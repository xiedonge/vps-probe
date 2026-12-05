#!/usr/bin/env bash

deploy() (
    set -euo pipefail
    if [[ ${1:-} == --direct ]]; then
        peer=${SSH_CONNECTION:-}
        peer=${peer%% *}
        if [[ ! $peer =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
            printf '请从要访问面板的设备用 IPv4 SSH 登录，或用 --allow-from 指定客户端 IPv4。\n' >&2
            exit 1
        fi
        shift
        set -- --append-from "$peer" "$@"
    fi
    tmp=$(mktemp -d)
    trap 'rm -rf -- "$tmp"' EXIT

    archive='https://github.com/xiedonge/vps-probe/archive/refs/tags/v0.2.2.tar.gz'
    curl -q -fsSL --retry 3 --connect-timeout 15 "$archive" -o "$tmp/source.tar.gz"
    tar -xzf "$tmp/source.tar.gz" --strip-components=1 -C "$tmp"
    bash "$tmp/install.sh" "$@"
)

deploy "$@"
