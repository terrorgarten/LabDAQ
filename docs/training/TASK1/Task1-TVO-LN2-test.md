# TASK1: TVO Sensor Measurement Validation Using Liquid Nitrogen Dip

## Goal

This task validates TVO sensor temperature measurement using a liquid nitrogen dip test. The goal is to confirm that:

- Sensor is connected to Lakeshore 218, integrated in the software and configured correctly
- Calibration data is prepared and loaded into the `tvo_temp_resistance` plugin and Lakeshore 218 correctly
- Software reads resistance, converts it to temperature correctly and stores the data in the output CSV.
- The measured temperature approaches the expected liquid nitrogen temperature of about `77.3 K`

We will be reading resistance from the Lakeshore 218. This is because we will also retain the raw data for further analysis - or incase the sensor calibration was mismatched, we would still be able to correct this in postprocessing. 

In order to display Kelvin values on the Lakeshore 218 display, we will upload the LUT curve file onto the device. This is only done to convert the resistance reading into Kelvins on the device screen, but the actual software readout remains resistance.

---

## Required Materials

### Hardware
- [ ] TVO sensor (s)
  - Provided by Matej
- [ ] Lakeshore 218, Lab computer, GPIB connection from computer to Lakeshore 218
  - Use Eino's setup
- [ ] Liquid Nitrogen. As a temporary cryostat, there is a plastic box available (ask Eino)
![img_8.png](img_8.png)


