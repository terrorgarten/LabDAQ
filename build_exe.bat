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

REM Copy README into the output bundle (do not overwrite)
if exist README.md (
    if not exist dist\labdaq\README.md copy README.md dist\labdaq\README.md >nul
)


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
