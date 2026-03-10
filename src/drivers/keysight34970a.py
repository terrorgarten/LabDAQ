"""
Keysight 34970A/34972A Data Acquisition/Switch Unit Driver

Supported Plug-in Modules (for automated scanning):
- 34901A: 20-channel multiplexer (ch 01-20) + 2 current inputs (ch 21-22) = 22 total
          4-wire: channels n paired with n+10 (1-10 paired with 11-20)
- 34902A: 16-channel high-speed multiplexer (ch 01-16)
          4-wire RTD: channels n paired with n+8 (1-8 paired with 9-16)
- 34907A: Multifunction module - 2 digital ports (ch 01-02) + 1 totalizer (ch 03) = 3 total
- 34908A: 40-channel single-ended multiplexer (ch 01-40), no 4-wire

NOT Scannable (rejected with clear error):
- 34903A: 20-channel actuator
- 34904A: 4x8 two-wire matrix switch
- 34905A/34906A: Dual 4-channel RF multiplexer

Channel Addressing:
- Format: scc where s=slot (1,2,3) and cc=channel (01-40)
- Examples: 101=slot1/ch1, 222=slot2/ch22, 340=slot3/ch40

SCPI Command Reference (per Keysight 34970A/34972A User's Guide):
- CONFigure:<function> [<range>[,<resolution>]],(@<ch_list>)
- SENSe:<function>:NPLC <value>,(@<ch_list>)  -- NPLC under SENSe subsystem
- SENSe:ZERO:AUTO {ON|OFF|ONCE}  -- Global autozero (not per-channel)
- ROUTe:CHANnel:DELay <seconds>,(@<ch_list>)
- ROUTe:CHANnel:DELay:AUTO {ON|OFF},(@<ch_list>)
- ROUTe:CHANnel:FWIRe {ON|OFF},(@<ch_list>)  -- 4-wire routing
- ROUTe:SCAN (@<ch_list>)  -- Define scan list
- TRIGger:SOURce {TIMer|BUS|IMMediate|EXTernal}
- TRIGger:TIMer <interval>
- TRIGger:COUNt {<n>|INFinity}
- INITiate  -- Start scan
- ABORt  -- Stop scan
- DATA:POINts?  -- Query available readings
- DATA:REMove? <count>  -- Remove and return readings

Reading Format (with CHAN and TIME REL enabled):
  <reading>,<channel>,<relative_time>[,<alarm>]
  Order: value, channel, time, alarm (per manual examples)
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np

from src.core.models import ReadMode, ReadSettings, SampleChunk
from src.drivers.schema import (
    DeviceGlobalConfigDefinition,
    DeviceSignalConfigDefinition,
    DriverParameter,
    ParameterOption,
)

from .base import BaseReadDevice
from .registry import register_driver
from .session.base import InstrumentSession

logger = logging.getLogger(__name__)


# =============================================================================
# CARD DEFINITIONS - Correct channel counts per Keysight manual
# =============================================================================


@dataclass
class CardCapabilities:
    """Capabilities for a plug-in module."""

    model: str
    channel_count: int  # Total channels including special ones
    scannable: bool
    supported_functions: Set[str]
    current_channels: Set[int]  # Relative channel numbers supporting current
    four_wire_pairs: Dict[int, int]  # low -> high channel pairing
    max_scan_rate_hz: float
    is_digital: bool = False


# Per Keysight 34970A/34972A User's Guide
_CARD_DEFINITIONS: Dict[str, CardCapabilities] = {
    # 34901A: 20-Channel Multiplexer + 2 current inputs
    "34901A": CardCapabilities(
        model="34901A",
        channel_count=22,  # Channels 01-22 (20 mux + 2 current on 21,22)
        scannable=True,
        supported_functions={
            "VOLT:DC",
            "VOLT:AC",
            "RES",
            "FRES",
            "FREQ",
            "PER",
            "TEMP",
            "CURR:DC",
            "CURR:AC",
        },
        current_channels={21, 22},  # Only ch 21-22 support current
        four_wire_pairs={i: i + 10 for i in range(1, 11)},  # 1->11, 2->12, ..., 10->20
        max_scan_rate_hz=60.0,
    ),
    # 34902A: 16-Channel High-Speed Multiplexer
    "34902A": CardCapabilities(
        model="34902A",
        channel_count=16,  # Channels 01-16
        scannable=True,
        supported_functions={"VOLT:DC", "VOLT:AC", "RES", "FREQ", "PER", "TEMP"},
        current_channels=set(),  # No current capability
        four_wire_pairs={i: i + 8 for i in range(1, 9)},  # 1->9, 2->10, ..., 8->16 for 4-wire RTD
        max_scan_rate_hz=250.0,
    ),
    # 34907A: Multifunction Module (DIO + Totalizer)
    "34907A": CardCapabilities(
        model="34907A",
        channel_count=3,  # Ch 01-02 = DIO ports, Ch 03 = totalizer
        scannable=True,
        supported_functions={"DIG", "TOT"},  # Digital byte read, totalizer
        current_channels=set(),
        four_wire_pairs={},
        max_scan_rate_hz=1000.0,
        is_digital=True,
    ),
    # 34908A: 40-Channel Single-Ended Multiplexer
    "34908A": CardCapabilities(
        model="34908A",
        channel_count=40,  # Channels 01-40
        scannable=True,
        supported_functions={"VOLT:DC", "VOLT:AC", "RES", "FREQ", "PER", "TEMP"},
        current_channels=set(),
        four_wire_pairs={},  # No 4-wire capability
        max_scan_rate_hz=60.0,
    ),
    # Non-scannable modules
    "34903A": CardCapabilities(
        model="34903A",
        channel_count=20,
        scannable=False,
        supported_functions=set(),
        current_channels=set(),
        four_wire_pairs={},
        max_scan_rate_hz=0,
    ),
    "34904A": CardCapabilities(
        model="34904A",
        channel_count=32,
        scannable=False,
        supported_functions=set(),
        current_channels=set(),
        four_wire_pairs={},
        max_scan_rate_hz=0,
    ),
    "34905A": CardCapabilities(
        model="34905A",
        channel_count=4,
        scannable=False,
        supported_functions=set(),
        current_channels=set(),
        four_wire_pairs={},
        max_scan_rate_hz=0,
    ),
    "34906A": CardCapabilities(
        model="34906A",
        channel_count=4,
        scannable=False,
        supported_functions=set(),
        current_channels=set(),
        four_wire_pairs={},
        max_scan_rate_hz=0,
    ),
}

# Slot base addresses
_SLOT_BASES = [100, 200, 300]

# Friendly mode names to SCPI functions
_MEASUREMENT_MODES: Dict[str, str] = {
    "DCV": "VOLT:DC",
    "ACV": "VOLT:AC",
    "DCI": "CURR:DC",
    "ACI": "CURR:AC",
    "2WRES": "RES",
    "4WRES": "FRES",
    "FREQ": "FREQ",
    "PER": "PER",
    "TEMP": "TEMP",
}

_SCPI_TO_FRIENDLY: Dict[str, str] = {v: k for k, v in _MEASUREMENT_MODES.items()}

# Ranges per mode (per Keysight specs)
_RANGES_BY_FUNCTION: Dict[str, List[str]] = {
    "DCV": ["AUTO", "0.1", "1", "10", "100", "300"],
    "ACV": ["AUTO", "0.1", "1", "10", "100", "300"],
    "DCI": ["AUTO", "0.01", "0.1", "1"],  # 34901A only
    "ACI": ["AUTO", "1"],  # 34901A only
    "2WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000", "100000000"],
    "4WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000", "100000000"],
    "FREQ": ["AUTO"],
    "PER": ["AUTO"],
    "TEMP": ["AUTO"],
}

# NPLC options (integration time in power line cycles)
_NPLC_OPTIONS = [0.02, 0.2, 1, 2, 10, 20, 100, 200]

# Thermocouple types
_TC_TYPES = ["B", "E", "J", "K", "N", "R", "S", "T"]

# RTD types (alpha coefficients)
_RTD_TYPES = ["85", "91"]  # 0.00385 and 0.00391


# =============================================================================
# DATA CLASSES
# =============================================================================


@dataclass
class ChannelConfig:
    """Per-channel measurement configuration."""

    channel: str
    slot: int
    relative_ch: int
    scpi_function: str
    friendly_mode: str
    range_value: str
    nplc: float
    delay_auto: bool
    delay_seconds: Optional[float]
    four_wire: bool
    # Temperature-specific
    temp_type: Optional[str]  # TC, RTD, FRTD, THER
    tc_type: Optional[str]
    rtd_alpha: Optional[str]
    thermistor_ohms: Optional[str]


# =============================================================================
# MAIN DRIVER CLASS
# =============================================================================


@register_driver("keysight34970a")
@register_driver("keysight34972a")
@register_driver("agilent34970a")
@register_driver("agilent34972a")
class Keysight34970ADriver(BaseReadDevice):
    """
    Driver for Keysight/Agilent 34970A and 34972A Data Acquisition Units.

    Supports dynamic slot/card discovery with proper channel enumeration
    for all scannable module types.
    """

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._log_prefix = f"[{self.id}]"

        # Discovered topology
        self._slots: Dict[int, Optional[CardCapabilities]] = {}
        self._valid_channels: List[str] = []
        self._channel_to_slot: Dict[str, int] = {}
        self._channel_to_card: Dict[str, CardCapabilities] = {}
        self._topology_discovered = False

        # Configuration
        self._channel_configs: Dict[str, ChannelConfig] = {}
        self._scan_channels: List[str] = []
        self._mode: Optional[ReadMode] = None
        self._sample_rate: float = 1.0
        self._batch_size: int = 1

        # Scan state
        self._scan_running: bool = False
        self._scan_start_wall: Optional[float] = None

        # Global settings
        self._power_line_freq: float = 60.0

    # =========================================================================
    # DETECTION
    # =========================================================================

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        """Detect 34970A or 34972A."""
        try:
            session.write("*CLS")
            time.sleep(0.05)
            idn = session.query("*IDN?").upper()
            is_keysight = any(b in idn for b in ["KEYSIGHT", "AGILENT", "HEWLETT"])
            is_model = "34970" in idn or "34972" in idn
            return is_keysight and is_model
        except Exception:
            return False

    @classmethod
    def supports_web_ui(cls) -> bool:
        """34972A has LAN option."""
        return True

    # =========================================================================
    # CAPABILITIES FOR UI
    # =========================================================================

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        """
        Return capabilities for UI population.

        Channels are statically listed for all possible slots/cards since
        we can't query the instrument at class method time. The actual
        channel validation happens during configure_channels().
        """
        # Generate all possible channels for 3 slots with max 42 channels each
        # This covers: 34908A (40ch) + 34901A current (22ch)
        all_channels = []
        for slot_base in _SLOT_BASES:
            for ch in range(1, 43):  # 01-42 covers all possibilities
                all_channels.append(str(slot_base + ch))

        return {
            "channels": all_channels,
            "nplc": _NPLC_OPTIONS,
            "modes": _MEASUREMENT_MODES,
            "ranges": _RANGES_BY_FUNCTION,
            "defaults": {
                "nplc": 1,
                "mode": "DCV",
            },
        }

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        """Global device settings."""
        return DeviceGlobalConfigDefinition(
            parameters=[
                DriverParameter(
                    name="power_line_freq",
                    label="Power Line Frequency",
                    type="select",
                    default="60",
                    options=[
                        ParameterOption(label="50 Hz", value="50"),
                        ParameterOption(label="60 Hz", value="60"),
                    ],
                ),
            ]
        )

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        """Signal/channel configuration for UI."""
        # Generate channel list for all slots
        channels = []
        for slot_base in _SLOT_BASES:
            for ch in range(1, 43):
                channels.append(str(slot_base + ch))

        mode_options = [ParameterOption(label=n, value=n) for n in _MEASUREMENT_MODES.keys()]

        range_options_map = {
            mode: [ParameterOption(label=r, value=r) for r in ranges]
            for mode, ranges in _RANGES_BY_FUNCTION.items()
        }

        return DeviceSignalConfigDefinition(
            channels=channels,
            parameters=[
                DriverParameter(
                    name="mode",
                    label="Mode",
                    type="select",
                    default="DCV",
                    options=mode_options,
                ),
                DriverParameter(
                    name="range",
                    label="Range",
                    type="select",
                    default="AUTO",
                    dependency="mode",
                    options_map=range_options_map,
                ),
                DriverParameter(
                    name="nplc",
                    label="NPLC",
                    type="select",
                    default=1,
                    options=[ParameterOption(label=str(n), value=n) for n in _NPLC_OPTIONS],
                    allow_custom=True,
                ),
                DriverParameter(
                    name="delay_auto",
                    label="Auto Channel Delay",
                    type="bool",
                    default=True,
                ),
                DriverParameter(
                    name="delay",
                    label="Channel Delay (s)",
                    type="float",
                    default=0.0,
                    min=0.0,
                    max=60.0,
                    visible_if={"delay_auto": False},
                ),
                DriverParameter(
                    name="temp_type",
                    label="Temp Sensor",
                    type="select",
                    default="TC",
                    options=[
                        ParameterOption(label="Thermocouple", value="TC"),
                        ParameterOption(label="RTD 2-wire", value="RTD"),
                        ParameterOption(label="RTD 4-wire", value="FRTD"),
                        ParameterOption(label="Thermistor", value="THER"),
                    ],
                    visible_if={"mode": "TEMP"},
                ),
                DriverParameter(
                    name="tc_type",
                    label="TC Type",
                    type="select",
                    default="K",
                    options=[ParameterOption(label=t, value=t) for t in _TC_TYPES],
                    visible_if={"mode": "TEMP"},
                ),
            ],
        )

    # =========================================================================
    # TOPOLOGY DISCOVERY
    # =========================================================================

    def _discover_topology(self) -> None:
        """Query instrument for installed cards and build channel map."""
        if self._topology_discovered:
            return

        self._slots.clear()
        self._valid_channels.clear()
        self._channel_to_slot.clear()
        self._channel_to_card.clear()

        for slot_base in _SLOT_BASES:
            slot_num = slot_base // 100  # 1, 2, or 3
            try:
                resp = self._query(f"SYST:CTYP? {slot_base}")
                card_type = self._parse_card_type(resp)

                if card_type and card_type in _CARD_DEFINITIONS:
                    card = _CARD_DEFINITIONS[card_type]
                    self._slots[slot_base] = card

                    if not card.scannable:
                        logger.warning(
                            "%s Slot %d: %s (NOT SCANNABLE - channels not available)",
                            self._log_prefix,
                            slot_num,
                            card_type,
                        )
                        continue

                    # Enumerate channels for this card
                    for rel_ch in range(1, card.channel_count + 1):
                        ch_str = str(slot_base + rel_ch)
                        self._valid_channels.append(ch_str)
                        self._channel_to_slot[ch_str] = slot_base
                        self._channel_to_card[ch_str] = card

                    logger.info(
                        "%s Slot %d: %s (%d channels: %d-%d)",
                        self._log_prefix,
                        slot_num,
                        card_type,
                        card.channel_count,
                        slot_base + 1,
                        slot_base + card.channel_count,
                    )
                else:
                    self._slots[slot_base] = None
                    logger.debug("%s Slot %d: Empty", self._log_prefix, slot_num)

            except Exception as e:
                logger.warning("%s Error querying slot %d: %s", self._log_prefix, slot_num, e)
                self._slots[slot_base] = None

        self._topology_discovered = True

        if not self._valid_channels:
            logger.warning("%s No scannable modules found", self._log_prefix)

    def _parse_card_type(self, response: str) -> Optional[str]:
        """Extract card model from SYST:CTYP? response."""
        resp = response.strip().upper()
        if not resp or resp == "0" or "NO MODULE" in resp:
            return None
        for model in _CARD_DEFINITIONS:
            if model.upper() in resp:
                return model
        return None

    # =========================================================================
    # CHANNEL OPERATIONS
    # =========================================================================

    def list_channels(self) -> List[str]:
        """Return available channels from discovered topology."""
        if not self._topology_discovered:
            try:
                self._discover_topology()
            except Exception as e:
                logger.error("%s Discovery failed: %s", self._log_prefix, e)
                return []
        return list(self._valid_channels)

    def _parse_channel_spec(self, spec: str) -> List[str]:
        """
        Parse channel specification. SCPI ranges are INCLUSIVE.

        Examples: "101", "101:105", "101,103,201:203"
        """
        channels: Set[str] = set()
        spec = re.sub(r"[@()]", "", spec.replace(" ", ""))

        for part in spec.split(","):
            if not part:
                continue
            if ":" in part:
                # Range - INCLUSIVE on both ends per SCPI
                start, end = part.split(":", 1)
                for ch in range(int(start), int(end) + 1):
                    channels.add(str(ch))
            else:
                channels.add(part)

        return sorted(channels, key=int)

    def _format_channel_list(self, channels: List[str]) -> str:
        """Format channels as SCPI channel list, compressing ranges."""
        if not channels:
            return "(@)"

        sorted_ch = sorted(int(c) for c in channels)
        parts: List[str] = []
        start = end = sorted_ch[0]

        for ch in sorted_ch[1:]:
            if ch == end + 1:
                end = ch
            else:
                parts.append(f"{start}:{end}" if start != end else str(start))
                start = end = ch

        parts.append(f"{start}:{end}" if start != end else str(start))
        return f"(@{','.join(parts)})"

    def _validate_channel(self, channel: str) -> Tuple[int, int, CardCapabilities]:
        """
        Validate channel against discovered topology.
        Returns: (slot_base, relative_channel, card_capabilities)
        """
        if channel not in self._channel_to_slot:
            raise ValueError(
                f"Channel {channel} not available. "
                f"Valid channels: {self._valid_channels[:10]}{'...' if len(self._valid_channels) > 10 else ''}"
            )

        slot = self._channel_to_slot[channel]
        card = self._channel_to_card[channel]
        rel_ch = int(channel) - slot

        return slot, rel_ch, card

    # =========================================================================
    # CONFIGURATION
    # =========================================================================

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        """
        Configure channels for acquisition.

        Note: In this framework, keys are signal_ids, and channel is in settings.
        We need to handle this properly.
        """
        if not channel_settings:
            return

        # Ensure topology is discovered
        if not self._topology_discovered:
            self._discover_topology()

        # Determine mode and rate from first channel
        first_settings = next(iter(channel_settings.values()))
        global_mode = self._resolve_read_mode(first_settings.mode)
        global_rate = first_settings.rate_hz
        global_batch = first_settings.batch_size if global_mode == ReadMode.BUFFERED else 1

        used_channels: Set[int] = set()
        configs: Dict[str, ChannelConfig] = {}

        for signal_key, settings in channel_settings.items():
            # The key might be signal_id or channel - check options for channel
            channel = settings.options.get("channel", signal_key)

            # Parse channel spec (might be range)
            for ch in self._parse_channel_spec(str(channel)):
                slot, rel_ch, card = self._validate_channel(ch)

                # Check mode consistency
                if self._resolve_read_mode(settings.mode) != global_mode:
                    raise ValueError("All channels must use same mode (single/buffered)")

                # Build config
                config = self._build_channel_config(ch, slot, rel_ch, card, settings)

                # Validate function for channel
                self._validate_function(ch, config, card, rel_ch)

                # Check duplicates
                ch_int = int(ch)
                if ch_int in used_channels:
                    raise ValueError(f"Channel {ch} configured multiple times")
                used_channels.add(ch_int)

                # 4-wire pairing check
                if config.four_wire and rel_ch in card.four_wire_pairs:
                    paired_rel = card.four_wire_pairs[rel_ch]
                    paired_ch = slot + paired_rel
                    if paired_ch in used_channels:
                        raise ValueError(
                            f"4-wire channel {ch} conflicts with paired channel {paired_ch}"
                        )
                    used_channels.add(paired_ch)

                configs[ch] = config

        self._channel_configs = configs
        self._mode = global_mode
        self._sample_rate = global_rate
        self._batch_size = max(1, global_batch)
        self._scan_channels = sorted(configs.keys(), key=int)

        logger.info(
            "%s Configured %d channels: %s",
            self._log_prefix,
            len(self._scan_channels),
            self._format_channel_list(self._scan_channels),
        )

    def _build_channel_config(
        self, channel: str, slot: int, rel_ch: int, card: CardCapabilities, settings: ReadSettings
    ) -> ChannelConfig:
        """Build normalized channel configuration."""
        opts = dict(settings.options)

        # Resolve measurement mode
        mode_input = opts.get("mode", "DCV")
        friendly_mode, scpi_func = self._resolve_function(mode_input)

        # Range
        range_val = str(opts.get("range", "AUTO")).upper()
        allowed = _RANGES_BY_FUNCTION.get(friendly_mode, ["AUTO"])
        if range_val not in allowed:
            range_val = "AUTO"

        # NPLC
        try:
            nplc = float(opts.get("nplc", 1))
        except (ValueError, TypeError):
            nplc = 1.0

        # Delay
        delay_auto = bool(opts.get("delay_auto", True))
        delay_secs = None
        if not delay_auto:
            try:
                delay_secs = float(opts.get("delay", 0))
            except (ValueError, TypeError):
                delay_secs = 0

        # 4-wire determination
        four_wire = scpi_func == "FRES"
        temp_type = opts.get("temp_type", "TC")
        if scpi_func == "TEMP" and temp_type == "FRTD":
            four_wire = True

        # Temperature specifics
        tc_type = rtd_alpha = thermistor_ohms = None
        if scpi_func == "TEMP":
            if temp_type == "TC":
                tc_type = opts.get("tc_type", "K")
            elif temp_type in ("RTD", "FRTD"):
                rtd_alpha = opts.get("rtd_alpha", "85")
            elif temp_type == "THER":
                thermistor_ohms = opts.get("thermistor_ohms", "10000")
        else:
            temp_type = None

        return ChannelConfig(
            channel=channel,
            slot=slot,
            relative_ch=rel_ch,
            scpi_function=scpi_func,
            friendly_mode=friendly_mode,
            range_value=range_val,
            nplc=nplc,
            delay_auto=delay_auto,
            delay_seconds=delay_secs,
            four_wire=four_wire,
            temp_type=temp_type,
            tc_type=tc_type,
            rtd_alpha=rtd_alpha,
            thermistor_ohms=thermistor_ohms,
        )

    def _resolve_read_mode(self, mode: ReadMode | str) -> ReadMode:
        """Resolve to ReadMode enum."""
        if isinstance(mode, ReadMode):
            return mode
        return ReadMode.BUFFERED if "buf" in str(mode).lower() else ReadMode.SINGLE

    def _resolve_function(self, mode_input: Any) -> Tuple[str, str]:
        """Resolve to (friendly_name, scpi_function)."""
        s = str(mode_input).upper()
        if s in _MEASUREMENT_MODES:
            return s, _MEASUREMENT_MODES[s]
        if s in _SCPI_TO_FRIENDLY:
            return _SCPI_TO_FRIENDLY[s], s
        return "DCV", "VOLT:DC"

    def _validate_function(
        self, channel: str, config: ChannelConfig, card: CardCapabilities, rel_ch: int
    ) -> None:
        """Validate function is supported on this channel."""
        func = config.scpi_function

        # Digital module special handling
        if card.is_digital:
            if func not in ("DIG", "TOT"):
                raise ValueError(
                    f"Channel {channel} on {card.model} only supports digital/totalizer"
                )
            return

        # Current measurement - only on dedicated current channels
        if func in ("CURR:DC", "CURR:AC"):
            if rel_ch not in card.current_channels:
                current_chs = [str(config.slot + c) for c in card.current_channels]
                raise ValueError(
                    f"Channel {channel} doesn't support current. "
                    f"Use current channels: {current_chs}"
                )

        # 4-wire needs paired channel
        if config.four_wire:
            if rel_ch not in card.four_wire_pairs:
                raise ValueError(
                    f"Channel {channel} doesn't support 4-wire measurement on {card.model}"
                )

    # =========================================================================
    # ACQUISITION
    # =========================================================================

    def start_acquisition(self) -> None:
        """Configure instrument and start acquisition."""
        if not self._channel_configs:
            raise RuntimeError("No channels configured")

        self._reset_instrument()

        if self._mode == ReadMode.BUFFERED:
            self._start_scan()
        else:
            self._setup_single_mode()

    def _reset_instrument(self) -> None:
        """Reset to known state."""
        try:
            self._write("ABOR")
        except Exception:
            pass

        time.sleep(0.1)
        self._write("*CLS")
        self._write("*RST")
        time.sleep(0.5)
        self._drain_errors()

    def _setup_single_mode(self) -> None:
        """Configure for single/polled reads."""
        for channel, config in self._channel_configs.items():
            self._apply_channel_config(channel, config)
        self._scan_running = False

    def _start_scan(self) -> None:
        """Configure and start continuous scanning."""
        # 1. Configure each channel
        for channel, config in self._channel_configs.items():
            self._apply_channel_config(channel, config)

        # 2. Set global autozero OFF (per SCPI: SENSe:ZERO:AUTO is global)
        self._write("SENS:ZERO:AUTO OFF")

        # 3. Build scan list
        ch_list = self._format_channel_list(self._scan_channels)
        self._write(f"ROUT:SCAN {ch_list}")

        # 4. Configure reading format
        # Per manual, field order is: reading, channel, time, alarm
        self._write("FORM:READ:CHAN ON")
        self._write("FORM:READ:TIME ON")
        self._write("FORM:READ:TIME:TYPE REL")
        self._write("FORM:READ:ALAR OFF")

        # 5. Configure trigger
        interval = 1.0 / self._sample_rate
        self._write("TRIG:SOUR TIM")
        self._write(f"TRIG:TIM {interval:.6f}")
        self._write("TRIG:COUN INF")

        # 6. Start scan and record wall-clock time
        self._scan_start_wall = time.time()
        self._write("INIT")
        self._scan_running = True

        logger.info(
            "%s Scan started: %d channels @ %.2f Hz",
            self._log_prefix,
            len(self._scan_channels),
            self._sample_rate,
        )

    def _apply_channel_config(self, channel: str, config: ChannelConfig) -> None:
        """
        Apply SCPI configuration to channel.

        IMPORTANT: CONFigure must be sent first as it resets other settings!
        """
        ch_arg = f"(@{channel})"
        func = config.scpi_function

        # 1. CONFigure (function and range) - must be first!
        if func == "TEMP":
            self._configure_temperature(channel, config)
        elif func in ("FREQ", "PER"):
            self._write(f"CONF:{func} {ch_arg}")
        else:
            if config.range_value == "AUTO":
                self._write(f"CONF:{func} {ch_arg}")
            else:
                self._write(f"CONF:{func} {config.range_value},{ch_arg}")

        # 2. NPLC via SENSe subsystem (correct SCPI path)
        if func not in ("FREQ", "PER"):
            # Per manual: SENSe:VOLTage:DC:NPLC, SENSe:RESistance:NPLC, etc.
            if func == "VOLT:DC":
                self._write(f"SENS:VOLT:DC:NPLC {config.nplc},{ch_arg}")
            elif func == "VOLT:AC":
                self._write(f"SENS:VOLT:AC:NPLC {config.nplc},{ch_arg}")
            elif func == "CURR:DC":
                self._write(f"SENS:CURR:DC:NPLC {config.nplc},{ch_arg}")
            elif func == "CURR:AC":
                self._write(f"SENS:CURR:AC:NPLC {config.nplc},{ch_arg}")
            elif func == "RES":
                self._write(f"SENS:RES:NPLC {config.nplc},{ch_arg}")
            elif func == "FRES":
                self._write(f"SENS:FRES:NPLC {config.nplc},{ch_arg}")
            elif func == "TEMP":
                self._write(f"SENS:TEMP:NPLC {config.nplc},{ch_arg}")

        # 3. Channel delay (use full command name to avoid ambiguity)
        if config.delay_auto:
            self._write(f"ROUT:CHAN:DELAY:AUTO ON,{ch_arg}")
        else:
            self._write(f"ROUT:CHAN:DELAY:AUTO OFF,{ch_arg}")
            if config.delay_seconds is not None:
                self._write(f"ROUT:CHAN:DELAY {config.delay_seconds:.6f},{ch_arg}")

        # 4. 4-wire routing (explicit control per manual)
        if config.four_wire:
            self._write(f"ROUT:CHAN:FWIR ON,{ch_arg}")

    def _configure_temperature(self, channel: str, config: ChannelConfig) -> None:
        """Configure temperature measurement per SCPI manual."""
        ch_arg = f"(@{channel})"
        temp_type = config.temp_type or "TC"

        if temp_type == "TC":
            # CONFigure:TEMPerature TC,<type>,<ref_junction>,(@ch)
            tc = config.tc_type or "K"
            self._write(f"CONF:TEMP TC,{tc},INT,{ch_arg}")

        elif temp_type == "RTD":
            # 2-wire RTD: CONFigure:TEMPerature RTD,<type>,<R0>,(@ch)
            alpha = config.rtd_alpha or "85"
            self._write(f"CONF:TEMP RTD,{alpha},100,{ch_arg}")

        elif temp_type == "FRTD":
            # 4-wire RTD: CONFigure:TEMPerature FRTD,<type>,<R0>,(@ch)
            alpha = config.rtd_alpha or "85"
            self._write(f"CONF:TEMP FRTD,{alpha},100,{ch_arg}")

        elif temp_type == "THER":
            # Thermistor: CONFigure:TEMPerature THERmistor,<type>,(@ch)
            ohms = config.thermistor_ohms or "10000"
            self._write(f"CONF:TEMP THER,{ohms},{ch_arg}")

    # =========================================================================
    # DATA RETRIEVAL
    # =========================================================================

    def read(self) -> Dict[str, SampleChunk]:
        """Read available samples."""
        if self._mode == ReadMode.BUFFERED:
            return self._read_scan_memory()
        return self._read_single()

    def _read_single(self) -> Dict[str, SampleChunk]:
        """Read channels using MEAS command (atomic configure+trigger+read)."""
        results: Dict[str, SampleChunk] = {}
        t0 = time.time()

        for channel in self._scan_channels:
            config = self._channel_configs[channel]
            try:
                func = config.scpi_function
                ch_arg = f"(@{channel})"

                # MEAS:<func>? is atomic and doesn't interfere with scan state
                if func == "TEMP":
                    resp = self._query(f"MEAS:TEMP? {ch_arg}")
                elif config.range_value == "AUTO":
                    resp = self._query(f"MEAS:{func}? {ch_arg}")
                else:
                    resp = self._query(f"MEAS:{func}? {config.range_value},{ch_arg}")

                value = float(resp.strip().split(",")[0])

                results[channel] = SampleChunk(
                    signal_id="",  # Mapped by worker
                    t0=t0,
                    dt=None,
                    values=np.array([value], dtype=float),
                    mode=ReadMode.SINGLE,
                    meta={"channel": channel, "function": func},
                    rtt_ms=self._latest_rtt_ms(),
                )
            except Exception as e:
                logger.error("%s Read error ch %s: %s", self._log_prefix, channel, e)

        return results

    def _read_scan_memory(self) -> Dict[str, SampleChunk]:
        """Read from scan memory using DATA:REMove?"""
        if not self._scan_running:
            return {}

        try:
            points_resp = self._query("DATA:POIN?")
            available = int(float(points_resp))
        except Exception as e:
            logger.warning("%s Points query failed: %s", self._log_prefix, e)
            return {}

        if available == 0:
            return {}

        # Calculate complete scans (3 fields per reading: value, channel, time)
        fields_per_reading = 3
        readings_available = available // fields_per_reading
        complete_scans = readings_available // len(self._scan_channels)

        if complete_scans == 0:
            return {}

        # Limit batch
        scans_to_read = min(complete_scans, self._batch_size)
        readings_to_fetch = scans_to_read * len(self._scan_channels)
        points_to_fetch = readings_to_fetch * fields_per_reading

        try:
            resp = self._query(f"DATA:REM? {points_to_fetch}")
            return self._parse_scan_data(resp)
        except Exception as e:
            logger.error("%s Data fetch failed: %s", self._log_prefix, e)
            return {}

    def _parse_scan_data(self, resp: str) -> Dict[str, SampleChunk]:
        """
        Parse DATA:REMove? response.

        Format (with CHAN ON, TIME REL ON): <value>,<channel>,<rel_time>,...
        Order per manual: reading, channel, time
        """
        if not resp or not resp.strip():
            return {}

        parts = resp.strip().split(",")
        fields_per_reading = 3  # value, channel, time

        by_channel: Dict[str, List[Tuple[float, float]]] = {ch: [] for ch in self._scan_channels}

        idx = 0
        while idx + fields_per_reading <= len(parts):
            try:
                value = float(parts[idx])
                channel = str(int(float(parts[idx + 1])))
                rel_time = float(parts[idx + 2])

                if channel in by_channel:
                    by_channel[channel].append((value, rel_time))

                idx += fields_per_reading
            except (ValueError, IndexError) as e:
                logger.warning("%s Parse error at %d: %s", self._log_prefix, idx, e)
                break

        # Build SampleChunks
        results: Dict[str, SampleChunk] = {}
        dt = 1.0 / self._sample_rate

        for channel, readings in by_channel.items():
            if not readings:
                continue

            values = np.array([r[0] for r in readings], dtype=float)

            # Compute t0 using scan start wall time + first relative time
            if self._scan_start_wall is not None and readings:
                t0 = self._scan_start_wall + readings[0][1]
            else:
                t0 = time.time() - len(values) * dt

            config = self._channel_configs.get(channel)

            results[channel] = SampleChunk(
                signal_id="",
                t0=t0,
                dt=dt,
                values=values,
                mode=ReadMode.BUFFERED,
                meta={
                    "channel": channel,
                    "function": config.scpi_function if config else None,
                    "nplc": config.nplc if config else None,
                    "batch_size": len(values),
                },
                rtt_ms=self._latest_rtt_ms(),
            )

        return results

    # =========================================================================
    # STOP & CLEANUP
    # =========================================================================

    def stop_acquisition(self) -> None:
        """Stop acquisition."""
        try:
            self._write("ABOR")
        except Exception as e:
            logger.warning("%s ABOR failed: %s", self._log_prefix, e)

        self._scan_running = False
        self._scan_start_wall = None

    def shutdown(self) -> None:
        """Shutdown driver."""
        try:
            self.stop_acquisition()
        except Exception:
            pass
        super().shutdown()

    # =========================================================================
    # SCPI HELPERS
    # =========================================================================

    def _write(self, cmd: str) -> None:
        """Write SCPI command."""
        logger.debug("%s >> %s", self._log_prefix, cmd)
        self.session.write(cmd)
        time.sleep(0.01)

    def _query(self, cmd: str) -> str:
        """Query SCPI command."""
        logger.debug("%s ?? %s", self._log_prefix, cmd)
        resp = self.session.query(cmd)
        logger.debug("%s << %s", self._log_prefix, resp[:80] if len(resp) > 80 else resp)
        return resp

    def _drain_errors(self) -> None:
        """Clear error queue."""
        for _ in range(50):
            try:
                resp = self.session.query("SYST:ERR?")
                if "+0," in resp or "No error" in resp.lower():
                    break
            except Exception:
                break
