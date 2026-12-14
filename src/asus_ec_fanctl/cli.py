"""CLI entry point for asus-ec-fanctl."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .acpi import AcpiError, AsusEcAcpi, read_dmi_info
from .daemon import DEFAULT_STATE_FILE, FanMode, load_mode, run_daemon, save_mode
from .hwmon import read_cpu_temp_c, read_hwmon_status, read_nvidia_telemetry, restore_bios_auto

SERVICE_NAME = "asus-ec-fanctl.service"


def _parse_pct_arg(raw: str) -> int | None:
    text = raw.strip().lower()
    if text == "auto":
        return None
    try:
        val = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Expected integer percentage 0..100 or 'auto', got '{raw}'."
        ) from exc
    if not (0 <= val <= 100):
        raise argparse.ArgumentTypeError(f"Percentage must be between 0 and 100, got {val}.")
    return val


def _systemctl_is_active(service: str = SERVICE_NAME) -> str:
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", service],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.stdout.strip() or "inactive"
    except OSError:
        return "unavailable"


def _require_root(action: str) -> None:
    if os.geteuid() != 0:
        print(
            f"Error: '{action}' requires root privileges. Re-run with sudo.",
            file=sys.stderr,
        )
        raise SystemExit(1)


def _restart_service(service: str = SERVICE_NAME) -> None:
    proc = subprocess.run(["systemctl", "restart", service], check=False)
    if proc.returncode != 0:
        raise SystemExit(proc.returncode)


def _stop_service(service: str = SERVICE_NAME) -> None:
    subprocess.run(["systemctl", "stop", service], check=False)


def cmd_probe(args: argparse.Namespace) -> int:
    _require_root("probe")
    ec = AsusEcAcpi(ec_path=args.ec_path)
    try:
        report = ec.probe()
    except AcpiError as exc:
        print(f"Probe failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        payload = {
            "compatible": report.compatible,
            "dmi": report.dmi,
            "ec_path": report.ec_path,
            "tried_paths": report.tried_paths,
            "st83_fan0": report.st83_fan0,
            "st83_fan1": report.st83_fan1,
            "rtah_fan0": report.rtah_fan0,
            "rtah_fan1": report.rtah_fan1,
            "ec_gpu_limit_c": report.ec_gpu_limit_c,
            "ec_cpu_temp_c": report.ec_cpu_temp_c,
            "ram_0x10": report.ram_0x10,
            "ram_0x30": report.ram_0x30,
        }
        print(json.dumps(payload, indent=2))
        return 0 if report.compatible else 2

    def _fmt_hex(v: int | None) -> str:
        return f"0x{v:02x} ({v})" if v is not None else "n/a"

    print("=== Hardware DMI ===")
    for k, v in report.dmi.items():
        print(f"  {k:<16}: {v}")

    print("\n=== Read-Only ACPI EC Probe ===")
    print(f"  Tried paths     : {', '.join(report.tried_paths)}")
    print(f"  Discovered EC0  : {report.ec_path or 'NONE'}")
    print(f"  ST83(0) CPU PWM : {_fmt_hex(report.st83_fan0)}")
    print(f"  ST83(1) GPU PWM : {_fmt_hex(report.st83_fan1)}")
    print(f"  RTAH(0) CPU RPM : {report.rtah_fan0 if report.rtah_fan0 is not None else 'n/a'}")
    print(f"  RTAH(1) GPU RPM : {report.rtah_fan1 if report.rtah_fan1 is not None else 'n/a'}")
    print(f"  EC GPU Limit    : {f'{report.ec_gpu_limit_c} C' if report.ec_gpu_limit_c is not None else 'n/a'}")
    print(f"  EC CPU Temp     : {f'{report.ec_cpu_temp_c} C' if report.ec_cpu_temp_c is not None else 'n/a'}")
    print(f"  RRAM 0x10       : {_fmt_hex(report.ram_0x10)}")
    print(f"  RRAM 0x30       : {_fmt_hex(report.ram_0x30)}")
    print(f"\nVerdict: {'COMPATIBLE (ST83/ST84 dual-fan EC detected)' if report.compatible else 'NOT COMPATIBLE'}")
    return 0 if report.compatible else 2


def cmd_status(args: argparse.Namespace) -> int:
    hw = read_hwmon_status()
    nv = read_nvidia_telemetry()
    cpu_temp = read_cpu_temp_c()
    svc_state = _systemctl_is_active()
    mode_obj = None
    if Path(args.state_file).exists():
        try:
            mode_obj = load_mode(Path(args.state_file))
        except (OSError, ValueError):
            mode_obj = None

    if args.json:
        payload = {
            "service": svc_state,
            "mode": mode_obj.to_dict() if mode_obj else None,
            "dmi": read_dmi_info(),
            "hwmon": {
                "path": str(hw.hwmon_dir) if hw.hwmon_dir else None,
                "fan1_rpm": hw.fan1_rpm,
                "fan2_rpm": hw.fan2_rpm,
                "pwm1_enable": hw.pwm1_enable,
                "pwm2_enable": hw.pwm2_enable,
            },
            "cpu_temp_c": cpu_temp,
            "gpu": {
                "temp_c": nv.temp_c,
                "power_w": nv.power_w,
                "graphics_mhz": nv.graphics_mhz,
                "pstate": nv.pstate,
            },
        }
        print(json.dumps(payload, indent=2))
        return 0

    mode_desc = "auto (BIOS)"
    if svc_state == "active" and mode_obj is not None:
        if mode_obj.mode == "fixed":
            cpu_s = "auto" if mode_obj.cpu_pct is None else f"{mode_obj.cpu_pct}%"
            gpu_s = "auto" if mode_obj.gpu_pct is None else f"{mode_obj.gpu_pct}%"
            mode_desc = f"fixed (CPU={cpu_s}, GPU={gpu_s})"
        else:
            targets = []
            if mode_obj.control_cpu:
                targets.append("CPU")
            if mode_obj.control_gpu:
                targets.append("GPU")
            mode_desc = f"curve ({'+'.join(targets) or 'none'})"

    print(f"Service  : {svc_state} | mode: {mode_desc}")
    print(
        f"CPU fan1 : {hw.fan1_rpm if hw.fan1_rpm is not None else 'n/a'} RPM "
        f"(pwm1_enable={hw.pwm1_enable if hw.pwm1_enable is not None else 'n/a'})"
    )
    print(
        f"GPU fan2 : {hw.fan2_rpm if hw.fan2_rpm is not None else 'n/a'} RPM "
        f"(pwm2_enable={hw.pwm2_enable if hw.pwm2_enable is not None else 'n/a'})"
    )
    if cpu_temp is not None:
        print(f"CPU temp : {cpu_temp} C")
    if nv.temp_c is not None:
        pwr = f"{nv.power_w:.2f} W" if nv.power_w is not None else "n/a"
        clk = f"{nv.graphics_mhz} MHz" if nv.graphics_mhz is not None else "n/a"
        pst = nv.pstate or "n/a"
        print(f"GPU      : {nv.temp_c} C | {pwr} | {clk} | {pst}")
    return 0


def _apply_mode(mode: FanMode, args: argparse.Namespace) -> int:
    _require_root(args.command)
    save_mode(mode, Path(args.state_file))
    if args.foreground:
        return run_daemon(mode)
    _restart_service()
    time.sleep(1.5)
    return cmd_status(argparse.Namespace(json=False, state_file=args.state_file))


def cmd_max(args: argparse.Namespace) -> int:
    mode = FanMode(
        mode="fixed",
        cpu_pct=100,
        gpu_pct=100,
        ec_path=args.ec_path,
        interval_s=args.interval,
    )
    return _apply_mode(mode, args)


def cmd_set(args: argparse.Namespace) -> int:
    cpu_pct = args.cpu_pct
    gpu_pct = args.cpu_pct if args.gpu_pct is None and not args.gpu_explicit else args.gpu_pct
    if cpu_pct is None and gpu_pct is None:
        return cmd_auto(args)
    mode = FanMode(
        mode="fixed",
        cpu_pct=cpu_pct,
        gpu_pct=gpu_pct,
        ec_path=args.ec_path,
        interval_s=args.interval,
    )
    return _apply_mode(mode, args)


def cmd_curve(args: argparse.Namespace) -> int:
    mode = FanMode(
        mode="curve",
        control_cpu=bool(args.both),
        control_gpu=True,
        ec_path=args.ec_path,
        curve_file=args.curve_file,
        interval_s=args.interval,
    )
    return _apply_mode(mode, args)


def cmd_auto(args: argparse.Namespace) -> int:
    _require_root("auto")
    _stop_service()
    restore_bios_auto()
    state_path = Path(args.state_file)
    if state_path.exists():
        try:
            state_path.unlink()
        except OSError:
            pass
    time.sleep(1.0)
    return cmd_status(argparse.Namespace(json=False, state_file=args.state_file))


def cmd_daemon(args: argparse.Namespace) -> int:
    _require_root("daemon")
    mode = load_mode(Path(args.state_file))
    if args.ec_path:
        mode.ec_path = args.ec_path
    return run_daemon(mode)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="asus-ec-fanctl",
        description=(
            "Safe dual-fan (CPU + GPU) controller for ASUS Zenbook / ProArt laptops "
            "on Linux using ACPI EC ST83/ST84."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--state-file",
        default=str(DEFAULT_STATE_FILE),
        help=f"Mode state file path (default: {DEFAULT_STATE_FILE})",
    )
    parser.add_argument(
        "--ec-path",
        default=None,
        help=r"Override ACPI EC0 path (e.g. \_SB.PC00.LPCB.EC0); auto-detected if omitted",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_probe = sub.add_parser("probe", help="Strictly read-only ACPI EC compatibility probe")
    p_probe.add_argument("--json", action="store_true", help="Output probe report as JSON")
    p_probe.set_defaults(func=cmd_probe)

    p_status = sub.add_parser("status", help="Show service state, fan RPMs, and CPU/GPU telemetry")
    p_status.add_argument("--json", action="store_true", help="Output status as JSON")
    p_status.set_defaults(func=cmd_status)

    p_max = sub.add_parser("max", help="Run both CPU and GPU fans at 100%")
    p_max.add_argument("--foreground", action="store_true", help="Run loop in foreground instead of systemd")
    p_max.add_argument("--interval", type=float, default=0.2, help="EC keepalive interval in seconds (default: 0.2)")
    p_max.set_defaults(func=cmd_max)

    p_set = sub.add_parser("set", help="Set fan speeds: set <pct|auto> [gpu_pct|auto]")
    p_set.add_argument("cpu_pct", type=_parse_pct_arg, help="CPU fan % (0-100 or 'auto')")
    p_set.add_argument(
        "gpu_pct",
        nargs="?",
        default=None,
        type=_parse_pct_arg,
        help="Optional GPU fan % (0-100 or 'auto'); defaults to cpu_pct",
    )
    p_set.add_argument("--foreground", action="store_true", help="Run loop in foreground instead of systemd")
    p_set.add_argument("--interval", type=float, default=0.2, help="EC keepalive interval in seconds (default: 0.2)")
    p_set.set_defaults(func=cmd_set)

    p_curve = sub.add_parser("curve", help="Run automatic temperature-driven fan curve")
    p_curve.add_argument(
        "--both",
        action="store_true",
        help="Drive both CPU and GPU fans via curve (default: GPU only, CPU stays BIOS auto)",
    )
    p_curve.add_argument("--curve-file", default=None, help="Path to custom curve JSON file")
    p_curve.add_argument("--foreground", action="store_true", help="Run loop in foreground instead of systemd")
    p_curve.add_argument("--interval", type=float, default=0.2, help="EC keepalive interval in seconds (default: 0.2)")
    p_curve.set_defaults(func=cmd_curve)

    p_auto = sub.add_parser("auto", help="Stop daemon and restore BIOS automatic fan control")
    p_auto.set_defaults(func=cmd_auto)

    p_daemon = sub.add_parser("daemon", help="Run keepalive daemon (invoked by systemd)")
    p_daemon.set_defaults(func=cmd_daemon)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(raw_argv)
    if args.command == "set":
        # Distinguish `set 80` (gpu follows cpu) from `set 80 auto` (gpu explicitly BIOS auto)
        positional = [tok for tok in raw_argv[raw_argv.index("set") + 1 :] if not tok.startswith("-")]
        args.gpu_explicit = len(positional) >= 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
