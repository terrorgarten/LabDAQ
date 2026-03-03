@echo on
setlocal EnableExtensions

if "%~1"=="" goto :usage

set "VERSION=%~1"
set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "PROJECT_ROOT=%%~fI"
set "CAN_UPLOAD=0"
set "NETWORK_DIR=X:\03- Lab Equipment\DAQ-Software\LabDAQ"
set "NETWORK_TARGET=%NETWORK_DIR%\labdaq-%VERSION%"
set "VERSIONED_DIR=%PROJECT_ROOT%\dist\labdaq-%VERSION%"

if "%CAN_UPLOAD%"=="1" (
    echo Uploading build to network share...
    if exist "%NETWORK_TARGET%\" rmdir /s /q "%NETWORK_TARGET%"
    robocopy "%VERSIONED_DIR%" "%NETWORK_TARGET%" /MIR /R:2 /W:2 /NFL /NDL /NP >nul
    if errorlevel 8 (
        echo ERROR: Network upload failed ^(robocopy exit code is 8 or higher^).
        goto :fail
    )
    echo Network upload completed: %NETWORK_TARGET%
) else (
    echo Skipped network upload ^(target unavailable^).
)
echo done
exit /b 0

:fail
echo fail
exit /b 1

:usage
echo Usage: %~nx0 v0.8.1-beta
exit /b 1
