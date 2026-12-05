#!/usr/bin/env python3
"""Read-only Linux monitoring. No network probes or privileged operations."""
import argparse
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

ROOT = Path(__file__).resolve().parent
PROC = Path('/proc')


def read(name):
    return (PROC / name).read_text(encoding='ascii')


def try_read(fn):
    try:
        return fn()
    except (OSError, ValueError, IndexError, KeyError, UnicodeError):
        return None


def cpu_ticks():
    fields = list(map(int, read('stat').splitlines()[0].split()[1:9]))
    return sum(fields), fields[3] + fields[4]


def cpu_usage(old, new):
    if old is None or new is None:
        return None
    elapsed, idle = new[0] - old[0], new[1] - old[1]
    if elapsed <= 0 or not 0 <= idle <= elapsed:
        return None
    return round(100 * (elapsed - idle) / elapsed, 1)


def memory():
    vals = {}
    for line in read('meminfo').splitlines():
        k, v = line.split(':', 1)
        if k in ('MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree'):
            vals[k] = int(v.split()[0]) * 1024
    return dict(total=vals['MemTotal'], used=vals['MemTotal'] - vals['MemAvailable'],
                swap_total=vals['SwapTotal'], swap_used=vals['SwapTotal'] - vals['SwapFree'])


def disk(path):
    total, used, free = shutil.disk_usage(path)
    return dict(path=path, total=total, used=used, available=free)


def counters(iface):
    rows = {}
    for line in read('net/dev').splitlines()[2:]:
        name, data = line.split(':', 1)
        fields = data.split()
        rows[name.strip()] = int(fields[0]), int(fields[8])
    if not iface:
        def primary():
            routes = []
            for line in read('net/route').splitlines()[1:]:
                f = line.split()
                if f[1] == '00000000' and int(f[3], 16) & 1 and f[0] in rows:
                    routes.append((int(f[6]), f[0]))
            return min(routes)[1] if routes else None
        iface = try_read(primary)
        if not iface:
            options = [n for n in rows if n != 'lo']
            iface = options[0] if len(options) == 1 else None
    if iface not in rows:
        return None
    rx, tx = rows[iface]
    return dict(iface=iface, rx=rx, tx=tx, rx_rate=None, tx_rate=None)


def local_port(proto, port):
    # IPv4 and IPv6 in our own network namespace; this is not a reachability check.
    readable = False
    uncertain = False
    for suffix in ('', '6'):
        try:
            rows = read('net/' + proto + suffix).splitlines()[1:]
        except FileNotFoundError:
            continue
        except OSError:
            uncertain = True
            continue
        readable = True
        for line in rows:
            f = line.split()
            if int(f[1].rsplit(':', 1)[1], 16) != port:
                continue
            if proto == 'udp' or f[3] == '0A':
                return 'present'
    return 'unknown' if uncertain or not readable else 'absent'


def service_state(unit):
    try:
        p = subprocess.run(
            ['systemctl', '--no-pager', 'show', '--property=LoadState',
             '--property=ActiveState', '--', unit], capture_output=True,
            text=True, timeout=2, env=dict(os.environ, LC_ALL='C'),
        )
        vals = dict(line.split('=', 1) for line in p.stdout.splitlines() if '=' in line)
        if vals.get('LoadState') == 'not-found':
            return 'not-found'
        return vals.get('ActiveState', 'unknown') if p.returncode == 0 else 'unknown'
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown'


def client_traffic(path):
    if not path:
        return {'state': 'disabled'}
    try:
        with open(path, 'rb') as f:
            data = f.read(64 * 1024 + 1)
        if len(data) > 64 * 1024:
            return {'state': 'invalid'}
        value = json.loads(data)
        if not isinstance(value, dict) or value.get('version') != 1:
            return {'state': 'invalid'}
        age = time.time() - value['timestamp']
        return dict(value, state='stale' if age > 20 or age < -60 else 'ok')
    except FileNotFoundError:
        return {'state': 'missing'}
    except (OSError, ValueError, KeyError, TypeError):
        return {'state': 'invalid'}


