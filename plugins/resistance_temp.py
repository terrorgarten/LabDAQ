"""Resistance Temperature Plugin - Convert resistance to temperature using TVO calibration curves.

Calibration data is sourced directly from ``plugins.tvo_temp`` so both TVO
plugins always use the exact same polynomial dataset and serial normalization.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from plugin_sdk.labdaq_plugin_sdk import BaseSignalPlugin, SampleChunk, register_plugin

try:
    from .tvo_temp import (
        TVO_CALIBRATION_DATA,
        TVO_SERIAL_NUMBERS,
        _normalize_serial_number,
        calculate_tvo_temperature,
        get_tvo_coefficients,
    )
except ImportError:
    from tvo_temp import (
        TVO_CALIBRATION_DATA,
        TVO_SERIAL_NUMBERS,
        _normalize_serial_number,
        calculate_tvo_temperature,
        get_tvo_coefficients,
    )

logger = logging.getLogger(__name__)

__all__ = [
    "TVO_CALIBRATION_DATA",
    "TVO_SERIAL_NUMBERS",
    "get_tvo_coefficients",
    "calculate_tvo_temperature",
    "ResistanceTempPlugin",
]


@register_plugin("tvo_resistance_temp")
class ResistanceTempPlugin(BaseSignalPlugin):
    """Convert resistance to temperature using TVO thermometer calibration."""

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        serial_choices = [{"value": sn, "label": f"TVO {sn}"} for sn in TVO_SERIAL_NUMBERS]

        return {
            "description": "Convert resistance to Temperature (K) using TVO thermometer calibration curves.",
            "inputs": [{"label": "Resistance Signal", "type": "signal"}],
            "outputs": [{"label": "Temperature Output", "type": "signal"}],
            "params": [
                {
                    "name": "serial_number",
                    "type": "choice",
                    "choices": serial_choices,
                    "default": TVO_SERIAL_NUMBERS[0],
                    "label": "TVO Serial Number",
                },
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        self._resistance_signal = config["inputs"][0]
        self._output_signal = config["outputs"][0]["id"]

        serial = self.params.get("serial_number", TVO_SERIAL_NUMBERS[0])
        self._serial_number = _normalize_serial_number(serial)

        if self._serial_number not in TVO_CALIBRATION_DATA:
            raise ValueError(
                f"Invalid TVO serial number: {self._serial_number}. Available: {TVO_SERIAL_NUMBERS}"
            )

        logger.info("Resistance Temperature plugin initialized: serial=%s", self._serial_number)

    @property
    def input_signals(self) -> List[str]:
        return [self._resistance_signal]

    @property
    def output_signals(self) -> List[str]:
        return [self._output_signal]

    def process(self, inputs: Dict[str, SampleChunk]) -> List[SampleChunk]:
        r_chunk = inputs.get(self._resistance_signal)
        if r_chunk is None:
            return []

        temp_values = calculate_tvo_temperature(r_chunk.values, self._serial_number)

        output_chunk = SampleChunk(
            signal_id=self._output_signal,
            t0=r_chunk.t0,
            dt=r_chunk.dt,
            values=temp_values,
            mode=r_chunk.mode,
            meta={
                **r_chunk.meta,
                "derived_from": r_chunk.signal_id,
                "tvo_serial_number": self._serial_number,
                "plugin": "tvo_resistance_temp",
            },
            rtt_ms=r_chunk.rtt_ms,
        )
        return [output_chunk]
