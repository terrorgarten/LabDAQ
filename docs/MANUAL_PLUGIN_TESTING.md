# Manual Plugin Testing

This checklist verifies the full detached plugin workflow from build output to operator use.

## Goal

Confirm that:

- the built distribution contains the native `plugins` library
- the built distribution contains the detached `plugin_sdk`
- a standalone plugin can be authored and verified outside the repository
- LabDAQ discovers the plugin from the deployed `plugins` folder
- configs fail clearly when a referenced plugin is missing

## 1. Build Verification

1. Build a versioned package:

```bat
scripts\build_exe.bat v0.13.1-beta
```

2. Open the produced folder in `dist\labdaq-v0.13.1-beta`.

3. Confirm these paths exist:

- `labdaq.exe`
- `labdaq-cli.exe`
- `plugins\`
- `plugin_sdk\labdaq_plugin_sdk.py`
- `plugin_sdk\verify_plugin.py`
- `plugin_sdk\README.md`
- `plugin_sdk\AGENTS.md`

4. Confirm `plugins\` already contains the shipped built-in plugin files.

Expected result:
- Build script finishes without errors.
- `plugins\` and `plugin_sdk\` are both present in the packaged output.

## 2. SDK Verification

1. Open a terminal in the packaged `plugin_sdk` folder.
2. Run:

```bat
python verify_plugin.py example_plugin.py
```

Expected result:
- verifier prints `[OK]`
- verifier prints `Verification passed.`

## 3. Author A New Standalone Plugin

1. In the packaged `plugin_sdk` folder, duplicate `example_plugin.py` to `manual_test_plugin.py`.
2. Change:
- plugin type to `manual_test_scale`
- class name to `ManualTestScalePlugin`
- output metadata string to `manual_test_scale`

3. Verify it:

```bat
python verify_plugin.py manual_test_plugin.py
```

Expected result:
- verifier passes with the new plugin type

## 4. Deploy Plugin Into The App

1. Copy `manual_test_plugin.py` into the packaged `plugins` folder.
2. Start `labdaq.exe`.
3. Open the Configurator.
4. Go to the Plugins tab.
5. Click `Plugin Sources...`.

Expected result:
- the system library is shown first
- the plugin count increases by one
- `manual_test_scale` appears under the system library plugin list

## 5. Configure The Plugin In The UI

1. Load or create a config with at least one real or mock input signal.
2. In the Plugins tab click `Add Plugin`.
3. Open the plugin type dropdown.
4. Select `manual_test_scale`.
5. Configure one input and one output.
6. Save the config.

Expected result:
- the new plugin type is selectable
- config saves normally
- reopening the config preserves the plugin entry

## 6. Missing Plugin Failure Test

1. Close LabDAQ.
2. Remove `manual_test_plugin.py` from the packaged `plugins` folder.
3. Reopen LabDAQ.
4. Try to load the config that references `manual_test_scale`.

Expected result:
- config load is rejected
- the error clearly says the plugin type is not currently loaded

## 7. Optional AI-Assisted Authoring Test

1. Open `plugin_sdk\AGENTS.md`.
2. Copy its full contents into a conversational AI tool.
3. Ask for a plugin such as:
   `Create a single-file LabDAQ plugin called linear_pressure that converts one voltage input to pressure using pressure = gain * voltage + offset.`
4. Save the returned code as `linear_pressure.py`.
5. Run:

```bat
python verify_plugin.py linear_pressure.py
```

6. If verification passes, copy it into the packaged `plugins` folder and confirm it appears in `Plugin Sources...`.

Expected result:
- AI returns one standalone file
- verifier catches structural mistakes before deployment
- valid plugin becomes visible in the app without rebuild

## Pass Criteria

The workflow is good if all of these are true:

- build output contains `plugins\` and `plugin_sdk\`
- verifier works outside the repository
- a new plugin file can be added without rebuild
- the UI transparently shows plugin sources and available plugin types
- configs referencing missing plugins fail with a clear message
