from __future__ import annotations

import logging
import time


from typing import Any, Dict, List, Set, Optional

import numpy as np

from src.core.models import ReadMode, ReadSettings, SampleChunk

from .base import BaseReadDevice
from .registry import register_driver
from .session.base import InstrumentSession
from .session.exceptions import SessionError

logger = logging.getLogger(__name__)

# =============================================================================
# CONSTANTS & PROTOCOL MAPPINGS
# =============================================================================

# Mapping from UI strings to Model 218 integer codes (Table 6-5 INTYPE)
_SENSOR_TYPES: Dict[str, int] = {
    "2.5V Diode": 0,
    "7.5V Diode": 1,
    "250 Ohm Plat": 2,
    "500 Ohm Plat": 3,
    "5k Ohm Plat": 4,
    "Cernox": 5,
}

# Inverse mapping for capabilities reporting
_SENSOR_TYPE_NAMES = list(_SENSOR_TYPES.keys())

_UNITS_MAP: Dict[str, str] = {
    "K": "KRDG?",
    "C": "CRDG?",
    "SENSOR": "SRDG?",
    "LINEAR": "LRDG?",
}

# Input groups for validation (Model 218 hardware constraint)
# Group A: Inputs 1-4 must match type
# Group B: Inputs 5-8 must match type
_INPUT_GROUPS = {
    "A": ["1", "2", "3", "4"],
    "B": ["5", "6", "7", "8"],
}


