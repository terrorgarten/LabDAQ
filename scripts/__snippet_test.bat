@echo on
setlocal EnableExtensions
set "VERSIONED_DIR=C:\Users\mkonopik\PycharmProjects\labdaq\dist\labdaq-v0.7.5-beta"
set "SCRIPT_DIR=C:\Users\mkonopik\PycharmProjects\labdaq\"
echo Finalizing deployment package...
if not exist "%VERSIONED_DIR%\configs" mkdir "%VERSIONED_DIR%\configs"
if not exist "%VERSIONED_DIR%\data" mkdir "%VERSIONED_DIR%\data"
echo Copying configuration files...
pushd "%SCRIPT_DIR%"
for %%f in (system.*.yaml multiplexor*.yaml) do (
    if exist "%%f" copy /y "%%f" "%VERSIONED_DIR%\configs\" >nul
)
if exist "README.md" copy /y "README.md" "%VERSIONED_DIR%\README.md" >nul
popd
echo done
