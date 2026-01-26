Here is the complete `README.md` file. It contains all technical details, the corrected architecture diagrams, and the development guides, formatted for direct use in your project.

***

# LabDAQ

Professional data acquisition system for laboratory instrumentation featuring high-speed buffered acquisition, real-time signal processing, and live visualization.

LabDAQ implements a producer-consumer architecture with strict separation between acquisition, processing, and output layers. Device workers run in isolated threads to ensure fault tolerance and independent timing.

## Installation

### Prerequisites
*   Python 3.12+ (3.10+ compatible)
*   NI-VISA or compatible VISA runtime (required for instrument communication)
*   Windows 10+ (primary development platform)

### Development Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install --upgrade pip
pip install -e .[ui]
```

### Production Deployment
To build a standalone executable for lab deployment (no Python required on target system):

1.  Run the build script:
    ```bash
    build_exe.bat
    ```
2.  The executable will be created in `dist/labdaq/`.
3.  Copy the entire `dist/labdaq/` folder to the target machine.
4.  Run `labdaq.exe` to start the application.

## Quick Start

The easiest way to use LabDAQ is via the Graphical User Interface (GUI).

1.  **Launch the GUI**
    ```bash
    python -m src.cli gui
    ```

2.  **Scan for Devices**
    *   Go to the **Configuration** tab.
    *   Click **Scan for Devices**.
    *   The system will detect connected VISA instruments (e.g., Keithley DMMs).

3.  **Configure Signals & Plugins**
    *   **Add Signals:** Map device channels to signal IDs (e.g., `voltage_rail_1`).
    *   **Add Plugins:** Use built-in plugins like `Shunt Current` or `PT-100 Temperature` to process raw data.
    *   **Add Plots:** Create real-time visualizations for your signals.

4.  **Run Acquisition**
    *   Go to the **Home** tab.
    *   Click **Start Acquisition**.
    *   Click **Show Plot Window** to view live data.

---

## Configuration GUI

The Configuration Editor allows you to manage your system setup without editing YAML files manually.

### Key Features
*   **Device Scanning:** Automatically detects connected instruments.
*   **Smart Duplication:** Quickly duplicate plugins and plots. The system automatically handles ID naming collisions (e.g., `plugin_copy1`).
*   **Save on Exit:** The application tracks unsaved changes and prompts you to save before closing. It automatically versions files (e.g., `config-edited-20251216.yaml`) to prevent overwriting your original setup.
*   **Live Validation:** Basic validation ensures signal IDs and device references are correct.

---

## Profiling & Stress Testing (Lab Reference)

LabDAQ uses multiple threads (acquisition + plugins) and may start a separate UI process. For bench validation, use a combination of:

- A **repeatable stress config** (real instruments, real rates)
- The **built-in bench harness** (throughput, drops, RTT, CPU, memory)
- A **sampling profiler** (find CPU hotspots with low overhead)

### Built-in bench harness

Run a timed acquisition session and write metrics to CSV:

```bash
python -m src.cli bench configs\performance-test.yaml --duration 120 --interval 1 --out data\bench-metrics.csv
```

Metrics captured at each interval:

- LocalBus counters: published / enqueued / dropped
- Throughput: batches/sec observed on `data.*`
- RTT stats: mean/max from `SampleBatch.rtt_ms`
- CPU time vs wall time (approximate utilization)
- Thread count

Optional memory tracking (adds overhead; use for endurance/leak checks):

```bash
python -m src.cli bench configs\performance-test.yaml --duration 600 --interval 2 --out data\bench-metrics.csv --tracemalloc
```

### Sampling CPU profiler: py-spy

Install:

```bash
pip install py-spy
```

Record a flame graph while running a stress config:

```bash
py-spy record -o data\profile.svg --subprocesses -- python -m src.cli run configs\performance-test.yaml
```

If `--subprocesses` doesn’t capture the UI process on your machine, run normally and attach by PID.

List Python PIDs in PowerShell:

```powershell
Get-Process python | Select-Object Id,ProcessName,CPU
```

Attach live:

```bash
py-spy top --pid <PID>
```

Record for 60 seconds:

```bash
py-spy record -o data\profile.svg --pid <PID> --duration 60
```

Tip: when UI is enabled it runs in a separate process; profile it separately if needed.

### What to watch during a run

- `dropped` should be ~0 at steady state (bursts during startup are OK)
- CPU should stay below your lab machine’s comfort limit
- RTT should be stable; spikes often indicate VISA/TCP issues
- For endurance: rerun `bench` for 30–60 minutes and confirm no upward drift

More detailed tuning guides:

- `docs/PERFORMANCE_TESTING.md`
- `docs/HIGHSPEED_TESTING_GUIDE.md`

## Configuration

LabDAQ is configured via YAML. The configuration defines devices, signals to acquire, processing plugins, and data sinks (UI/CSV).

### Basic Configuration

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
      # "buffered" for internal memory (fast), "single" for polling (slow)
      mode: buffered
      rate_hz: 100.0
      options:
        range: "10.0"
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
  max_points: 2000
    queue_size: 5000
  # "minmax" bins data preserving peaks; "raw" plots every point
  decimation: minmax
    plots:
        - title: "Rails"
            curves:
                - signal_id: voltage_rail_1
                    label: "Rail 1 Voltage"
                    color: "#00d1b2"
```

