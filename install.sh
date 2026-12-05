#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
config=/etc/vps-probe-traffic.conf
access_config=/etc/vps-probe-access.conf
app_dir=/opt/vps-probe
units=(vps-probe-capture.service vps-probe.service)

die() {
    printf '安装失败：%s\n' "$*" >&2
    exit 1
}

usage() {
    cat <<'EOF'
用法：bash install.sh [--iface 网卡] [--local-address 本机地址] [--port tcp:端口|udp:端口]
                     [--allow-from 客户端IPv4 | --append-from 客户端IPv4 | --local-only]
默认选取默认路由的网卡和该网卡的全局作用域地址，统计 tcp:28609。
--local-address 和 --port 可以重复。已有配置会保留。
--allow-from 设置直连名单，--append-from 追加至现有名单。两者可重复指定地址。
--local-only 恢复仅本机访问。
EOF
}

iface=''
addresses=()
ports=()
access_mode=''
access_ips=()
local_only=false
original_args=("$@")
while (( $# )); do
    case $1 in
        -h|--help) usage; exit 0 ;;
        --local-only) local_only=true; shift ;;
        --iface|--local-address|--port|--allow-from|--append-from)
            (( $# >= 2 )) && [[ -n $2 && $2 != --* ]] || die "$1 缺少参数"
            case $1 in
                --iface) iface=$2 ;;
                --local-address) addresses+=("$2") ;;
                --port) ports+=("$2") ;;
                --allow-from|--append-from)
                    [[ -z $access_mode || $access_mode == "$1" ]] || die '--allow-from 和 --append-from 不能同时使用。'
                    access_mode=$1
                    access_ips+=("$2")
                    ;;
            esac
            shift 2
            ;;
        *) die "未知参数 $1。查看 --help。" ;;
    esac
done

[[ -d /run/systemd/system ]] || die '需要运行 systemd 的 Linux。'
if (( EUID != 0 )); then
    command -v sudo >/dev/null || die '需要 root 权限或 sudo。'
    exec sudo -- bash "$source_dir/install.sh" "${original_args[@]}"
fi

for command in curl ip ss flock systemctl; do
    command -v "$command" >/dev/null || die "缺少 $command。"
done
[[ -x /usr/bin/python3 ]] && /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' \
    || die '需要 /usr/bin/python3（Python 3.8 或更新版本）。'

exec 9>/run/lock/vps-probe-install.lock
flock -n 9 || die '另一个安装正在进行。'

access_args=''
if [[ -n $access_mode ]]; then
    [[ $local_only == false ]] || die '直连地址和 --local-only 不能同时使用。'
    access_args=$(/usr/bin/python3 - "$access_config" "$access_mode" "${access_ips[@]}" <<'PY'
from ipaddress import IPv4Address
from pathlib import Path
import sys

path, mode, *addresses = sys.argv[1:]
config = Path(path)
if mode == '--append-from' and config.exists():
    line = config.read_text().strip()
    prefix = 'VPS_ACCESS_ARGS="'
    if not line.startswith(prefix) or not line.endswith('"'):
        sys.exit(f'无法读取现有直连配置 {config}')
    old_args = line[len(prefix):-1].split()
    if len(old_args) % 2 or any(flag != '--allow-from' for flag in old_args[::2]):
        sys.exit(f'无法读取现有直连配置 {config}')
    addresses = old_args[1::2] + addresses
try:
    unique = dict.fromkeys(IPv4Address(address) for address in addresses)
except ValueError:
    sys.exit('直连名单仅接受 IPv4 地址。')
print(' '.join(f'--allow-from {address}' for address in unique))
PY
    ) || die '无法更新直连名单。'
fi

