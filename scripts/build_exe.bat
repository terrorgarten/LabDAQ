@echo off
setlocal EnableExtensions

REM LabDAQ Build Script
REM Usage: build_exe.bat v0.7.5-beta

if "%~1"=="" goto :usage

set "VERSION=%~1"
set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "PROJECT_ROOT=%%~fI"
set "PYTHON_EXE=%PROJECT_ROOT%\.venv\Scripts\python.exe"
set "MAIN_WINDOW_FILE=%PROJECT_ROOT%\src\ui\main_window.py"
set "BUILD_DIR=%PROJECT_ROOT%\build"
set "DIST_DIR=%PROJECT_ROOT%\dist"
set "STAGING_DIR=%DIST_DIR%\labdaq"
set "VERSIONED_DIR=%DIST_DIR%\labdaq-%VERSION%"
set "INTERNAL_DIR=%VERSIONED_DIR%\_internal"
set "INTERNAL_PLUGIN_DIR=%INTERNAL_DIR%\plugins"
set "INTERNAL_PLUGIN_SDK_DIR=%INTERNAL_DIR%\plugin_sdk"
set "PLUGIN_DIR=%VERSIONED_DIR%\plugins"
set "PLUGIN_SDK_DIR=%VERSIONED_DIR%\plugin_sdk"
set "NETWORK_DIR=X:\03- Lab Equipment\DAQ-Software\LabDAQ"
set "NETWORK_TARGET=%NETWORK_DIR%\labdaq-%VERSION%"
set "CAN_UPLOAD=0"

echo ====================================
echo  LabDAQ Build Script
echo ====================================
echo Version: %VERSION%
echo.

REM Validate version format: v<major>.<minor>.<patch>[-suffix]
powershell -NoProfile -Command "$v='%VERSION%'; if ($v -match '^v\d+\.\d+\.\d+(-[A-Za-z0-9.-]+)?$') { exit 0 } else { exit 1 }"
if errorlevel 1 (
    echo ERROR: Invalid version '%VERSION%'.
    echo Expected format: v0.7.5 or v0.7.5-beta
    goto :fail
)

if not exist "%PYTHON_EXE%" (
    echo ERROR: Missing virtual environment interpreter: %PYTHON_EXE%
    echo Create it first with: python -m venv .venv
    goto :fail
)

if not exist "%MAIN_WINDOW_FILE%" (
    echo ERROR: Missing UI file: %MAIN_WINDOW_FILE%
    goto :fail
)

echo Checking network deployment target...
if exist "%NETWORK_DIR%\" (
    set "CAN_UPLOAD=1"
    echo Network target is available.
) else (
    echo WARNING: Network target not available: %NETWORK_DIR%
    echo Upload step will be skipped.
)
echo.

echo Updating UI version in src\ui\main_window.py ...
powershell -NoProfile -Command "$path='%MAIN_WINDOW_FILE%'; $v='%VERSION%'; $raw=Get-Content -Raw -Encoding UTF8 -Path $path; if ($raw.Length -gt 0 -and $raw[0] -eq [char]0xFEFF) { $raw=$raw.Substring(1) }; if ($raw -notmatch '(?m)^VERSION\s*=.*$') { throw 'VERSION constant not found.' }; $updated=[regex]::Replace($raw,'(?m)^VERSION\s*=.*$','VERSION = ' + [char]34 + $v + [char]34,1); $enc=New-Object System.Text.UTF8Encoding($false); [System.IO.File]::WriteAllText((Resolve-Path $path), $updated, $enc)"
if errorlevel 1 (
    echo ERROR: Failed to update version in main UI header.
    goto :fail
)

echo Checking PyInstaller...
"%PYTHON_EXE%" -m pip show pyinstaller >nul 2>&1
if errorlevel 1 (
    echo Installing PyInstaller...
    "%PYTHON_EXE%" -m pip install pyinstaller
    if errorlevel 1 (
        echo ERROR: Failed to install PyInstaller.
        goto :fail
    )
)

echo.
echo Cleaning previous build artifacts...
if exist "%BUILD_DIR%" rmdir /s /q "%BUILD_DIR%"
if exist "%STAGING_DIR%" rmdir /s /q "%STAGING_DIR%"
if exist "%VERSIONED_DIR%" rmdir /s /q "%VERSIONED_DIR%"
if exist "%BUILD_DIR%\" (
    echo ERROR: Could not remove build directory: %BUILD_DIR%
    goto :fail
)
if exist "%STAGING_DIR%\" (
    echo ERROR: Could not remove staging directory: %STAGING_DIR%
    goto :fail
)
if exist "%VERSIONED_DIR%\" (
    echo ERROR: Could not remove previous versioned output: %VERSIONED_DIR%
    echo Close any running executables or Explorer windows using that folder and try again.
    goto :fail
)

echo.
echo Building LabDAQ executable...
echo This may take several minutes...
echo.
pushd "%PROJECT_ROOT%"
"%PYTHON_EXE%" -m PyInstaller labdaq.spec --clean --noconfirm
if errorlevel 1 (
    popd
    echo ERROR: Build failed.
    goto :fail
)
popd

