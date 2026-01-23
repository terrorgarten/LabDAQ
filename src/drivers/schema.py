from __future__ import annotations
from typing import List, Dict, Any, Optional, Literal
from pydantic import BaseModel, Field

class ParameterOption(BaseModel):
    """Represents a single option in a selection list."""
    label: str
    value: Any

class DriverParameter(BaseModel):
    """
    Defines a configurable parameter for the driver.

    This model is used by both global device configuration and per-signal configuration.
    The UI dynamically generates form widgets based on this definition.

    Attributes:
        name: Internal key used in options dict (e.g. "mode", "nplc")
        label: Human-readable label shown in UI
        type: Widget type - select (dropdown), float/int (spinbox), bool (checkbox), text (input)
        default: Default value if not specified
        description: Tooltip/help text for the parameter

        # For 'select' type:
        options: List of available choices when no dependency
        allow_custom: If True, user can enter custom values not in the list

        # For numeric types (float/int):
        min: Minimum allowed value
        max: Maximum allowed value
        step: Increment step for spinbox
        unit: Display unit suffix (e.g. "Hz", "V")

        # Dependency Logic:
        dependency: Name of another parameter this depends on
        options_map: Dict mapping parent parameter values to available options
                     e.g. {"DCV": [option1, option2], "ACV": [option3, option4]}

        # Visibility dependency:
        visible_if: Conditions for when this parameter should be visible
                    e.g. {"mode": "DCV"} - visible only when mode is DCV
                    e.g. {"mode": ["DCV", "ACV"]} - visible when mode is DCV or ACV
                    e.g. {"add_noise": True} - visible when add_noise is True
    """
    name: str
    label: str
    type: Literal["select", "float", "int", "bool", "text"]
    default: Any = None
    description: Optional[str] = None
    
    # For 'select' types
    options: List[ParameterOption] = Field(default_factory=list)
    allow_custom: bool = False
    
    # For numeric types
    min: Optional[float] = None
    max: Optional[float] = None
    step: Optional[float] = None
    unit: Optional[str] = None
    
    # Dependency Logic:
    # If 'dependency' is set, 'options' are ignored and 'options_map' is consulted.
    dependency: Optional[str] = None
    options_map: Optional[Dict[str, List[ParameterOption]]] = None
    
    # Visibility dependency (simple boolean logic)
    # e.g. visible_if={"mode": "DCV"} or visible_if={"mode": ["DCV", "ACV"]}
    # e.g. visible_if={"add_noise": True}
    visible_if: Optional[Dict[str, Any]] = None

    def get_available_options(self, parent_value: Any = None) -> List[ParameterOption]:
        """
        Get the available options for this parameter.

        If this parameter has a dependency, looks up options from options_map.
        Otherwise returns the static options list.
        """
        if self.dependency and self.options_map:
            key = str(parent_value) if parent_value is not None else None
            if key and key in self.options_map:
                return self.options_map[key]
            # Fallback: return empty or first available
            return []
        return self.options

    def check_visibility(self, current_values: Dict[str, Any]) -> bool:
        """
        Check if this parameter should be visible given current form values.

        Args:
            current_values: Dict of current parameter values in the form

        Returns:
            True if parameter should be visible, False otherwise
        """
        if not self.visible_if:
            return True

        for dep_key, dep_expected in self.visible_if.items():
            current_val = current_values.get(dep_key)

            # Handle list of allowed values
            if isinstance(dep_expected, list):
                if current_val not in dep_expected:
                    return False
            else:
                # Single value comparison
                if current_val != dep_expected:
                    return False
        return True


class DeviceGlobalConfigDefinition(BaseModel):
    """
    Configuration definition for the device itself (e.g. connection settings, global modes).
    The UI uses this to build the device setup form (DeviceConfigDialog).

    These settings are stored in DeviceConfig.options and apply to the entire device,
    not individual channels/signals.

    Example uses:
        - LakeShore 218: Sensor type groups (A and B)
        - DAQ6510: Power line frequency setting
        - Demo driver: Simulation quality mode
    """
    parameters: List[DriverParameter] = Field(default_factory=list)


class DeviceSignalConfigDefinition(BaseModel):
    """
    Configuration definition for signal/channel settings.
    The UI uses this to build the signal configuration form (SignalConfigDialog).

    These settings are stored in SignalConfig.read.options and apply per-channel.

    Attributes:
        channels: List of valid channel identifiers for this device
                  Empty list means channels are dynamic or device-determined
        parameters: List of configurable parameters for each signal

    Example parameters:
        - DMM: mode (DCV/ACV/etc), range, nplc
        - LakeShore: readout type (temperature_K, sensor_units)
        - Demo: waveform, frequency, amplitude, noise settings
    """
    channels: List[str] = Field(default_factory=list)
    parameters: List[DriverParameter] = Field(default_factory=list)

    def get_parameter(self, name: str) -> Optional[DriverParameter]:
        """Get a parameter definition by name."""
        for param in self.parameters:
            if param.name == name:
                return param
        return None
