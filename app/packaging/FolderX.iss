; Inno Setup script: turns dist\FolderX into one installer, dist\FolderX_Setup.exe
; Built by packaging\build_windows.bat when Inno Setup 6 is installed (https://jrsoftware.org/isinfo.php).
; Installs for the current user only (no admin rights needed).

#define AppName "FolderX"
#define AppVersion GetEnv("FOLDERX_VERSION")
#if AppVersion == ""
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6C1F2D7A-3B7E-4E3A-9C0D-F01DE5A0A1B2}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Aetherix Motion
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=FolderX_Setup
SetupIconFile=folderx.ico
UninstallDisplayIcon={app}\FolderX.exe
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\..\dist\FolderX\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
; FolderX panel for Premiere Pro (Window > Extensions > FolderX)
Source: "..\..\premiere\FolderX_Panel\*"; DestDir: "{userappdata}\Adobe\CEP\extensions\FolderX"; Flags: recursesubdirs createallsubdirs ignoreversion

[Registry]
; lets Premiere load the panel (same setting CleanCut / PlaceX use); left in place on uninstall
Root: HKCU; Subkey: "Software\Adobe\CSXS.9"; ValueType: string; ValueName: "PlayerDebugMode"; ValueData: "1"
Root: HKCU; Subkey: "Software\Adobe\CSXS.10"; ValueType: string; ValueName: "PlayerDebugMode"; ValueData: "1"
Root: HKCU; Subkey: "Software\Adobe\CSXS.11"; ValueType: string; ValueName: "PlayerDebugMode"; ValueData: "1"
Root: HKCU; Subkey: "Software\Adobe\CSXS.12"; ValueType: string; ValueName: "PlayerDebugMode"; ValueData: "1"
Root: HKCU; Subkey: "Software\Adobe\CSXS.13"; ValueType: string; ValueName: "PlayerDebugMode"; ValueData: "1"

[Icons]
Name: "{group}\FolderX"; Filename: "{app}\FolderX.exe"
Name: "{userdesktop}\FolderX"; Filename: "{app}\FolderX.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\FolderX.exe"; Description: "Open FolderX now"; Flags: nowait postinstall skipifsilent
; updates run this installer silently from inside FolderX: open the new version afterwards
Filename: "{app}\FolderX.exe"; Flags: nowait; Check: WizardSilent

; Your library, settings, downloaded tools and models stay in %LOCALAPPDATA%\FolderX
; (and Ollama's models in Ollama's own folder) when FolderX is uninstalled.
