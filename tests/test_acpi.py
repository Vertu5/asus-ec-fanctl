"""Unit tests for ACPI EC auto-discovery, parsing, and ST83/ST84 wrappers."""

from __future__ import annotations

from pathlib import Path

import pytest

from asus_ec_fanctl.acpi import (
    AcpiError,
    AsusEcAcpi,
    is_valid_pwm_byte,
    parse_acpi_int,
    pct_to_pwm,
)


class FakeAcpiTransport:
    """In-memory mock of /proc/acpi/call recording all evaluated expressions."""

    def __init__(self, responses: dict[str, str]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def evaluate(self, expression: str) -> str:
        self.calls.append(expression)
        return self.responses.get(expression, "Error: AE_NOT_FOUND")


def test_parse_acpi_int_handles_hex_dec_and_errors() -> None:
    assert parse_acpi_int("0xff") == 255
    assert parse_acpi_int("0x0") == 0
    assert parse_acpi_int("0x272d\n") == 0x272D
    assert parse_acpi_int("42") == 42
    assert parse_acpi_int("Error: AE_NOT_FOUND") is None
    assert parse_acpi_int("") is None
    assert parse_acpi_int("not_a_number") is None


def test_is_valid_pwm_byte() -> None:
    assert is_valid_pwm_byte(0)
    assert is_valid_pwm_byte(0xFF)
    assert not is_valid_pwm_byte(None)
    assert not is_valid_pwm_byte(-1)
    assert not is_valid_pwm_byte(0x100)
    assert not is_valid_pwm_byte(0xFFFFFFFF)


def test_pct_to_pwm_clamping_and_endpoints() -> None:
    assert pct_to_pwm(-10) == 0
    assert pct_to_pwm(0) == 0
    assert pct_to_pwm(50) == 128
    assert pct_to_pwm(100) == 255
    assert pct_to_pwm(150) == 255


def test_discover_ec_path_intel_ux8402ze() -> None:
    ec_prefix = r"\_SB.PC00.LPCB.EC0"
    transport = FakeAcpiTransport(
        {
            f"{ec_prefix}.ST83 0x00": "0xff",
            f"{ec_prefix}.ST83 0x01": "0x0",
        }
    )
    ec = AsusEcAcpi(transport=transport)
    assert ec.discover_ec_path() == ec_prefix
    assert ec.get_fan_pwm(0) == 0xFF
    assert ec.get_fan_pwm(1) == 0x00


def test_discover_ec_path_amd_fallback() -> None:
    amd_prefix = r"\_SB.PCI0.SBRG.EC0"
    transport = FakeAcpiTransport(
        {
            f"{amd_prefix}.ST83 0x00": "0x80",
            f"{amd_prefix}.ST83 0x01": "0x40",
        }
    )
    ec = AsusEcAcpi(transport=transport)
    assert ec.discover_ec_path() == amd_prefix


def test_discover_ec_path_raises_when_incompatible() -> None:
    transport = FakeAcpiTransport({})
    ec = AsusEcAcpi(transport=transport)
    with pytest.raises(AcpiError):
        ec.discover_ec_path()


def test_probe_is_strictly_read_only_and_collects_telemetry(tmp_path: Path) -> None:
    (tmp_path / "sys_vendor").write_text("ASUSTeK COMPUTER INC.\n")
    (tmp_path / "board_name").write_text("UX8402ZE\n")

    ec_prefix = r"\_SB.PC00.LPCB.EC0"
    transport = FakeAcpiTransport(
        {
            f"{ec_prefix}.ST83 0x00": "0xff",
            f"{ec_prefix}.ST83 0x01": "0x0",
            f"{ec_prefix}.RTAH 0x00": "0x272d",
            f"{ec_prefix}.RTAH 0x01": "0x0",
            f"{ec_prefix}.STCC 0x00 0x27": "0x57",
            f"{ec_prefix}.RP2E 0x98": "0x5c",
            f"{ec_prefix}.RRAM 0xCC 0x10": "0x8b",
            f"{ec_prefix}.RRAM 0xCC 0x30": "0xc5",
        }
    )
    ec = AsusEcAcpi(transport=transport)
    report = ec.probe(dmi_root=tmp_path)

    assert report.compatible
    assert report.ec_path == ec_prefix
    assert report.dmi["board_name"] == "UX8402ZE"
    assert report.st83_fan0 == 0xFF
    assert report.st83_fan1 == 0x00
    assert report.ec_gpu_limit_c == 87
    assert report.ec_cpu_temp_c == 92
    assert report.ram_0x10 == 0x8B
    assert report.ram_0x30 == 0xC5
    # Verify NO write methods (ST84 / WRAM / ST9E) were ever called during probe
    assert not any("ST84" in c or "WRAM" in c or "ST9E" in c for c in transport.calls)


def test_set_fan_pwm_validates_and_clamps() -> None:
    ec_prefix = r"\_SB.PC00.LPCB.EC0"
    transport = FakeAcpiTransport(
        {
            f"{ec_prefix}.ST84 0x01 0xFF": "0x0",
            f"{ec_prefix}.ST84 0x00 0x00": "0x0",
        }
    )
    ec = AsusEcAcpi(transport=transport, ec_path=ec_prefix)
    ec.set_fan_pwm(1, 300)
    ec.set_fan_pwm(0, -5)

    assert transport.calls == [
        f"{ec_prefix}.ST84 0x01 0xFF",
        f"{ec_prefix}.ST84 0x00 0x00",
    ]
    with pytest.raises(ValueError):
        ec.set_fan_pwm(2, 128)
