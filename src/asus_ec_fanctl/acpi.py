"""Safe ACPI EC interface and read-only auto-discovery via /proc/acpi/call.

This module intentionally avoids blind writes to EC RAM registers such as
WRAM(0xCD, 0x10) or WRAM(0xCD, 0x30). On ASUS dual-fan Zenbook / ProArt models
that implement the SMI EC mailbox methods ST83 (read fan PWM) and ST84 (set fan
PWM), ST84 alone drives fan 0 (CPU) and fan 1 (GPU) while preserving the EC's
native ~0.5-1 s hardware watchdog.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, Sequence

DEFAULT_ACPI_CALL_PATH = Path("/proc/acpi/call")

# Ordered candidate EC paths observed across Intel and AMD ASUS laptop DSDTs.
CANDIDATE_EC_PATHS: tuple[str, ...] = (
    r"\_SB.PC00.LPCB.EC0",  # Intel 11th-14th gen (e.g. Zenbook Pro 14 Duo UX8402ZE)
    r"\_SB.PCI0.LPCB.EC0",  # Earlier Intel ASUS laptops
    r"\_SB.PCI0.SBRG.EC0",  # AMD Ryzen ASUS laptops (e.g. ProArt H5600)
    r"\_SB.PC00.SBRG.EC0",  # Newer AMD variants
)


class AcpiError(RuntimeError):
    """Raised when an ACPI call cannot be executed or returns an error."""


class AcpiTransport(Protocol):
    """Abstract transport for evaluating ACPI methods (mockable in tests)."""

    def evaluate(self, expression: str) -> str:
        """Evaluate an ACPI expression and return its raw stripped output string."""


class ProcAcpiCallTransport:
    """Direct transport using the Linux /proc/acpi/call kernel interface."""

    def __init__(self, path: Path | str = DEFAULT_ACPI_CALL_PATH) -> None:
        self.path = Path(path)

    def evaluate(self, expression: str) -> str:
        if not self.path.exists():
            raise AcpiError(
                f"{self.path} does not exist. Load the kernel module first: "
                "sudo modprobe acpi_call"
            )
        try:
            self.path.write_bytes((expression.strip() + "\n").encode("ascii"))
            raw = self.path.read_bytes()
        except PermissionError as exc:
            raise AcpiError(
                f"Permission denied accessing {self.path}. Run with sudo or as root."
            ) from exc
        except OSError as exc:
            raise AcpiError(f"Failed executing ACPI call '{expression}': {exc}") from exc

        return raw.replace(b"\x00", b"").decode("ascii", errors="replace").strip()


def parse_acpi_int(raw: str) -> int | None:
    """Parse an integer returned by /proc/acpi/call, or None on ACPI error/invalid."""
    text = raw.strip()
    if not text or text.lower().startswith("error"):
        return None
    try:
        return int(text, 0)
    except ValueError:
        return None


def is_valid_pwm_byte(val: int | None) -> bool:
    """Return True if val is a valid 8-bit EC PWM duty byte (0x00..0xFF)."""
    return val is not None and 0x00 <= val <= 0xFF


def pct_to_pwm(pct: int) -> int:
    """Convert a percentage [0..100] to an 8-bit EC PWM value [0x00..0xFF]."""
    clamped = max(0, min(100, int(pct)))
    return int(round(clamped * 255 / 100))


def read_dmi_info(dmi_root: Path = Path("/sys/class/dmi/id")) -> dict[str, str]:
    """Read basic non-sensitive hardware identification strings from sysfs DMI."""
    fields = ("sys_vendor", "product_name", "product_family", "board_name", "bios_version", "bios_date")
    info: dict[str, str] = {}
    for name in fields:
        path = dmi_root / name
        try:
            info[name] = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            pass
    return info


@dataclass
class ProbeReport:
    """Result of a strictly read-only ACPI EC capability probe."""

    dmi: dict[str, str]
    ec_path: str | None = None
    st83_fan0: int | None = None
    st83_fan1: int | None = None
    rtah_fan0: int | None = None
    rtah_fan1: int | None = None
    ec_gpu_limit_c: int | None = None
    ec_cpu_temp_c: int | None = None
    ram_0x10: int | None = None
    ram_0x30: int | None = None
    tried_paths: list[str] = field(default_factory=list)

    @property
    def compatible(self) -> bool:
        """True if EC0 was found and both ST83(0) and ST83(1) returned valid PWM bytes."""
        return (
            self.ec_path is not None
            and is_valid_pwm_byte(self.st83_fan0)
            and is_valid_pwm_byte(self.st83_fan1)
        )


class AsusEcAcpi:
    """High-level wrapper for ASUS EC fan methods (ST83, ST84, RTAH, STCC, RRAM)."""

    def __init__(
        self,
        transport: AcpiTransport | None = None,
        ec_path: str | None = None,
    ) -> None:
        self.transport: AcpiTransport = transport or ProcAcpiCallTransport()
        self._ec_path = ec_path

    @property
    def ec_path(self) -> str:
        if self._ec_path is None:
            self._ec_path = self.discover_ec_path()
        return self._ec_path

    def _eval_int(self, method: str, *args: int) -> int | None:
        arg_str = " ".join(f"0x{a:02X}" for a in args)
        expr = f"{method} {arg_str}".strip()
        return parse_acpi_int(self.transport.evaluate(expr))

    def discover_ec_path(
        self,
        candidates: Sequence[str] = CANDIDATE_EC_PATHS,
    ) -> str:
        """Auto-discover the ACPI EC0 path using strictly read-only ST83 calls."""
        for candidate in candidates:
            val0 = self._eval_int(f"{candidate}.ST83", 0x00)
            val1 = self._eval_int(f"{candidate}.ST83", 0x01)
            if is_valid_pwm_byte(val0) and is_valid_pwm_byte(val1):
                self._ec_path = candidate
                return candidate
        raise AcpiError(
            "Could not find a compatible ASUS EC0 path supporting ST83(0) and ST83(1). "
            f"Tried: {', '.join(candidates)}. "
            "Pass --ec-path explicitly if your DSDT uses a different scope."
        )

    def probe(
        self,
        candidates: Sequence[str] = CANDIDATE_EC_PATHS,
        dmi_root: Path = Path("/sys/class/dmi/id"),
    ) -> ProbeReport:
        """Run a strictly read-only diagnostic probe across candidate EC paths."""
        report = ProbeReport(dmi=read_dmi_info(dmi_root))
        paths_to_try = [self._ec_path] if self._ec_path else list(candidates)

        for candidate in paths_to_try:
            report.tried_paths.append(candidate)
            val0 = self._eval_int(f"{candidate}.ST83", 0x00)
            val1 = self._eval_int(f"{candidate}.ST83", 0x01)
            if is_valid_pwm_byte(val0) and is_valid_pwm_byte(val1):
                report.ec_path = candidate
                report.st83_fan0 = val0
                report.st83_fan1 = val1
                # Optional extra read-only telemetry (non-fatal if absent on other models)
                report.rtah_fan0 = self._eval_int(f"{candidate}.RTAH", 0x00)
                report.rtah_fan1 = self._eval_int(f"{candidate}.RTAH", 0x01)
                gpu_lim = self._eval_int(f"{candidate}.STCC", 0x00, 0x27)
                if gpu_lim is not None and 0 < gpu_lim < 130:
                    report.ec_gpu_limit_c = gpu_lim
                cpu_t = self._eval_int(f"{candidate}.RP2E", 0x98)
                if cpu_t is not None and 0 < cpu_t < 130:
                    report.ec_cpu_temp_c = cpu_t
                ram10 = self._eval_int(f"{candidate}.RRAM", 0xCC, 0x10)
                if is_valid_pwm_byte(ram10):
                    report.ram_0x10 = ram10
                ram30 = self._eval_int(f"{candidate}.RRAM", 0xCC, 0x30)
                if is_valid_pwm_byte(ram30):
                    report.ram_0x30 = ram30
                break

        return report

    def get_fan_pwm(self, fan_index: int) -> int | None:
        """Read current EC-commanded PWM [0..255] via ST83(fan_index)."""
        if fan_index not in (0, 1):
            raise ValueError(f"fan_index must be 0 (CPU) or 1 (GPU), got {fan_index}")
        val = self._eval_int(f"{self.ec_path}.ST83", fan_index)
        return val if is_valid_pwm_byte(val) else None

    def set_fan_pwm(self, fan_index: int, pwm: int) -> None:
        """Set EC PWM [0..255] for a single fan via ST84(fan_index, pwm)."""
        if fan_index not in (0, 1):
            raise ValueError(f"fan_index must be 0 (CPU) or 1 (GPU), got {fan_index}")
        clamped = max(0, min(255, int(pwm)))
        raw = self.transport.evaluate(
            f"{self.ec_path}.ST84 0x{fan_index:02X} 0x{clamped:02X}"
        )
        if raw.lower().startswith("error"):
            raise AcpiError(f"ST84 failed for fan {fan_index}: {raw}")

    def read_ec_gpu_limit_c(self) -> int | None:
        """Read EC GPU thermal target ceiling (TGPU, in C) via STCC(0x00, 0x27)."""
        val = self._eval_int(f"{self.ec_path}.STCC", 0x00, 0x27)
        if val is not None and 0 < val < 130:
            return val
        return None
