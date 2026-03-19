# LabDAQ Architecture

## Overview

Modular data acquisition framework with:
- Pydantic config -> orchestrator -> device workers -> drivers -> VISA hardware
- Local bus for distributing `SampleChunk`s
- Isolated recorder/live-plot/control services consuming process-boundary streams

## Visuals

```mermaid
graph TD
    YAML[System Config YAML] --> Config[Config Models]
    Config --> Orch[Acquisition Orchestrator]
    Orch -->|spawn| Worker1[Device Worker 1]
    Orch -->|spawn| Worker2[Device Worker 2]
    Worker1 --> Driver1[Driver DMM6500]
    Worker2 --> Driver2[Driver DAQ6510]
    Driver1 -.-> HW1[Instrument 1]
    Driver2 -.-> HW2[Instrument 2]
    Worker1 --> Bus[Message Bus]
    Worker2 --> Bus
    Bus --> Sink1[Log Sink]
    Bus --> Sink2[CSV Sink]
```

```mermaid
sequenceDiagram
    participant Worker
    participant Driver
    participant HW
    participant Bus
    loop poll_interval
        Worker->>Driver: read()
        alt Buffered
            Driver->>HW: TRAC:ACT?
            HW-->>Driver: count
            Driver->>HW: TRAC:DATA?
            HW-->>Driver: values+channel ids
        else Polling
            Driver->>HW: MEAS?(@channel)
            HW-->>Driver: value
        end
        Driver-->>Worker: {channel_id: SampleChunk}
        Worker->>Bus: publish(data.signal_id)
    end
```

