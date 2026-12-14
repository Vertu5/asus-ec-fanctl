#!/usr/bin/env bash
# Safe installer for asus-ec-fanctl:
#  1. Verifies/loads acpi_call kernel module
#  2. Installs stdlib-only Python package into /usr/local/lib/asus-ec-fanctl
#  3. Runs strictly read-only `probe` before enabling anything
#  4. Installs CLI wrapper, systemd service, default curve config, and sleep hook
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root: sudo ./scripts/install.sh" >&2
  exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_LIB="/usr/local/lib/asus-ec-fanctl"
INSTALL_BIN="/usr/local/bin/asus-ec-fanctl"
CONFIG_DIR="/etc/asus-ec-fanctl"

echo "[1/5] Checking acpi_call kernel module..."
if ! modprobe acpi_call 2>/dev/null; then
  echo "ERROR: Could not load 'acpi_call' kernel module." >&2
  echo "Install it first (e.g. 'sudo apt install acpi-call-dkms' on Ubuntu/Debian," >&2
  echo "or build from https://github.com/nix-community/acpi_call)." >&2
  exit 1
fi
echo "acpi_call" > /etc/modules-load.d/acpi_call.conf

echo "[2/5] Installing Python package to ${INSTALL_LIB}..."
rm -rf "${INSTALL_LIB}"
mkdir -p "${INSTALL_LIB}"
cp -r "${REPO_ROOT}/src/asus_ec_fanctl" "${INSTALL_LIB}/"

cat > "${INSTALL_BIN}" <<'EOF'
#!/usr/bin/env bash
exec env PYTHONPATH="/usr/local/lib/asus-ec-fanctl${PYTHONPATH:+:$PYTHONPATH}" \
  python3 -m asus_ec_fanctl "$@"
EOF
chmod 0755 "${INSTALL_BIN}"

echo "[3/5] Running read-only ACPI EC compatibility probe..."
if ! "${INSTALL_BIN}" probe; then
  echo "" >&2
  echo "WARNING: Automatic ST83/ST84 probe did not detect a compatible EC path." >&2
  echo "No writes were made. Check 'docs/TECHNICAL_NOTES.md' or pass --ec-path." >&2
  exit 2
fi

echo "[4/5] Installing configuration, systemd service, and suspend/resume hook..."
mkdir -p "${CONFIG_DIR}"
if [[ ! -f "${CONFIG_DIR}/curve.json" ]]; then
  cp "${REPO_ROOT}/config/default-curve.json" "${CONFIG_DIR}/curve.json"
fi

cp "${REPO_ROOT}/systemd/asus-ec-fanctl.service" /etc/systemd/system/asus-ec-fanctl.service
install -m 0755 "${REPO_ROOT}/systemd/asus-ec-fanctl-sleep" /usr/lib/systemd/system-sleep/asus-ec-fanctl-sleep

# Stop prototype service if present so two daemons never contend on /proc/acpi/call
if systemctl is-active --quiet ux8402-fans.service 2>/dev/null; then
  echo "Stopping legacy ux8402-fans.service to avoid contention on /proc/acpi/call..."
  systemctl stop ux8402-fans.service
  systemctl disable ux8402-fans.service 2>/dev/null || true
fi

systemctl daemon-reload

echo "[5/5] Installation complete!"
echo ""
echo "Usage:"
echo "  sudo asus-ec-fanctl max           # Both CPU + GPU fans at 100%"
echo "  sudo asus-ec-fanctl set 80        # Both fans at 80%"
echo "  sudo asus-ec-fanctl set auto 100  # CPU BIOS auto, GPU fan at 100%"
echo "  sudo asus-ec-fanctl curve         # Automatic GPU thermal curve (CPU BIOS auto)"
echo "  sudo asus-ec-fanctl auto          # Restore BIOS automatic fan control"
echo "  asus-ec-fanctl status             # Live RPM & CPU/GPU telemetry (no sudo needed)"
