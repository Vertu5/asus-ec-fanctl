# Technical Notes: ACPI / EC Reverse-Engineering on ASUS Zenbook Pro 14 Duo (`UX8402ZE`)

This document summarizes the firmware-level root cause of the `fan2 = 0 RPM` GPU overheating bug on the ASUS Zenbook Pro 14 Duo OLED (`UX8402ZE`, BIOS `UX8402ZE.307`, RTX 3050 Ti Laptop GPU) under Linux, how it was diagnosed without guessing, and how `asus-ec-fanctl` avoids unsafe EC RAM writes.

---

## 1. Symptoms & Baseline Measurements

Under heavy CUDA compute load on Ubuntu 24.04 (Linux `7.0.0-44-generic`, NVIDIA proprietary driver `580.178.04`, `asus-nb-wmi` active):

| Condition | `fan1` (CPU) | `fan2` (GPU) | GPU Temp | GPU Power | GPU Clock |
|---|---:|---:|---:|---:|---:|
| Stock Linux (`pwm1/2_enable = 2`, AUTO) | 2 300–5 700 RPM | **0 RPM** | **88–89 °C** | ~18.6 W | **210 MHz** (throttled) |
| Stock Linux (`echo 0 > pwm2_enable`) | 8 600–10 000 RPM | **0 RPM** | **87–89 °C** | ~18.6 W | **210 MHz** (throttled) |
| With `asus-ec-fanctl max` (`ST84`) | **10 000 RPM** | **10 300–10 400 RPM** | **68–69 °C** | **26.5 W** | **1 380 MHz** |

Crucially, running the built-in UEFI hardware fan diagnostic confirmed both fans and tachometers were physically healthy.

---

## 2. Diagnostic Methodology

### Step 1: Dynamic Tracing (`sysfs`, `bpftrace`, `ec_sys`)
1. Writing `0` (full-speed) to `/sys/class/hwmon/hwmon*/pwm2_enable` (the GPU fan control exposed by `asus-nb-wmi`) caused **`fan1`** to jump to 8 600–10 000 RPM while **`fan2`** remained at `0 RPM`.
2. Tracing `kprobe:asus_wmi_evaluate_method3`, `kprobe:ec_read`, and `kprobe:ec_write` with `bpftrace` showed zero standard `0x62/0x66` EC register traffic; `/sys/kernel/debug/ec/ec0/io` via `ec_sys` read all `0x00`.

### Step 2: Static ACPI Disassembly (`acpidump` + `iasl -d`)
Extracting and disassembling the runtime ACPI tables (`DSDT` and `SSDT1..23`) explained every observation directly:

1. **Banked I/O & SMI EC Mailbox (not standard `0x62/0x66` EC RAM):**
   - Tachometers (`THL0/THH0`, `THL1/THH1`), CPU temp (`ECPU`), and thermal control byte (`CNTD`) live in a banked `SystemIO` region (`0x0381` bank select `BRAH = 0xC9`, `0x0382/0x0383` index/data `BRAI/BRAD`).
   - Advanced EC transactions go through a `SystemMemory` mailbox (`CMD`, `EDA1..EDA5`) committed via SMI (`ECAC()` → `ISMI(0x9C)`).

2. **Why `pwm1_enable` and `pwm2_enable` behave identically in `asus-nb-wmi`:**
   - In `WMNB` (`DEVS = 0x53564544`), both `0x00110013` (`ASUS_WMI_DEVID_CPU_FAN_CTRL`) and `0x00110014` (`ASUS_WMI_DEVID_GPU_FAN_CTRL`) read EC RAM `0x30` via `RRAM(0xCC, 0x30)`, flip the **exact same bit `0x40`**, and write back `WRAM(0xCD, 0x30, val)`.
   - `0x00110014` gates on `RRAM(0xCC, 0x10) & 0x02` (dual-fan flag), which evaluates true (`0x8b`), then triggers the exact same bit as `0x00110013`.
   - Neither `0x00110024` nor `0x00110025` (ROG custom fan curve WMI IDs) exists in the DSDT.

