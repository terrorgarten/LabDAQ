# LabDAQ

Professional data acquisition system for laboratory instrumentation with high-speed buffered acquisition, real-time signal processing, and live visualization.

## Installation

### Prerequisites

- Python 3.12+ (3.10+ compatible)
- NI-VISA or compatible VISA runtime for instrument communication
- Windows 10+ (primary development platform)

### Development Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install --upgrade pip
pip install -e .[ui]
```

### Production Deployment

Build standalone executable for lab deployment (no Python required on target):

```bash
build_exe.bat
# Deploy dist/labdaq/ folder to target system
```

After building, update `labdaq.spec` if you add new modules, then rebuild.

### Quick Start

```bash
# Scan for connected devices
python -m src.cli scan system.scaffold.yaml

# Run acquisition with live plotting
python -m src.cli run system.multiplexor-ui.yaml
```

---

## Architecture

### System Overview

LabDAQ implements a producer-consumer architecture with strict separation between acquisition, processing, and output layers. Device workers run in isolated threads to ensure fault tolerance and independent timing.

```mermaid
graph TB
    subgraph Config["Configuration Layer"]
        YAML[YAML Config]
    end
    
    subgraph Orch["Orchestration Layer"]
        Orchestrator[Acquisition Orchestrator]
    end
    
    subgraph Workers["Device Workers (Threads)"]
        DW1[Device Worker 1]
        DW2[Device Worker 2]
        DW3[Device Worker N]
    end
    
    subgraph Plugins["Plugin Workers (Threads)"]
        PW1[Plugin Worker 1]
        PW2[Plugin Worker 2]
    end
    
    subgraph Bus["Message Bus"]
        LocalBus[Local Bus<br/>Topic: data.*]
    end
    
    subgraph Sinks["Data Sinks"]
        CSV[CSV Writer]
        UI[Live Plot UI<br/>Separate Process]
    end
    
    YAML --> Orchestrator
    Orchestrator --> DW1 & DW2 & DW3
    Orchestrator --> PW1 & PW2
    
    DW1 & DW2 & DW3 --> LocalBus
    PW1 & PW2 --> LocalBus
    LocalBus --> CSV & UI
```

### Data Flow

```mermaid
sequenceDiagram
    participant Device
    participant DeviceWorker
    participant Bus
    participant PluginWorker
    participant Sinks
    
    Note over DeviceWorker: Event-based timing loop
    DeviceWorker->>Device: read()
    Device-->>DeviceWorker: SampleChunk
    DeviceWorker->>Bus: publish(raw data)
    
    Bus->>PluginWorker: subscribe callback
    Note over PluginWorker: Buffer & process batch
    PluginWorker->>PluginWorker: process(inputs)
    PluginWorker->>Bus: publish(processed data)
    
    Bus->>Sinks: subscribe callback
    Sinks->>Sinks: write CSV / update UI
```

### Key Components

**Device Workers**: One thread per instrument for fault isolation. Event-based timing for precision. Publishes raw acquisition data only.

**Plugin Workers**: Signal processing in dedicated threads. Configurable policies (process_all or latest_only). Multi-input support for derived signals.

**Message Bus**: Topic-based publish/subscribe pattern. Asynchronous delivery with per-subscriber queues.

**Sinks**: CSV logging, live UI plotting (separate process), extensible for databases or remote publishers.

---

## Configuration

### Basic System Configuration

```yaml
devices:
  - id: dmm1
    resource: TCPIP0::192.168.1.10::inst0::INSTR
    driver_hint: dmm6500

signals:
  - id: voltage_rail_1
    device: dmm1
    channel: ch1
    unit: V
    read:
      mode: single          # or "buffered"
      rate_hz: 10.0
      options:
        range: "1.0"
        nplc: 0.1

csv_sink:
  enabled: true
  directory: data
  filename: output.csv
  flush_every: 100
  topic_prefix: data.

ui:
  enabled: true
  refresh_hz: 30
  window_seconds: 60
  max_points: 500
  decimation: minmax
  signals:
    - signal_id: voltage_rail_1
      label: "Rail 1 Voltage"
      color: "#00d1b2"
```

### Plugin Configuration

Plugins process raw signals to create derived data (e.g., convert voltage to current, create scatter plots).

```yaml
plugins:
  global_plugins:
    # Convert shunt voltage to current
    - id: current_calc
      type: shunt_current
      inputs: [v_shunt]
      outputs:
        - id: i_shunt
          unit: A
      params:
        resistance_ohms: 0.001
    
    # Create V-I scatter plot
    - id: iv_curve
      type: voltage_current_scatter
      inputs: [v_sample, i_shunt]
      outputs:
        - id: iv_scatter
          kind: scatter
      params:
        match_tolerance_s: 0.05
