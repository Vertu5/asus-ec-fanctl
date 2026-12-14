# asus-ec-fanctl

**Safe, stdlib-only dual-fan (CPU + GPU) control for ASUS Zenbook / ProArt laptops on Linux via ACPI EC `ST83`/`ST84`.**

On several dual-fan ASUS laptops (such as the **Zenbook Pro 14 Duo OLED `UX8402ZE`**), the discrete GPU fan (`fan2`) remains stuck at **0 RPM** under Linux even while the GPU hits 88–89 °C and thermal-throttles to 210 MHz — and even when `pwm2_enable` is forced to full speed (`0`).

`asus-ec-fanctl` fixes this cleanly by auto-discovering the laptop's ACPI Embedded Controller (`EC0`), verifying compatibility strictly in read-only mode via `ST83`, and driving the fans directly via `ST84` without blindly overwriting unrelated EC RAM registers.

---

## Measured Impact (`UX8402ZE`, RTX 3050 Ti Laptop GPU)

| Mode | CPU `fan1` | GPU `fan2` | GPU Temp | GPU Power | GPU Graphics Clock |
|---|---:|---:|---:|---:|---:|
| Linux default (`asus-nb-wmi` AUTO) | 2 300–5 700 RPM | **0 RPM** | **88–89 °C** | 18.6 W | **210 MHz** (throttled) |
| Linux `echo 0 > pwm2_enable` | 10 000 RPM | **0 RPM** | **87–89 °C** | 18.6 W | **210 MHz** (throttled) |
| **`asus-ec-fanctl max`** | **10 000 RPM** | **10 400 RPM** | **67–70 °C** | **29–31 W** | **1 537–1 732 MHz** (+700%) |

---

## Why This Happens (Root Cause)

Disassembling the `UX8402ZE` ACPI DSDT revealed two facts (full details in [docs/TECHNICAL_NOTES.md](docs/TECHNICAL_NOTES.md)):

1. Both WMI device IDs used by Linux's `asus-nb-wmi` (`0x00110013` for `pwm1_enable` and `0x00110014` for `pwm2_enable`) flip the **exact same bit (`0x40`) in EC RAM `0x30`** (`WRAM(0xCD, 0x30, val | 0x40)`), which only ramps `fan1`.
2. Live read-only probing proved the EC deliberately commands **`ST83(1) = 0x00`** (0% PWM) to `fan2` even while the GPU hits its `87 °C` thermal throttle limit (`STCC(0x00, 0x27) = 0x57`) and the CPU sits at `92 °C` (`RP2E(0x98) = 0x5c`).
3. Calling the BIOS's internal per-fan method **`EC0.ST84(fan_idx, pwm)`** (`0` = CPU, `1` = GPU, `0x00..0xFF`) immediately drives both fans up to ~10 400 RPM. The EC's internal ~0.5–1 s thermal loop acts as a **built-in hardware watchdog**, reclaiming control automatically if software stops — so a lightweight 200 ms keepalive daemon (<0.1% CPU) keeps speeds rock-steady while remaining fail-safe.

---

## Safety Guarantees

- **Strictly read-only probe first:** `sudo asus-ec-fanctl probe` verifies `EC0` path and `ST83(0)` / `ST83(1)` without writing a single byte.
- **No blind `WRAM 0x10` / `0x30` overwrites:** Unlike hardcoded laptop scripts, `asus-ec-fanctl` never overwrites raw EC RAM bytes (`0x10` / `0x30`), avoiding corruption of unrelated firmware flags.
- **Fail-safe EC watchdog:** Stopping the daemon (or crashing) automatically hands control back to the EC within ~1 second and restores `pwm1_enable = 2` / `pwm2_enable = 2`.
- **Zero external runtime dependencies:** Pure Python 3.10+ standard library.

> **Disclaimer:** Controlling laptop fans via ACPI methods is provided **as-is** under the MIT License. Use at your own risk and always monitor temperatures when running custom low-speed settings under load.

---

## Requirements

- Linux with Python 3.10+ and `systemd`
- The `acpi_call` kernel module:
  - Ubuntu / Debian: `sudo apt install acpi-call-dkms`
  - Arch: `sudo pacman -S acpi_call`
  - Newer kernels (6.12+ / 7.0) if distro package fails to compile: build from [nix-community/acpi_call](https://github.com/nix-community/acpi_call)
  - Note: Secure Boot must be disabled (or `acpi_call` signed with your MOK).

---

## Quickstart

```bash
git clone https://github.com/Vertu5/asus-ec-fanctl.git
cd asus-ec-fanctl

# 1. Optional: test strictly read-only before installing anything
sudo modprobe acpi_call
sudo PYTHONPATH=src python3 -m asus_ec_fanctl probe

# 2. Install CLI, systemd service, default curve, and suspend/resume hook
sudo ./scripts/install.sh
```

### Daily Commands

```bash
# Both CPU and GPU fans at 100% (~10 000 RPM each)
sudo asus-ec-fanctl max

# Set both fans to a fixed percentage (e.g. 80%)
sudo asus-ec-fanctl set 80

# Independent control: leave CPU under BIOS auto, force GPU fan to 100%
sudo asus-ec-fanctl set auto 100

# Automatic GPU thermal curve with hysteresis (leaves CPU under BIOS auto)
sudo asus-ec-fanctl curve

# Automatic thermal curves for BOTH CPU and GPU
sudo asus-ec-fanctl curve --both

# Stop daemon and return control to BIOS automatic mode
sudo asus-ec-fanctl auto

# Check live RPMs, mode, and CPU/GPU telemetry (no sudo required)
asus-ec-fanctl status
```

To enable your last-configured mode automatically on boot:

```bash
sudo systemctl enable asus-ec-fanctl.service
```

To uninstall cleanly (restores BIOS auto mode):

```bash
sudo ./scripts/uninstall.sh
```

---

## Supported & Tested Hardware

| Model | Board / BIOS | Discovered ACPI EC Path | Status |
|---|---|---|---|
| ASUS Zenbook Pro 14 Duo OLED (`UX8402ZE`) | `UX8402ZE` / `UX8402ZE.307` | `\_SB.PC00.LPCB.EC0` | Verified (CPU 10 000 RPM, GPU 10 400 RPM) |

Auto-discovery checks `\_SB.PC00.LPCB.EC0`, `\_SB.PCI0.LPCB.EC0`, `\_SB.PCI0.SBRG.EC0`, and `\_SB.PC00.SBRG.EC0` automatically (and supports `--ec-path` for custom DSDTs).

**Have another ASUS Zenbook / ProArt / Vivobook?** Run `sudo asus-ec-fanctl probe` and open a [Hardware Compatibility Report](.github/ISSUE_TEMPLATE/hardware_report.md) — please do **not** upload proprietary `dsdt.dsl` dumps.

---

## Development & Tests

```bash
pytest -v
```

---

## Roadmap

- [x] Read-only ACPI `EC0` auto-discovery (`ST83`, `RTAH`, `STCC`, `RRAM`)
- [x] Fixed (`max`, `set <cpu> [gpu]`) and piecewise-linear thermal `curve` modes with hysteresis
- [x] `systemd` service + `systemd-sleep` suspend/resume hook
- [ ] Phase 2: Native Linux `hwmon` DKMS kernel module (`asus_ec_fan.ko`) removing the `acpi_call` dependency — see [docs/KERNEL_MODULE_PLAN.md](docs/KERNEL_MODULE_PLAN.md)
