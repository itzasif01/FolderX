@echo off
rem Starts FolderX in its own window (developer copy). No black window stays open.
rem Problems are written to logs\folderx.log. The installable app is made with packaging\build_windows.bat.
cd /d "%~dp0.."
".venv\Scripts\python.exe" -c "import webview" 2>nul || ".venv\Scripts\python.exe" -m pip install --quiet "pywebview>=5.3"
start "" ".venv\Scripts\pythonw.exe" "app\folderx_app.py" %*
