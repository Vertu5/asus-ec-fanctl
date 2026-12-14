"""Piecewise-linear thermal fan curve with hysteresis."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


@dataclass(frozen=True)
class CurvePoint:
    """Single (temperature_C, fan_percent) anchor on a thermal curve."""

    temp_c: float
    pct: float


DEFAULT_GPU_CURVE: tuple[CurvePoint, ...] = (
    CurvePoint(45.0, 0.0),
    CurvePoint(55.0, 40.0),
    CurvePoint(65.0, 65.0),
    CurvePoint(75.0, 85.0),
    CurvePoint(82.0, 100.0),
)

DEFAULT_CPU_CURVE: tuple[CurvePoint, ...] = (
    CurvePoint(50.0, 0.0),
    CurvePoint(65.0, 45.0),
    CurvePoint(75.0, 70.0),
    CurvePoint(85.0, 90.0),
    CurvePoint(92.0, 100.0),
)


class FanCurve:
    """Piecewise-linear temperature-to-fan-% curve with ramp-down hysteresis."""

    def __init__(
        self,
        points: Sequence[CurvePoint],
        hysteresis_c: float = 3.0,
    ) -> None:
        if len(points) < 2:
            raise ValueError("FanCurve requires at least two (temp_c, pct) points.")
        sorted_pts = sorted(points, key=lambda p: p.temp_c)
        for i in range(1, len(sorted_pts)):
            if sorted_pts[i].temp_c <= sorted_pts[i - 1].temp_c:
                raise ValueError("FanCurve temperatures must be strictly increasing.")
        for p in sorted_pts:
            if not (0.0 <= p.pct <= 100.0):
                raise ValueError(f"FanCurve percentage out of [0, 100]: {p.pct}")
        if hysteresis_c < 0.0:
            raise ValueError("hysteresis_c must be non-negative.")

        self.points: tuple[CurvePoint, ...] = tuple(sorted_pts)
        self.hysteresis_c: float = float(hysteresis_c)
        self._last_pct: int | None = None
        self._peak_temp_c: float | None = None

    def evaluate_raw(self, temp_c: float) -> int:
        """Pure piecewise-linear interpolation clamped to curve endpoints."""
        if temp_c <= self.points[0].temp_c:
            return int(round(self.points[0].pct))
        if temp_c >= self.points[-1].temp_c:
            return int(round(self.points[-1].pct))

        for lo, hi in zip(self.points, self.points[1:]):
            if lo.temp_c <= temp_c <= hi.temp_c:
                frac = (temp_c - lo.temp_c) / (hi.temp_c - lo.temp_c)
                pct = lo.pct + frac * (hi.pct - lo.pct)
                return max(0, min(100, int(round(pct))))
        return int(round(self.points[-1].pct))

    def step(self, temp_c: float) -> int:
        """Evaluate curve with anti-oscillation hysteresis on temperature drop.

        Rising temperatures always increase fan speed immediately. When
        temperature drops, fan speed only decreases once temperature has fallen
        at least `hysteresis_c` below the peak that drove the current speed.
        """
        raw = self.evaluate_raw(temp_c)
        if self._last_pct is None or self._peak_temp_c is None:
            self._last_pct = raw
            self._peak_temp_c = temp_c
            return raw

        if raw >= self._last_pct:
            self._last_pct = raw
            self._peak_temp_c = max(self._peak_temp_c, temp_c)
            return raw

        if temp_c <= self._peak_temp_c - self.hysteresis_c:
            self._last_pct = raw
            self._peak_temp_c = temp_c
            return raw

        return self._last_pct

    def reset(self) -> None:
        self._last_pct = None
        self._peak_temp_c = None

    @classmethod
    def from_list(cls, raw_points: Sequence[Sequence[float]], hysteresis_c: float = 3.0) -> "FanCurve":
        pts = [CurvePoint(float(pair[0]), float(pair[1])) for pair in raw_points]
        return cls(pts, hysteresis_c=hysteresis_c)


def load_curves_from_json(path: Path) -> tuple[FanCurve, FanCurve]:
    """Load (cpu_curve, gpu_curve) from a JSON configuration file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    hyst = float(data.get("hysteresis_c", 3.0))
    cpu_pts = data.get("cpu_curve")
    gpu_pts = data.get("gpu_curve")
    cpu_curve = (
        FanCurve.from_list(cpu_pts, hysteresis_c=hyst)
        if cpu_pts
        else FanCurve(DEFAULT_CPU_CURVE, hysteresis_c=hyst)
    )
    gpu_curve = (
        FanCurve.from_list(gpu_pts, hysteresis_c=hyst)
        if gpu_pts
        else FanCurve(DEFAULT_GPU_CURVE, hysteresis_c=hyst)
    )
    return cpu_curve, gpu_curve