if [[ -e $config ]]; then
    [[ -z $iface ]] && (( ${#addresses[@]} == 0 && ${#ports[@]} == 0 )) \
        || die "已存在 $config。请在该文件中调整采集参数。"
    printf '沿用现有配置 %s\n' "$config"
else
    if [[ -z $iface ]]; then
        iface=$(ip -o -4 route show default | awk '{for (i=1;i<NF;i++) if ($i=="dev") {print $(i+1); exit}}')
    fi
    if [[ -z $iface ]]; then
        iface=$(ip -o -6 route show default | awk '{for (i=1;i<NF;i++) if ($i=="dev") {print $(i+1); exit}}')
    fi
    [[ $iface =~ ^[A-Za-z0-9_.:-]+$ && $iface != lo ]] || die '请用 --iface 指定非回环网卡。'
    ip link show dev "$iface" >/dev/null || die "找不到网卡 $iface。"
    if (( ${#ports[@]} == 0 )); then
        ports=(tcp:28609)
    fi

    config_lines=$(/usr/bin/python3 -B - "$source_dir" "$iface" "${#addresses[@]}" "${addresses[@]}" "${ports[@]}" <<'PY'
import json
import subprocess
import sys
from argparse import ArgumentTypeError
from ipaddress import ip_address

source_dir, iface, count, *values = sys.argv[1:]
sys.path.insert(0, source_dir)
from traffic import local_arg, port_arg

addresses, ports = values[:int(count)], values[int(count):]
interface = json.loads(subprocess.check_output(['ip', '-j', 'address', 'show', 'dev', iface]))[0]
assigned = {ip_address(item['local']): item['scope'] for item in interface['addr_info']}
try:
    addresses = [ip_address(addr) for addr in addresses] if addresses else [
        addr for addr, scope in assigned.items() if scope == 'global'
    ]
    addresses = list(dict.fromkeys(addresses))
    ports = list(dict.fromkeys(f'{"tcp" if proto == 6 else "udp"}:{port}'
                               for proto, port in map(port_arg, ports)))
    if not 1 <= len(addresses) <= 16 or len(ports) > 16:
        raise ValueError('需要 1–16 个本机地址和 1–16 个代理端口。')
    for addr in addresses:
        local_arg(str(addr))
        if addr not in assigned:
            raise ValueError(f'{addr} 未绑定在 {iface} 上。')
except (ValueError, ArgumentTypeError) as exc:
    sys.exit(str(exc))

capture = [f'--iface {iface}', *(f'--local-address {addr}' for addr in addresses),
           *(f'--port {port}' for port in ports)]
panel = [f'--iface {iface}', '--service sing-box.service', *(f'--port-check {port}' for port in ports)]
print(f'VPS_TRAFFIC_ARGS="{" ".join(capture)}"')
print(f'VPS_PANEL_ARGS="{" ".join(panel)}"')
PY
    ) || die '无法生成采集配置。'

    if ! systemctl is-active --quiet vps-probe.service && [[ -n $(ss -H -lnt 'sport = :17890') ]]; then
        die 'TCP 17890 已被占用，请先释放面板端口。'
    fi
    for port in "${ports[@]}"; do
        proto=${port%%:*}
        option=-lnt
        [[ $proto == udp ]] && option=-lnu
        if [[ -z $(ss -H "$option" "sport = :${port#*:}") ]]; then
            printf '当前没有监听 %s，代理开始监听后才能看到对应流量。\n' "$port" >&2
        fi
    done
fi

restart_units=("${units[@]}")
if [[ -n $access_mode || $local_only == true ]] \
    && cmp -s "$source_dir/traffic.py" "$app_dir/traffic.py" \
    && cmp -s "$source_dir/${units[0]}" "/etc/systemd/system/${units[0]}" \
    && systemctl is-active --quiet "${units[0]}"; then
    restart_units=("${units[1]}")
fi

getent group vpsprobe-view >/dev/null || groupadd --system vpsprobe-view
install -d -m 0755 "$app_dir"
for asset in probe.py traffic.py index.html app.js style.css; do
    install -m 0644 "$source_dir/$asset" "$app_dir/$asset"
done
if [[ ! -e $config ]]; then
    temp_config=$(mktemp "${config}.XXXXXX")
    trap 'rm -f -- "$temp_config"' EXIT
    printf '%s\n' "$config_lines" > "$temp_config"
    chmod 0640 "$temp_config"
    mv -T -- "$temp_config" "$config"
fi
if [[ -n $access_mode || $local_only == true ]]; then
    temp_access=$(mktemp "${access_config}.XXXXXX")
    printf 'VPS_ACCESS_ARGS="%s"\n' "$access_args" > "$temp_access"
    mv -T -- "$temp_access" "$access_config"
fi
for unit in "${units[@]}"; do
    install -m 0644 "$source_dir/$unit" /etc/systemd/system/
done
systemctl daemon-reload
systemctl restart "${restart_units[@]}"

for (( attempt=0; attempt<15; attempt++ )); do
    if systemctl is-active --quiet "${units[0]}" && systemctl is-active --quiet "${units[1]}" \
        && curl --noproxy '*' -fs --max-time 2 http://127.0.0.1:17890/api/status \
        | /usr/bin/python3 -c 'import json, sys; sys.exit(json.load(sys.stdin)["traffic"]["state"] != "ok")' 2>/dev/null; then
        systemctl enable "${units[@]}"
        printf '\nVPS 探针已启动，面板地址 http://127.0.0.1:17890\n'
        if [[ -n $access_args ]]; then
            printf '直连已启用，TCP 17890 允许 %s。\n' "${access_args//--allow-from /}"
        fi
        exit 0
    fi
    sleep 1
done
journalctl -u "${units[0]}" -u "${units[1]}" -n 20 --no-pager >&2
die '面板未读到有效的采集快照。'
