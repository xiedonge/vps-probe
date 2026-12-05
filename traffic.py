#!/usr/bin/env python3
"""Passive Linux source IP byte totals. Never transmits or logs packet content."""
import argparse
from functools import lru_cache
from ipaddress import ip_address
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import time

ETH_P_ALL = 3
ETH_P_IP = 0x0800
ETH_P_IPV6 = 0x86DD
HOST = 0
OUTGOING = 4
SOL_PACKET = 263
PACKET_STATISTICS = 6
TOP = 100
MAX_IPS = 4096
CAPTURE_LEN = 256
TCP, UDP = 6, 17
U16 = struct.Struct('!H')
PORTS = struct.Struct('!HH')


def parse_header(buf, ether):
    """Return (src, dst, proto, sport, dport, IP packet length) or None."""
    n = len(buf)
    if ether == ETH_P_IP and n >= 20 and buf[0] >> 4 == 4:
        at = (buf[0] & 15) * 4
        total = U16.unpack_from(buf, 2)[0]
        if at < 20 or U16.unpack_from(buf, 6)[0] & 0x1fff:
            return None
        src, dst, proto = buf[12:16], buf[16:20], buf[9]
    elif ether == ETH_P_IPV6 and n >= 40 and buf[0] >> 4 == 6:
        payload = U16.unpack_from(buf, 4)[0]
        if not payload:  # jumbograms not supported
            return None
        total, at, proto = 40 + payload, 40, buf[6]
        src, dst = buf[8:24], buf[24:40]
        for _ in range(8):
            if proto not in (0, 43, 44, 51, 60):
                break
            if at + 2 > min(n, total):
                return None
            next_proto = buf[at]
            if proto == 44:
                if at + 8 > min(n,total) or U16.unpack_from(buf, at + 2)[0] & 0xfff8:
                    return None
                at += 8
            elif proto == 51:
                at += (buf[at + 1] + 2) * 4
            else:
                at += (buf[at + 1] + 1) * 8
            proto = next_proto
    else:
        return None
    min_transport = 20 if proto == TCP else 8 if proto == UDP else 0
    if not min_transport or at + min_transport > min(n, total):
        return None
    sport, dport = PORTS.unpack_from(buf, at)
    return src, dst, proto, sport, dport, total


@lru_cache(maxsize=8192)
def public_address(raw):
    addr = ip_address(raw)
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return str(addr) if addr.is_global and not addr.is_multicast else None


def classify(buf, ether, packet_type, locals_, service_ports):
    if packet_type not in (HOST, OUTGOING):
        return None
    parsed = parse_header(buf, ether)
    if not parsed:
        return None
    src, dst, proto, sport, dport, size = parsed
    if packet_type == HOST and dst in locals_ and (proto, dport) in service_ports:
        ip, direction = public_address(src), 0
    elif packet_type == OUTGOING and src in locals_ and (proto, sport) in service_ports:
        ip, direction = public_address(dst), 1
    else:
        return None
    return (ip, direction, size) if ip is not None else None


class Totals:
    def __init__(self, max_ips=MAX_IPS, top=TOP):
        self.started = int(time.time())
        self.rows = {}
        self.limits = max_ips, top
        self.overflow = [0, 0]
        self.total = [0, 0]

    def add(self, ip, direction, size):
        self.total[direction] += size
        if ip not in self.rows and len(self.rows) >= self.limits[0]:
            self.overflow[direction] += size
            return
        self.rows.setdefault(ip, [0, 0])[direction] += size

    def snapshot(self, iface, ports, kernel_drops):
        sorted_rows = sorted(self.rows.items(), key=lambda row: (-sum(row[1]), row[0]))
        rows = sorted_rows[:self.limits[1]]
        rest = sorted_rows[self.limits[1]:]
        other = [sum(v[i] for _, v in rest) + self.overflow[i] for i in (0, 1)]
        return dict(version=1, timestamp=int(time.time()), started=self.started,
                    iface=iface, ports=ports, kernel_drops=kernel_drops,
                    total_up=self.total[0], total_down=self.total[1], tracked=len(self.rows),
                    capacity=self.limits[0], other_up=other[0], other_down=other[1],
                    overflow=bool(any(self.overflow)),
                    rows=[dict(ip=ip, up=pair[0], down=pair[1]) for ip,pair in rows])


def write_atomic(path, payload):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.probe-', suffix='.json')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=True, separators=(',', ':'))
            os.fchmod(f.fileno(), 0o640)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def port_arg(s):
    name, sep, val = s.partition(':')
    if name not in ('tcp', 'udp') or not sep or not val.isascii() or not val.isdecimal() or not 1 <= len(val) <= 5 or not 1 <= int(val) <= 65535:
        raise argparse.ArgumentTypeError('格式 tcp:28609 或 udp:实际端口')
    return (TCP if name == 'tcp' else UDP), int(val)


def local_arg(s):
    try:
        addr = ip_address(s)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('必须是网卡上实际配置的 IPv4 或 IPv6 地址') from exc
    if addr.is_loopback or addr.is_unspecified or addr.is_multicast or '%' in s:
        raise argparse.ArgumentTypeError('不可使用回环、未指定、多播或带接口 scope 的 IP')
    return addr.packed


def open_packet_socket(iface):
    # Initial zero protocol avoids receiving packets on other interfaces before bind.
    s = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, 0)
    try:
        s.bind((iface, ETH_P_ALL))
        s.settimeout(.5)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
    except BaseException:
        s.close()
        raise
    return s


def main():
    p = argparse.ArgumentParser(description='仅聚合指定本机代理端口的客户端公网 IP 字节数')
    p.add_argument('--iface', required=True)
    p.add_argument('--local-address', type=local_arg, action='append', required=True)
    p.add_argument('--port', type=port_arg, action='append', required=True)
    p.add_argument('--output', type=Path, default=Path('/run/vps-probe-traffic/clients.json'))
    a = p.parse_args()
    locals_, ports = set(a.local_address), set(a.port)
    if len(ports) > 16 or len(locals_) > 16 or a.iface == 'lo':
        p.error('最多 16 个代理端口和 16 个本机地址，网卡须是非回环网卡')
    if not a.output.is_absolute() or not a.output.parent.is_dir():
        p.error('输出需要绝对路径，且目录必须已存在')
    labels = [f"{'tcp' if proto == TCP else 'udp'}:{port}" for proto,port in sorted(ports)]
    totals = Totals()
    drops = 0
    try:
        with open_packet_socket(a.iface) as s:
            print(f"统计 {a.iface}: {', '.join(labels)}", flush=True)
            next_write = 0
            while True:
                now = time.monotonic()
                if now >= next_write:
                    _, delta_drops = struct.unpack('=II', s.getsockopt(SOL_PACKET, PACKET_STATISTICS, 8))
                    drops += delta_drops
                    write_atomic(a.output, totals.snapshot(a.iface, labels, drops))
                    next_write = now + 5
                try:
                    buf, info = s.recvfrom(CAPTURE_LEN)
                except socket.timeout:
                    continue
                match = classify(buf, info[1], info[2], locals_, ports)
                if match:
                    totals.add(*match)
    except OSError as exc:
        p.exit(1, f'采集失败：{exc}；检查网卡、输出目录与 CAP_NET_RAW 权限。\n')


if __name__ == '__main__':
    main()
