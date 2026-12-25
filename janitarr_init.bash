#!/usr/bin/with-contenv bash
# janitarr self-update hook (LinuxServer custom-cont-init.d).
# Runs the latest installer from the repository on every container boot.
curl -fsSL "https://raw.githubusercontent.com/kftar/janitarr/main/janitarr.sh" | bash
exit 0
