from __future__ import annotations

import numpy as np

from src.core.models import ReadMode, SampleChunk
from fuji_pressure_drop import FujiPressureDropPlugin
from level_gauge import LevelGaugePlugin
from mass_flow_meter import MassFlowMeterPlugin


def test_level_gauge_plugin_process() -> None:
    plugin = LevelGaugePlugin(
        {
            "inputs": ["r_meas"],
            "outputs": [{"id": "level_out"}],
            "params": {
                "sensor_length_m": 2.0,
                "reference_resistance_ohm": 100.0,
                "offset_m": 0.1,
            },
        }
    )
    chunk = SampleChunk(
        signal_id="r_meas",
        t0=0.0,
        dt=1.0,
        values=np.asarray([0.0, 50.0, 100.0]),
        mode=ReadMode.BUFFERED,
        meta={},
    )

    out = plugin.process({"r_meas": chunk})[0]
    np.testing.assert_allclose(out.values, np.asarray([2.1, 1.1, 0.1]))
    assert out.meta["plugin"] == "level_gauge"


def test_mass_flow_meter_plugin_process() -> None:
    plugin = MassFlowMeterPlugin(
        {
            "inputs": ["i_meas"],
            "outputs": [{"id": "flow_out"}],
            "params": {
                "live_zero_current_a": 0.004,
                "live_span_current_a": 0.016,
                "full_scale_flow_per_hour": 142.0,
            },
        }
    )
    chunk = SampleChunk(
        signal_id="i_meas",
        t0=0.0,
        dt=1.0,
        values=np.asarray([0.004, 0.012, 0.020]),
        mode=ReadMode.BUFFERED,
        meta={},
    )

    out = plugin.process({"i_meas": chunk})[0]
    np.testing.assert_allclose(
        out.values,
        np.asarray([0.0, 71.0 / 3600.0, 142.0 / 3600.0]),
    )
    assert out.meta["plugin"] == "mass_flow_meter"


def test_fuji_pressure_drop_plugin_process() -> None:
    plugin = FujiPressureDropPlugin(
        {
            "inputs": ["v_meas"],
            "outputs": [{"id": "dp_out"}],
            "params": {
                "pressure_span": 1500.0,
                "current_gain_ma_per_v": 100.0,
                "live_zero_ma": 4.0,
                "live_span_ma": 16.0,
            },
        }
    )
    chunk = SampleChunk(
        signal_id="v_meas",
        t0=0.0,
        dt=1.0,
        values=np.asarray([0.04, 0.12, 0.20]),
        mode=ReadMode.BUFFERED,
        meta={},
    )

    out = plugin.process({"v_meas": chunk})[0]
    np.testing.assert_allclose(out.values, np.asarray([0.0, 750.0, 1500.0]))
    assert out.meta["plugin"] == "fuji_pressure_drop"