```

Plugin outputs can be plotted in the UI by adding them to `ui.signals`:

```yaml
ui:
  signals:
    - signal_id: i_shunt
      label: "Load Current"
      color: "#ff3860"
    - signal_id: iv_scatter
      label: "IV Curve"
      color: "#209cee"
```

---

## Adding a Custom Device Driver

### Step 1: Create Driver Class

Create a new file in `src/drivers/` (e.g., `my_instrument.py`):

```python
from __future__ import annotations
import time
import numpy as np
from typing import Dict
from src.core.models import ReadMode, ReadSettings, SampleChunk
from src.drivers.base import BaseReadDevice
from src.drivers.session.visa_session import VisaSession
from src.drivers.registry import register_driver

@register_driver("my_instrument")  # Register with hint for driver_hint matching
class MyInstrumentDriver(BaseReadDevice):
    """Driver for My Custom Instrument."""
    
    def __init__(self, device_id: str, session: VisaSession) -> None:
        super().__init__(device_id, session)
        self._settings: Dict[str, ReadSettings] = {}
        self._mode = ReadMode.SINGLE
    
    @classmethod
    def detect(cls, session) -> bool:
        """Detect if this driver is compatible with the instrument."""
        try:
            idn = session.query("*IDN?")
            return "MY_VENDOR" in idn and "MY_MODEL" in idn
        except Exception:
            return False
    
    def configure_channels(self, settings: Dict[str, ReadSettings]) -> None:
        """Configure device channels based on settings."""
        self._settings = settings
        
        # Determine if we should use buffered or polling mode
        modes = {s.mode for s in settings.values()}
        if len(modes) > 1:
            raise ValueError("All channels must use the same mode")
        self._mode = list(modes)[0]
        
        # Send SCPI commands to configure device
        for channel_id, cfg in settings.items():
            self._write(f":CONF:VOLT:DC {cfg.options.get('range', 'AUTO')}, (@{channel_id})")
            nplc = cfg.options.get('nplc', 1.0)
            self._write(f":VOLT:NPLC {nplc}, (@{channel_id})")
    
    def start_acquisition(self) -> None:
        """Start acquisition (called once before read loop)."""
        if self._mode == ReadMode.BUFFERED:
            # Configure buffer and trigger model for high-speed scanning
            self._write(":TRAC:CLEAR")
            self._write(":TRAC:POINTS 10000")
            self._write(":INIT")
        # For SINGLE mode, no initialization needed
    
    def read(self) -> Dict[str, SampleChunk]:
        """Read data from device and return chunks keyed by channel_id."""
        if self._mode == ReadMode.BUFFERED:
            return self._read_buffered()
        else:
            return self._read_single()
    
    def _read_single(self) -> Dict[str, SampleChunk]:
        """Polling mode: read each channel sequentially."""
        chunks = {}
        t0 = time.time()
        
        for channel_id, settings in self._settings.items():
            # Read single value from channel
            response = self._query(f":MEAS:VOLT:DC? (@{channel_id})")
            value = float(response.strip())
            
            chunks[channel_id] = SampleChunk(
                signal_id="",  # Will be set by DeviceWorker
                t0=t0,
                dt=0.0,
                values=np.array([value], dtype=float),
                mode=ReadMode.SINGLE,
                meta={"channel": channel_id},
                rtt_ms=(time.time() - t0) * 1000,
            )
        
        return chunks
    
    def _read_buffered(self) -> Dict[str, SampleChunk]:
        """Buffered mode: fetch batch of readings from device buffer."""
        # Check how many points are available
        available = int(self._query(":TRAC:ACT?").strip())
        if available == 0:
            return {}
        
        # Fetch data from buffer
        data_str = self._query(f":TRAC:DATA? 1, {available}")
        values = [float(x) for x in data_str.split(',')]
        
        # Demultiplex if multiple channels (assuming interleaved: ch1, ch2, ch1, ch2, ...)
        n_channels = len(self._settings)
        chunks = {}
        
        for idx, channel_id in enumerate(self._settings.keys()):
            channel_values = np.array(values[idx::n_channels], dtype=float)
            rate_hz = self._settings[channel_id].rate_hz
            
            chunks[channel_id] = SampleChunk(
                signal_id="",
                t0=time.time() - (len(channel_values) / rate_hz),
                dt=1.0 / rate_hz,
                values=channel_values,
                mode=ReadMode.BUFFERED,
                meta={"channel": channel_id},
                rtt_ms=0.0,
            )
        
        return chunks
    
    def stop_acquisition(self) -> None:
        """Stop acquisition (called when shutting down)."""
        try:
            self._write(":ABOR")
        except Exception:
            pass
    
    def shutdown(self) -> None:
        """Release resources."""
        try:
            self._session.close()
        except Exception:
            pass
    
    def _write(self, command: str) -> None:
        """Send SCPI command to device."""
        self._session.write(command)
    
    def _query(self, command: str) -> str:
        """Send SCPI query and return response."""
        return self._session.query(command)