### UI Sink Options

The UI runs in a separate process. Performance settings are critical for high-speed acquisition.

| Option | Default | Description |
| :--- | :--- | :--- |
| `ui.refresh_hz` | 30 | UI redraw rate. Higher values increase CPU/GPU usage. |
| `ui.window_seconds` | 60 | Rolling history kept in memory. Reduce for high channel counts. |
| `ui.queue_size` | 2000 | IPC queue depth between acquisition and UI process. Increase for bursts. |
| `ui.decimation` | `minmax` | `minmax` preserves peaks for high-speed data. Use `raw` only for slow (<100Hz) signals. |

### Plugin Configuration

Plugins process raw signals to create derived data. LabDAQ includes several built-in plugins:

*   **Shunt Current (`shunt_current`):** Calculates current from a voltage drop across a shunt resistor ($I = V/R$).
*   **PT-100 Temperature (`pt100_temp`):** Converts voltage/resistance to temperature using the CERN Cryolab calibration curve. Handles 4-wire measurements or fixed-current excitation.
*   **Scatter (`voltage_current_scatter`):** Combines two signals (e.g., V and I) into X-Y scatter data for IV curves.
*   **Multiply (`multiply`):** Multiplies two signals (e.g., Power = V * I).
*   **Scale (`scale`):** Applies linear scaling ($y = mx + b$).

**Example YAML Configuration:**

```yaml
plugins:
  global_plugins:
    - id: temp_sensor_1
      type: pt100_temp
      inputs: [voltage_ch101]
      outputs:
        - id: temperature_1
          unit: K
      params:
        fixed_current: 0.001
        use_fixed_current: true
```

---

## Architecture

## Core Components (How the system fits together)

- `AcquisitionOrchestrator`: boots the system from YAML config, creates device workers + plugin workers, and attaches sinks.
- `DeviceWorker`: per-device acquisition loop (thread). Reads from the driver and publishes `SampleBatch` messages on `data.<signal_id>`.
- `PluginWorker`: per-plugin processing loop (thread). Subscribes to `data.<input>` topics, buffers inputs, calls `plugin.process()`, and publishes derived outputs.
- `LocalBus`: in-process pub/sub. Each subscription has its own queue + worker thread.
- `CsvSink`: subscribes to `data.*` and appends batches to CSV (wide-ish schema supporting time-series + scatter).
- `PyQtGraphSink`: optional UI sink. Runs a separate UI process and receives decimated snapshots over multiprocessing queues.

### Lifecycle / flow (high level)

1. `src.cli` loads config.
2. Orchestrator discovers devices + configures channels.
3. DeviceWorkers publish raw data.
4. PluginWorkers consume raw data and publish derived data.
5. Sinks consume everything they’re subscribed to (CSV/UI).

### Topic conventions

- All signal data (raw or derived) is published under: `data.<signal_id>`
- Sinks/plugins typically subscribe by prefix (`data.`) or specific topics (`data.some_signal`).

## Known Risks & Guardrails

These are the main “gotchas” to keep in mind as you evolve the MVP:

- **Backpressure & drops**: `LocalBus` uses bounded queues per subscriber. If a subscriber can’t keep up, messages will be dropped and counted (see the `bench` metrics).
- **Subscriber exception isolation**: subscriber callbacks are wrapped so an exception won’t kill the subscription thread (otherwise you can silently lose the stream).
- **UI config shape**: the current UI configuration uses `ui.plots[].curves[]`. If you omit `plots`, the UI sink falls back to “one plot per known signal id”.
- **Threading expectations**: plugin code must be non-blocking/fast (vectorized numpy preferred). Heavy or blocking work will cause backlog/drops.
- **Timing meaning**: `SampleBatch.rtt_ms` is device session RTT (not total end-to-end latency). For full pipeline latency you’d need additional timestamps.

### System Overview

LabDAQ uses a message bus architecture. Device Workers (Producers) push raw data to a local bus. Plugin Workers (Transformers) process that data. Sinks (Consumers) display or save it.

```mermaid
graph TB
    subgraph Config["Configuration Layer"]
        YAML[YAML Config]
    end
    
    subgraph Orch["Orchestrator"]
        Orchestrator[Acquisition Orchestrator]
    end
    
    subgraph Workers["Device Workers (Threads)"]
        DW1[Device Worker 1]
        DW2[Device Worker 2]
    end
    
    subgraph Plugins["Plugin Workers (Threads)"]
        PW1[Plugin Worker 1]
    end
    
    subgraph Bus["Message Bus"]
        LocalBus[Local Bus<br/>Topic: data.*]
    end
    
    subgraph Sinks["Data Sinks"]
        CSV[CSV Writer]
        UI[Live Plot UI<br/>Separate Process]
    end
    
    YAML --> Orchestrator
    Orchestrator --> DW1 & DW2
    Orchestrator --> PW1
    
    DW1 & DW2 --> LocalBus
    PW1 --> LocalBus
    LocalBus --> CSV & UI
```

