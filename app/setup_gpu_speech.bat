@echo off
rem Sets up speech-to-text on the NVIDIA graphics card, just for FolderX.
rem Creates 01_FolderX_Workspace\.venv-speech (Arkiv and FolderX's main .venv are not changed).
rem Downloads about 1.5 GB (faster-whisper + NVIDIA cuBLAS and cuDNN libraries). Run it once.
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo Could not find .venv\Scripts\python.exe in %cd%
  pause
  exit /b 1
)
echo.
echo [1/3] Creating the speech environment (.venv-speech)...
if not exist ".venv-speech\Scripts\python.exe" ".venv\Scripts\python.exe" -m venv .venv-speech
if errorlevel 1 goto failed
echo.
echo [2/3] Installing faster-whisper and the NVIDIA libraries (about 1.5 GB, takes a few minutes)...
".venv-speech\Scripts\python.exe" -m pip install --upgrade pip
".venv-speech\Scripts\python.exe" -m pip install faster-whisper nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10"
if errorlevel 1 goto failed
echo.
echo [3/3] Testing speech on the graphics card...
".venv-speech\Scripts\python.exe" "app\fx\whisper_helper.py" --selftest large-v3-turbo
if errorlevel 1 goto failed
echo.
echo Done. Restart FolderX: new speech will use the graphics card.
pause
exit /b 0
:failed
echo.
echo Something went wrong. Copy everything in this window and send it to Claude.
echo FolderX still works: speech keeps running on the CPU.
pause
exit /b 1