if not exist "%STAGING_DIR%\" (
    echo ERROR: Expected build output not found: %STAGING_DIR%
    goto :fail
)

echo Creating versioned output folder...
mkdir "%VERSIONED_DIR%"
if errorlevel 1 (
    echo ERROR: Failed to create versioned output folder: %VERSIONED_DIR%
    goto :fail
)

echo Copying staged build into versioned output...
robocopy "%STAGING_DIR%" "%VERSIONED_DIR%" /MIR /R:2 /W:2 /NFL /NDL /NP >nul
if errorlevel 8 (
    echo ERROR: Failed to copy staged build into versioned output folder.
    goto :fail
)

rmdir /s /q "%STAGING_DIR%"
if exist "%STAGING_DIR%\" (
    echo ERROR: Failed to remove staging directory after packaging: %STAGING_DIR%
    goto :fail
)

echo.
echo Finalizing deployment package...
if not exist "%VERSIONED_DIR%\configs" mkdir "%VERSIONED_DIR%\configs"
if not exist "%VERSIONED_DIR%\data" mkdir "%VERSIONED_DIR%\data"

echo Promoting packaged plugin assets to deployment root...
if exist "%INTERNAL_PLUGIN_DIR%\" (
    robocopy "%INTERNAL_PLUGIN_DIR%" "%PLUGIN_DIR%" /MIR /R:2 /W:2 /NFL /NDL /NP >nul
    if errorlevel 8 (
        echo ERROR: Failed to copy packaged plugins to deployment root.
        goto :fail
    )
    rmdir /s /q "%INTERNAL_PLUGIN_DIR%"
)
if exist "%INTERNAL_PLUGIN_SDK_DIR%\" (
    robocopy "%INTERNAL_PLUGIN_SDK_DIR%" "%PLUGIN_SDK_DIR%" /MIR /R:2 /W:2 /NFL /NDL /NP >nul
    if errorlevel 8 (
        echo ERROR: Failed to copy packaged plugin SDK to deployment root.
        goto :fail
    )
    rmdir /s /q "%INTERNAL_PLUGIN_SDK_DIR%"
)

echo Validating packaged plugin assets...
if not exist "%PLUGIN_DIR%\" (
    echo ERROR: Missing packaged plugin directory: %PLUGIN_DIR%
    goto :fail
)
if not exist "%PLUGIN_SDK_DIR%\" (
    echo ERROR: Missing packaged plugin SDK directory: %PLUGIN_SDK_DIR%
    goto :fail
)
if not exist "%PLUGIN_SDK_DIR%\labdaq_plugin_sdk.py" (
    echo ERROR: Missing SDK module in packaged plugin SDK folder.
    goto :fail
)
if not exist "%PLUGIN_SDK_DIR%\verify_plugin.py" (
    echo ERROR: Missing plugin verifier CLI in packaged plugin SDK folder.
    goto :fail
)
if not exist "%PLUGIN_SDK_DIR%\AGENTS.md" (
    echo ERROR: Missing AI authoring guide in packaged plugin SDK folder.
    goto :fail
)

echo Copying configuration files...
pushd "%PROJECT_ROOT%"
for %%f in (system.*.yaml multiplexor*.yaml) do (
    if exist "%%f" copy /y "%%f" "%VERSIONED_DIR%\configs\" >nul
)
if exist "README.md" copy /y "README.md" "%VERSIONED_DIR%\README.md" >nul
popd

echo.
if "%CAN_UPLOAD%"=="1" (
    echo Uploading build to network share...
    if exist "%NETWORK_TARGET%\" rmdir /s /q "%NETWORK_TARGET%"
    robocopy "%VERSIONED_DIR%" "%NETWORK_TARGET%" /MIR /R:2 /W:2 /NFL /NDL /NP >nul
    if errorlevel 8 (
        echo ERROR: Network upload failed. Robocopy exit code is 8 or higher.
        goto :fail
    )
    echo Network upload completed: %NETWORK_TARGET%
) else (
    echo Skipped network upload. Target unavailable.
)

echo.
echo ====================================
echo  Build Complete!
echo ====================================
echo.
echo Executable location: %VERSIONED_DIR%
echo GUI executable: %VERSIONED_DIR%\labdaq.exe
echo CLI executable: %VERSIONED_DIR%\labdaq-cli.exe
echo Native plugins folder: %PLUGIN_DIR%
echo Detached plugin SDK: %PLUGIN_SDK_DIR%
echo.
echo Usage:
echo   1. Double-click labdaq.exe to launch the GUI.
echo   2. Use CLI control: labdaq-cli.exe ctl status
echo   3. Start headless run: labdaq-cli.exe run configs\system.example.yaml
echo   4. Author custom plugins with plugin_sdk\README.md and verify_plugin.py
echo   5. Copy verified plugin files into plugins\
echo.
pause
exit /b 0

:usage
echo ERROR: Missing version argument.
echo Usage: %~nx0 v0.7.5-beta
goto :fail

:fail
pause
exit /b 1
