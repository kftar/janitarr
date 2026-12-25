#!/usr/bin/with-contenv bash
#
# janitarr universal installer + self-update hook.
#
# Run once inside a Radarr / Radarr-4k / Sonarr container:
#
#   curl -fsSL https://raw.githubusercontent.com/kftar/janitarr/main/janitarr_init.bash | bash
#
# It detects the app, installs python3 if needed, and downloads / updates all
# janitarr files. It also installs itself to /config/custom-cont-init.d/ so the
# container runs it (and pulls the latest files) on every boot.

REPO="${JANITARR_REPO:-https://raw.githubusercontent.com/kftar/janitarr/main}"
CONFIG="${CONFIG_DIR:-/config}"

# Detect the app from /config
if [ -f "$CONFIG/sonarr.db" ]; then
    APP=sonarr
elif [ -f "$CONFIG/radarr.db" ]; then
    APP=radarr
else
    echo "[janitarr] ERROR: cannot detect Radarr/Sonarr in $CONFIG" >&2
    exit 1
fi
echo "[janitarr] detected app: $APP"

# Ensure python3 exists (LinuxServer arr images may not ship it)
if ! command -v python3 >/dev/null 2>&1; then
    echo "[janitarr] installing python3..."
    apk add --no-cache python3 >/dev/null 2>&1 || true
fi

mkdir -p "$CONFIG/custom-cont-init.d" "$CONFIG/custom-services.d" "$CONFIG/scripts"

# fetch <repo-relative-path> <dest> - download via temp file so a running
# script is never truncated while it is being replaced
fetch() {
    if curl -fsSL "$REPO/$1" -o "$2.tmp"; then
        mv -f "$2.tmp" "$2"
        echo "[janitarr] updated $2"
    else
        rm -f "$2.tmp"
        echo "[janitarr] WARNING: failed to download $1" >&2
    fi
}

fetch "janitarr_init.bash"                     "$CONFIG/custom-cont-init.d/janitarr_init.bash"
fetch "custom-services.d/ImportBlockedCleaner" "$CONFIG/custom-services.d/ImportBlockedCleaner"
fetch "$APP/ImportBlockedCleaner.py"           "$CONFIG/scripts/ImportBlockedCleaner.py"

chmod +x "$CONFIG/custom-cont-init.d/janitarr_init.bash" \
         "$CONFIG/custom-services.d/ImportBlockedCleaner" \
         "$CONFIG/scripts/ImportBlockedCleaner.py"

# keep the user's settings if they already exist
[ -f "$CONFIG/import-blocked-cleaner.conf" ] || fetch "import-blocked-cleaner.conf" "$CONFIG/import-blocked-cleaner.conf"

echo "[janitarr] done"
