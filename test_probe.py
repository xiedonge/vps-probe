import argparse
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import tempfile
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import probe


class SamplingTest(unittest.TestCase):
    def test_cpu_delta(self):
        self.assertIsNone(probe.cpu_usage(None, (100, 50)))
        self.assertEqual(probe.cpu_usage((100, 50), (200, 75)), 75)
        self.assertIsNone(probe.cpu_usage((100, 50), (90, 51)))

    def test_proc_and_bounded_history(self):
        self.assertGreater(probe.memory()['total'], 0)
        a = argparse.Namespace(disk='/', iface=None, service=[], port_check=[],
                               name='测试', interval=5)
        s = probe.Sampler(a)
        for _ in range(182):
            s.tick()
        result = s.snapshot()
        self.assertEqual(180, len(result['history']))
        self.assertGreater(result['disk']['total'], 0)
        self.assertGreaterEqual(result['uptime'], 0)

    def test_live_local_port_detection(self):
        with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
            tcp.bind(('127.0.0.1', 0))
            udp.bind(('127.0.0.1', 0))
            tp, up = tcp.getsockname()[1], udp.getsockname()[1]
            self.assertEqual(probe.local_port('tcp', tp), 'absent')
            tcp.listen()
            self.assertEqual(probe.local_port('tcp', tp), 'present')
            self.assertEqual(probe.local_port('udp', up), 'present')

    @patch('probe.subprocess.run')
    def test_service(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, 'LoadState=loaded\nActiveState=active\n', '')
        self.assertEqual(probe.service_state('sing-box.service'), 'active')
        run.return_value = subprocess.CompletedProcess([], 1, 'LoadState=not-found\nActiveState=inactive\n', '')
        self.assertEqual(probe.service_state('unknown.service'), 'not-found')
        run.side_effect = subprocess.TimeoutExpired('systemctl', 2)
        self.assertEqual(probe.service_state('slow.service'), 'unknown')

    def test_cli_parser(self):
        self.assertEqual(probe.port_check('tcp:28609'), ('tcp', 28609))
        for invalid in ('udp:0', 'tcp:65536', 'dns:53', 'udp: 443'):
            with self.assertRaises(argparse.ArgumentTypeError):
                probe.port_check(invalid)


class HttpTest(unittest.TestCase):
    def test_run_cli_and_request(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        path = Path(__file__).with_name('probe.py')
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        sample = Path(fixture.name) / 'clients.json'
        sample.write_text(json.dumps(dict(version=1, timestamp=int(time.time()), total_up=1024,
                                          rows=[dict(ip='203.0.113.35', up=1024, down=2048)])))
        p = subprocess.Popen([sys.executable, str(path), '--port', str(port),
                              '--name', 'RackNerd 测试', '--interval', '3', '--traffic-file', str(sample),
                              '--service', 'sing-box.service', '--port-check', f'tcp:{port}'],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def get(path, headers=None):
            with_conn = HTTPConnection('127.0.0.1', port, timeout=2)
            try:
                with_conn.request('GET', path, headers=headers or {})
                r = with_conn.getresponse()
                return r.status, dict(r.getheaders()), r.read()
            finally:
                with_conn.close()
        try:
            deadline = time.monotonic() + 9
            while True:
                try:
                    resp = get('/api/status')
                    if resp[0] == 200 and len(json.loads(resp[2])['history']) >= 2:
                        break
                except ConnectionRefusedError:
                    pass
                if time.monotonic() > deadline or p.poll() is not None:
                    self.fail('CLI did not produce two live samples')
                time.sleep(.15)
            row = json.loads(resp[2])
            self.assertEqual(row['host'], 'RackNerd 测试')
            self.assertIsNotNone(row['cpu'])
            self.assertEqual(row['traffic']['state'], 'ok')
            self.assertEqual(row['traffic']['rows'][0]['ip'], '203.0.113.35')
            self.assertEqual(row['ports'][f'tcp:{port}'], 'present')
            self.assertIn('sing-box.service', row['services'])
            self.assertEqual(resp[1]['Cache-Control'], 'no-store')
            self.assertIn("frame-ancestors 'none'", resp[1]['Content-Security-Policy'])
            self.assertEqual(get('/')[0], 200)
            self.assertEqual(get('/app.js')[0], 200)
            self.assertEqual(get('/style.css')[0], 200)
            self.assertEqual(get('/anything-else')[0], 404)
            self.assertEqual(get('/api/status', {'Host': f'invalid.test:{port}'})[0], 403)
            self.assertEqual(get('/api/status', {'Sec-Fetch-Site': 'cross-site'})[0], 403)
        finally:
            p.terminate()
            p.communicate(timeout=5)


if __name__ == '__main__':
    unittest.main()
