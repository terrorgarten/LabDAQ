@echo on
setlocal EnableExtensions

if "%~1"=="" goto :usage

set "VERSION=%~1"
set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "PROJECT_ROOT=%%~fI"
set "VERSIONED_DIR=%PROJECT_ROOT%\dist\labdaq-%VERSION%"

echo Finalizing deployment package...
if not exist "%VERSIONED_DIR%\configs" mkdir "%VERSIONED_DIR%\configs"
if not exist "%VERSIONED_DIR%\data" mkdir "%VERSIONED_DIR%\data"
echo Copying configuration files...
pushd "%PROJECT_ROOT%"
for %%f in (system.*.yaml multiplexor*.yaml) do (
    if exist "%%f" copy /y "%%f" "%VERSIONED_DIR%\configs\" >nul
)
if exist "README.md" copy /y "README.md" "%VERSIONED_DIR%\README.md" >nul
popd
echo done
exit /b 0

:usage
echo Usage: %~nx0 v0.8.1-beta
exit /b 1
