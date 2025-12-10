# LabDAQ

## Installation & Prerequisites

1. Install Python 3.12 (3.10+ should work) and a C compiler toolchain for any optional native deps (e.g., Visual Studio Build Tools on Windows).
2. Create and activate a virtual environment.
3. Install VISA runtime/drivers required by your instruments (e.g., NI-VISA) so `pyvisa` can talk to the hardware.
4. Install LabDAQ in editable mode with the UI extras:

```bash
python -m venv .venv
.venv\Scripts\activate  # or source .venv/bin/activate on Linux/macOS
pip install --upgrade pip
pip install -e .[ui]
```

### Building Executable (for lab deployment)

To create a standalone Windows executable:

```bash
# Build the executable (creates dist/labdaq/)
build_exe.bat

# Copy dist/labdaq/ folder to target PC
# No Python installation needed on target PC
```

See [BUILDING_EXECUTABLE.md](docs/BUILDING_EXECUTABLE.md) for details.

### Quick run examples

```bash
# List available VISA resources and scaffold a config
python -m src.cli scan system.scaffold.yaml

# Run the multiplexor UI example
python -m src.cli run system.multiplexor-ui.yaml
```

## Runtime Architecture Overview

- **Acquisition core** – `AcquisitionOrchestrator` discovers instruments, spins up one `DeviceWorker` thread per device, and manages shared coordination primitives (stop events, queues, plugin chains).
- **Bus & sinks** – every `SampleBatch` is published on the in-process `LocalBus`, allowing CSV logging, PyQtGraph, or future ZeroMQ/REST sinks to subscribe without touching the drivers.
- **UI & other processes** – long-running UI/PSU/automation components are launched via `SubprocessService`, meaning the orchestrator simply treats them as sinks while letting Windows/macOS keep GUI work on the process main thread.
- **Config-driven behavior** – YAML config feeds Pydantic models (`UiConfig`, `SignalConfig`, etc.) so orchestration, workers, and sinks all read from the same validated source of truth.

## Extensibility & Multi-Process Roadmap

- **Additional control planes** – the same sink abstraction can start a PSU control UI, a headless ZeroMQ publisher, or other automation helpers in their own processes without touching the acquisition loop.
- **Remote/UIs** – the UI sink already runs out-of-process; swapping the snapshot queue for a ZeroMQ socket or WebSocket bridge is just a transport change because `DataAggregator` and `LivePlotWindow` are decoupled.
- **Future device services** – `DeviceWorker` reads are isolated per instrument, so adding a PSU polling thread or a waveform generator simply means defining a new driver + worker; stop semantics (event + graceful shutdown) already align with multi-process deployments.
- **Process supervision** – `SubprocessService` tracks PID/health so orchestrator shutdown tears down every helper (UI today, PSU or analytics later) without bespoke plumbing.

## Core Data Structures

| Structure | Purpose |
| --- | --- |
| `ReadSettings` / `SignalReadConfig` | Declarative read intent: mode (`single`/`buffered`), rate, batch size, and instrument-specific options. |
| `SampleChunk` | Raw driver output, retaining acquisition metadata (`t0`, `dt`, `mode`, `meta`, `rtt_ms`). |
| `SampleBatch` | Bus-friendly payload keyed by `signal_id`; sinks only depend on this shape. |
| `SignalMapping` | Tuple mapping (`signal_id`, `channel_id`, `PluginChain`) so workers can demultiplex driver chunks. |
| `UiConfig` / `UiSignalPlotConfig` | Governs snapshot windowing, queue sizing, decimation mode, and per-plot styling. |
| `DataAggregator` snapshots | Rolling windows of numpy arrays backing both local PyQtGraph processes and future remote subscribers. |

## Architecture Document: Modular Python DAQ

# 1. High-Level Architecture
The system is designed around a **Producer-Consumer** model decoupled by an internal message bus. It emphasizes a strict separation between **Logical Configuration** (User Intent) and **Physical Implementation** (Driver Logic).

### System Context Diagram

```mermaid
graph TD
    subgraph Configuration
        YAML[System Config YAML] -->|Loads| ConfigObj[Configuration Models]
    end

    subgraph "Core Orchestration"
        Orch[Acquisition Orchestrator] -->|Spawns| Worker1[Device Worker Thread 1]
        Orch -->|Spawns| Worker2[Device Worker Thread 2]
    end

    subgraph "Hardware Abstraction Layer"
        Worker1 -->|Calls| Driver1[Driver: Keithley DMM]
        Worker2 -->|Calls| Driver2[Driver: LakeShore Controller]
        
        Driver1 -.->|SCPI| HW1[Hardware Device]
        Driver2 -.->|SCPI| HW2[Hardware Device]
    end

    subgraph "Data Transport"
        Worker1 -->|Publish| Bus[Message Bus]
        Worker2 -->|Publish| Bus
    end

    subgraph "Sinks (Consumers)"
        Bus -->|Subscribe| CSV[CSV Logger]
        Bus -->|Subscribe| DB[Database/UI Sink]
    end

    ConfigObj --> Orch
```

---

## 2. Key Architectural Decisions & Reasoning

### A. Thread-Per-Device Concurrency
**Decision:** Each physical instrument runs in its own isolated `DeviceWorker` thread.
**Reasoning:**
1.  **VISA I/O & The GIL:** Python's Global Interpreter Lock (GIL) is released during I/O operations (like `pyvisa.read`). This allows Python to efficiently handle multiple instruments simultaneously without blocking.
2.  **Fault Isolation:** If one device times out or hangs, it stalls only its own thread, not the entire acquisition system or the UI.
3.  **Independent Timing:** A slow temperature controller (reading every 1s) does not block a fast DMM (reading every 10ms).

