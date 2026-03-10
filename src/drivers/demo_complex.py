from __future__ import annotations

import math
import random
import time
from typing import Any, Dict, List

import numpy as np

from src.core.models import ReadMode, ReadSettings, SampleChunk
from src.drivers.base import BaseReadDevice
from src.drivers.registry import register_driver
from src.drivers.schema import (
    DeviceGlobalConfigDefinition,
    DeviceSignalConfigDefinition,
    DriverParameter,
    ParameterOption,
)
from src.drivers.session.base import InstrumentSession


@register_driver("demo_complex")
class DemoComplexDriver(BaseReadDevice):
    """
    A demonstration driver that fully utilizes the Schema capabilities.
    
    Features:
    - Global "Simulation Performance" setting.
    - Per-channel "Waveform Type" with dependencies.
    - "Add Noise" toggle that reveals "Noise Amplitude".
    """

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._start_time = time.time()
        self._channels: Dict[str, ReadSettings] = {}

        # Default global settings
        self.device_settings = {
            "performance_mode": "Normal",
            "simulate_hardware_latency": False
        }

    # -------------------------------------------------------------------------
    # Schema Definition
    # -------------------------------------------------------------------------

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        perf_param = DriverParameter(
            name="performance_mode",
            label="Simulation Quality",
            type="select",
            default="Normal",
            options=[
                ParameterOption(label="High Res (Slow)", value="High"),
                ParameterOption(label="Normal", value="Normal"),
                ParameterOption(label="Low Res (Fast)", value="Low")
            ],
            description="Controls the simulated sampling fidelity."
        )

        latency_param = DriverParameter(
            name="simulate_hardware_latency",
            label="Simulate Hardware Latency",
            type="bool",
            default=False,
            description="If enabled, reads will artificial sleep to mimic slow bus."
        )

        return DeviceGlobalConfigDefinition(
            parameters=[perf_param, latency_param]
        )

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        # 1. Waveform Type
        waveform_param = DriverParameter(
            name="waveform",
            label="Waveform Function",
            type="select",
            default="Sine",
            options=[
                ParameterOption(label="Sine Wave", value="Sine"),
                ParameterOption(label="Square Wave", value="Square"),
                ParameterOption(label="Sawtooth", value="Sawtooth"),
                ParameterOption(label="Constant DC", value="DC")
            ]
        )

        # 2. Frequency (Visible if not DC)
        freq_param = DriverParameter(
            name="frequency",
            label="Frequency (Hz)",
            type="float",
            default=1.0,
            min=0.1,
            max=1000.0,
            step=0.1,
            # Simple visibility logic: Hide if waveform is DC
            visible_if={"waveform": ["Sine", "Square", "Sawtooth"]}
        )

        # 3. Amplitude (Visible if not DC)
        amp_param = DriverParameter(
            name="amplitude",
            label="Amplitude (V)",
            type="float",
            default=5.0,
            min=0.0,
            max=20.0,
            visible_if={"waveform": ["Sine", "Square", "Sawtooth"]}
        )

        # 4. DC Offset
        offset_param = DriverParameter(
            name="offset",
            label="DC Offset (V)",
            type="float",
            default=0.0,
            min=-10.0,
            max=10.0
        )

        # 5. Noise Toggle
        noise_param = DriverParameter(
            name="add_noise",
            label="Add Random Noise",
            type="bool",
            default=False
        )

        # 6. Noise Level (Visible if noise is on)
        noise_lvl_param = DriverParameter(
            name="noise_level",
            label="Noise Peak-to-Peak (V)",
            type="float",
            default=0.1,
            min=0.001,
            max=2.0,
            visible_if={"add_noise": True}
        )

        return DeviceSignalConfigDefinition(
            channels=["Ch1", "Ch2", "Ch3", "Ch4"],
            parameters=[
                waveform_param,
                freq_param,
                amp_param,
                offset_param,
                noise_param,
                noise_lvl_param
            ]
        )

    # -------------------------------------------------------------------------
    # Detection & Lifecycle
    # -------------------------------------------------------------------------

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        return "DEMO" in session.resource_name.upper()

    @classmethod
    def supports_web_ui(cls) -> bool:
        """Demo driver supports web interface via HTTP."""
        return True

    def list_channels(self) -> List[str]:
        return ["Ch1", "Ch2", "Ch3", "Ch4"]

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        self._channels = {}
        valid_chs = self.list_channels()

        for signal_key, settings in channel_settings.items():
            channel_raw = settings.options.get("channel", signal_key)
            ch = str(channel_raw).strip()
            # Robust case matching
            matched_ch = next((vc for vc in valid_chs if vc.upper() == ch.upper()), None)
            if not matched_ch:
                raise ValueError(f"Unknown channel {ch}")
            self._channels[matched_ch] = settings

    def start_acquisition(self) -> None:
        self._start_time = time.time()
        if self.device_settings.get("simulate_hardware_latency"):
            time.sleep(0.5)

    def stop_acquisition(self) -> None:
        pass

    def read(self) -> Dict[str, SampleChunk]:
        t_now = time.time()

        if self.device_settings.get("simulate_hardware_latency"):
            time.sleep(0.05)

        results = {}
        for ch, settings in self._channels.items():
            val = self._compute_value(ch, t_now, settings.options)
            chunk = SampleChunk(
                signal_id="",
                t0=t_now,
                dt=None,
                values=np.array([val], dtype=float),
                mode=ReadMode.SINGLE,
                meta={"simulated": True},
                rtt_ms=0.0
            )
            results[ch] = chunk
        return results

    def _compute_value(self, ch: str, t: float, opts: Dict[str, Any]) -> float:
        wf = opts.get("waveform", "Sine")
        freq = float(opts.get("frequency", 1.0))
        amp = float(opts.get("amplitude", 5.0))
        offset = float(opts.get("offset", 0.0))

        t_rel = t - self._start_time
        val = 0.0

        if wf == "Sine":
            val = amp * math.sin(2 * math.pi * freq * t_rel)
        elif wf == "Square":
            phase = (t_rel * freq) % 1.0
            if phase < 0: phase += 1.0
            val = amp if phase < 0.5 else -amp
        elif wf == "Sawtooth":
            phase = (t_rel * freq) % 1.0
            if phase < 0: phase += 1.0
            val = 2 * amp * (phase - 0.5)

        val += offset

        if opts.get("add_noise", False):
            noise_lvl = float(opts.get("noise_level", 0.1))
            val += random.uniform(-noise_lvl/2, noise_lvl/2)

        return val