@register_driver("lakeshore218")
class Lakeshore218Driver(BaseReadDevice):
    """
    Driver for Lake Shore Model 218 Temperature Monitor.

    Hardware Constraints:
    - 8 Channels total.
    - Inputs 1-4 (Group A) must share the same 'sensor_type'.
    - Inputs 5-8 (Group B) must share the same 'sensor_type'.
    - Max aggregate update rate ~16Hz.
    """

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._channel_settings: Dict[str, ReadSettings] = {}
        # Stores formatted configs optimized for the read loop
        self._read_map: Dict[str, Any] = {}
        self._log_prefix = f"[{self.id}]"

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        """
        Detects Model 218 using QIDN? (legacy) or *IDN?.
        """
        try:
            # Lake Shore 218 uses QIDN? instead of standard *IDN? in older firmware.
            # We try QIDN? first as it's specific to LS, then fallback.
            try:
                resp = session.query("QIDN?")
            except SessionError:
                resp = session.query("*IDN?")

            resp_upper = resp.upper()
            return "MODEL218" in resp_upper or "MODEL 218" in resp_upper
        except Exception:
            return False

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        return {
            "channels": [str(i) for i in range(1, 9)],
            "sensor_types": _SENSOR_TYPE_NAMES,
            "units": list(_UNITS_MAP.keys()),
            "defaults": {
                "sensor_type": "2.5V Diode",
                "units": "K",
            }
        }

    def list_channels(self) -> List[str]:
        return [str(i) for i in range(1, 9)]

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        """
        Validates configurations and enforces Group A/B constraints.
        """
        normalized_settings = {}

        # 1. Normalize and Validate Individual Settings
        for ch_id, settings in channel_settings.items():
            if ch_id not in self.list_channels():
                raise ValueError(f"Invalid channel ID: {ch_id}")

            opts = settings.options or {}

            # Resolve Sensor Type
            sensor_type_str = opts.get("sensor_type", "2.5V Diode")
            if sensor_type_str not in _SENSOR_TYPES:
                raise ValueError(f"Invalid sensor_type '{sensor_type_str}'. Must be one of {_SENSOR_TYPE_NAMES}")

            # Resolve Units
            units = opts.get("units", "K").upper()
            if units not in _UNITS_MAP:
                raise ValueError(f"Invalid units '{units}'. Must be one of {list(_UNITS_MAP.keys())}")

            # Force Single Mode (Polling) as this device is slow/serial
            normalized = ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=settings.rate_hz,
                batch_size=1,
                options={
                    "sensor_type": sensor_type_str,
                    "sensor_code": _SENSOR_TYPES[sensor_type_str],
                    "units": units,
                    "query_cmd": _UNITS_MAP[units]
                }
            )
            normalized_settings[ch_id] = normalized

        # 2. Validate Grouping Constraints (Hardware Limitation)
        self._validate_group_consistency(normalized_settings)

        self._channel_settings = normalized_settings

        # Pre-calculate read map for faster lookup in read loop
        self._read_map = {
            cid: {
                "cmd": s.options["query_cmd"],
                "units": s.options["units"]
            }
            for cid, s in self._channel_settings.items()
        }

    def _validate_group_consistency(self, settings: Dict[str, ReadSettings]) -> None:
        """
        Ensure channels in Group A (1-4) and Group B (5-8) share the same sensor type.
        """
        for group_name, pins in _INPUT_GROUPS.items():
            group_types: Set[str] = set()
            active_pins_in_group = []

            for pin in pins:
                if pin in settings:
                    group_types.add(settings[pin].options["sensor_type"])
                    active_pins_in_group.append(pin)

            if len(group_types) > 1:
                # E.g. found {"2.5V Diode", "500 Ohm Plat"} in same group
                raise ValueError(
                    f"Hardware Constraint: All active channels in Group {group_name} {active_pins_in_group} "
                    f"must use the same 'sensor_type'. Found conflicts: {group_types}"
                )

    def start_acquisition(self) -> None:
        """
        Configures the hardware:
        1. Sets Input Type for Group A and B.
        2. Enables requested channels, disables others to maximize speed.
        """
        if not self._channel_settings:
            raise RuntimeError("No channels configured")

        # 1. Determine config for Group A and Group B
        # We only need to check one channel per group because validation passed.
        group_configs: Dict[str, Optional[int]] = {}
        for group_name, pins in _INPUT_GROUPS.items():
            sensor_code = None
            for pin in pins:
                if pin in self._channel_settings:
                    sensor_code = self._channel_settings[pin].options["sensor_code"]
                    break
            group_configs[group_name] = sensor_code

        # 2. Apply INTYPE configuration
        for group_name, sensor_code in group_configs.items():
            if sensor_code is not None:
                # INTYPE <group>, <type>  (e.g., INTYPE A, 0)
                self._write(f"INTYPE {group_name}, {sensor_code}")

        # 3. Enable/Disable Channels (INPUT <input>, <off/on>)
        # To maximize update rate (up to 16Hz total), turn off unused channels.
        for i in range(1, 9):
            ch_id = str(i)
            if ch_id in self._channel_settings:
                self._write(f"INPUT {ch_id}, 1")
            else:
                self._write(f"INPUT {ch_id}, 0")

        # Allow current source settling time
        time.sleep(0.5)
        logger.info("%s Acquisition started. Active channels: %s",
                    self._log_prefix, list(self._channel_settings.keys()))

    def read(self) -> Dict[str, SampleChunk]:
        """
        Polls configured channels.
        Note: Model 218 supports 'KRDG? 0' to read all, but output formatting depends on which
        channels are enabled. For reliability and mixed-unit support (some K, some V),
        we poll individually.
        """
        results = {}
        t_now = time.time()

        # Group by command to potentially optimize later,
        # though strictly sequential is safer for legacy serial devices.
        for ch_id, meta in self._read_map.items():
            cmd_base = meta["cmd"]
            try:
                # e.g., KRDG? 1
                resp = self._query(f"{cmd_base} {ch_id}")

                # Check for common error indicated by +999 or similar OOR values
                val = float(resp.strip())

                results[ch_id] = SampleChunk(
                    signal_id="",  # Will be populated by engine or wrapper
                    t0=t_now,
                    dt=None,
                    values=np.array([val], dtype=float),
                    mode=ReadMode.SINGLE,
                    meta={"units": meta["units"]},
                    rtt_ms=self._latest_rtt_ms()
                )
            except Exception as e:
                logger.warning("%s Read failed for Ch %s: %s", self._log_prefix, ch_id, e)

        return results

    def stop_acquisition(self) -> None:
        # No specific stop logic required for polled mode on this device.
        pass

    def _write(self, cmd: str) -> None:
        logger.debug("%s >> %s", self._log_prefix, cmd)
        self.session.write(cmd)

    def _query(self, cmd: str) -> str:
        logger.debug("%s ?? %s", self._log_prefix, cmd)
        resp = self.session.query(cmd)
        logger.debug("%s << %s", self._log_prefix, resp.strip())
        return resp

