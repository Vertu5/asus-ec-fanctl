"""Dynamic sysfs hwmon, CPU/GPU temperature, and NVIDIA telemetry helpers."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

HWMON_ROOT = Path("/sys/class/hwmon")


@dataclass
class GpuTelemetry:
    """Snapshot of discrete NVIDIA GPU thermal and clock state."""

    temp_c: int | None = None
    power_w: float | None = None
    graphics_mhz: int | None = None
    pstate: str | None = None


@dataclass
class HwmonStatus:
    """Snapshot of ASUS hwmon fan RPMs and PWM enable modes."""

    hwmon_dir: Path | None = None
    fan1_rpm: int | None = None
    fan2_rpm: int | None = None
    pwm1_enable: int | None = None
    pwm2_enable: int | None = None


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def find_hwmon_by_names(
    names: tuple[str, ...],
    hwmon_root: Path = HWMON_ROOT,
) -> Path | None:
    """Locate the first /sys/class/hwmon/hwmon* directory matching one of `names`."""
    if not hwmon_root.is_dir():
        return None
    for entry in sorted(hwmon_root.glob("hwmon*")):
        name_file = entry / "name"
        try:
            hw_name = name_file.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if hw_name in names:
            return entry
    return None


def find_asus_hwmon(hwmon_root: Path = HWMON_ROOT) -> Path | None:
    """Locate the dynamic sysfs hwmon directory exposed by asus-nb-wmi."""
    return find_hwmon_by_names(("asus",), hwmon_root=hwmon_root)


def read_hwmon_status(hwmon_root: Path = HWMON_ROOT) -> HwmonStatus:
    """Read current CPU/GPU fan RPMs and pwm*_enable flags from asus-nb-wmi."""
    hwdir = find_asus_hwmon(hwmon_root=hwmon_root)
    if hwdir is None:
        return HwmonStatus()
    return HwmonStatus(
        hwmon_dir=hwdir,
        fan1_rpm=_read_int(hwdir / "fan1_input"),
        fan2_rpm=_read_int(hwdir / "fan2_input"),
        pwm1_enable=_read_int(hwdir / "pwm1_enable"),
        pwm2_enable=_read_int(hwdir / "pwm2_enable"),
    )


def set_pwm_enable(hwdir: Path | None, fan_index: int, mode: int) -> bool:
    """Write pwm1_enable or pwm2_enable (0=fullspeed, 2=auto). Returns True on success."""
    if hwdir is None or fan_index not in (0, 1):
        return False
    target = hwdir / f"pwm{fan_index + 1}_enable"
    try:
        target.write_text(f"{mode}\n", encoding="utf-8")
        return True
    except OSError:
        return False


def restore_bios_auto(hwmon_root: Path = HWMON_ROOT) -> bool:
    """Restore both pwm1_enable and pwm2_enable to BIOS automatic mode (2)."""
    hwdir = find_asus_hwmon(hwmon_root=hwmon_root)
    if hwdir is None:
        return False
    ok1 = set_pwm_enable(hwdir, 0, 2)
    ok2 = set_pwm_enable(hwdir, 1, 2)
    return ok1 or ok2


def read_cpu_temp_c(hwmon_root: Path = HWMON_ROOT) -> int | None:
    """Read CPU package temperature in Celsius from coretemp / k10temp / zenpower / acpitz."""
    hwdir = find_hwmon_by_names(
        ("coretemp", "k10temp", "zenpower", "asus", "acpitz"),
        hwmon_root=hwmon_root,
    )
    if hwdir is None:
        return None
    milli = _read_int(hwdir / "temp1_input")
    if milli is None:
        return None
    temp = int(round(milli / 1000.0))
    return temp if 0 < temp < 130 else None


def read_nvidia_telemetry(timeout_s: float = 1.5) -> GpuTelemetry:
    """Query discrete NVIDIA GPU temperature, power, clock, and P-state via nvidia-smi."""
    if shutil.which("nvidia-smi") is None:
        return GpuTelemetry()
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=temperature.gpu,power.draw,clocks.current.graphics,pstate",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return GpuTelemetry()

    if proc.returncode != 0 or not proc.stdout.strip():
        return GpuTelemetry()

    first_line = proc.stdout.strip().splitlines()[0]
    parts = [p.strip() for p in first_line.split(",")]
    if len(parts) < 4:
        return GpuTelemetry()

    def _to_int(s: str) -> int | None:
        try:
            return int(float(s))
        except ValueError:
            return None

    def _to_float(s: str) -> float | None:
        try:
            return float(s)
        except ValueError:
            return None

    return GpuTelemetry(
        temp_c=_to_int(parts[0]),
        power_w=_to_float(parts[1]),
        graphics_mhz=_to_int(parts[2]),
        pstate=parts[3] if parts[3] and parts[3] != "[N/A]" else None,
    )
