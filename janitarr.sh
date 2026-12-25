#!/usr/bin/env bash
#
# janitarr installer for Linux.
#
# Docker (LinuxServer *arr container) - run once inside the container:
#   curl -fsSL https://raw.githubusercontent.com/kftar/janitarr/main/janitarr.sh | bash
#
# Bare-metal (systemd) - run as root, once per arr config folder:
#   sudo bash janitarr.sh --config-dir /path/to/arr-config
#
# Automatically detects whether it runs inside an arr container (Docker/s6) or
# on bare-metal. Docker installs the service + a self-update boot hook; bare-metal
# installs a systemd service + timer. Both call the cross-platform python runner.

set -euo pipefail

REPO="${JANITARR_REPO:-https://raw.githubusercontent.com/kftar/janitarr/main}"
CONFIG_DIR="${CONFIG_DIR:-}"
APP="${APP:-}"

while [ $# -gt 0 ]; do
    case "$1" in
        --config-dir) CONFIG_DIR="${2:-}"; shift 2 ;;
        --config-dir=*) CONFIG_DIR="${1#*=}"; shift ;;
        --app) APP="${2:-}"; shift 2 ;;
        --app=*) APP="${1#*=}"; shift ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
        *) echo "janitarr: unknown argument: $1" >&2; exit 2 ;;
    esac
done

log() { echo "[janitarr] $*"; }
die() { echo "[janitarr] ERROR: $*" >&2; exit 1; }

is_docker() {
    [ -f /.dockerenv ] || [ -d /run/s6 ] || [ -d /etc/s6-overlay ]
}

fetch() {
    # fetch <repo-relative-path> <dest> [mode]
    local rel="$1" dest="$2" mode="${3:-0644}" tmp
    mkdir -p "$(dirname "$dest")" 2>/dev/null || true
    tmp="${dest}.janitarr-tmp"
    if curl -fsSL --retry 3 --connect-timeout 15 "$REPO/$rel" -o "$tmp" && [ -s "$tmp" ]; then
        mv -f "$tmp" "$dest"
        chmod "$mode" "$dest" 2>/dev/null || true
        log "updated $dest"
    else
        rm -f "$tmp" 2>/dev/null
        if [ -f "$dest" ]; then
            log "WARNING: failed to download $rel - keeping existing $dest"
        else
            log "WARNING: failed to download $rel"
        fi
    fi
}

fix_owner() {
    # chown the given paths to the owner of the config dir (so files match the arr user)
    local dir="$1"; shift
    [ "$(id -u)" -eq 0 ] || return 0
    local owner
    owner="$(stat -c '%u:%g' "$dir" 2>/dev/null)" || return 0
    [ -n "$owner" ] || return 0
    local p
    for p in "$@"; do
        [ -e "$p" ] && chown "$owner" "$p" 2>/dev/null || true
    done
}

detect_app() {
    local dir="$1"
    if [ -f "$dir/sonarr.db" ]; then echo sonarr; return 0; fi
    if [ -f "$dir/radarr.db" ]; then echo radarr; return 0; fi
    local inst
    inst="$(sed -n 's:.*<InstanceName>\(.*\)</InstanceName>.*:\1:p' "$dir/config.xml" 2>/dev/null | head -n1 | tr '[:upper:]' '[:lower:]')"
    case "$inst" in
        *sonarr*) echo sonarr; return 0 ;;
        *radarr*) echo radarr; return 0 ;;
    esac
    return 1
}

ensure_python3() {
    command -v python3 >/dev/null 2>&1 && return 0
    log "python3 not found - installing with apk..."
    apk add --no-cache python3 >/dev/null 2>&1 || true
    command -v python3 >/dev/null 2>&1
}

