# FolderX panel for Premiere Pro

A CEP panel (HTML + ExtendScript) that talks to the FolderX app running on the same PC.

- `FolderX_Panel/index.html`, `js/main.js`: the panel. Finds the running app through
  `%LOCALAPPDATA%\FolderX\bridge.json` (port + token, written by FolderX when it starts) and
  calls its local API (`/api/premiere/lookup`, `/api/premiere/words`, `/api/premiere/describe`,
  `/api/search`, `/api/analyze`, `/api/job`).
- `FolderX_Panel/js/timeline.js`: the Name timeline tab (naming rules + timeline map file).
- `FolderX_Panel/host/folderx.jsx`: the Premiere side. Lists project clips, makes bins, moves
  and renames clips in the project, opens clips in the Source Monitor with in/out, reads the
  active timeline and renames its clips. It never touches files on disk.
- Undo records are kept in `%LOCALAPPDATA%\FolderX\premiere_undo\` (last 10 sorts per project).

Install: `Install_Premiere_Panel.bat` (or the FolderX installer does it). Debug: with the panel
open, visit http://localhost:8771 in Chrome.
