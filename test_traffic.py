from argparse import ArgumentTypeError
from ipaddress import ip_address
import json
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest.mock import patch

import probe
import traffic as t

pack_ip = lambda s: ip_address(s).packed
LOCAL = '192.0.2.10'
REMOTE = '8.8.8.8'


def l4(sport, dport, proto):
    return struct.pack('!HH', sport, dport) + bytes(16 if proto == t.TCP else 4)


def v4(src, dst, sport, dport, proto=t.TCP, size=900, frag=0, ihl=5):
    return (bytes([0x40 | ihl, 0]) + struct.pack('!HHH', size, 0, frag) +
            bytes([64, proto, 0, 0]) + pack_ip(src) + pack_ip(dst) +
            bytes(4 * (ihl - 5)) + l4(sport, dport, proto))


def v6(src, dst, sport, dport, proto=t.UDP, ext=None):
    nxt, extra = ext if ext else (proto, b'')
    return (b'\x60\x00\x00\x00' + struct.pack('!HBB', 80, nxt, 64) +
            pack_ip(src) + pack_ip(dst) + extra + l4(sport, dport, proto))


class Packets(unittest.TestCase):
    def test_directions_and_filtering(self):
        scope = {pack_ip(LOCAL)}, {(t.TCP, 28609)}
        inbound = v4(REMOTE, LOCAL, 50000, 28609, size=1200, ihl=6)
        outbound = v4(LOCAL, REMOTE, 28609, 50000, size=900)
        self.assertEqual((REMOTE, 0, 1200), t.classify(inbound, t.ETH_P_IP, t.HOST, *scope))
        self.assertEqual((REMOTE, 1, 900), t.classify(outbound, t.ETH_P_IP, t.OUTGOING, *scope))
        for packet, pkt_type in [
            (inbound, t.OUTGOING), (outbound, t.HOST),
            (v4(REMOTE, '192.0.2.11', 50000, 28609), t.HOST),
            (v4(REMOTE, LOCAL, 50000, 22), t.HOST),
            (v4('192.168.0.2', LOCAL, 50000, 28609), t.HOST),
            (v4(LOCAL, REMOTE, 50000, 443), t.OUTGOING),
            (v4(REMOTE, LOCAL, 50000, 28609, t.UDP), t.HOST),
            (v4(REMOTE, LOCAL, 50000, 28609, frag=1), t.HOST),
            (inbound[:21], t.HOST),
            (inbound, 3),
        ]:
            self.assertIsNone(t.classify(packet, t.ETH_P_IP, pkt_type, *scope))

    def test_ipv6_udp_and_extension(self):
        a, b = '2606:4700::1111', '2001:db8::1'
        p = v6(a, b, 51000, 443, ext=(0, bytes([t.UDP, 0]) + bytes(6)))
        scope = {pack_ip(b)}, {(t.UDP, 443)}
        self.assertEqual((a, 0, 120), t.classify(p,t.ETH_P_IPV6,t.HOST,*scope))
        o = v6(b, a, 443, 51000)
        self.assertEqual((a, 1, 120), t.classify(o,t.ETH_P_IPV6,t.OUTGOING,*scope))
        frag = v6(a, b, 51000, 443, ext=(44, bytes([t.UDP,0,0,8]) + bytes(4)))
        self.assertIsNone(t.classify(frag,t.ETH_P_IPV6,t.HOST,*scope))

    @patch('traffic.socket.socket')
    def test_socket_setup(self, socket):
        t.open_packet_socket('eth0')
        socket.assert_called_once_with(t.socket.AF_PACKET, t.socket.SOCK_DGRAM, 0)
        socket.return_value.bind.assert_called_once_with(('eth0', t.ETH_P_ALL))

    def test_arguments(self):
        self.assertEqual(t.port_arg('udp:443'), (17,443))
        for s in ('udp:0','tcp:65536','any:1','tcp:123456','udp:４４３'):
            with self.assertRaises(ArgumentTypeError):
                t.port_arg(s)


class Export(unittest.TestCase):
    def test_aggregation_overflow_and_snapshot_age(self):
        book = t.Totals(max_ips=2,top=1)
        for row in [('8.8.8.8',0,100),('8.8.8.8',1,250),('1.1.1.1',1,100),
                    ('9.9.9.9',0,25),('9.9.9.9',1,15)]:
            book.add(*row)
        payload = book.snapshot('eth0',['tcp:28609'],12)
        self.assertEqual(payload['rows'],[dict(ip='8.8.8.8',up=100,down=250)])
        self.assertEqual((payload['total_up'],payload['total_down']),(125,365))
        self.assertTrue(payload['overflow'])
        self.assertEqual((payload['other_up'],payload['other_down']),(25,115))
        self.assertEqual(payload['kernel_drops'],12)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'clients.json'
            self.assertEqual(probe.client_traffic(p)['state'],'missing')
            t.write_atomic(p,payload)
            self.assertEqual(p.stat().st_mode & 0o777,0o640)
            self.assertEqual(probe.client_traffic(p)['state'],'ok')
            payload['timestamp']=int(time.time())-21
            t.write_atomic(p,payload)
            self.assertEqual(probe.client_traffic(p)['state'],'stale')
            p.write_text('invalid')
            self.assertEqual(probe.client_traffic(p)['state'],'invalid')
            self.assertEqual(set(Path(d).iterdir()),{p})


if __name__ == '__main__':
    unittest.main()