```

The `@register_driver("my_instrument")` decorator automatically registers your driver. The string argument becomes the driver hint that can be used in configuration files.

### Step 2: Import Driver Module

The driver will be auto-discovered when you import the module. Add to `src/drivers/__init__.py`:

```python
# Import to register driver
from . import my_instrument
```

Or import it in `src/drivers/registry.py` in the `_ensure_default_drivers()` function.

### Step 3: Use in Configuration

```yaml
devices:
  - id: my_device
    resource: TCPIP0::192.168.1.50::inst0::INSTR
    driver_hint: my_instrument

signals:
  - id: my_signal
    device: my_device
    channel: "1"
    unit: V
    read:
      mode: single
      rate_hz: 10.0
      options:
        range: "10.0"
        nplc: 1.0
```

### Driver Development Tips

**Use decorator registration**: The `@register_driver("hint")` decorator automatically registers your driver. The hint string is used for exact matching in `driver_hint` config.

**Implement detect() method**: This classmethod should return True if the driver is compatible with the connected instrument (check *IDN? response).

**Use VISA session methods**: `_write()` and `_query()` handle logging and error handling.

**Handle both modes**: Support SINGLE (polling) and BUFFERED (high-speed scanning) if hardware allows.

**Validate in configure_channels**: Check that requested settings are supported by hardware.

**Return empty dict if no data**: If buffer is empty in buffered mode, return `{}` instead of blocking.

**Include metadata**: Add device-specific info to `meta` dict (firmware version, temperature, etc.).

---

## Adding a Custom Plugin

### Step 1: Create Plugin Class

Create a new Python file (e.g., `my_plugins.py`):

```python
from __future__ import annotations
from typing import Any, Dict, List
import numpy as np
from src.core.models import SampleChunk
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import register_plugin

@register_plugin("power_calculator")
class PowerPlugin(BaseSignalPlugin):
    """Calculate power from voltage and current: P = V * I"""
    
    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        # Extract configuration
        self._voltage_input = config["inputs"][0]
        self._current_input = config["inputs"][1]
        self._power_output = config["outputs"][0]["id"]
    
    @property
    def input_signals(self) -> List[str]:
        """Signals this plugin needs to receive."""
        return [self._voltage_input, self._current_input]
    
    @property
    def output_signals(self) -> List[str]:
        """Signals this plugin produces."""
        return [self._power_output]
    
    def process(self, inputs: Dict[str, SampleChunk]) -> List[SampleChunk]:
        """Process inputs and return outputs."""
        # Get input chunks
        v_chunk = inputs.get(self._voltage_input)
        i_chunk = inputs.get(self._current_input)
        
        # Return empty if either input is missing
        if v_chunk is None or i_chunk is None:
            return []
        
        # Calculate power: P = V * I (element-wise)
        power_values = v_chunk.values * i_chunk.values
        
        # Create output chunk
        output = SampleChunk(
            signal_id=self._power_output,
            t0=v_chunk.t0,
            dt=v_chunk.dt,
            values=power_values,
            mode=v_chunk.mode,
            meta={
                "unit": "W",
                "derived_from": [self._voltage_input, self._current_input],
            },
            rtt_ms=v_chunk.rtt_ms,
        )
        
        return [output]
```

### Step 2: Import Plugin Module

In `src/core/acquisition/orchestrator.py`, add import at the top:

```python
# Auto-load built-in plugins
try:
    import src.plugins.builtin
    import my_plugins  # Add your custom plugins module
except ImportError:
    pass
```

Or for production, place in `src/plugins/` directory and it will auto-load.

### Step 3: Configure Plugin

Add to your YAML configuration:

```yaml
plugins:
  global_plugins:
    - id: power_calc
      type: power_calculator
      inputs: [v_sample, i_load]
      outputs:
        - id: power_dissipated
          kind: time_series
      params: {}
```

### Step 4: Plot Plugin Output

```yaml
ui:
  signals:
    - signal_id: power_dissipated
      label: "Power (W)"
      color: "#b86bff"
