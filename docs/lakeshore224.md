# LakeShore Model 224 Temperature Monitor Driver

## Overview

The LakeShore Model 224 is a 12-channel temperature monitor supporting diodes, platinum RTDs, and NTC RTDs. This driver provides full integration with the labdaq system.

## Key Features

- **12 Input Channels**: A, B, C1-C5, D1-D5
- **Per-Input Configuration**: Each input can have independent sensor type, range, and curve settings
- **Multiple Readout Types**: Temperature (K or °C) and sensor units (resistance/voltage)
- **Shared User Curves**: Curves 21-59 can be assigned to any input
- **Rate-Limited Communication**: Built-in pacing for ethernet socket stability
- **Dual Readout Support**: Multiple signals can reference the same physical input with different readouts

## Channel Naming

| Input | Index | Description |
|-------|-------|-------------|
| A     | 0     | Input A     |
| B     | 1     | Input B     |
| C1    | 2     | Input C1    |
| C2    | 3     | Input C2    |
| C3    | 4     | Input C3    |
| C4    | 5     | Input C4    |
| C5    | 6     | Input C5    |
| D1    | 7     | Input D1    |
| D2    | 8     | Input D2    |
| D3    | 9     | Input D3    |
| D4    | 10    | Input D4    |
| D5    | 11    | Input D5    |

## Sensor Types

| Type | Code | Description |
|------|------|-------------|
| Disabled | 0 | Input disabled |
| Diode | 1 | Silicon diode sensors |
| Platinum RTD | 2 | Platinum RTD sensors |
| NTC RTD | 3 | NTC RTD sensors |

## Configuration

### Device-Level Options

```yaml
devices:
  - id: temp_monitor
    driver_hint: lakeshore224
    resource: TCPIP::192.168.1.100::7777::SOCKET
    options:
      read_strategy: auto        # auto, force_bulk, force_individual
      bulk_threshold: 3          # Number of channels to trigger bulk read
      curve_policy: verify       # ignore, verify, set
      missing_curve_policy: warn_only  # fail, fallback_to_sensor_units, warn_only
      status_enabled: false      # Enable RDGST polling
      status_period_s: 1.0       # Status poll interval
      min_inter_command_delay_s: 0.05  # Rate limiting for socket stability
```

### Signal-Level Options

```yaml
signals:
  - id: temp_A
    device: temp_monitor
    channel: A
    rate_hz: 1.0
    read:
      sensor_type: Diode         # Diode, Platinum RTD, NTC RTD, Disabled
      autorange: true            # Enable autorange
      range: "2.5 V"             # Manual range (when autorange=false)
      compensation: false        # Current reversal for RTDs
      readout: temperature_K     # temperature_K, temperature_C, sensor_units
      use_existing_curve: true   # Don't modify curve assignment
      curve_number: 0            # 0=none, 1-20=standard, 21-59=user
```

### Ranges by Sensor Type

**Diode:**
- 2.5 V (code 0)
- 10 V (code 1)

**Platinum RTD:**
- 10 Ω (code 0)
- 30 Ω (code 1)
- 100 Ω (code 2)
- 300 Ω (code 3)
- 1 kΩ (code 4)
- 3 kΩ (code 5)
- 10 kΩ (code 6)

**NTC RTD:**
- 10 Ω to 100 kΩ (codes 0-8)

## Curve Configuration

### Curve Numbers

- **0**: No curve (sensor units only)
- **1-20**: Standard factory curves
- **21-59**: User-uploaded curves (via Lake Shore Curve Handler)

### Curve Policies

| Policy | Behavior |
|--------|----------|
| `ignore` | Don't touch curve settings on instrument |
| `verify` | Check that instrument curve matches config, warn/fail if mismatch |
| `set` | Write INCRV command to set curves at acquisition start |

### Missing Curve Policies

| Policy | Behavior |
|--------|----------|
| `fail` | Raise error if temperature readout has no curve |
| `fallback_to_sensor_units` | Log warning, readings may be raw |
| `warn_only` | Log warning, use existing instrument setting |

## Dual Readout Example

Read both temperature and raw sensor units from the same input:

```yaml
signals:
  - id: temp_A_kelvin
    device: temp_monitor
    channel: A
    rate_hz: 1.0
    read:
      readout: temperature_K
      use_existing_curve: true

  - id: temp_A_raw
    device: temp_monitor
    channel: A
    rate_hz: 1.0
    read:
      readout: sensor_units
```

## Read Strategies

| Strategy | Description |
|----------|-------------|
| `auto` | Use bulk when channels ≥ bulk_threshold |
| `force_bulk` | Always use `<CMD>? 0` (returns all 12 values) |
| `force_individual` | Always query each channel separately |

## Communication Notes

### Ethernet Socket Considerations

The Model 224's ethernet interface is sensitive to:
- **Pacing**: Too-fast command sequences can cause timeouts
- **Session count**: Only one active connection at a time

The driver implements:
- Minimum inter-command delay (default 50ms)
- Single query-response semantics (no parallel reads)

### VISA Resource String Examples

```
TCPIP::192.168.1.100::7777::SOCKET   # Ethernet
GPIB0::12::INSTR                      # GPIB
ASRL3::INSTR                          # Serial
```

## Status Flags (RDGST)

When `status_enabled: true`, the driver polls input status and includes flags in sample metadata:

| Bit | Flag | Description |
|-----|------|-------------|
| 0 | invalid_reading | Reading is invalid |
| 4 | temp_underrange | Temperature below range |
| 5 | temp_overrange | Temperature above range |
| 6 | sensor_zero | Sensor at zero |
| 7 | sensor_overrange | Sensor above range |

## Utility Methods

### Refresh Curve Catalog

Query curve headers from the instrument:

```python
driver = Lakeshore224Driver(device_id, session)
catalog = driver.refresh_curve_catalog(slots=range(21, 60))
# Returns: {21: {"name": "CX-1050", "serial": "12345", ...}, ...}
```

### Query Input Status

```python
status = driver.get_input_status("A")
# Returns: {"invalid_reading": False, "temp_underrange": False, ...}
```

### Query Input Type

```python
intype = driver.get_input_type("A")
# Returns: {"sensor_type": "Diode", "autorange": True, ...}
```

## Differences from Model 218

| Feature | Model 218 | Model 224 |
|---------|-----------|-----------|
| Inputs | 8 (1-8) | 12 (A, B, C1-C5, D1-D5) |
| Sensor Config | Per-group (1-4, 5-8) | Per-input |
| User Curves | Fixed slots 21-28 | Shared slots 21-59 |
| Bulk Read | 8 values | 12 values |
| Ethernet | Less sensitive | Needs pacing |

