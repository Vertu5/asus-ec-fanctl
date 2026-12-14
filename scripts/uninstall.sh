#!/usr/bin/env bash
# Clean uninstaller for asus-ec-fanctl: stops daemon, restores BIOS auto, removes files.
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root: sudo ./scripts/uninstall.sh" >&2
  exit 1
fi

echo "Stopping asus-ec-fanctl.service and restoring BIOS automatic fan control..."
if [[ -x /usr/local/bin/asus-ec-fanctl ]]; then
  /usr/local/bin/asus-ec-fanctl auto || true
fi
systemctl disable --now asus-ec-fanctl.service 2>/dev/null || true

rm -f /etc/systemd/system/asus-ec-fanctl.service
rm -f /usr/lib/systemd/system-sleep/asus-ec-fanctl-sleep
rm -f /usr/local/bin/asus-ec-fanctl
rm -rf /usr/local/lib/asus-ec-fanctl
rm -rf /run/asus-ec-fanctl

systemctl daemon-reload
echo "Uninstalled cleanly. User config in /etc/asus-ec-fanctl/ (if any) was preserved."
