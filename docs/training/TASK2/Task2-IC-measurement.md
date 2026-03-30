# TASK2: Critical Current Measurement of the Sample Using Manual PSU Ramp

## Goal

This task demonstrates how to configure LabDAQ for a critical current measurement of the sample and perform a manual current ramp while monitoring the voltage response of the measured sections.

The goal is to confirm that:

- The rack is powered correctly and all required instruments are operational
- The DMMs are connected to the software and configured correctly
- The sample voltages, shunt voltage and overall voltage are read and stored correctly in the output CSV
- The software-derived current from the shunt voltage is calculated correctly
- The V-I plots are configured correctly for the individual sections and the overall sample
- Users can identify the onset of the transition region from the live V-I curves
- Quench protection is verified on the designated DMM and disarmed on the others as required for the demonstration
- The PSU setup is configured correctly for manual ramping in master-slave parallel mode

In this task, the sample is already prepared in the cryostat and connected to the DMMs appropriately. The rack wiring, GPIB connections and Ethernet connections are already in place. Focus on powering the system, configuring LabDAQ and performing the measurement.

The current will be inferred from the shunt voltage using the `shunt_current` plugin. The section and overall voltage signals will then be paired with the current signal using the `voltage_current_scatter` plugin to generate live V-I plots.

## Experiment Overview

We are going to be testing Bahar's sample in the cryostat. The sample is already prepared and connected to the DMMs. The rack is already wired and ready for the measurement.

The layour of the sample is depicted below:

![img_2.png](img_2.png)

![img_3.png](img_3.png)

We are using two SM1500 400A power supplies and a 150mV / 1000A shunt resistor.

---

## Required Materials

### Hardware
- [ ] Rack with the full measurement setup
- [ ] Sample installed in cryostat
- [ ] 2x SM1500 400A power supplies
  - Connected in master-slave parallel mode
- [ ] DMMs connected to the sample voltage taps, shunt and overall voltage
- [ ] Ethernet and GPIB connections between instruments and control computer
- [ ] Lab computer

### Software
- [ ] LabDAQ
  - Available in the shared drive: `\\cernbox-drive\project\e\epmagnetsrd\03- Lab Equipment\DAQ-Software\LabDAQ`

---

# Procedure

## 1. Review the Measurement Scope

In this task, we will measure the critical current behavior of the sample by ramping the PSU current manually and monitoring the voltage response of the sample sections.

The main idea is:

- Read DC voltage from all relevant DMM channels
- Read shunt voltage and convert it into current using `shunt_current` plugin
- Pair each section voltage with the recalculated current to obtain live V-I curves
- Observe when the section curves begin to depart from the superconducting state and enter the transition region

The users should build the LabDAQ configuration themselves so that it reaches the required structure for the measurement.

---

## 2. Start the Rack

Before opening the software, power up the full measurement rack.

### Steps
1. Turn on the general rack power switch
2. Turn on PSU 1
3. Turn on PSU 2
4. Turn on all required DMMs
5. Wait until all instruments have completed their startup sequence
6. Verify that the instruments are reachable from the control computer

The rack is already wired, so no re-cabling is required for this task.

---

## 3. Verify the Instrument Connections

The devices are already connected via Ethernet and GPIB. Before configuring signals in LabDAQ, verify that the instruments can be detected by the software.

### Steps
1. Open `Labdaq.exe`
2. Go to the `Configurator` tab
3. Open the `Devices` section
4. Use `Scan for devices` to verify that the instruments are visible
5. Compare the detected devices with the expected setup

Expected instrument types in this measurement include:

- Keithley DMM6500
- Keithley DMM7510
- HP 34401A

You should identify which instruments correspond to:

- Section voltage taps (written on the wires)
- Shunt voltage
- Overall voltage

---

## 4. Install or Verify LabDAQ

Install or verify the availability of LabDAQ on the control computer.

### LabDAQ
LabDAQ is the software used for the data acquisition and live visualization.

- Source path: `\\cernbox-drive\project\e\epmagnetsrd\03- Lab Equipment\DAQ-Software\LabDAQ`
- Use the latest version available
- Drag and drop the LabDAQ folder to the desktop if needed
- Launch `Labdaq.exe`

If LabDAQ is already available on the machine, verify that it starts correctly.

---

## 5. Add the Devices in LabDAQ

