# Phase 2 Roadmap: Native Linux `hwmon` Kernel Module (`asus_ec_fan.ko`)

`asus-ec-fanctl` v0.1 uses `acpi_call` so users can immediately run it on any Linux distribution without compiling custom driver code. Phase 2 replaces the `acpi_call` dependency with a small, clean, out-of-tree DKMS kernel module (`asus_ec_fan.ko`) exposing standard Linux `hwmon` attributes.

## Goals

1. **Zero `acpi_call` dependency:** Call `ST83`, `ST84`, `RTAH`, and `RP2E` directly inside the kernel via `acpi_evaluate_integer()` after resolving the `EC0` handle with `acpi_get_handle()`.
2. **Standard `hwmon` interface** (`hwmon_device_register_with_info()`):
   - `fan1_input`, `fan2_input` (RPM via `RTAH` or delegated to `asus-nb-wmi`)
   - `pwm1`, `pwm2` (`0..255` read via `ST83`, written via `ST84`)
   - `pwm1_enable`, `pwm2_enable` (`1` = manual PWM keepalive, `2` = BIOS auto)
   - `temp1_input` (EC CPU temperature `ECPU` via `RP2E(0x98)` in millidegrees C)
3. **In-kernel EC watchdog keepalive:** Use a `struct delayed_work` (200 ms period) active **only** while `pwm1_enable == 1` or `pwm2_enable == 1`, cancelled cleanly on module unload, `pwm*_enable = 2`, or PM suspend (and restarted on resume).
4. **Strict DMI allowlist + `force=1` module parameter:** Only bind automatically on confirmed models (starting with `ASUSTeK COMPUTER INC.` / `UX8402ZE`), while allowing owners of sibling Zenbook/ProArt models to test safely with `modprobe asus_ec_fan force=1` after verifying `ST83`.
5. **Userspace compatibility:** Once `pwm1`/`pwm2` are standard `hwmon` attributes, standard tools (`lm-sensors`, `fancontrol`, `CoolerControl`, KDE/GNOME widgets) work out of the box.

## Why DKMS First (Before Upstream `platform-driver-x86` RFC)

Mainline `drivers/platform/x86/asus-wmi.c` prefers official WMI device IDs (`0x001100xx`, `0x001200xx`) over private EC SMI methods like `ST84`, because private ACPI method names can differ across BIOS generations. Shipping a well-tested DKMS driver with real multi-model DMI reports from community users provides the empirical foundation needed before pitching any upstream quirk or RFC on `platform-driver-x86@vger.kernel.org`.
