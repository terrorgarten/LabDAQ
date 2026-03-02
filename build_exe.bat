@echo off
REM LabDAQ Build Script
REM Builds a distributable executable package for Windows

echo ====================================
echo  LabDAQ Build Script
echo ====================================
echo.

REM Resolve project-local venv python explicitly to avoid wrong interpreter builds
set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON_EXE%" (
    echo ERROR: Missing virtual environment interpreter: %PYTHON_EXE%
    echo Create it first with: python -m venv .venv
    pause
    exit /b 1
)

REM Install PyInstaller if not present
echo Checking PyInstaller...
"%PYTHON_EXE%" -m pip show pyinstaller >nul 2>&1
if %errorlevel% neq 0 (
    echo Installing PyInstaller...
    "%PYTHON_EXE%" -m pip install pyinstaller
)

REM Clean previous builds
echo.
echo Cleaning previous builds...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

REM Build the executable
echo.
echo Building LabDAQ executable...
echo This may take several minutes...
echo.
"%PYTHON_EXE%" -m PyInstaller labdaq.spec --clean --noconfirm

if %errorlevel% neq 0 (
    echo.
    echo ERROR: Build failed!
    pause
    exit /b 1
)

REM Create deployment package structure
echo.
echo Finalizing deployment package...

REM Ensure configs directory exists
if not exist dist\labdaq\configs mkdir dist\labdaq\configs

REM Copy example configs
echo Copying configuration files...
for %%f in (system.*.yaml multiplexor*.yaml) do (
    if not exist "dist\labdaq\configs\%%f" (
        copy "%%f" "dist\labdaq\configs\" >nul
    )
)

REM Create data directory
if not exist dist\labdaq\data mkdir dist\labdaq\data

REM Copy README
if exist README.md (
    copy README.md dist\labdaq\README.md >nul
)

echo.
echo ====================================
echo  Build Complete!
echo ====================================
echo.
echo Executable location: dist\labdaq\
echo GUI executable: dist\labdaq\labdaq.exe
echo CLI executable: dist\labdaq\labdaq-cli.exe
echo.
echo Usage:
echo   1. Double-click labdaq.exe to launch the GUI.
echo   2. Use CLI control: labdaq-cli.exe ctl status
echo   3. Start headless run: labdaq-cli.exe run configs\system.example.yaml
echo.
echo To deploy:
echo   Copy the entire 'dist\labdaq' folder to the target PC.
echo   Ensure NI-VISA is installed on the target PC.
echo.
pause