Now add the instruments required for the critical current measurement - use the `Scan for devices` button to detect the instruments automatically.

### Name your devices
Double click on the device to open its configuration, then assign a unique name. The devices have numbers - eg. 10 etc, which correspond to the address (for IP: 192.168.1.**10**, for GPIB1::**10**)
#### Reference manual steps
1. Go to `Configurator > Devices`
2. Add each DMM manually or use detected devices from the scan
3. For each device, define:
   - Device ID
   - VISA resource string
   - Driver type

Finally, use `Test all devices` to verify communication.
### Device checklist
- [ ] Add all Ethernet DMMs
- [ ] Add all GPIB DMMs
- [ ] Assign clear and consistent IDs
- [ ] Test communication successfully

![img.png](img.png)


### Notes
Good practice is to use a consistent naming convention for the devices, for example:
- `dmm10`
- `dmm12`
- `dmm13`
- `dmm14`
- `dmm15`
- `dmm16`
- `dmm17`
- `dmm5_agilent`
- `dmm6_agilent`

---

## 6. Add the Signals

Once the devices are added, configure the voltage signals that will be acquired during the measurement.

The setup typically includes:

- Section voltages
- Shunt voltage
- Overall voltage

### Steps
1. Go to `Configurator > Signals`
2. To simplify the configuration, you can use `Add All Channels` to add all channels at once
3. Then go over the signals and edit the settings as needed.
4. Use `Test all signals` to verify readout

### Signals to create (example names)
- `section0_v`
- `section1_v`
- `section2_v`
- `section3_v`
- `section4_v`
- `section5_v`
- `section6_v`
- `shunt_v`
- `overall_v`

You can use the default settings for each signal.

### Checklist
- [ ] All section voltage signals added
- [ ] Shunt voltage signal added
- [ ] Overall voltage signal added
- [ ] All signals read correctly

![img_1.png](img_1.png)
---

## 7. Adding the Processing Plugins

After the raw voltage signals are configured, add the plugins required to derive the current and generate the V-I curves.

There are two main plugin steps in this task:

- Convert `shunt_v` to current using `shunt_current`
- Pair each voltage signal with `shunt_i` using `voltage_current_scatter`

Note: All plugins also produce signals, so you can wire plugin outputs to other plugin inputs - and that's exactly what we do here.

![img_4.png](img_4.png)

---

### Configure the Shunt Current Plugin

The current is not read directly from a current source in this task. Instead, it is derived from the measured shunt voltage.

### Steps
1. Go to `Configurator > Plugins`
2. Add a new plugin of type `shunt_current`
3. Select `shunt_v` as input
4. Define output signal `shunt_i`
5. Set shunt resistance to the correct value - we have shunt resistor with **150mV** at **1000A**

![img_9.png](img_9.png)
---

### Configure the V-I Scatter Plugins

Now add the plugins that combine voltage and current into live V-I traces.

These plugins should be added for: overall voltage vs current and each section voltage vs current
Example naming convention:
- `overall_vi`
- `section0_vi`
- `section1_vi`
- `section2_vi`
- `section3_vi`
- `section4_vi`
- `section5_vi`
- `section6_vi`



### Steps
1. Add a new `voltage_current_scatter` plugin
2. Select the appropriate voltage signal and `shunt_i` as inputs
3. Define the output signal ID
4. Set the matching tolerance
5. Repeat for all sections and the overall channel

Recommended parameters: `match_tolerance_s: 0.25` for measurements at 1Hz rate.

![img_6.png](img_6.png)

---

## 8. Add the Plots

Once the raw and processed signals are available, configure plotting in the Plots tab.

### Steps
1. Go to the plot configuration section
2. Add plots manually or use `Autogenerate plots` if suitable
3. Rename the plots clearly if needed - make sure the X and Y labels match the expected data.

You can also mix multiple signals on one plot - for example you can put all voltage readouts to one plot for comparison. This is up to you.

---

### Add Groups

To keep the UI organized, create groups for the signals and plots.

The signals should be grouped into:

- Critical current / V-I curves
- Raw measurement channels and supporting signals

### Steps
1. Open the groups configuration
2. Create one group for the V-I curves
3. Create one group for the raw voltages and current-related channels
4. Assign the relevant signals and plots to the appropriate groups

![img_7.png](img_7.png)

