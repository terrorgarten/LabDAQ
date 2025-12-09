@echo off
REM LabDAQ Build Script
REM Builds a distributable executable package for Windows

echo ====================================
echo  LabDAQ Build Script
echo ====================================
echo.

REM Check if virtual environment is activated
if not defined VIRTUAL_ENV (
    echo ERROR: Virtual environment not activated!
    echo Please run: .venv\Scripts\activate
    pause
    exit /b 1
)

REM Install PyInstaller if not present
echo Checking PyInstaller...
pip show pyinstaller >nul 2>&1
if %errorlevel% neq 0 (
    echo Installing PyInstaller...
    pip install pyinstaller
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
pyinstaller labdaq.spec --clean --noconfirm

if %errorlevel% neq 0 (
    echo.
    echo ERROR: Build failed!
    pause
    exit /b 1
)

REM Create deployment package
echo.
echo Creating deployment package...

REM Copy example configs without overwriting existing ones
echo.
echo Checking for new example configurations...
if not exist dist\labdaq\configs mkdir dist\labdaq\configs
for %%f in (system.*.yaml multiplexor*.yaml) do (
    if not exist "dist\labdaq\configs\%%f" (
        echo Copying new config: %%f
        copy "%%f" "dist\labdaq\configs\" >nul
    )
)

REM Create data directory
if not exist dist\labdaq\data mkdir dist\labdaq\data

REM Create README for deployment
echo Creating README...
(
echo ====================================
echo  LabDAQ - Laboratory Data Acquisition
echo ====================================
echo.
echo QUICK START:
echo.
echo 1. Ensure NI-VISA is installed on this PC
echo 2. Open a Command Prompt in this folder
echo 3. Run: labdaq.exe scan configs\system.scaffold.yaml
echo 4. Edit the generated YAML config
echo 5. Run: labdaq.exe run configs\your-config.yaml
echo.
echo EXAMPLE CONFIGS:
echo   - configs\system.multiplexor-ui.yaml  - Multi-signal with live plots
echo   - configs\system.highspeed-ui.yaml    - High-speed demo
echo   - configs\system.plugin-demo.yaml     - Plugin system example
echo.
echo DATA OUTPUT:
echo   - CSV files: data\*.csv
echo   - Logs: Console output
echo.
echo TROUBLESHOOTING:
echo   - No VISA resources found: Install NI-VISA or compatible driver
echo   - UI doesn't open: Check if [ui] extra dependencies are included
echo   - Performance issues: Reduce window_seconds or max_points in config
echo.
echo For full documentation, see: https://github.com/your-org/labdaq
echo.
) > dist\labdaq\README.txt

echo.
echo ====================================
echo  Build Complete!
echo ====================================
echo.
echo Executable location: dist\labdaq\
echo Main executable: dist\labdaq\labdaq.exe
echo.
echo To test locally:
echo   cd dist\labdaq
echo   labdaq.exe scan configs\system.scaffold.yaml
echo.
echo To deploy:
echo   Copy the entire 'dist\labdaq' folder to target PC
echo   Ensure NI-VISA is installed on target PC
echo.
pause

