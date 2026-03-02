# Labdaq TODO
Presentation
- three steps 1 readout 1.1 lakeshore + calibrates 2 control devices 3 verif test perf .. docs
- Show what drivers have and what needs to be added, show plan, concrete ids to verify it fits the needs
- Use graphs or sth not ljke list, show pics of devices, use colors, done in prog planned etc..; crosscheck; agilents?? do peoples use.
- Second block lake shore on read side
- Lakeshore:
  - What settings?
- PSU; magna deltas and new in blue racks lambdas
- Come up with plan on impl drivers for these which should go first
- Missing config for DMMs - autozero, digits. 


## Bugs

- On close devices stay in vx11 mode - is freeing on exit ok? Sometimes on remove device it doesnt find them again unless restarting labdaq. It manifests by not running the loadign animation but directly says 0 devices in the modal. 
- Old demo plugins - remove multiply, fix scale - scale needs proper UI for entering the parameters.



## Features 
- UI should also show readout type in the signals list (DCV, ACV, Ohm etc)
- Lakeshore calibration support - this needs to be a plugin implementation using existing curves (to be provided)
- Agilent/HP drivers - reuse from old DAQ
- For signals that are processed (not direct from hardware channel), we should store a flag in the csv export to indicate its processed, not raw data. 

## Device extensibility - Recommendations for Improvement

### 1. Schema-Based UI Generation
**Issue**: Adding a new specific setting (like "Sensor Type") requires editing `config_editor.py`.
**Solution**: Drivers should return a UI Schema (e.g., JSON Schema or a custom `Parameter` list) in `get_capabilities`. The UI should auto-generate form fields based on this schema.
*   *Benefit*: Zero-code UI support for new drivers.

### 2. Auto-Discovery of Drivers
**Issue**: Manual modification of `registry.py`.
**Solution**: Use Python's `pkgutil` or `importlib.metadata` entry points to discover drivers in the `src.drivers` package automatically on startup.
*   *Benefit*: True "drop-in" driver support.

### 3. Capability Flags
**Issue**: `config_editor.py` has `if "daq6510" in driver_name:` hacks.
**Solution**: Define standard capability flags in `get_capabilities`, e.g., `supports_scanning`, `supports_buffering`, `grouped_channels_constraint`.
*   *Benefit*:Removes driver-specific logic from the generic UI.

### 4. Advanced Validator Feedback
**Issue**: Validation logic errors only appear at runtime/config time via exceptions.
**Solution**: Add a `validate_configuration(settings)` method to `BaseReadDevice` that the UI can call *before* applying settings, returning user-friendly error messages (e.g., "Channel 1 and 2 must share the same sensor type").




## SUMMARIES
- (no items listed)

## PLOTS
- [ ] Plot numbers jumping esp with multi signal
- [ ] Plot numbers with dots on 1000s for readibility - 1.000.000.000.....
- [ ] Window size and history views - or showing full signal? Study and implement [HIGH PRIO]


## PLUGINS/SIGNALS
- [ ] Remove fake plugins
- [ ] Signal id rename -> change everywhere in plugins plots etc

## DRIVERS
- [ ] Agilents / HPs - reuse from old DAQ

## GENERAL/CONFIG
- [ ] Scan is taking too long - lower timeouts?

## PSU
- [ ] ... tbd low prio
- [ ] Dont allow empty stsrt
- [ ] Auto perform checks of signals before acq starts

---

## Wero
- Agilents
- Lakeshore
- Csv in columns

- PSU not prio for werka

---

## NOTES
- Groups
- Signals get grouped; with per group
- Custom config file format to be opened by labdaq
- As first chars so that orders by date
- Flush every ... explain and show
    - Or self optimized
- Multiplot - turn off one - on hover it still shows - shouldnt show when one signal is turned off
- Live plotting - show full signal
- Window size and history views
    - -> ???
- Plotting - dynamic sci notation for the numbers? See old daq
- Csv format should have info about raw vs processed signal
- Csv should have header with detsils about setup (dump yaml config)
- On close devices stay in vx11 mode - is freeing on exit ok?
- Signal id rename -> change everywhere in plugins plots etc
- Live plotting - show constants lines/signal
- Testing devices - freezes when device fails

## BUGS
- 7510 foesnt auto add channels
    - -> capabilities broken
