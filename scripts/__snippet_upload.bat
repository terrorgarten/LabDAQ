@echo on
setlocal EnableExtensions
set "CAN_UPLOAD=0"
set "NETWORK_TARGET=X:\03- Lab Equipment\DAQ-Software\LabDAQ\labdaq-v0.7.5-beta"
set "VERSIONED_DIR=C:\Users\mkonopik\PycharmProjects\labdaq\dist\labdaq-v0.7.5-beta"
if "%CAN_UPLOAD%"=="1" (
    echo Uploading build to network share...
    if exist "%NETWORK_TARGET%\" rmdir /s /q "%NETWORK_TARGET%"
    robocopy "%VERSIONED_DIR%" "%NETWORK_TARGET%" /MIR /R:2 /W:2 /NFL /NDL /NP >nul
    if errorlevel 8 (
        echo ERROR: Network upload failed (robocopy exit code is 8 or higher).
        goto :fail
    )
    echo Network upload completed: %NETWORK_TARGET%
) else (
    echo Skipped network upload (target unavailable).
)
echo done
exit /b 0
:fail
echo fail
exit /b 1