### B. Configuration: "Logical Intent" vs. "Physical Hardware"
**Decision:** Users configure **Signals** (e.g., "Heater_Temp"), not just Device Channels. Configuration is per-signal, not per-device.
**Reasoning:**
*   Allows the hardware to be swapped (e.g., changing from a DMM to a DAQ card) without changing the downstream analysis/UI code which relies on the logical `signal_id`.
*   The `build_channel_settings` function aggregates these logical requests and passes them to the driver, allowing the driver to validate if the hardware can physically support the requested combination.

### C. The "Intelligent Driver" Pattern
**Decision:** The Driver class (`BaseReadDevice`) is responsible for determining the execution strategy (Polling vs. Buffering).
**Reasoning:**
*   The generic `DeviceWorker` is "dumb"; it just calls `read()`.
*   The Driver receives the configuration map. It checks: *"Are all channels requesting high speed?"*
    *   **If Yes:** It configures the hardware **Scan List** and **Buffer**. `read()` becomes a buffer fetch.
    *   **If No:** It configures for **Software Polling**. `read()` loops through channels manually.
*   This hides the complexity of SCPI scan lists from the rest of the application.

### D. The Data Bus & Plugin Chain
**Decision:** Data is published to a Bus (`data.{signal_id}`) after passing through a `PluginChain`.
**Reasoning:**
*   **Decoupling:** The UI or Database doesn't need to know which device produced the data, only the `signal_id`.
*   **On-the-fly Processing:** The `PluginChain` allows injecting logic like "Convert Volts to Kelvin" or "Moving Average" *before* the data hits the bus, keeping sinks simple.

---

## 3. Sequence of Operations

### Startup & Configuration Phase

```mermaid
sequenceDiagram
    participant User
    participant Orch as Orchestrator
    participant Disc as Discovery
    participant Driver as Device Driver
    participant Worker as Device Worker

    User->>Orch: Start(config)
    Orch->>Disc: discover_devices(config)
    Disc->>Driver: create_driver_for_session()
    Driver-->>Disc: Driver Instance
    
    Orch->>Orch: build_channel_settings()
    Note right of Orch: Aggregates logical signals<br/>per device ID
    
    Orch->>Driver: configure_channels(settings_dict)
    Note right of Driver: Validates hardware constraints.<br/>Decides Polling vs Scanning.
    
    Orch->>Worker: Init(Driver, SignalMap)
    Orch->>Worker: Start Thread
```

### Acquisition Phase (The Loop)

```mermaid
sequenceDiagram
    participant Worker as Device Worker Thread
    participant Driver as Device Driver
    participant HW as Hardware (SCPI)
    participant Bus as Message Bus

    loop Every poll_interval
        Worker->>Driver: read()
        
        alt Buffered Mode
            Driver->>HW: TRAC:ACT? (Points available?)
            HW-->>Driver: 10
            Driver->>HW: TRAC:DATA? (Fetch Batch)
            HW-->>Driver: [0.1, 101, 0.2, 102...]
            Driver-->>Worker: {101: Chunk, 102: Chunk}
        else Polling Mode
            Driver->>HW: MEAS? (@101)
            HW-->>Driver: 0.1
            Driver-->>Worker: {101: Chunk}
        end

        Worker->>Worker: Map ChannelID -> SignalID
        Worker->>Worker: Run Plugins (e.g. Scaling)
        Worker->>Bus: Publish(SignalID, ProcessedBatch)
    end
```

---

## 4. Data Structures

The system relies on structured data to maintain type safety and context.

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

## Plugin System

LabDAQ supports extensible signal processing via a decorator-based plugin registry. Plugins can:
- Transform single signals (e.g., voltage → current)
- Combine multiple signals (e.g., create IV scatter plots)
- Emit multiple outputs from one input
- Chain with each other (outputs become inputs to downstream plugins)

### Creating a custom plugin

```python
# my_plugins.py
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import register_plugin
from src.core.models import SampleChunk
import numpy as np

@register_plugin("my_scaler")
class MyScalerPlugin(BaseSignalPlugin):
    """Example: multiply signal by a constant."""
    
    def __init__(self, config):
        super().__init__(config)
        self._input = config["inputs"][0]
        self._output = config["outputs"][0]["id"]
        self._factor = self.params.get("factor", 1.0)
    
    @property
    def input_signals(self):
        return [self._input]
    
    @property
    def output_signals(self):
        return [self._output]
    
    def process(self, inputs):
        chunk = inputs.get(self._input)
        if chunk is None:
            return []
        
        scaled = chunk.values * self._factor
        output = SampleChunk(
            signal_id=self._output,
            t0=chunk.t0,
            dt=chunk.dt,
            values=scaled,
            mode=chunk.mode,
            meta={**chunk.meta, "scaled_by": self._factor},
        )
        return [output]
```

Then in your YAML config:

```yaml
plugins:
  global_plugins:
    - id: my_instance
      type: my_scaler
      inputs: [raw_signal]
      outputs:
        - id: scaled_signal
          kind: time_series
      params:
        factor: 2.5
```

### Built-in plugins

- **`shunt_current`**: Convert voltage drop across a shunt resistor to current (`I = V / R`).
- **`voltage_current_scatter`**: Combine voltage and current signals into scatter data for IV curves.
- **`scale`**: Linear transform (`output = input * scale + offset`).

### How it works

1. Device workers publish raw signals on the bus (`data.<signal_id>`).
2. Plugin workers subscribe to their input signals, buffer recent batches.
3. When all inputs are ready, the plugin runs and publishes new signals.
4. Sinks (CSV, UI, etc.) subscribe to both raw and derived signals.
5. Plugins can chain: one plugin's output can be another's input.

This architecture keeps plugins decoupled from devices and sinks, making the system extensible without modifying core code.
