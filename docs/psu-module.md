# PSU Module - Technical Reference

## Table of Contents

1. [Overview](#overview)
2. [Module Layout](#module-layout)
3. [Architecture](#architecture)
4. [Core Abstractions](#core-abstractions)
   - [AbstractPsuDevice](#abstractpsudevice)
   - [PsuDeviceReadback](#psudevicereadback)
5. [Device Registry](#device-registry)
6. [Built-in Devices](#built-in-devices)
   - [Sm15Device](#sm15device)
   - [SimulatedSm15Device](#simulatedsm15device)
   - [CompositePsuDevice](#compositepsudevice)
7. [Control Loop](#control-loop)
   - [States](#states)
   - [Ramp Logic](#ramp-logic)
   - [Feedback and Staleness](#feedback-and-staleness)
8. [Session Contracts](#session-contracts)
   - [PsuSessionDevice](#psusessiondevice)
   - [PsuSessionRequest](#psusessionrequest)
9. [Supervisor Commands](#supervisor-commands)
10. [UI Integration](#ui-integration)
11. [Adding a New Device Type](#adding-a-new-device-type)
12. [Error Handling Reference](#error-handling-reference)
13. [SM15K SCPI Reference](#sm15k-scpi-reference)

---

## Overview

The PSU module implements a software-controlled current source with ramping, feedback-driven safe-level transitions, and multi-device aggregation. It runs as a supervised subprocess and exposes its state through the supervisor's status snapshot. The control loop is decoupled from the hardware interface through `AbstractPsuDevice`, making it straightforward to add new device types or simulate hardware during development.

Key capabilities:

- Linear current ramping at a configurable slew rate
- Multi-device parallel operation with weighted current distribution
- Feedback-signal integration (from the live acquisition stream, or from device readback)
- Automatic safe-level transition on feedback loss with configurable recovery timeout
- Full SCPI communication log accessible from the UI

---

## Module Layout

```
src/core/services/psu/
├── __init__.py                      # Public exports for the service package
├── contracts.py                     # Request/command/state data types
├── control.py                       # LinearPsuController - state machine and ramp logic
├── service.py                       # run_psu_service - subprocess entry point
└── devices/
    ├── __init__.py                  # Public exports for the devices sub-package
    ├── base.py                      # AbstractPsuDevice interface + PsuDeviceReadback
    ├── registry.py                  # Factory registry, create/probe functions
    ├── composite.py                 # CompositePsuDevice - multi-device aggregation
    ├── sm15/
    │   ├── __init__.py
    │   ├── driver.py                # Sm15Device - SM15K SCPI driver
    │   ├── transport.py             # Sm15VisaTransport / Sm15Transport - TCP/SCPI I/O
    │   └── endpoint.py              # parse_sm15_endpoint - host:port parsing helper
    └── simulated/
        ├── __init__.py
        └── driver.py                # SimulatedSm15Device - RC circuit model
```

---

## Architecture

```mermaid
flowchart TB
  subgraph Supervisor[Supervisor Process]
    subgraph PSU["PSU Subprocess (run_psu_service)"]
      CTRL["LinearPsuController\n(state machine, ramp logic)"]
      DEV["AbstractPsuDevice\n(Sm15Device / SimulatedSm15Device / CompositePsuDevice)"]
      FBSUB["ZMQ Subscriber\n(live acquisition feedback)"]
      TRANS["Transport Layer\n(PyVISA / TCP socket)"]
      CTRL -->|"set_current_reference\nenable_output"| DEV
      CTRL -.->|reads feedback| FBSUB
      DEV -->|SCPI commands| TRANS
    end
    CQ[Command Queue]
    SS[Status Snapshot]
    CQ -->|drained each tick| CTRL
    PSU -->|heartbeat| SS
  end
  UI["UI Process\n(PsuControlWindow)"]
  UI -->|"COMMAND_PSU_CONTROL\n(ZMQ REQ/REP)"| CQ
  UI -->|"COMMAND_STATUS\n(ZMQ REQ/REP)"| SS
```

The PSU subprocess is spawned by the supervisor when `COMMAND_START_PSU` is received. It owns the device connection for its lifetime and publishes a heartbeat that is included in every `COMMAND_STATUS` response. Control commands are forwarded by the supervisor through an inter-process queue.

---

## Core Abstractions

### AbstractPsuDevice

Defined in `devices/base.py`. All device implementations must subclass this and implement every abstract method.

```python
class AbstractPsuDevice(ABC):
    def connect(self) -> None: ...
    def close(self) -> None: ...
    def enable_output(self, enabled: bool) -> None: ...
    def set_current_reference(self, amps: float) -> None: ...
    def tick(self, dt_s: float) -> None: ...
    def readback(self) -> PsuDeviceReadback: ...
```

**Contracts:**

| Method | Contract |
|---|---|
| `connect()` | Establish the device connection, query limits, initialise all state. Must be safe to call if already connected (no-op). On failure, must close any partially-opened handles before re-raising. |
| `close()` | Disable output, then close the connection. Must succeed even if not connected. Catches and logs internal exceptions rather than raising. |
| `enable_output(enabled)` | Enables or disables the current output. Disabling must also zero the current setpoint. |
| `set_current_reference(amps)` | Commands the device to the given current. Must validate against device limits before writing. Positive values use the source path; negative values (if allowed) use the sink path. |
| `tick(dt_s)` | Called once per control loop iteration. Use for watchdog heartbeats, simulation state advances, or other periodic housekeeping. Must handle `dt_s <= 0` gracefully. |
| `readback()` | Return current device state. **Non-destructive**: must not drain error queues, send state-changing commands, or otherwise side-effect the device. |

---

### PsuDeviceReadback

Frozen dataclass returned by `readback()`. Carries both the measurement values used by the control loop and a flexible `status` dict for UI diagnostics.

```python
@dataclass(frozen=True)
class PsuDeviceReadback:
    output_enabled: bool
    current_setpoint_a: float
    current_readback_a: float
    voltage_readback_v: float
    power_readback_w: float
    mode: str
    status: dict[str, Any]
```

| Field | Description |
|---|---|
| `output_enabled` | Whether the output is currently active. |
| `current_setpoint_a` | Last commanded current - tracked in driver state, not re-queried from hardware. |
| `current_readback_a` | Measured (or simulated) current. |
| `voltage_readback_v` | Measured (or simulated) voltage. |
| `power_readback_w` | Computed: `current_readback_a x voltage_readback_v`. |
| `mode` | Device operating mode: `"OFF"`, `"CC"`, `"CV"`, `"CP"`, `"ON"`, or `"MIXED"` (composite only). |
| `status` | Device-specific dict. For SM15, includes: `idn`, `device_max_current_a`, `device_max_voltage_v`, `device_max_negative_current_a`, `last_error_code`, `last_error_message`, `status_reg_a`, `status_reg_b`, `warnings`, `comm_log`. For composite, includes: `devices` (list), `distribution`, `aggregate_limit_hit`. |

---

## Device Registry

Defined in `devices/registry.py`. Implements a lightweight factory pattern that maps device type strings to constructor callables.

### Registration

```python
from src.core.services.psu.devices import (
    register_psu_device_factory,
    register_psu_device_options_validator,
)

register_psu_device_factory("my_device", factory_fn)
register_psu_device_options_validator("my_device", validator_fn)
```

Factory signature:

```python
def factory_fn(max_output_current_a: float, options: dict[str, Any]) -> AbstractPsuDevice: ...
```

Validator signature:

```python
def validator_fn(device_options: dict[str, Any], context: str) -> None: ...
```

The validator is called during request parsing (`PsuSessionRequest.from_payload`). Raise `ValueError` with a descriptive message to reject invalid options before the session starts.

Both registries are keyed on the lowercased `device_type` string. Default registrations (`simulated_sm15`, `sm15`) are lazy - they are inserted on the first call to `create_psu_device` or `validate_psu_device_options`, not at import time.

### Creation

```python
from src.core.services.psu.devices import create_psu_device, create_psu_device_group

# Single device
device = create_psu_device("sm15", max_output_current_a=400.0, options={...})

# One device or N devices wrapped in CompositePsuDevice automatically
device = create_psu_device_group(session.devices)
```

### Connection Probe

```python
from src.core.services.psu.devices import probe_psu_devices

result = probe_psu_devices(session.devices)
# result["ok"]         -> True if all devices responded
# result["devices"]    -> per-device outcome dicts
# result["message"]    -> summary string
```

`probe_psu_devices` creates each device, calls `connect()` and `readback()`, then `close()`. It catches all exceptions per device and reports them individually. Used by the supervisor to validate connectivity before starting the service.

---

## Built-in Devices

### Sm15Device

Full SCPI driver for the Delta Elektronika SM15K power supply. Source file: `devices/sm15/driver.py`.

#### Constructor Parameters

| Parameter | Default | Description |
|---|---|---|
| `host` | required | IP address or hostname |
| `port` | `8462` | TCP port (SM15K default) |
| `max_output_current_a` | required | Software current limit (A) |
| `voltage_compliance_v` | required | Compliance voltage written to `SOURce:VOLtage` |
| `watchdog_ms` | `1000` | Watchdog timeout in ms; `None` to disable |
| `timeout_s` | `2.0` | SCPI query timeout (s) |
| `verify_remote` | `True` | Query and confirm remote source after setup |
| `poll_errors_after_write` | `False` | Drain error queue after every write (debug mode) |
| `allow_negative_current` | `False` | Enable sink (negative current) operation |

#### Connect Sequence

```
transport.connect()
  -> *CLS
  -> *IDN?
  -> SOURce:CURrent:MAXimum?
  -> SOURce:VOLtage:MAXimum?
  -> SOURce:CURrent:NEGative:MAXimum?   (failure is non-fatal; limit recorded as None)

  -> SYSTem:REMote:CV REMote
  -> SYSTem:REMote:CC REMote
  -> SYSTem:REMote:CP REMote
  -> SYSTem:ERRor?                       (flush parser errors from remote setup)

  [if verify_remote=True]
  -> SYSTem:REMote:CV?   (must contain "REM")
  -> SYSTem:REMote:CC?   (must contain "REM")
  -> SYSTem:REMote:CP?   (must contain "REM")
  -> raises RuntimeError if any response does not contain "REM"

  -> SYSTem:RSD OFF
  -> SOURce:VOLtage <voltage_compliance_v>
  -> SOURce:CURrent 0.0000
  -> SOURce:CURrent:NEGative 0.0000
  -> OUTPut OFF

  [if watchdog_ms is not None]
  -> SYSTem:COMmunicate:WATchdog SET,<watchdog_ms>
```

> **Important:** The remote source token is `REMote` (not `Ethernet`). The SM15K manual documents `REMote`/`Local` as the canonical values. `Ethernet` is listed as an explanatory synonym only and is rejected by stricter firmware builds, producing SCPI error -100.

#### Readback

`readback()` queries the following in order:

```
OUTPut?
MEASure:CURrent?
MEASure:VOLtage?
STATus:REGister:A?    (operating mode: bit 0=CV, bit 1=CC, bit 2=CP)
STATus:REGister:B?    (remote control: bits 0-2 must be set when output is on)
```

`SYSTem:ERRor?` is **never** called inside `readback()`. Draining the error queue is destructive - it removes errors that may need to be correlated with the write that caused them. Instead:

- `last_error_code` and `last_error_message` are populated by `_raise_if_error_queued()` (called when `poll_errors_after_write=True`) and by `_flush_error_queue()` (called explicitly after write groups).
- These instance variables are included in `status` and surfaced to the UI on every poll.

If `STATus:REGister:B?` indicates that remote control is not active while the output is on, a warning is added to `status["warnings"]`.

#### Watchdog

| Action | SCPI command |
|---|---|
| Enable (once, on connect) | `SYSTem:COMmunicate:WATchdog SET,<ms>` |
| Heartbeat (every tick) | `SYSTem:COMmunicate:WATchdog?` |
| Disable (on close) | `SYSTem:COMmunicate:WATchdog STOP` |

Any valid SCPI command resets the watchdog timer. The heartbeat query is used rather than re-sending `SET,<ms>` on every tick, which would add unnecessary parser exposure and is redundant per the manual.

#### Communication Log

Both transport implementations maintain a `deque[str]` of up to 200 recent exchanges. Each entry has the form:

```
HH:MM:SS TX SOURce:CURrent 5.0000
HH:MM:SS RX 0,"No error"
HH:MM:SS ERR query_failed: <exception text>
```

The full buffer is included in `status["comm_log"]` on every `readback()` call. The PSU window in the UI renders this log with colour-coding (blue = TX, green = RX, red = ERR).

---

### SimulatedSm15Device

Source file: `devices/simulated/driver.py`. A first-order RC circuit simulation. No network I/O.

| Parameter | Default | Description |
|---|---|---|
| `max_output_current_a` | required | Current limit (A) |
| `time_constant_s` | `0.75` | RC time constant for simulated rise/fall |

`tick(dt_s)` advances the state using:

```
alpha = 1 - exp(-dt_s / time_constant_s)
current_readback_a += (target - current_readback_a) * alpha
```

Used for local development and automated tests that do not require hardware. Reports `mode="CC"` when output is enabled, `"OFF"` otherwise.

---

### CompositePsuDevice

Source file: `devices/composite.py`. Wraps two or more devices and presents them as a single `AbstractPsuDevice`. Created automatically by `create_psu_device_group` when `len(devices) > 1`.

#### Current Distribution

For a requested current `amps` A:

```
for each member:
    ratio   = member.share_weight / sum(all share_weights)
    raw     = amps * ratio
    clamped = clamp(raw, -member.max_output_current_a, +member.max_output_current_a)
    member.device.set_current_reference(clamped)

if any clamped != raw:
    status["aggregate_limit_hit"] = True
```

**Example - three devices, unequal weights:**

| Device | max (A) | share_weight | Requested 12 A | Delivered |
|---|---|---|---|---|
| psu-1 | 5 A | 1 | 3.0 A | 3.0 A |
| psu-2 | 5 A | 2 | 6.0 A | 5.0 A (clamped) |
| psu-3 | 5 A | 1 | 3.0 A | 3.0 A |
| **Total** | | | 12.0 A | **11.0 A** (`aggregate_limit_hit=True`) |

#### Readback Aggregation

| Field | Aggregation |
|---|---|
| `current_setpoint_a` | Sum of all member setpoints |
| `current_readback_a` | Sum of all member readbacks |
| `voltage_readback_v` | Mean of all member voltages |
| `power_readback_w` | Sum of all member powers |
| `output_enabled` | `True` only if all members report `True` |
| `mode` | Single mode string if all match; `"MIXED"` otherwise |

`status` includes:

```python
{
    "devices": [...],          # per-device id, mode, readback, status dict
    "distribution": {...},     # device_id -> commanded current (A)
    "aggregate_limit_hit": bool,
}
```

---

## Control Loop

### States

`LinearPsuController` (defined in `control.py`) implements the following state machine:

```mermaid
stateDiagram-v2
    [*] --> TRACKING : session start
    TRACKING --> HOLD : hold command
    HOLD --> TRACKING : resume command
    TRACKING --> SAFE_LEVEL : feedback stale\nor safe-level command
    HOLD --> SAFE_LEVEL : feedback stale
    SAFE_LEVEL --> TRACKING : feedback restored\nbefore timeout
    SAFE_LEVEL --> FAULT : timeout elapsed
    TRACKING --> FAULT : stop command
    HOLD --> FAULT : stop command
    SAFE_LEVEL --> FAULT : stop command
    FAULT --> [*] : terminal - requires session restart
```

| State | Output | Behaviour |
|---|---|---|
| `TRACKING` | On | Ramps `current_reference_a` toward `target_current_a` at `ramp_rate_a_per_s` per second |
| `HOLD` | On | Holds `current_reference_a` at the value it had when hold was issued (optionally anchored to measurement) |
| `SAFE_LEVEL` | On | Ramps toward `safe_current_a`; transitions to FAULT if not completed within the safety timeout |
| `FAULT` | **Off** | Output disabled; `current_reference_a = 0`; terminal - requires session restart |

### Ramp Logic

Each control loop tick:

```python
step_a = ramp_rate_a_per_s * dt_s
delta  = target - current_reference_a

if abs(delta) <= step_a:
    current_reference_a = target        # reached
elif delta > 0:
    current_reference_a += step_a       # ramp up
else:
    current_reference_a -= step_a       # ramp down

current_reference_a = clamp(current_reference_a, -max_output_current_a, +max_output_current_a)
```

In `SAFE_LEVEL`, `target` is replaced with `safe_current_a`.

### Feedback and Staleness

The control loop subscribes to a ZMQ signal stream (live acquisition) or uses device readback (simulated input).

Staleness threshold:

```python
feedback_stale_s = max(1.0, 3.0 / max(0.5, tick_rate_hz))
# At 10 Hz -> 300 ms
# At 1 Hz  -> 3.0 s
```

If no feedback update is received within `feedback_stale_s`:

1. Controller transitions to `SAFE_LEVEL`.
2. Ramp toward `safe_current_a` begins.
3. Safety timeout is computed as:
   ```python
   timeout_s = max(3.0, abs(current_reference_a - safe_current_a) / ramp_rate_a_per_s + 2.0)
   ```
4. If feedback is restored before timeout: automatic return to `TRACKING`.
5. If timeout elapses without recovery: transition to `FAULT`.

---

## Session Contracts

### PsuSessionDevice

Specifies one physical (or simulated) device within a session.

| Field | Type | Required | Description |
|---|---|---|---|
| `device_id` | `str` | No (default: `"psu-N"`) | Unique identifier within the session |
| `device_type` | `str` | **Yes** | Registered device type key (e.g. `"sm15"`, `"simulated_sm15"`) |
| `max_output_current_a` | `float` | **Yes** | Per-device current limit; must be > 0 |
| `share_weight` | `float` | No (default: `1.0`) | Distribution weight for composite operation; must be > 0 |
| `device_options` | `dict` | No | Type-specific configuration (validated by registered validator) |

**SM15-specific `device_options`:**

| Key | Required | Default | Description |
|---|---|---|---|
| `host` | **Yes** | - | IP address or hostname; accepts embedded port (`192.168.0.50:8463`) |
| `voltage_compliance_v` | **Yes** | - | Compliance voltage (V); must be > 0 |
| `port` | No | `8462` | TCP port; overrides embedded port if both given |
| `timeout_s` | No | `2.0` | SCPI query timeout (s) |
| `watchdog_ms` | No | `1000` | Watchdog timeout (ms); `0` or omit to disable |
| `verify_remote` | No | `True` | Confirm remote control after setup |
| `poll_errors_after_write` | No | `False` | Check error queue after every write (debug) |
| `allow_negative_current` | No | `False` | Allow negative (sink) current setpoints |

### PsuSessionRequest

Top-level session configuration. Constructed from the JSON payload of `COMMAND_START_PSU`.

| Field | Type | Required | Description |
|---|---|---|---|
| `input_signal_id` | `str` | **Yes** | Signal name for feedback, or `"__simulated_device_current__"` |
| `target_current_a` | `float` | No (default: `0`) | Initial ramp target; clamped to `+-max_output_current_a` |
| `ramp_rate_a_per_s` | `float` | **Yes** | Current slew rate; must be > 0 |
| `max_output_current_a` | `float` | Derived | Sum of all `device.max_output_current_a`; must be > 0 |
| `tick_rate_hz` | `float` | **Yes** | Control loop frequency; must be > 0 |
| `output_enabled` | `bool` | No (default: `False`) | Initial output state |
| `safe_current_a` | `float` | No (default: `0`) | Current to ramp to on feedback loss; clamped |
| `devices` | `list[PsuSessionDevice]` | **Yes** | One or more device specifications |

The `device_type` field at the top level of `PsuSessionRequest` is derived automatically from the `devices` list:

| Devices | `device_type` |
|---|---|
| One device, type `"sm15"` | `"sm15"` |
| Two devices, both `"sm15"` | `"sm15_group"` |
| Mixed device types | `"psu_group"` |

---

## Supervisor Commands

All commands use the supervisor's ZMQ REQ/REP control endpoint. See `src/core/services/common/protocol.py` for command constants and `send_supervisor_command`.

### `COMMAND_TEST_PSU_CONNECTION`

Tests connectivity to the specified devices without starting the PSU service. Uses `probe_psu_devices` internally (connect -> readback -> close per device).

**Request payload:**

```json
{
  "devices": [
    {
      "device_id": "psu-1",
      "device_type": "sm15",
      "max_output_current_a": 400.0,
      "share_weight": 1.0,
      "device_options": {
        "host": "192.168.0.50",
        "voltage_compliance_v": 15.0
      }
    }
  ]
}
```

**Response:**

```json
{
  "ok": true,
  "result": "connected",
  "device_status": {
    "ok": true,
    "device_count": 1,
    "devices": [
      {
        "device_id": "psu-1",
        "ok": true,
        "message": "connected",
        "current_readback_a": 0.0,
        "voltage_readback_v": 15.0,
        "mode": "OFF",
        "status": { "idn": "DELTA,...", "device_max_current_a": 400.0 }
      }
    ]
  }
}
```

### `COMMAND_START_PSU`

Starts the PSU service subprocess. The supervisor probes devices first; if the probe fails, the service is not started. In live-signal mode, the supervisor also verifies that the named signal exists in the active acquisition config.

**Request payload:**

```json
{
  "input_signal_id": "__simulated_device_current__",
  "target_current_a": 25.0,
  "ramp_rate_a_per_s": 5.0,
  "tick_rate_hz": 10.0,
  "output_enabled": false,
  "safe_current_a": 0.0,
  "devices": [
    {
      "device_id": "psu-1",
      "device_type": "sm15",
      "max_output_current_a": 400.0,
      "share_weight": 1.0,
      "device_options": {
        "host": "192.168.0.50",
        "voltage_compliance_v": 15.0,
        "watchdog_ms": 1000
      }
    }
  ]
}
```

**Response:** `{ "ok": true/false, "status": {...}, "error": "..." }`

**Error keys:**

| Error prefix | Meaning |
|---|---|
| `invalid_psu_request:` | Payload validation failed (bad field type, missing required field) |
| `psu_connection_failed:` | `probe_psu_devices` returned a failure for one or more devices |
| `psu_requires_active_acquisition` | Live-signal mode requested but acquisition is not running |
| `unknown_psu_signal:` | `input_signal_id` not found in the active acquisition config |

### `COMMAND_PSU_CONTROL`

Sends a runtime control command to the running PSU service via its inter-process queue. Returns immediately with the current status snapshot; the command is applied on the next service tick.

**Request payload:**

```json
{
  "action": "update",
  "payload": {
    "target_current_a": 50.0,
    "ramp_rate_a_per_s": 2.0,
    "output_enabled": true
  }
}
```

**Actions:**

| `action` | `payload` fields | Effect |
|---|---|---|
| `"hold"` | _(none)_ | Freeze at current setpoint -> `HOLD` state |
| `"resume"` | _(none)_ | Return to ramping -> `TRACKING` state |
| `"update"` | `target_current_a`, `ramp_rate_a_per_s`, `max_output_current_a`, `output_enabled`, `tick_rate_hz` | Mutate session parameters in-flight |
| `"set_output"` | `output_enabled: bool` | Toggle output without changing other parameters |
| `"stop"` | _(none)_ | Immediate fault - output off, state -> `FAULT` |

### `COMMAND_STOP_PSU`

Terminates the PSU service process. Sends SIGTERM, then joins with a 3-second timeout.

**Request payload:** `{ "reason": "operator_stop" }` _(reason is optional)_

---

## UI Integration

The `PsuControlWindow` (`src/ui/psu_window.py`) is a non-modal `QDialog` that polls supervisor status at 250 ms intervals.

**Setup page** - device configuration, signal selection, session parameters, Connect / Start Session buttons.

**Monitor page** - live current cards (Setpoint / Measured / Error), ramp controls, current/voltage/power plot, and two collapsible diagnostic panels:

- **Device Details** - mode, metrics, identity (IDN, host, device limits).
- **SCPI Communication Log** - scrolling log of the last 200 SCPI exchanges from the device transport layer. TX entries are blue, RX green, ERR red. A Clear button resets the log.

The comm log is read from `status["comm_log"]` in the device status sub-dict. It is populated via `transport.comm_log_snapshot()` on every `readback()` call. The UI tracks the last-seen log length and appends only new entries, so no entries are duplicated across polls.

---

## Adding a New Device Type

The registry pattern requires three things: a device class, a factory function, and registration. Validators are optional but recommended.

### Step 1 - Implement the Device Class

Create a subclass of `AbstractPsuDevice`. Place it in a new sub-package under `devices/`:

```python
# src/core/services/psu/devices/mydevice/driver.py
from __future__ import annotations
import logging
from ..base import AbstractPsuDevice, PsuDeviceReadback

logger = logging.getLogger("src.core.services.psu.devices")


class MyDevice(AbstractPsuDevice):
    def __init__(
        self,
        *,
        host: str,
        port: int = 5000,
        max_output_current_a: float,
        timeout_s: float = 2.0,
    ) -> None:
        self.host = str(host)
        self.port = int(port)
        self.max_output_current_a = max(0.0, float(max_output_current_a))
        self.timeout_s = float(timeout_s)
        self.connected = False
        self.output_enabled = False
        self.current_setpoint_a = 0.0
        self._cached_idn: str | None = None

    def connect(self) -> None:
        logger.info("MyDevice connect host=%s port=%d", self.host, self.port)
        # Open TCP connection, send handshake, query device limits.
        # On failure: close any partial handles, re-raise.
        self.connected = True

    def close(self) -> None:
        logger.info("MyDevice close host=%s connected=%s", self.host, self.connected)
        try:
            if self.connected:
                self.enable_output(False)
                # Close transport.
        finally:
            self.connected = False

    def enable_output(self, enabled: bool) -> None:
        self.output_enabled = bool(enabled)
        if not self.output_enabled:
            self.current_setpoint_a = 0.0
        # Send command to device.

    def set_current_reference(self, amps: float) -> None:
        amps = float(amps)
        if abs(amps) > self.max_output_current_a:
            raise ValueError(f"current {amps} A exceeds limit {self.max_output_current_a} A")
        self.current_setpoint_a = amps
        # Send command to device.

    def tick(self, dt_s: float) -> None:
        _ = float(dt_s)
        # Optional: watchdog heartbeat, periodic housekeeping.

    def readback(self) -> PsuDeviceReadback:
        # Query measurements from device. Must NOT drain error queues.
        current_meas = 0.0   # replace with real query
        voltage_meas = 0.0   # replace with real query
        output_on = self.output_enabled
        return PsuDeviceReadback(
            output_enabled=output_on,
            current_setpoint_a=self.current_setpoint_a,
            current_readback_a=current_meas,
            voltage_readback_v=voltage_meas,
            power_readback_w=current_meas * voltage_meas,
            mode="CC" if output_on else "OFF",
            status={
                "connected": self.connected,
                "host": self.host,
                "idn": self._cached_idn,
            },
        )
```

### Step 2 - Write a Factory Function

```python
# src/core/services/psu/devices/mydevice/driver.py (continued)
from typing import Any


def _build_my_device(max_output_current_a: float, options: dict[str, Any]) -> AbstractPsuDevice:
    host = str(options.get("host") or "").strip()
    if not host:
        raise ValueError("host is required for mydevice")
    return MyDevice(
        host=host,
        port=int(options.get("port", 5000)),
        max_output_current_a=max_output_current_a,
        timeout_s=float(options.get("timeout_s", 2.0)),
    )
```

### Step 3 - Write an Options Validator

```python
def _validate_my_device_options(device_options: dict[str, Any], context: str) -> None:
    host = str(device_options.get("host") or "").strip()
    if not host:
        raise ValueError(f"{context}.device_options.host is required for mydevice")
    port = device_options.get("port", 5000)
    try:
        port_int = int(port)
        if not (1 <= port_int <= 65535):
            raise ValueError("out of range")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{context}.device_options.port invalid: {exc}") from exc
```

### Step 4 - Register

Register before the first call to `create_psu_device` or `validate_psu_device_options`. The right place is application startup - for example in the supervisor's initialisation code, or in a `conftest.py` for tests.

```python
from src.core.services.psu.devices import (
    register_psu_device_factory,
    register_psu_device_options_validator,
)
from src.core.services.psu.devices.mydevice.driver import (
    _build_my_device,
    _validate_my_device_options,
)

register_psu_device_factory("mydevice", _build_my_device)
register_psu_device_options_validator("mydevice", _validate_my_device_options)
```

### Step 5 - Use in a Session Payload

Single device:

```json
{
  "command": "start_psu",
  "payload": {
    "input_signal_id": "__simulated_device_current__",
    "target_current_a": 10.0,
    "ramp_rate_a_per_s": 1.0,
    "tick_rate_hz": 10.0,
    "devices": [
      {
        "device_id": "mydevice-1",
        "device_type": "mydevice",
        "max_output_current_a": 50.0,
        "device_options": {
          "host": "192.168.1.100",
          "port": 5000
        }
      }
    ]
  }
}
```

Multi-device group (current distributed by `share_weight`):

```json
{
  "devices": [
    { "device_id": "mydevice-1", "device_type": "mydevice",
      "max_output_current_a": 25.0, "share_weight": 1.0,
      "device_options": { "host": "192.168.1.100" } },
    { "device_id": "mydevice-2", "device_type": "mydevice",
      "max_output_current_a": 25.0, "share_weight": 1.0,
      "device_options": { "host": "192.168.1.101" } }
  ]
}
```

### Step 6 - Write Tests

Use `_FakeTransport` as a pattern (see `tests/unit/psu/test_devices.py`). The key things to test are:

- Connect sequence sends exactly the expected commands.
- `readback()` does not call `SYSTem:ERRor?` or any state-changing query.
- `set_current_reference` rejects out-of-range values.
- `close()` disables output and does not raise on a clean or broken connection.
- Factory and validator reject missing or invalid options.

---

## Error Handling Reference

### Exception Hierarchy

| Exception | Layer | When raised |
|---|---|---|
| `PsuCommunicationError` | Transport | Network connection failures, socket timeouts, send/receive errors |
| `PsuProtocolError` | Transport / Driver | Malformed SCPI responses, empty commands, linebreaks in commands |
| `Sm15CommandError` | Driver | Device returns non-zero error code from `SYSTem:ERRor?` |
| `RuntimeError` | Driver | `verify_remote` check fails (unit not in remote control) |
| `ValueError` | Driver / Registry | Invalid parameters, current out of range, unsupported device type |

All exceptions from `connect()` are caught, cleanup is performed, then the exception is re-raised. The supervisor translates these into `"psu_connection_failed:..."` error strings in the response payload.

### Error Queue Semantics

The SM15K error queue (`SYSTem:ERRor?`) is FIFO and **destructive**: each call returns and removes the oldest entry. This has important implications:

- **Never drain in `readback()`** - a periodic readback that drains the queue will consume errors before the control path can see them, making faults appear intermittent.
- **Use `_flush_error_queue(context)`** immediately after command groups that may produce parser errors. The context string is logged alongside the error, making it easy to identify the offending sequence.
- **Use `_raise_if_error_queued()`** when `poll_errors_after_write=True` to fail fast during development or bring-up.
- **Surface from instance state** - `_last_error_code` and `_last_error_message` are updated by the above calls and included in every `readback()` status dict.

### Bring-Up Checklist

1. Enable `poll_errors_after_write=True` temporarily to get immediate attribution of SCPI errors.
2. Verify that `SYSTem:REMote:CV?`, `SYSTem:REMote:CC?`, `SYSTem:REMote:CP?` all return a value containing `"REM"` after connect.
3. Check `STATus:REGister:B?` bits 0-2 are set when the output is on (confirms remote control is active).
4. Open the SCPI Communication Log panel in the PSU window to see the full TX/RX trace during a connection or ramp.
5. Verify firmware revision matches the manual (P0151). Earlier firmware may reject some query forms.

---

## SM15K SCPI Reference

All commands below are for firmware P0151. The manual is authoritative; this table summarises the commands used by the driver.

| Command | Direction | Description |
|---|---|---|
| `*CLS` | Write | Clear status registers and error queue |
| `*IDN?` | Query | Device identity string |
| `SOURce:CURrent:MAXimum?` | Query | Hardware positive current limit (A) |
| `SOURce:VOLtage:MAXimum?` | Query | Hardware voltage limit (V) |
| `SOURce:CURrent:NEGative:MAXimum?` | Query | Hardware sink current limit (A) |
| `SYSTem:REMote:CV REMote` | Write | Set voltage-source control to remote (Ethernet) |
| `SYSTem:REMote:CC REMote` | Write | Set current-source control to remote |
| `SYSTem:REMote:CP REMote` | Write | Set power-source control to remote |
| `SYSTem:REMote:CV?` | Query | Query CV remote status; expected `REMOTE` |
| `SYSTem:REMote:CC?` | Query | Query CC remote status |
| `SYSTem:REMote:CP?` | Query | Query CP remote status |
| `SYSTem:RSD OFF` | Write | Disable Remote Shutdown (RSD) default state |
| `SOURce:VOLtage <NR2>` | Write | Set compliance voltage |
| `SOURce:CURrent <NR2>` | Write | Set positive current setpoint |
| `SOURce:CURrent:NEGative <NR2>` | Write | Set sink current setpoint |
| `OUTPut ON\|OFF` | Write | Enable or disable output |
| `OUTPut?` | Query | Returns `1` (ON) or `0` (OFF) |
| `MEASure:CURrent?` | Query | Measured output current (A) |
| `MEASure:VOLtage?` | Query | Measured output voltage (V) |
| `STATus:REGister:A?` | Query | Operating mode register (bit 0=CV, 1=CC, 2=CP) |
| `STATus:REGister:B?` | Query | Remote control status (bits 0-2 = Rem CV/CC/CP) |
| `SYSTem:ERRor?` | Query | Oldest queued error: `<code>,"<message>"` |
| `SYSTem:COMmunicate:WATchdog SET,<NR1>` | Write | Enable watchdog with timeout in ms (20-10000) |
| `SYSTem:COMmunicate:WATchdog?` | Query | Query watchdog state; resets the timer |
| `SYSTem:COMmunicate:WATchdog STOP` | Write | Disable watchdog |

**Notes:**

- Commands are terminated with LF (0x0A). The default TCP port is 8462.
- `SYSTem:ERRor?` returns `0,"No error"` when the queue is empty. A non-zero code means a prior command failed.
- The allowed values for `SYSTem:REMote:CV|CC|CP` are `REMote` and `Local` (short forms: `REM`, `LOC`). `Ethernet` and `Front` are documented only as explanatory equivalents in some manual editions and are not the canonical tokens.
- `STATus:REGister:A?` and `STATus:REGister:B?` bit layouts are firmware-dependent. Verify against the P0151 manual appendix for your hardware revision.
