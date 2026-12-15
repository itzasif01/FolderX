@echo off
rem Installs the FolderX panel into Premiere Pro (current user, no admin needed).
rem Close Premiere first. Then open it and choose Window > Extensions > FolderX.
setlocal
set "SRC=%~dp0FolderX_Panel"
set "DEST=%APPDATA%\Adobe\CEP\extensions\FolderX"
if not exist "%SRC%\CSXS\manifest.xml" (
  echo Can't find the panel files next to this script: %SRC%
  pause & exit /b 1
)
echo Copying the panel to %DEST% ...
if exist "%DEST%" rmdir /s /q "%DEST%"
xcopy "%SRC%" "%DEST%\" /e /i /q /y >nul || (echo Copy failed. & pause & exit /b 1)
rem Premiere only loads panels that aren't from the Adobe store when this is on (same as CleanCut / PlaceX).
for %%V in (9 10 11 12 13) do reg add "HKCU\Software\Adobe\CSXS.%%V" /v PlayerDebugMode /t REG_SZ /d 1 /f >nul
echo.
echo Done. Open Premiere Pro, then Window ^> Extensions ^> FolderX.
echo Keep the FolderX app open in the background while you use the panel.
pause