read_interval() {
    local conf="$1" value
    value=""
    if [ -f "$conf" ]; then
        value="$(grep -E '^[[:space:]]*importBlockedCleanerScriptInterval=' "$conf" | head -n1 \
            | sed -E 's/^[^=]*=//' | sed -E 's/[[:space:]]*#.*$//' | tr -d "\"' ")"
    fi
    [ -n "$value" ] || value="15m"
    echo "$value"
}

install_files() {
    local dir="$1" app="$2"
    fetch "janitarr.py" "$dir/janitarr.py" 0755
    fetch "$app/ImportBlockedCleaner.py" "$dir/scripts/ImportBlockedCleaner.py" 0755
    rm -rf "$dir/scripts/__pycache__" 2>/dev/null || true
    if [ ! -f "$dir/import-blocked-cleaner.conf" ]; then
        fetch "import-blocked-cleaner.conf" "$dir/import-blocked-cleaner.conf" 0644
    else
        log "keeping existing $dir/import-blocked-cleaner.conf"
    fi
}

install_docker() {
    local dir="${CONFIG_DIR:-/config}"
    [ -d "$dir" ] || die "config dir not found: $dir"
    ensure_python3 || log "WARNING: python3 is not available yet"
    local app
    app="${APP:-$(detect_app "$dir" || true)}"
    [ -n "$app" ] || die "cannot detect Radarr/Sonarr in $dir"
    log "docker install: app=$app config=$dir"

    install_files "$dir" "$app"
    fetch "custom-services.d/ImportBlockedCleaner" "$dir/custom-services.d/ImportBlockedCleaner" 0755
    fetch "janitarr_init.bash" "$dir/custom-cont-init.d/janitarr_init.bash" 0755
    fix_owner "$dir" "$dir/janitarr.py" "$dir/scripts/ImportBlockedCleaner.py" \
        "$dir/import-blocked-cleaner.conf" \
        "$dir/custom-services.d/ImportBlockedCleaner" \
        "$dir/custom-cont-init.d/janitarr_init.bash"
    log "done - restart the container to start the service"
}

install_baremetal() {
    [ "$(id -u)" -eq 0 ] || die "bare-metal install must run as root (use sudo)"
    [ -n "$CONFIG_DIR" ] || die "--config-dir is required for bare-metal (e.g. --config-dir /var/lib/radarr)"
    local dir="$CONFIG_DIR"
    [ -d "$dir" ] || die "config dir not found: $dir"
    local app
    app="${APP:-$(detect_app "$dir" || true)}"
    [ -n "$app" ] || die "cannot detect Radarr/Sonarr in $dir"
    command -v python3 >/dev/null 2>&1 || die "python3 is required"
    command -v systemctl >/dev/null 2>&1 || die "systemd (systemctl) is required"
    log "bare-metal install: app=$app config=$dir"

    install_files "$dir" "$app"
    fix_owner "$dir" "$dir/janitarr.py" "$dir/scripts/ImportBlockedCleaner.py" \
        "$dir/import-blocked-cleaner.conf"

    local name interval unit
    name="$(basename "$dir" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9._-]/-/g')"
    [ -n "$name" ] || name="janitarr"
    interval="$(read_interval "$dir/import-blocked-cleaner.conf")"
    unit="janitarr-$name"

    cat > "/etc/systemd/system/$unit.service" <<EOF
[Unit]
Description=janitarr ImportBlockedCleaner ($dir)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/env python3 $dir/janitarr.py --config-dir $dir --once
EOF
    cat > "/etc/systemd/system/$unit.timer" <<EOF
[Unit]
Description=janitarr ImportBlockedCleaner timer ($dir)

[Timer]
OnBootSec=2min
OnUnitActiveSec=$interval
AccuracySec=1min
Unit=$unit.service

[Install]
WantedBy=timers.target
EOF
    systemctl daemon-reload
    systemctl enable --now "$unit.timer"
    log "installed systemd timer $unit.timer (interval $interval)"
    log "done"
}

if is_docker; then
    install_docker
else
    install_baremetal
fi