3. **Hidden per-fan EC PWM methods (`ST83` / `ST84`) and EC GPU thermal limit (`STCC`):**
   - `\_SB.PC00.LPCB.EC0.ST83(fan_idx)` (`CMD=0xFF, EDA1=0x83, EDA2=fan_idx`): returns the EC's commanded PWM byte (`0x00..0xFF`) for fan `0` (CPU) or fan `1` (GPU).
   - `\_SB.PC00.LPCB.EC0.ST84(fan_idx, pwm)` (`CMD=0xFF, EDA1=0x84, EDA2=fan_idx, EDA3=pwm`): writes a per-fan PWM byte (`0x00..0xFF`) directly to the EC.
   - `\_SB.PC00.LPCB.EC0.STCC(0x00, 0x27)`: returns the EC-configured GPU thermal target ceiling (`TGPU = 0x57 = 87 °C`, referenced in `SSDT15` NVIDIA GPS `_DSM` when `NLIM = 1`), not the instantaneous die temperature (it remains `0x57` even when `nvidia-smi` drops to `67 °C`).

### Step 3: Read-Only Live EC Probe via `acpi_call`
Before issuing any write, strictly read-only evaluation on the live system while `nvidia-smi` reported `87 °C` proved the root cause conclusively:

```text
\_SB.PC00.LPCB.EC0.ST83 0x00       -> 0xff   (CPU fan commanded 100%)
\_SB.PC00.LPCB.EC0.ST83 0x01       -> 0x0    (GPU fan deliberately commanded 0%!)
\_SB.PC00.LPCB.EC0.STCC 0x00 0x27  -> 0x57   (87 C: EC GPU thermal ceiling TGPU)
\_SB.PC00.LPCB.EC0.RP2E 0x98       -> 0x5c   (92 C: EC live CPU temperature ECPU)
\_SB.PC00.LPCB.EC0.RRAM 0xCC 0x10  -> 0x8b   (bit 0x02 dual-fan present, plus other flags 0x88)
\_SB.PC00.LPCB.EC0.RRAM 0xCC 0x30  -> 0xc5   (bit 0x40 full-speed set, plus other flags 0x85)
\_SB.PC00.LPCB.EC0.RTAH 0x00       -> 0x272d (10 029 RPM)
\_SB.PC00.LPCB.EC0.RTAH 0x01       -> 0x0    (0 RPM)
```

### Step 4: Verification of Upstream Linux `asus-wmi.c` (`0x00110019`)
We also audited `torvalds/linux/drivers/platform/x86/asus-wmi.c` (`throttle_thermal_policy_write`):
- `UX8402ZE` exposes WMI ID `0x00110019` (`ASUS_WMI_DEVID_THROTTLE_THERMAL_POLICY_VIVO`), whose DSDT `APTS` table uses `0 = Balanced`, `1 = Whisper`, `2 = Performance`.
- Upstream `asus-wmi.c` **already** translates sysfs `performance (1)` → WMI `OVERBOOST_VIVO (2)` and sysfs `quiet (2)` → WMI `SILENT_VIVO (1)`.
- Therefore, thermal profile translation is **not** broken in mainline Linux; the actual unresolved Linux gap is specifically the EC's `fan2` remaining at `ST83(1) = 0x00`.

---

## 3. Design & Safety Choices in `asus-ec-fanctl`

1. **No blind `WRAM 0x10` / `0x30` overwrites:**
   Some laptop-specific scripts overwrite `WRAM(0xCD, 0x10, 0x03)` and `WRAM(0xCD, 0x30, 0x41)`. On `UX8402ZE`, `0x10` holds `0x8b` and `0x30` holds `0xc5` — blindly overwriting those bytes would clobber unrelated EC state bits (`0x88` and `0x84`). Testing confirmed `ST84` alone spins `fan2` from 0 to 10 400 RPM without touching `WRAM`.
2. **Fail-safe EC hardware watchdog (~0.5–1 s):**
   Calling `ST84 0x01 0xFF` once and polling `ST83 0x01` every `0.5 s` alternates `0xff → 0x0 → 0xff → 0x0` because the EC thermal loop reclaims control roughly every second. Refreshing `ST84` every `0.2 s` holds fans smoothly steady while guaranteeing that if the daemon crashes or stops, the EC automatically regains control within 1 second.
3. **Read-only auto-discovery before any write:**
   The daemon refuses to call `ST84` unless `ST83(0)` and `ST83(1)` both return valid 8-bit PWM values (`0x00..0xFF`) on the discovered (or configured) `EC0` scope.