### Production Thread Model

Hardware acquisition is isolated in daemon threads. Processing logic runs in separate threads. The UI runs in a separate process to avoid GIL contention.

```mermaid
graph TD
    MainProcess[Main Process]
    
    subgraph Acquisition
        DW1[DeviceWorker 1<br>Polls @ 100Hz]
        DW2[DeviceWorker 2<br>Polls @ 10Hz]
    end
    
    subgraph Processing
        PW1[PluginWorker<br>Process All]
        PW2[PluginWorker<br>Latest Only]
    end
    
    subgraph Output
        CSV[CSV Sink]
    end
    
    subgraph Visualization
        UI[PyQtGraph Sink<br>Separate Process]
    end
    
    MainProcess --> DW1 & DW2
    MainProcess --> PW1 & PW2
    MainProcess --> CSV
    
    DW1 & DW2 -.->|Queue| UI
    PW1 & PW2 -.->|Queue| UI
```

### Data Flow Timeline

A single sample's journey from hardware to disk/screen takes approximately 50ms, with acquisition occurring independently of processing latency.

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

### Error Handling State Machine

Device workers implement automatic fault detection. Transient errors trigger retries; permanent failures isolate the worker without crashing the system.

```mermaid
stateDiagram-v2
    [*] --> RUNNING
    
    state RUNNING {
        [*] --> READING
        READING --> SUCCESS : Data OK
        READING --> ERROR : Timeout/Exception
    }

    state RECOVERY {
        [*] --> CHECK_COUNT
        CHECK_COUNT --> RETRY : Errors < 5
        CHECK_COUNT --> FAULT : Errors >= 5
        RETRY --> BACKOFF
        BACKOFF --> RUNNING
    }

    SUCCESS --> RUNNING : Reset Counter
    ERROR --> RECOVERY : Increment Counter
    
    FAULT --> [*] : Stop Worker
```

---

## Developer Guide

### Adding a Custom Device Driver

1.  Create a new file in `src/drivers/`.
2.  Inherit from `BaseReadDevice`.
3.  Decorate with `@register_driver("hint_name")`.

```python
from src.drivers.base import BaseReadDevice
from src.drivers.registry import register_driver
from src.core.models import SampleChunk, ReadMode
import time
import numpy as np

@register_driver("my_instrument")  # Matches 'driver_hint' in YAML
class MyInstrumentDriver(BaseReadDevice):
    
    def configure_channels(self, settings):
        # Configure hardware based on settings dict
        self._write(":CONF:VOLT:DC")
    
    def read(self):
        # Polling implementation
        val = float(self._query(":MEAS?"))
        
        return {
            "ch1": SampleChunk(
                signal_id="", # Orchestrator fills this
                t0=time.time(),
                dt=0.0,
                values=np.array([val]),
                mode=ReadMode.SINGLE
            )
        }
```

### Adding a Custom Plugin

1.  Create a new file in `src/plugins/` (e.g., `my_plugin.py`).
2.  Inherit from `BaseSignalPlugin`.
3.  Decorate with `@register_plugin("my_plugin_type")`.
4.  Import your new file in `src/plugins/builtin.py` (or ensure it's imported by the application) to register it.

```python
from typing import Dict, List, Any
from src.core.models import SampleChunk
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import register_plugin

@register_plugin("my_custom_plugin")
class MyCustomPlugin(BaseSignalPlugin):
    
    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "My custom processing logic.",
            "inputs": [{"label": "Input Signal", "type": "signal"}],
            "outputs": [{"label": "Output Signal", "type": "signal"}],
            "params": [
                {"name": "factor", "type": "float", "default": 1.0},
                # Supported param types: float, int, bool, str, choice
                # Example choice param with dropdown UI:
                {"name": "mode", "type": "choice", "choices": [
                    {"value": "fast", "label": "Fast Mode"},
                    {"value": "precise", "label": "Precise Mode"}
                ], "default": "fast", "label": "Operating Mode"}
            ]
        }

    def process(self, inputs: Dict[str, SampleChunk]) -> List[SampleChunk]:
        # inputs: Dict[signal_id, SampleChunk]
        chunk = inputs.get(self.config["inputs"][0])
        if chunk is None:
            return []
            
        factor = float(self.params.get("factor", 1.0))
        
        # Vectorized calculation
        result = chunk.values * factor
        
        # Create output chunk
        return [self.create_output_chunk(
            values=result,
            source_chunk=chunk
        )]
```

---

