# Adding New Device Drivers to LabDAQ

This guide documents the process of adding support for new hardware devices to the LabDAQ architecture. It uses the `Lakeshore218` implementation as a reference case.

## 1. Architecture Overview

Drivers in LabDAQ act as a translation layer between the high-level `AcquisitionEngine` and the physical hardware.

*   **Location**: `src/drivers/`
*   **Base Class**: `src.drivers.base.BaseReadDevice`
*   **Registration**: Decorator based (`@register_driver`)
*   **Communication**: Typically via `InstrumentSession` (wrapping PyVISA).

The system supports two main acquisition modes:
1.  **Polled (Single)**: The software asks for a value, the device responds (e.g., Lake Shore 218).
2.  **Buffered/Stream**: The device acquires internally, and software fetches chunks (e.g., DAQ6510).

## 2. Implementation Steps

### Step 1: Create the Driver File
Create a new file in `src/drivers/`, e.g., `src/drivers/my_device.py`.

### Step 2: Class Definition
Inherit from `BaseReadDevice` and decorate with `@register_driver`.

```python
from src.drivers.base import BaseReadDevice
from src.drivers.registry import register_driver
from src.core.models import SampleChunk, ReadMode

@register_driver("my_device_hint")
class MyDeviceDriver(BaseReadDevice):
    ...
```

### Step 3: Implement Abstract Methods

| Method | Purpose |
|--------|---------|
| `detect(cls, session)` | Static check if the connected device matches this driver (usually `*IDN?`). |
| `list_channels(self)` | Return list of valid channel IDs (e.g., `["1", "2"]`). |
| `configure_channels(self, settings)` | validate settings and store them. **Do not write to hardware yet.** |
| `start_acquisition(self)` | Apply configuration to hardware and start measurement. |
| `read(self)` | Fetch data. Returns `Dict[str, SampleChunk]`. |
| `stop_acquisition(self)` | Stop measurement/generators. |

### Step 4: UI Capabilities (`get_capabilities`)
To allow the Config Editor to configure your device dynamically, implement `get_capabilities`:

```python
@classmethod
def get_capabilities(cls) -> Dict[str, Any]:
    return {
        "channels": ["1", "2", "3", "4"],
        "modes": {"DC Voltage": "VOLT:DC", "Resistance": "RES"},
        "units": ["V", "Ohm"], # Optional, for specific UIs
        "defaults": {
            "mode": "DC Voltage",
            "nplc": 1.0
        }
    }
```

### Step 5: Register the Module
Ensure your module is imported so the decorator runs. Edit `src/drivers/registry.py` -> `_ensure_default_drivers()`:

```python
if "src.drivers.my_device" not in modules:
    from . import my_device
```

## 3. Data Flow & Types

### Input: `ReadSettings`
Passed to `configure_channels`. Contains:
*   `mode`: `ReadMode.SINGLE` or `ReadMode.BUFFERED`.
*   `rate_hz`: Desired sampling rate.
*   `options`: Dictionary of arbitrary config (mode, range, NPLC, sensor_type).

### Output: `SampleChunk`
Returned by `read()`. Represents a slice of data along with time and metadata.
*   `t0`: Start timestamp.
*   `values`: Numpy array of float data.
*   `meta`: Dictionary for units, flags, etc.

## 4. UI Customization
If your device requires specific UI controls (like "Sensor Type" for Lake Shore):
1.  Add keys to `get_capabilities` (e.g., `sensor_types`).
2.  Update `src/ui/config_editor.py` -> `_on_device_changed` to read these capabilities and show/hide widgets.
3.  Update `get_config` in `config_editor.py` to save these options into the `options` dictionary.

---

# Extensibility Analysis & Recommendations

## Current Status
The system architecture exhibits a dichotomy in extensibility:

1.  **Data Pipeline (High Extensibility)**:
    *   The `DeviceWorker` -> `Bus` -> `Sink` pipeline is excellent. Adding the `Lakeshore218` driver required **zero changes** to the acquisition core (`src/core/`).
    *   The `SampleChunk` model abstracts device details effectively.
    *   Polled and Buffered drivers coexist seamlessly.

2.  **Configuration & UI (Low Extensibility)**:
    *   **UI Coupling**: The `ConfigEditor` (`src/ui/config_editor.py`) is tightly coupled to specific device features. Adding "Sensor Type" required modifying the core UI code, rather than the driver defining its own UI schema.
    *   **Registry Manual Import**: Users must manually edit `_ensure_default_drivers` in `registry.py` to ensure their new file is imported, defeating the purpose of a fully decoupled plugin system.
    *   **Hardcoded Validation**: Hardware constraints (like Lake Shore groups) are hardcoded in the driver `configure_channels`, but the UI has no way of knowing them before the user tries to save.


