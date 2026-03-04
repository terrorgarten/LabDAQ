# LakeShore Model 224 Temperature Monitor Driver

## Overview

LakeShore 224 support in LabDAQ is input-centric. The device has 12 physical inputs (`A`, `B`, `C1`-`C5`, `D1`-`D5`), and `INTYPE`, `DIOCUR`, and `FILTER` are all configured per physical input.

If multiple signals reference the same input, their input-programming options must match.

## Sensor Types (INTYPE)

| Label | Code |
|---|---|
| Disabled | 0 |
| Diode | 1 |
| PTC RTD (Platinum) | 2 |
| NTC RTD (Cernox) | 3 |

## Device-Level Options

These remain global:

- `read_strategy` (`auto`, `force_bulk`, `force_individual`)
- `bulk_threshold`
- `curve_policy` (`ignore`, `verify`, `set`)
- `missing_curve_policy` (`fail`, `fallback_to_sensor_units`, `warn_only`)
- `disable_unused_inputs`
- `verify_input_programming`
- `status_enabled`, `status_period_s`
- `min_inter_command_delay_s`

## Signal-Level Options

Per signal (merged per input with consistency checks):

- `sensor_type`
- `preferred_units` (`Kelvin`, `Celsius`, `Sensor`)
- `autorange` (RTD only)
- `range`
- `compensation` (RTD current reversal)
- `diode_current` (`10 uA`, `1 mA`) for diode only
- `filter_on`, `filter_points` (2..64), `filter_window` (1..10)
- `readout` (`temperature_K`, `temperature_C`, `sensor_units`)
- `use_existing_curve`, `curve_number`

### Diode Current Ordering

When `sensor_type=Diode`, the driver writes `DIOCUR` after `INTYPE` because setting diode type resets current to `10 uA`.

## Example

```yaml
devices:
  - id: temp_monitor
    driver_hint: lakeshore224
    resource: TCPIP::192.168.1.100::7777::SOCKET
    options:
      read_strategy: auto
      curve_policy: verify
      missing_curve_policy: warn_only
      disable_unused_inputs: true
      verify_input_programming: true
      min_inter_command_delay_s: 0.05

signals:
  - id: temp_A
    device: temp_monitor
    channel: A
    unit: ""
    read:
      mode: single
      rate_hz: 1.0
      batch_size: 1
      options:
        sensor_type: PTC RTD (Platinum)
        preferred_units: Kelvin
        autorange: true
        compensation: true
        filter_on: false
        filter_points: 8
        filter_window: 10
        readout: temperature_K
        use_existing_curve: true

  - id: raw_A
    device: temp_monitor
    channel: A
    unit: ""
    read:
      mode: single
      rate_hz: 1.0
      batch_size: 1
      options:
        sensor_type: PTC RTD (Platinum)
        preferred_units: Kelvin
        autorange: true
        compensation: true
        filter_on: false
        filter_points: 8
        filter_window: 10
        readout: sensor_units
```