```

### Plugin Development Tips

**Handle missing inputs**: Always check if input chunks are None before processing.

**Match array lengths**: For multi-input plugins, handle cases where input arrays have different lengths.

**Use numpy operations**: Vectorize calculations for performance (avoid Python loops).

**Return empty list if not ready**: If you can't produce output yet, return `[]`.

**Preserve timing info**: Use input chunk timing (t0, dt) for output chunks.

**Chain plugins**: Plugin outputs can be inputs to other plugins.

### Built-in Plugins

**shunt_current**: Convert voltage to current using Ohm's law.
```yaml
type: shunt_current
params:
  resistance_ohms: 0.001
```

**voltage_current_scatter**: Create V-I scatter plot from voltage and current signals.
```yaml
type: voltage_current_scatter
params:
  match_tolerance_s: 0.05
```

**voltage_scaler**: Scale voltage by a factor.
```yaml
type: voltage_scaler
params:
  scale_factor: 10.0
```

---

## Performance Characteristics

| Metric | Value |
|--------|-------|
| Timing precision | ±0.5ms (event-based) |
| Max sample rate | 1000 Hz per signal (hardware dependent) |
| Multi-device throughput | 8 devices @ 100 Hz simultaneously |
| UI responsiveness | 30 Hz refresh with decimation |
| CPU overhead | 5-10% per device worker |

---

## Error Handling

Device workers implement automatic fault detection:

- Transient errors (timeouts): Retry with exponential backoff
- 5 consecutive errors: Enter FAULT state, stop worker
- Configuration errors: Immediate fault
- Other devices continue operating independently

Logging with colored output (Windows Terminal):

- DEBUG: Cyan
- INFO: Green
- WARNING: Yellow
- ERROR: Red
- CRITICAL: Bold Red

---

## Production Readiness

Recent architecture improvements ensure reliability:

- Device workers never blocked by plugin processing (separate threads)
- Zero data loss with `process_all` policy for analysis plugins
- Event-based timing for precise acquisition intervals
- Fault states with clear recovery paths
- Thread-safe buffer management

---

## License

Copyright 2024-2025. Internal laboratory use.

| Structure | Role | Key Fields |
| :--- | :--- | :--- |
| **`ReadSettings`** | Describes *how* to read a channel. | `mode` (Single/Buffered), `rate_hz`, `batch_size` |
| **`SampleChunk`** | Raw data output from a Driver. | `values` (numpy array), `t0` (timestamp), `dt` (interval), `meta` |
| **`SampleBatch`** | Logical data on the Bus. | `signal_id` (Logical Name), `values`, `t0` |
| **`SignalMapping`** | Links physical to logical in Worker. | `(signal_id, channel_id, plugin_chain)` |

## 5. Extensibility Guide

1.  **Adding a Device:**
    *   Create a class inheriting `BaseReadDevice`.
    *   Decorate with `@register_driver`.
    *   Implement `detect`, `configure_channels`, `start_acquisition`, `read`.
2.  **Adding a Sink:**
    *   Inherit `BaseSink`.
    *   Implement `process_message`.
    *   Add to `AcquisitionOrchestrator` list.
3.  **Adding Processing Logic:**
    *   Create a `BaseSignalPlugin`.
    *   Add it to the YAML config under `plugins` for a specific signal.

# LabDAQ

Modular laboratory data acquisition framework with pluggable drivers, configurable workers, and passive sinks over a message bus.

## Quickstart

```powershell
pip install -e .
python -m pytest -q
python -m cli scan system.scaffold.yaml
python -m cli run system.example.yaml
```

## UI sink options

| Option | Default | Description |
| --- | --- | --- |
| `ui.refresh_hz` | 30 | UI redraw rate; higher values raise CPU/GPU usage. |
| `ui.window_seconds` | 30 | Rolling history kept in memory; shorten (e.g., 20s) for many fast signals. |
| `ui.max_points` | 2000 | Per-signal cap before trimming; applies before decimation. |
| `ui.queue_size` | 2000 | Snapshot queue depth connecting acquisition to the UI process. |
| `ui.decimation` | `minmax` | `minmax` bins data while preserving peaks; use `raw` only below ~100 Hz per signal. |

### Switching between raw and decimated plots

Use `ui.decimation: raw` when displaying slow signals where every point matters and the sample rate is low enough that PyQtGraph can keep up. Stick with `minmax` for high-throughput buffered reads; it retains peaks/troughs without overwhelming the UI process.

```
ui:
  enabled: true
  refresh_hz: 20
  window_seconds: 120
  max_points: 2000
  queue_size: 4000
  decimation: raw
  signals:
    - signal_id: v_rail_1
      label: "Rail 1"
      color: "#00d1b2"
```

Set `decimation: minmax` for the original streaming behavior.

