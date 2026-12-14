"""Low-overhead keepalive daemon driving ASUS EC ST84 against the ~1 s EC watchdog."""

from __future__ import annotations

import json
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .acpi import AcpiError, AsusEcAcpi, pct_to_pwm
from .curve import DEFAULT_CPU_CURVE, DEFAULT_GPU_CURVE, FanCurve, load_curves_from_json
from .hwmon import (
    find_asus_hwmon,
    read_cpu_temp_c,
    read_nvidia_telemetry,
    restore_bios_auto,
    set_pwm_enable,
)

DEFAULT_STATE_FILE = Path("/run/asus-ec-fanctl/mode.json")
DEFAULT_CONFIG_DIR = Path("/etc/asus-ec-fanctl")
DEFAULT_CURVE_FILE = DEFAULT_CONFIG_DIR / "curve.json"


@dataclass
class FanMode:
    """Persistent mode specification read by the systemd daemon."""

    mode: str = "fixed"  # "fixed" or "curve"
    cpu_pct: int | None = 100  # None => leave CPU fan under BIOS auto
    gpu_pct: int | None = 100  # None => leave GPU fan under BIOS auto
    control_cpu: bool = False  # Used when mode == "curve"
    control_gpu: bool = True  # Used when mode == "curve"
    ec_path: str | None = None
    curve_file: str | None = None
    interval_s: float = 0.2
    temp_poll_s: float = 1.0

    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "cpu_pct": self.cpu_pct,
            "gpu_pct": self.gpu_pct,
            "control_cpu": self.control_cpu,
            "control_gpu": self.control_gpu,
            "ec_path": self.ec_path,
            "curve_file": self.curve_file,
            "interval_s": self.interval_s,
            "temp_poll_s": self.temp_poll_s,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "FanMode":
        def _opt_pct(val) -> int | None:
            if val is None:
                return None
            return max(0, min(100, int(val)))

        mode = str(data.get("mode", "fixed"))
        if mode not in ("fixed", "curve"):
            raise ValueError(f"Unsupported mode: {mode}")

        return cls(
            mode=mode,
            cpu_pct=_opt_pct(data.get("cpu_pct", 100)),
            gpu_pct=_opt_pct(data.get("gpu_pct", 100)),
            control_cpu=bool(data.get("control_cpu", False)),
            control_gpu=bool(data.get("control_gpu", True)),
            ec_path=data.get("ec_path") or None,
            curve_file=data.get("curve_file") or None,
            interval_s=max(0.1, min(0.5, float(data.get("interval_s", 0.2)))),
            temp_poll_s=max(0.5, min(5.0, float(data.get("temp_poll_s", 1.0)))),
        )


def save_mode(mode: FanMode, state_file: Path = DEFAULT_STATE_FILE) -> None:
    """Atomically save FanMode JSON for the systemd daemon."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(mode.to_dict(), indent=2) + "\n", encoding="utf-8")
    tmp.replace(state_file)


def load_mode(state_file: Path = DEFAULT_STATE_FILE) -> FanMode:
    """Load FanMode JSON, falling back to default 100% dual-fan mode if absent."""
    if not state_file.exists():
        return FanMode()
    data = json.loads(state_file.read_text(encoding="utf-8"))
    return FanMode.from_dict(data)


def _load_ec_override(config_dir: Path = DEFAULT_CONFIG_DIR) -> str | None:
    cfg = config_dir / "config.json"
    if not cfg.exists():
        return None
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
        val = data.get("ec_path")
        return str(val) if val else None
    except (OSError, ValueError):
        return None


def run_daemon(
    mode: FanMode,
    ec: AsusEcAcpi | None = None,
    max_iterations: int | None = None,
) -> int:
    """Run the keepalive loop until SIGTERM/SIGINT (or max_iterations in tests)."""
    running = True

    def _stop(signum, frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    resolved_ec_path = mode.ec_path or _load_ec_override()
    controller = ec or AsusEcAcpi(ec_path=resolved_ec_path)

    # Verify EC path once via read-only ST83 before issuing any ST84 write.
    try:
        ec_path = controller.ec_path
    except AcpiError as exc:
        print(f"asus-ec-fanctl daemon error: {exc}", file=sys.stderr)
        return 1

    hwdir = find_asus_hwmon()
    cpu_curve = FanCurve(DEFAULT_CPU_CURVE)
    gpu_curve = FanCurve(DEFAULT_GPU_CURVE)
    if mode.mode == "curve":
        cpath = Path(mode.curve_file) if mode.curve_file else DEFAULT_CURVE_FILE
        if cpath.exists():
            cpu_curve, gpu_curve = load_curves_from_json(cpath)

    print(
        f"asus-ec-fanctl daemon started (ec={ec_path}, mode={mode.mode}, "
        f"interval={mode.interval_s:.2f}s)",
        flush=True,
    )

    last_temp_ts = 0.0
    cur_cpu_pct: int | None = mode.cpu_pct if mode.mode == "fixed" else None
    cur_gpu_pct: int | None = mode.gpu_pct if mode.mode == "fixed" else None
    cpu_fullspeed_active = False

    iterations = 0
    try:
        while running:
            now = time.monotonic()

            if mode.mode == "curve" and (now - last_temp_ts >= mode.temp_poll_s or last_temp_ts == 0.0):
                last_temp_ts = now
                if mode.control_gpu:
                    nv = read_nvidia_telemetry()
                    gpu_temp = nv.temp_c if nv.temp_c is not None else controller.read_ec_gpu_temp_c()
                    if gpu_temp is not None:
                        pct = gpu_curve.step(float(gpu_temp))
                        cur_gpu_pct = pct if pct > 0 else None
                    else:
                        # Safe fallback if GPU temperature cannot be read: keep BIOS auto
                        cur_gpu_pct = None
                else:
                    cur_gpu_pct = None

                if mode.control_cpu:
                    cpu_temp = read_cpu_temp_c()
                    if cpu_temp is not None:
                        pct = cpu_curve.step(float(cpu_temp))
                        cur_cpu_pct = pct if pct > 0 else None
                    else:
                        cur_cpu_pct = None
                else:
                    cur_cpu_pct = None

            # Use native kernel pwm1_enable=0 when CPU fan target is 100%, auto (2) otherwise
            want_cpu_fullspeed = cur_cpu_pct == 100
            if want_cpu_fullspeed != cpu_fullspeed_active:
                set_pwm_enable(hwdir, 0, 0 if want_cpu_fullspeed else 2)
                cpu_fullspeed_active = want_cpu_fullspeed

            if cur_cpu_pct is not None:
                controller.set_fan_pwm(0, pct_to_pwm(cur_cpu_pct))
            if cur_gpu_pct is not None:
                controller.set_fan_pwm(1, pct_to_pwm(cur_gpu_pct))

            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            time.sleep(mode.interval_s)
    finally:
        restore_bios_auto()
        print("asus-ec-fanctl daemon stopped; BIOS auto fan control restored.", flush=True)

    return 0
