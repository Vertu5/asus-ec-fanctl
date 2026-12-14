"""Unit tests for CLI argument parsing, state persistence, and daemon loop."""

from __future__ import annotations

from pathlib import Path

from asus_ec_fanctl.acpi import AsusEcAcpi
from asus_ec_fanctl.cli import build_parser
from asus_ec_fanctl.daemon import FanMode, load_mode, run_daemon, save_mode
from asus_ec_fanctl.hwmon import GpuTelemetry


class _FakeTransport:
    def __init__(self, responses: dict[str, str]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def evaluate(self, expression: str) -> str:
        self.calls.append(expression)
        return self.responses.get(expression, "Error: AE_NOT_FOUND")


def test_mode_roundtrip_persistence(tmp_path: Path) -> None:
    state = tmp_path / "run" / "mode.json"
    orig = FanMode(mode="fixed", cpu_pct=None, gpu_pct=85, interval_s=0.25)
    save_mode(orig, state)
    loaded = load_mode(state)
    assert loaded.mode == "fixed"
    assert loaded.cpu_pct is None
    assert loaded.gpu_pct == 85
    assert loaded.interval_s == 0.25


def test_cli_parses_all_modes() -> None:
    parser = build_parser()

    a_max = parser.parse_args(["max"])
    assert a_max.command == "max"

    a_set_both = parser.parse_args(["set", "80"])
    assert a_set_both.cpu_pct == 80
    assert a_set_both.gpu_pct is None

    a_set_ind = parser.parse_args(["set", "auto", "100"])
    assert a_set_ind.cpu_pct is None
    assert a_set_ind.gpu_pct == 100

    a_curve = parser.parse_args(["curve", "--both"])
    assert a_curve.command == "curve"
    assert a_curve.both is True

    a_probe = parser.parse_args(["--ec-path", r"\_SB.PC00.LPCB.EC0", "probe", "--json"])
    assert a_probe.ec_path == r"\_SB.PC00.LPCB.EC0"
    assert a_probe.json is True


def test_daemon_fixed_gpu_only_never_touches_cpu_fan_st84(monkeypatch) -> None:
    ec_prefix = r"\_SB.PC00.LPCB.EC0"
    transport = _FakeTransport(
        {
            f"{ec_prefix}.ST83 0x00": "0x80",
            f"{ec_prefix}.ST83 0x01": "0x00",
            f"{ec_prefix}.ST84 0x01 0xFF": "0x0",
        }
    )
    ec = AsusEcAcpi(transport=transport)

    # Avoid touching real sysfs hwmon during unit tests
    monkeypatch.setattr("asus_ec_fanctl.daemon.find_asus_hwmon", lambda: None)
    monkeypatch.setattr("asus_ec_fanctl.daemon.restore_bios_auto", lambda: True)
    monkeypatch.setattr("asus_ec_fanctl.daemon.time.sleep", lambda _: None)

    mode = FanMode(mode="fixed", cpu_pct=None, gpu_pct=100, interval_s=0.1)
    rc = run_daemon(mode, ec=ec, max_iterations=2)
    assert rc == 0

    st84_calls = [c for c in transport.calls if "ST84" in c]
    assert st84_calls == [
        f"{ec_prefix}.ST84 0x01 0xFF",
        f"{ec_prefix}.ST84 0x01 0xFF",
    ]


def test_daemon_curve_mode_drives_gpu_from_telemetry(monkeypatch) -> None:
    ec_prefix = r"\_SB.PC00.LPCB.EC0"
    transport = _FakeTransport(
        {
            f"{ec_prefix}.ST83 0x00": "0x80",
            f"{ec_prefix}.ST83 0x01": "0x00",
            f"{ec_prefix}.ST84 0x01 0xFF": "0x0",
        }
    )
    ec = AsusEcAcpi(transport=transport)

    monkeypatch.setattr("asus_ec_fanctl.daemon.find_asus_hwmon", lambda: None)
    monkeypatch.setattr("asus_ec_fanctl.daemon.restore_bios_auto", lambda: True)
    monkeypatch.setattr("asus_ec_fanctl.daemon.time.sleep", lambda _: None)
    monkeypatch.setattr(
        "asus_ec_fanctl.daemon.read_nvidia_telemetry",
        lambda: GpuTelemetry(temp_c=85, power_w=25.0, graphics_mhz=1500, pstate="P0"),
    )

    mode = FanMode(mode="curve", control_cpu=False, control_gpu=True, interval_s=0.1)
    rc = run_daemon(mode, ec=ec, max_iterations=2)
    assert rc == 0

    st84_calls = [c for c in transport.calls if "ST84" in c]
    assert st84_calls == [
        f"{ec_prefix}.ST84 0x01 0xFF",
        f"{ec_prefix}.ST84 0x01 0xFF",
    ]
