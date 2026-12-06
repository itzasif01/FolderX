@echo off
rem Makes dist\FolderX_Setup.exe from the app already built in dist\FolderX (skips the long build).
call "%~dp0build_windows.bat" installer
