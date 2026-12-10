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

    case "$(apk --print-arch)" in
        armhf) archive=qra-pistar-os-beta-armhf-0f203a568df167288c0f93946356bf271b4aeb84e4179c3ef9a066ab072f0f7f.tar.gz ;;
        *) echo 'Для архитектуры этой системы нет пакета QRA.' >&2; return 1 ;;
    esac

    for package in bash curl; do
        if ! apk info -e "$package" >/dev/null; then
            apk add --no-cache "$package" </dev/null
        fi
    done
    workdir=$(mktemp -d /data/.qra-beta-install.XXXXXX)
    trap 'rm -rf -- "$workdir"' EXIT
    cd "$workdir"
    curl -4 -fsSL --proto '=https' --max-time 60 \
        "https://s3.qra-team.online/Files/$archive" \
        -o "$archive"
    printf '%s  %s\n' '0f203a568df167288c0f93946356bf271b4aeb84e4179c3ef9a066ab072f0f7f' "$archive" | sha256sum -c - >/dev/null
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