class Sampler:
    def __init__(self, args):
        self.a = args
        self.lock = threading.Lock()
        self.samples = deque(maxlen=180)
        self.latest = None
        self.old_cpu = self.old_net = self.old_at = None
        self.services = {}
        self.last_service = None

    def tick(self):
        t = time.monotonic()
        cpu = try_read(cpu_ticks)
        usage = cpu_usage(self.old_cpu, cpu)
        self.old_cpu = cpu
        mem = try_read(memory)
        fs = try_read(lambda: disk(self.a.disk))
        net = try_read(lambda: counters(self.a.iface))
        old = self.old_net
        if net and old and old['iface'] == net['iface'] and t > self.old_at:
            for k in ('rx', 'tx'):
                if net[k] >= old[k]:
                    net[k + '_rate'] = round((net[k] - old[k]) / (t - self.old_at))
        self.old_net, self.old_at = net, t
        if self.last_service is None or t - self.last_service >= 15:
            self.services = {u: service_state(u) for u in self.a.service}
            self.last_service = t
        ports = {f'{p}:{n}': try_read(lambda: local_port(p, n)) or 'unknown'
                 for p, n in self.a.port_check}
        now = datetime.now(timezone.utc).isoformat(timespec='seconds')
        row = dict(timestamp=now, cpu=usage, memory=mem, disk=fs, net=net,
                   services=self.services, ports=ports, host=self.a.name,
                   load=try_read(lambda: list(os.getloadavg())),
                   uptime=try_read(lambda: int(float(read('uptime').split()[0]))),
                   interval=self.a.interval, traffic=client_traffic(getattr(self.a, 'traffic_file', None)))
        with self.lock:
            self.latest = row
            self.samples.append(dict(cpu=usage,
                                     mem=round(100 * mem['used'] / mem['total'], 1)
                                     if mem and mem['total'] else None,
                                     timestamp=now))

    def run(self):
        while True:
            start = time.monotonic()
            self.tick()
            time.sleep(max(0.25, self.a.interval - (time.monotonic() - start)))

    def snapshot(self):
        with self.lock:
            return None if self.latest is None else dict(self.latest, history=list(self.samples))


class Server(HTTPServer):
    def verify_request(self, request, client_address):
        return client_address[0] == '127.0.0.1' or client_address[0] in self.allowed_clients

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(3)
        return sock, addr

    def accepts_host(self, host):
        address, _, port = host.lower().rpartition(':')
        if port != str(self.server_port):
            return False
        if address in ('localhost', '127.0.0.1'):
            return True
        if not self.allowed_clients:
            return False
        try:
            IPv4Address(address)
        except ValueError:
            return False
        return True


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        host = self.headers.get_all('Host') or []
        if len(host) != 1 or not self.server.accepts_host(host[0]) or self.headers.get('Sec-Fetch-Site') == 'cross-site':
            self.send_error(403)
            return
        if self.path in self.server.assets:
            kind, body = self.server.assets[self.path]
            code = 200
        elif self.path == '/api/status':
            row = self.server.sampler.snapshot()
            code = 200 if row is not None else 503
            kind = 'application/json; charset=utf-8'
            body = json.dumps(row if row is not None else {'status': 'warming-up'},
                              ensure_ascii=False, allow_nan=False).encode()
        else:
            self.send_error(404)
            return
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy',
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def port_check(value):
    proto, sep, n = value.partition(':')
    if proto not in ('tcp', 'udp') or not sep or not re.fullmatch(r'[0-9]{1,5}', n) or not 1 <= int(n) <= 65535:
        raise argparse.ArgumentTypeError('例如 tcp:28609 或 udp:443')
    return proto, int(n)


def main():
    p = argparse.ArgumentParser(description='只读 Linux VPS 探针')
    p.add_argument('--port', type=int, default=17890, help='面板端口（默认 17890）')
    p.add_argument('--allow-from', type=IPv4Address, action='append', default=[],
                   help='允许此客户端 IPv4 直连，可重复指定')
    p.add_argument('--name', default=os.uname().nodename, help='面板显示名')
    p.add_argument('--interval', type=int, default=5, help='采样间隔，3–60 秒（默认 5 秒）')
    p.add_argument('--iface', help='网卡名；默认选 IPv4 默认路由网卡')
    p.add_argument('--disk', default='/', help='要监控的文件系统路径（默认 /）')
    p.add_argument('--service', action='append', default=[], help='systemd 服务名，可重复')
    p.add_argument('--port-check', action='append', type=port_check, default=[],
                   help='只读检查本机端口，可重复；如 tcp:28609')
    p.add_argument('--traffic-file', help='可选：独立采集器的 JSON 快照路径')
    a = p.parse_args()
    if not 1024 <= a.port <= 65535 or not 3 <= a.interval <= 60:
        p.error('端口须在 1024–65535，采样间隔须在 3–60 秒')
    if len(a.service) > 4 or any(not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@-]{0,126}\.service', u)
                                 for u in a.service):
        p.error('最多 4 个完整的 systemd 服务名，例如 sing-box.service')
    if len(a.port_check) > 16:
        p.error('最多检查 16 个本机端口')
    if not Path('/proc/meminfo').is_file():
        p.error('需要 Linux /proc；请在 VPS 上运行，不是在 Mac 上启动')
    sampler = Sampler(a)
    bind = '0.0.0.0' if a.allow_from else '127.0.0.1'
    with Server((bind, a.port), Handler) as server:
        server.allowed_clients = {str(addr) for addr in a.allow_from}
        server.sampler = sampler
        server.assets = {url: (mime + '; charset=utf-8', (ROOT / fname).read_bytes())
                         for url, mime, fname in [('/', 'text/html', 'index.html'),
                            ('/style.css', 'text/css', 'style.css'),
                            ('/app.js', 'text/javascript', 'app.js')]}
        threading.Thread(target=sampler.run, daemon=True).start()
        print(f'VPS Probe · http://127.0.0.1:{a.port}', flush=True)
        if server.allowed_clients:
            print(f'IPv4 直连：{bind}:{a.port}，允许 {", ".join(sorted(server.allowed_clients))}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
