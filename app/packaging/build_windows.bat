@echo off
setlocal
title FolderX build
rem Builds the FolderX desktop app and its installer.
rem   Result: dist\FolderX_Setup.exe  (or dist\FolderX_Windows.zip if Inno Setup is not installed)
rem Run it by double-clicking. Takes 5-15 minutes the first time (downloads build tools).

set "PKG=%~dp0"
pushd "%PKG%..\.."
set "WS=%CD%"
popd
set "VENV=%WS%\.venv-build"
set "PY=%VENV%\Scripts\python.exe"

if /i "%~1"=="installer" if exist "%WS%\dist\FolderX\FolderX.exe" goto installer

echo.
echo [1/4] Build environment
if exist "%PY%" goto have_venv
if exist "%WS%\.venv\Scripts\python.exe" (
  "%WS%\.venv\Scripts\python.exe" -m venv "%VENV%"
) else (
  py -3 -m venv "%VENV%"
)
if not exist "%PY%" goto no_python
:have_venv
"%PY%" -m pip install --upgrade pip >nul
"%PY%" -m pip install -r "%WS%\requirements-build.txt"
if errorlevel 1 goto failed

echo.
echo [2/4] Building FolderX.exe
"%PY%" -m PyInstaller --noconfirm --clean --distpath "%WS%\dist" --workpath "%WS%\build-temp" "%PKG%FolderX.spec"
if errorlevel 1 goto failed

echo.
echo [3/4] Checking the build
"%WS%\dist\FolderX\folderx-helper.exe" --self-check
if errorlevel 1 goto failed

:installer
set "FOLDERX_VERSION="
for /f "tokens=2 delims== " %%V in ('findstr /b /c:"VERSION =" "%WS%\app\fx\version.py"') do set "FOLDERX_VERSION=%%~V"
echo.
echo [4/4] Making the installer (version %FOLDERX_VERSION%)
set "ISCC="
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LOCALAPPDATA%\Programs\Inno Setup 7\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 7\ISCC.exe"
if exist "%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 7\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 7\ISCC.exe"
if not defined ISCC for /f "delims=" %%I in ('where ISCC.exe 2^>nul') do set "ISCC=%%I"
if not defined ISCC for /f "tokens=2,*" %%A in ('reg query "HKLM\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1" /v InstallLocation 2^>nul ^| find "InstallLocation"') do if exist "%%B\ISCC.exe" set "ISCC=%%BISCC.exe"
if not defined ISCC for /f "tokens=2,*" %%A in ('reg query "HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Inno Setup 6_is1" /v InstallLocation 2^>nul ^| find "InstallLocation"') do if exist "%%B\ISCC.exe" set "ISCC=%%BISCC.exe"
if not defined ISCC goto zip
echo Using Inno Setup: %ISCC%
"%ISCC%" "%PKG%FolderX.iss"
if errorlevel 1 goto failed
echo.
echo Done: %WS%\dist\FolderX_Setup.exe
goto end

:zip
echo Inno Setup not found - making a zip instead (install Inno Setup 6 for a real installer).
powershell -NoProfile -Command "Compress-Archive -Path '%WS%\dist\FolderX' -DestinationPath '%WS%\dist\FolderX_Windows.zip' -Force"
if errorlevel 1 goto failed
echo.
echo Done: %WS%\dist\FolderX_Windows.zip  (unzip, then run FolderX\FolderX.exe)
goto end

:no_python
echo Python 3 was not found. Install Python 3.12 from python.org, then run this again.
goto end

:failed
echo.
echo BUILD FAILED - copy the messages above and send them to Claude.

:end
echo.
pause
