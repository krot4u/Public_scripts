#!/bin/sh
set -eu

main() {
    release=/etc/pistar-os-release
    if ! grep -Fxq 'Pi-Star OS' "$release" ||
        ! grep -Fxq 'Version: 2026.12.09.1' "$release" ||
        ! grep -Fxq 'Architecture: armhf' "$release"; then
        echo 'Установщик рассчитан на Pi-Star OS Beta 2026.12.09.1 (armhf).' >&2
        return 1
    fi
    if [ "$(id -u)" -ne 0 ] || ! mountpoint -q /data; then
        echo 'Запустите установщик через sudo на загруженном Pi-Star OS.' >&2
        return 1
    fi

    case "${1:-}" in
        '') exec 3</dev/tty ;;
        --check) ;;
        *) echo 'Неизвестный параметр установщика.' >&2; return 2 ;;
    esac

    for package in bash curl; do
        if ! apk info -e "$package" >/dev/null; then
            apk add --no-cache "$package" </dev/null
        fi
    done
    workdir=$(mktemp -d)
    trap 'rm -rf -- "$workdir"' EXIT
    cd "$workdir"
    archive=qra-pistar-os-beta-2026.12.09.1.tar.gz
    curl -4 -fsSL --proto '=https' --max-time 60 \
        "https://raw.githubusercontent.com/krot4u/Public_scripts/dd9effac1f4ef427510f9fe7a6470c3c29636afa/PiStarOS-Beta/$archive" \
        -o "$archive"
    printf '%s  %s\n' '4c3d4f422fc1114540c18f39f547b49f2d5cfc65e7ae0ebae31e9b5ca996b88d' "$archive" | sha256sum -c - >/dev/null
    tar -xzf "$archive"
    cd PiStarOS-Beta
    sha256sum -c SHA256SUMS >/dev/null
    if [ "${1:-}" = --check ]; then
        echo 'Комплект QRA готов к установке.'
        return 0
    fi
    bash install.sh setup <&3
    echo 'Настройка QRA завершена.'
}

main "$@"
