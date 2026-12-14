"""Unit tests for piecewise-linear thermal fan curves and hysteresis."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from asus_ec_fanctl.curve import CurvePoint, FanCurve, load_curves_from_json


def test_curve_interpolation_and_endpoints() -> None:
    curve = FanCurve(
        [CurvePoint(50, 0), CurvePoint(70, 50), CurvePoint(80, 100)],
        hysteresis_c=3.0,
    )
    assert curve.evaluate_raw(30) == 0
    assert curve.evaluate_raw(50) == 0
    assert curve.evaluate_raw(60) == 25
    assert curve.evaluate_raw(70) == 50
    assert curve.evaluate_raw(75) == 75
    assert curve.evaluate_raw(80) == 100
    assert curve.evaluate_raw(95) == 100


def test_curve_hysteresis_ramps_up_immediately_and_delays_ramp_down() -> None:
    curve = FanCurve(
        [CurvePoint(50, 0), CurvePoint(70, 60), CurvePoint(80, 100)],
        hysteresis_c=4.0,
    )
    assert curve.step(60) == 30
    assert curve.step(80) == 100  # immediate ramp-up
    assert curve.step(78) == 100  # only 2 C below peak -> holds 100%
    assert curve.step(77) == 100  # only 3 C below peak -> holds 100%
    assert curve.step(76) == 84   # 4 C below peak -> ramps down cleanly


def test_curve_validation_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        FanCurve([CurvePoint(50, 0)])
    with pytest.raises(ValueError):
        FanCurve([CurvePoint(50, 0), CurvePoint(50, 50)])
    with pytest.raises(ValueError):
        FanCurve([CurvePoint(50, 0), CurvePoint(80, 120)])
    with pytest.raises(ValueError):
        FanCurve([CurvePoint(50, 0), CurvePoint(80, 100)], hysteresis_c=-1.0)


def test_load_curves_from_json(tmp_path: Path) -> None:
    cfg = tmp_path / "curve.json"
    cfg.write_text(
        json.dumps(
            {
                "hysteresis_c": 5.0,
                "gpu_curve": [[40, 0], [80, 100]],
                "cpu_curve": [[50, 0], [90, 100]],
            }
        ),
        encoding="utf-8",
    )
    cpu_c, gpu_c = load_curves_from_json(cfg)
    assert cpu_c.hysteresis_c == 5.0
    assert gpu_c.evaluate_raw(60) == 50
    assert cpu_c.evaluate_raw(70) == 50
