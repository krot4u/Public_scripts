#!/usr/bin/env bash
set -euo pipefail

usage() {
    echo 'Usage: bash install.sh [setup|check|apply|refresh|rollback] [profile.json]'
    echo '       bash install.sh wireguard /path/wgP25.conf'
}

mode="${1:-apply}"
case "$mode" in
    -h|--help) usage; exit 0 ;;
    setup|check|apply|refresh|rollback|wireguard) ;;
    *) usage >&2; exit 2 ;;
esac
if [[ "$#" -gt 2 || ( "$#" -eq 2 && "$mode" != check && "$mode" != apply && "$mode" != wireguard ) ]]; then
    usage >&2
    exit 2
fi

marker=/etc/pistar-os-release
if [[ ! -r "$marker" ]] || ! grep -Fxq 'Pi-Star OS' "$marker" ||
    ! grep -Fxq 'Version: 2026.12.09.1' "$marker" || ! grep -Fxq 'Architecture: armhf' "$marker"; then
    echo 'This installer requires Pi-Star OS 2026.12.09.1 (armhf).' >&2
    exit 1
fi
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ "$mode" == check ]]; then
    command -v python3 >/dev/null || { echo 'Install python3 to check the profile.' >&2; exit 1; }
    exec python3 "$source_dir/qra_beta.py" check "${@:2}"
fi
if [[ "$EUID" -ne 0 ]] || ! mountpoint -q /data; then
    echo 'Run as root with the Pi-Star data partition mounted.' >&2
    exit 1
fi
if [[ "$mode" == apply || "$mode" == setup ]]; then
    missing=()
    for package in python3 curl; do
        if ! apk info -e "$package" >/dev/null; then
            missing+=("$package")
        fi
    done
    if [[ "${#missing[@]}" -gt 0 ]]; then
        apk add --no-cache "${missing[@]}"
    fi
fi
exec python3 "$source_dir/qra_beta.py" "$mode" "${@:2}"
