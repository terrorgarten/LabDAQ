from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List

from src.core.contracts import ReadSettings, SampleChunk
from src.drivers.schema import DeviceGlobalConfigDefinition, DeviceSignalConfigDefinition

from .session.base import InstrumentSession


class BaseReadDevice(ABC):
    """Base class for read-only devices with channelized acquisition."""

    def __init__(self, device_id: str, session: InstrumentSession):
        self.id = device_id
        self.session = session
        self._configured_channels: Dict[str, ReadSettings] = {}

    # ---- Detection --------------------------------------------------------

    @classmethod
    @abstractmethod
    def detect(cls, session: InstrumentSession) -> bool:
        """Return True if this driver supports the hardware attached to session."""
        ...

    # ---- Configuration Definitions ----------------------------------------

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        """
        Return the definition of global configuration parameters for this driver/device.
        (e.g. IP address, slot configuration, global modes).
        """
        return DeviceGlobalConfigDefinition(parameters=[])

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        """
        Return the definition of signal/channel configuration parameters for this driver.
        Used by the UI to dynamically build the settings editor.
        """
        return DeviceSignalConfigDefinition(channels=[], parameters=[])

    @classmethod
    def validate_global_configuration(cls, settings: Dict[str, Any]) -> None:
        """
        Verify that the provided global settings are valid for this device.
        Should raise ValueError if invalid.
        """
        del settings
        return None

    @classmethod
    def validate_signal_configuration(
        cls, settings: ReadSettings, channel: str | None = None
    ) -> None:
        """
        Verify that the provided signal settings are valid for this device/driver.
        If channel is provided, also checks channel-specific constraints.
        Should raise ValueError or similar if invalid.

        Default implementation validates against the schema returned by get_signal_config_definition().
        """
        schema = cls.get_signal_config_definition()
        opts = settings.options

        # 1. Validate Channel
        if channel and channel not in schema.channels:
            raise ValueError(f"Invalid channel '{channel}'. Allowed: {schema.channels}")

        # 2. Validate Parameters
        for param in schema.parameters:
            if param.name not in opts:
                if param.default is not None:
                    continue  # Use default
                # Optional: could enforce required fields here if we mark them required
                continue

            val = opts[param.name]

            # Simple Type Coercion Check (Loose)
            # if param.type == "float": ...

            # Dependency & Options Logic
            allowed_values = []
            if param.dependency:
                dep_key = param.dependency
                dep_val = opts.get(dep_key)

                # If dependency value not provided, look up its default in schema
                if dep_val is None:
                    for p_dep in schema.parameters:
                        if p_dep.name == dep_key:
                            dep_val = p_dep.default
                            break

                # Resolve against options map
                if dep_val is not None and param.options_map and str(dep_val) in param.options_map:
                    allowed_values = [o.value for o in param.options_map[str(dep_val)]]
            elif param.options:
                allowed_values = [o.value for o in param.options]

            if allowed_values:
                # Robust check (handle "10" vs "10.0" if numeric)
                match = False
                for allowed in allowed_values:
                    if str(val) == str(allowed):
                        match = True
                        break
                    # Try float comparison if both look numeric
                    try:
                        if abs(float(val) - float(allowed)) < 1e-9:
                            match = True
                            break
                    except (ValueError, TypeError):
                        pass

                if not match and not param.allow_custom:
                    raise ValueError(
                        f"Invalid value '{val}' for parameter '{param.name}'. Allowed: {allowed_values}"
                    )

    # ---- Channels & configuration ----------------------------------------

    @abstractmethod
    def list_channels(self) -> List[str]:
        """Return the list of channel identifiers supported by this device."""
        ...

    def configure_device(self, settings: Dict[str, Any]) -> None:
        """
        Configure global device settings (e.g. sensor types, connection params).
        Default implementation stores them in self.device_settings.
        Drivers should override this if they need to apply settings immediately or validate them against hardware state.
        """
        self.device_settings = settings
        # Optional: Validate here using the schema?
        # self.validate_global_configuration(settings)

    @abstractmethod
    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        """Validate, normalize, and store per-channel acquisition settings."""
        ...

    # ---- Acquisition lifecycle -------------------------------------------

    @abstractmethod
    def start_acquisition(self) -> None:
        """Configure the hardware for acquisition using stored channel settings."""
        ...

    @abstractmethod
    def read(self) -> Dict[str, SampleChunk]:
        """Return the latest samples per configured channel."""
        ...

    @abstractmethod
    def stop_acquisition(self) -> None:
        """Disarm the device after acquisition (e.g. ABOR, clear buffers)."""
        ...

    @classmethod
    def supports_web_ui(cls) -> bool:
        """
        Return True if this device offers a web UI when connected via TCP/IP.
        When True, the UI will display an "Open Web UI" button in the Devices tab
        that opens http://<device_ip> in the browser.

        Default implementation returns False. Override in subclasses to enable web UI support.
        """
        return False

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        """
        Legacy capability reporting.
        Deprecated: Use get_signal_config_definition() instead.
        """
        return {"channels": [], "nplc": [], "modes": {}, "ranges": {}}

    # Deprecated alias for backward compatibility during refactor
    @classmethod
    def get_configuration_definition(cls) -> DeviceSignalConfigDefinition:
        return cls.get_signal_config_definition()

    # Deprecated alias for backward compatibility during refactor
    def validate_configuration(self, settings: ReadSettings, channel: str | None = None) -> None:
        self.validate_signal_configuration(settings, channel)

    def shutdown(self) -> None:
        """Stop acquisition and close the session."""
        try:
            self.stop_acquisition()
        finally:
            self.session.close()

    def _latest_rtt_ms(self) -> float | None:
        return getattr(self.session, "last_rtt_ms", None)