### Software
- [ ] VS Code
- [ ] Lakeshore Curve Handler
  - [Download from here](https://www.lakeshore.com/resources/software/curve-handler)
- [ ] LabDAQ
  - Available in the shared drive `\\cernbox-drive\project\e\epmagnetsrd\03- Lab Equipment\DAQ-Software\LabDAQ`
- [ ] Calibration PDF for the selected TVO sensor
    - Can be found in the shared drive - find the correct one matching your sensor serial number: `\\cernbox-drive\project\e\epmagnetsrd\03- Lab Equipment\Temperature sensors\FT TVO Temp. Sensors`

### Input Files
- TVO sensor calibration PDF
- Example `.xls.340` file from `\\cernbox-drive\project\e\epmagnetsrd\03- Lab Equipment\Temperature sensors\FT TVO Temp. Sensors\Lakeshore Curve files\26-2021-11-25`
- Existing `tvo_temp.py` plugin source

# Procedure

## 1. Select the TVO Sensor

Select one (or more) TVO sensor(s) for validation. The most of this tutorial is written for one single sensor but you can ofcourse use more. You will just need to repeat some of the steps. Additionally, locate the corresponding calibration PDF in the shared drive - find the correct one matching your sensor serial number: `\\cernbox-drive\project\e\epmagnetsrd\03- Lab Equipment\Temperature sensors\FT TVO Temp. Sensors`

---

## 2. Set Up the Hardware

### Connect Lakeshore 218 to the Lab Computer

For this experiment, we will be using Eino's setup - it is already connected to the computer via GPIB.
Make sure that the cables are connected end to end and you can detect the device from the computer. You can use the
NI MAX application to verify the GPIB VISA connections - or LabDAQ: Configuration tab > Devices > Scan for devices button.

### 2.2 Connect the TVO Sensor
Connect the selected TVO sensor to Lakeshore 218. Eino's setup has the connection wired out into the thermal shield of the 
demonstrator coil, so just connect the sensor(s) to one of the outlets.

![img_9.png](img_9.png)

---

## Install Required Software

Install or verify the availability of the following tools:

### Code / text editor
You can use [VS Code](https://code.visualstudio.com/Download), Spyder or any other code editor. Notepad will also do, but standard code editors are recommended.

### Lakeshore Curve Handler
Used to inspect and upload the LUT / curve file to the Lakeshore 218. Download from [Lakeshore website](https://www.lakeshore.com/resources/software/curve-handler)

### LabDAQ
LabDAQ is the software Matej made for the data acquisition
- Source path: `\\cernbox-drive\projects\e\epmagnetsrd\03- Lab Equipment\DAQ-Software\LabDAQ`
- Use the latest version available
- Drag and drop the LabDAQ folder to the desktop
- Launch `labdaq.exe`

---

## Prepare the TVO Sensor Calibration Data

Since we are using a new sensor that we don't have the calibration data yet in LabDAQ plugin or in the Lakeshore-compatible LUT table, we need to parse out the data from the calibration PDF document and prepare the following:
We will be working with TVOs here - each TVO has its own specific calibration curve, which is usually split into three
sections, each defined by a 7th order polynomial. The sections are commonly defined by the following resistance thresholds:
- 3.5 K - 8 K
- 8 K - 80 K
- 80 K - 300 K
---

## Add the calibration curve to the `tvo_temp` Plugin

LabDAQ uses runtime plugins now. That means that in the LabDAQ folder, you will find a subfolder called `plugins`, where you can edit or add the sources to the plugins used.
These are then loaded at runtime to the Configuration > Plugins tab.

For the TVO sensors, the plugin TVO-related plugins are:
- `tvo_resistance` - takes resistance value as input and fits it to the calibration polynomial - this is useful for Lakeshores
- `tvo_temp` - takes in two signals on input - voltage and current - and uses these to calculate resistance and fit the curve. This plugin can also get a fix current value, which is handy if you have an external current source that is set to some constant value.

You should add the calibration data only to the `tvo_temp` plugin. The other TVO related plugins take data from this file.

### Steps
1. Find the folder with LabDAQ software on your desktop
2. Navigate to `plugins` folder
3. Open `tvo_temp.py`
4. Locate the `_TVO_CALIBRATION_DATA_RAW` dictionary (line 22)
5. Add a new entry for the selected sensor - copy the polynomial coefficients from the calibration sheet to the code. You can use the placeholder bellow and just change the values.
6. Save the file, restart LabDAQ and verify that the new sensor is now available:
   - Configurator tab > Plugins > Add Plugin button > Plugin type dropdown > Select `tvo_resistance_temp`
   - Check that the new sensor is listed in the `TVO Serial Number` dropdown menu

Example placeholder:
```text
"26-2021-11-25-1": {                        # <-- Sensor serial number
        "thresholds": [2042.2, 1331.36],    # <-- Thresholds for the three polynomials
        "coeffs": [                         # <--- Polynomial coefficient values
            [
                -1.537932915543371,
                49.819853718318534,
                -313.2991136341029,
                1274.7265679434283,
                -2572.369849887132,
                2657.524085207821,
                -749.3109721621692,
            ],
            [
                529.4783615632715,
                -6291.316764763459,
                30198.529092965415,
                -74949.8046946708,
                102125.32802866974,
                -72494.31335171137,
                21302.4625026179,
            ],
            [
                363191.3977775937,
                -2566816.1676057433,
                7542679.198581987,
                -11794922.891558668,
                10351163.81483036,
                -4833056.823920836,
                938092.7814895861,
            ],
        ],
    },
```

## Prepare and upload the .curve file to the Lakeshore 218 device

Goal in this step is to format the data from the PDF calibration sheet into lakeshore-compatible LUT table.

Such file has the following structure:
```text
Sensor Model:   TVO
Serial Number:  115-2025-03-14-14
Data Format:    3      (Ohms vs. Kelvin)
SetPoint Limit: 300      (Kelvin)
Temperature coefficient:  1 (Negative)
Number of Breakpoints:   116

No.   Units (Ohm)  Temperature (K)

1. 4306.63 3.5044
2. 4296.15 3.51608
3. 4286.28 3.5271
4. 4276.98 3.53767
5. 4267.73 3.54827
...
116. 975.59 285.819
```
The TVO calibration sheets, as discussed above, are split into three more granular sections. Here, we will simply merge the static values into one block, totaling 116 entries.

So you can again use VS Code or other code editor and copy the data from the PDF into a new file. You can use the example above as a starting point. Make sure to replace the `Serial Number` with actual serial number of your sensor, and properly enter the data section.
Save the file with filename equal to the Serial Number and extension `.xls.340` - eg. `115-2025-03-14-14.xls.340`

You should store this file in this folder for archival purposes: `\\cernbox-drive\project\e\epmagnetsrd\03- Lab Equipment\Temperature sensors\FT TVO Temp. Sensors\Lakeshore Curve files\`

Hint: Chatgpt can read the PDF and generate the file for you, but you need to provide him example `.xls.340` file contents and the calibration PDF.

Next, open the Lakeshore Curve Handler application and connect to the Lakeshore 218 device:


![img_1.png](img_1.png)

Now we can open the prepared .xls.340 file and view the curve inside this application:

![img_2.png](img_2.png)

If everything is correct, you should see the curve in the UI now. Verify the name, values etc. and click `Write` button.
Lakeshore 218 uses 1:1 mapping between the channels and user curves. Eg user curve 1 maps to channel A. So you need to upload the curve to the appropriate user curve slot which corresponds to the channel you have connected your sensor to.

Confirm the upload and wait for it to finish.

Additionally, you can also use the `Save as` button to save the curve as .curve file - this is another format used by Lakeshores, and is generally more compatible than the older `.xls.340` format.

Now on the Lakeshore 218, you can go to `Input type`, select `Cernox`. In the `Curve select` menu, select the user curve you just uploaded. You should now see a Kelvin value, or T. OVER - because we are in room temperature, the LUT might be overshot. 
![img_6.png](img_6.png)
![img_7.png](img_7.png)

## Configure LabDAQ for the measurements

Now it's time to configure LabDAQ to gather data from the measurement. 

You can follow this guideline:
1) Open labdaq.exe and go to the Configurator tab.
2) Add devices - use `Scan for devices` button and wait for it to locate the device.
3) Configure the device - double click the Lakeshore 218 device to enter the configuration menu. 
4) Now you need to set the `Input type` to `Cernox`. The gates A (channel A1..4) and B (channel B1..4) can only have the channels configured to the same type of input. For now, we will put both gates to Cernox.![img_3.png](img_3.png)
5) Use the `Test all devices` button to verify that the device is connected.
6) Now lets go to the `Signals` tab. Here, you should configure a signal to be read of the channel you have your sensor connected to. For example, A1. Important: set the readout type to `Sensor Units` - this will read resistance in Ohms from the device. ![img_4.png](img_4.png)
7) Again, use the `Test all signals` button to verify that the signal is working.
8) Now we will need to add a processing step to the data stream - plugin. Again, add a plugin, select `tvo_resistance` and configure it. Use the resistance signal you have just added, select the appropriate TVO calibration from the dropdown.
9) Now we will need to define plots - this is rather simple, just use `Autogenerate plots` button. 
10) You should also add a constant line that we are monitoring - this is 77.3K for us here. Open the temperature plot, and add a constant line for this value. ![img_5.png](img_5.png)
11) You can also configure the CSV and other fields. Up to you.
12) Finally, return back to the home screen and click `Start Acquisition` button to verify you get readings in the plots.

Bonus - if you're using multiple sensors, you can add multiple temperature signals to the same plot to visualize the offsets between the sensors.

## Perform the dip test

Now we should be ready to perform the dip test!

Make sure you can see the Kelvin values on the Lakeshore 218 display, and start the data acquisition in LabDAQ.
Fill the plastic box with liquid nitrogen, and insert the TVO sensor into the box. Monitor the temperature plot, compare the temperature values on Lakeshore 218 display with the LabDAQ live data.
If everything is correct, you should see the temperature values approach the expected value of 77.3K. Revisit the Goals in the beginning of the document and verify that all points are fulfilled!