---

## 9. Dry Run to Verify LabDAQ Setup

1. Go to the home menu
2. Click `Start Acquisition`
3. Verify that all raw and processed signals are updating
4. Verify that data is being written to CSV
5. Stop the dry acquisition

---

## 10. Verify Quench Protection

For this demonstration:

- One DMM should keep quench protection enabled
- On the other DMMs, the quench protection script must be disarmed (to disarm, set the values to low level, trigger the quench detection with noise and once it triggers, click "exit" on screen)

![img_10.png](img_10.png)

### Steps
1. Identify which DMM is responsible for the quench protection monitoring
2. Verify the quench protection setup
   - Responsible DMM has script quench detection script running
   - The quench DMM has a COM cable connected to the trigger blue box
   - The trigger blue box is connected to the interlock of the master PSU (see 11.).

Verify that the quench protection works end to end:
1. Trigger a quench condition by introducing voltage to the quench DMM
2. Check that the trigger box light turns to red
3. Verify the interlock triggered - RSD LED turns red when interlock is triggered (disabled output)
---

## 11. Configure the PSU Setup

The current source for this task is formed by two SM1500 400A power supplies connected in master-slave parallel mode.

The manual ramp should only be performed from the master PSU.

Verify that:
- Both PSUs are powered on
- The master-slave parallel configuration is active (The slave PSU has Remote CC and Remote CV LEDs on)
- The interlock (red RSD led) is off - this requires the quench protection to be running on the quench detection DMM.
  - Note: we have two PSUs with individual interlocks, so you need to connect the quench protection to the interlock of the master PSU, and the slave PSU needs to have the blind interlock in place to keep it active.
- Small manual ramp on the master PSU is working correctly, and the power output is being split evenly between the two PSUs.

Note: You need to turn on Output via the button on the PSU front panel to enable the output. The PSUs will not output current until this is done!

---

## 12. Final Pre-Measurement Checks

Before starting the current ramp, perform a final verification.

### Checklist
- [ ] Rack power is on
- [ ] PSUs are on and configured correctly
- [ ] DMMs are on and communicating
- [ ] When starting the acquisition for a test from labdaq, the readings are shown on the live plots
- [ ] CSV data write works
- [ ] Quench protection state is verified
- [ ] Sample is ready in the cryostat
- [ ] Operators understand which PSU is used for ramping

---

## 13. Run the Experiment

Now start the live acquisition in LabDAQ and verify again that you get correct readings, check also if a small ramp is visible and correct in the current signal plot.
At this point, the system should be ready for the manual current ramp.

### Cooldown

**!!! IMPORTANT - USE PROTECTIVE EQUIPMENT - GLASSES, GLOVES, LAB SHOES! !!!**

Once the acquisition is started, you can cool the sample down. Use the provided dewar and pout LN2 into the cryostat.

You can also supply a small amount of current to the system at this point to observe the superconductive transition behavior. The voltage signals should drop close to zero.


### Perform the Manual Current Ramp

Once we reach the superconducting state, we can perform the manual ramp. 

Use the master PSU front panel and gradually increase the current from 0 to the point where the transition-like behavior becomes visible in the V-I curves.

*Note: You can right-click a plot to save it as PNG - e.g. once you see the transition*

### Steps
1. Begin from zero current or the approved initial current
2. Increase current manually using master PSU
3. Observe the shunt-derived current in LabDAQ
4. Monitor all section voltage traces for the onset of resistive behavior
5. Observe the `sectionX_vi` and `overall_vi` plots
6. Continue ramping carefully until the transition-like V-I behavior becomes visible
7. Ramp back to zero current

Optionally, you can also verify that the quench protection is working correctly by triggering it with a higher input current.

---

## 14. Review the Goals

At the end of the measurement, revisit the goals from the beginning of the document and verify that all points were fulfilled.

Questions to confirm:
- Did the users successfully configure the LabDAQ setup themselves?
- Were all required devices and signals added correctly?
- Was the shunt current calculated correctly?
- Were the V-I curves generated correctly?
- Were the groups organized properly?
- Was the quench protection state set correctly?
- Did the live V-I curves show the expected transition characteristics?

You can also:

- Save the configuration file for reuse
- Export screenshots of the V-I curves
- Estimate the critical current more quantitatively in postprocessing

---