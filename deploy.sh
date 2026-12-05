#!/usr/bin/env bash

deploy() (
    set -euo pipefail
    tmp=$(mktemp -d)
    trap 'rm -rf -- "$tmp"' EXIT

    archive='https://github.com/xiedonge/vps-probe/archive/refs/tags/v0.2.0.tar.gz'
    curl -q -fsSL --retry 3 --connect-timeout 15 "$archive" -o "$tmp/source.tar.gz"
    tar -xzf "$tmp/source.tar.gz" --strip-components=1 -C "$tmp"
    bash "$tmp/install.sh" "$@"
)

deploy "$@"
