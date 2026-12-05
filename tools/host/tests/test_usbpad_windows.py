import runpy
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HOST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOST))
import switch_remote
import usbpad


class FakeSerial:
    def __init__(self, *, port, **settings):
        if port is not None:
            raise AssertionError('must configure lines before opening')
        self.settings = settings
        self.port = port
        self.timeout = settings['timeout']
        self.write_timeout = settings['write_timeout']
        self.incoming = bytearray(b'ROM banner\r\n')
        self.outgoing = []
        self.closed = False

    def open(self):
        if self.port != 'COM12' or self.dtr or self.rts:
            raise AssertionError('unexpected initial port or line state')

    @property
    def in_waiting(self):
        return len(self.incoming)

    def read(self, n):
        out = bytes(self.incoming[:n])
        del self.incoming[:n]
        return out

    def write(self, data):
        self.outgoing.append(data)
        line = data.strip().split(b' ')[0]
        answers = {b'AUTH': b'OK auth', b'PING': b'OK pong', b'RESET': b'OK reset',
                   b'BTN': b'OK btn', b'MBEGIN': b'OK begin', b'MEV': b'OK macro state=ready',
                   b'MPLAY': b'OK play'}
        self.incoming.extend(answers[line] + b'\r\n')
        return len(data)

    def close(self):
        self.closed = True


class WindowsSerialTest(unittest.TestCase):
    def test_com_uses_existing_auth_button_and_neutral_protocol(self):
        opened = []

        def serial(**kw):
            opened.append(FakeSerial(**kw))
            return opened[-1]

        fake = SimpleNamespace(Serial=serial, SerialTimeoutException=TimeoutError)
        with patch.object(usbpad, 'WINDOWS', True), patch.dict(sys.modules, serial=fake):
            client = switch_remote.make_client('usb://com12', keepalive_s=0)
            self.assertEqual(client.serial_device, 'COM12')
            self.assertEqual(client.request('ping')['result'], {'pong': 'pong'})
            self.assertTrue(client.request('input.button', {'button': 'a', 'duration_ms': 78})['ok'])
            sample = {'format': 'eden-input-macro', 'duration_frames': 7,
                      'events': [{'frame': 0, 'buttons': ['a']}]}
            self.assertEqual(client.play_macro(sample), {'accepted': True, 'samples': 1})
            with self.assertRaises(socket.timeout):
                client.conn.sock.recv(64)
            self.assertEqual(client.scene_status()['gate'], 'no_scene_receiver')
            client.close()
        self.assertEqual(len(opened), 1)
        port = opened[0]
        self.assertEqual(port.settings['baudrate'], 921600)
        self.assertEqual(port.settings['bytesize'], 8)
        self.assertEqual(port.settings['parity'], 'N')
        self.assertEqual(port.settings['stopbits'], 1)
        self.assertEqual(port.timeout, 5.0)
        self.assertEqual(port.write_timeout, 5.0)
        self.assertTrue(port.closed)
        self.assertEqual(port.outgoing, [
            b'\nAUTH serial-link-no-token\n', b'PING\n', b'BTN 0 tap 78\n',
            b'MBEGIN 1 7\n', b'MEV 0 1 0 0 0 0\nMSTATUS\n', b'MPLAY\n', b'RESET\n',
        ])

    def test_windows_import_does_not_use_getuid(self):
        with patch.object(switch_remote.os, 'getuid', None, create=True):
            imported = runpy.run_path(str(HOST / 'switch_remote.py'))
        self.assertIsNone(imported['DEFAULT_CAPD'])

    def test_busy_com_does_not_try_another_device(self):
        def busy_open():
            raise PermissionError('COM12 is already open')
        port = FakeSerial(port=None, timeout=5.0, write_timeout=5.0)
        port.open = busy_open
        fake = SimpleNamespace(Serial=lambda **kw: port, SerialTimeoutException=TimeoutError)
        with patch.object(usbpad, 'WINDOWS', True), patch.dict(sys.modules, serial=fake):
            client = switch_remote.make_client('usb://COM12', keepalive_s=0)
            response = client.request('ping')
            self.assertFalse(response['ok'])
            self.assertEqual(response['error']['code'], 'unreachable')
            self.assertIsNone(client.conn.sock)
            self.assertEqual(port.outgoing, [])

    def test_rejects_wrong_com_device(self):
        with patch.object(usbpad, 'WINDOWS', True):
            for spec in ('COM0', 'COM12/extra', '/dev/ttyUSB0', 'COM'):
                with self.subTest(spec=spec), self.assertRaises(ValueError):
                    usbpad.device_path(spec)
