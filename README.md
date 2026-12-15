# FolderX

Local AI footage organizer for video editors. Point it at a folder of raw footage and it
works out what every clip and image shows and says, sorts everything into clean folders
(A-Roll, B-Roll, topics, social proof) with descriptive file names, and makes the whole
library searchable. Everything runs on your own PC: no uploads, no subscriptions.

- **Video:** finds shots, looks at a few frames per shot with a local vision model
  (Qwen3-VL by default, through [Ollama](https://ollama.com)), transcribes speech with
  Whisper, and writes one summary, folder and name per clip.
- **Images:** client reviews, messages, payment proof and results are read and filed under
  `07_Social-Proof`; account, card and phone numbers are masked before anything is saved.
- **Organize safely:** Link mode adds the sorted folders without moving or copying your
  originals; Move mode sorts in place. Everything can be undone.
- **Search:** "a dog barking indoors", "client says we doubled their leads".
- **Premiere Pro panel:** sort the clips already in a project into FolderX bins with clean
  names, and search your footage without leaving Premiere (see below).

## Install (Windows 10/11)

1. Download `FolderX_Setup.exe` from the [Releases](../../releases) page and run it.
2. FolderX opens on **Models & setup**: press Install on FFmpeg, Ollama, the default model
   `qwen3-vl:4b-instruct` and the search model. Each item shows its download size.
3. Add a footage folder and press **Analyze**.

New versions show an **Update** button in the app.

Recommended: an NVIDIA graphics card with 8 GB or more. It works on the CPU too, more slowly.

## Premiere Pro panel

The installer also adds a **FolderX** panel to Premiere Pro (Window > Extensions > FolderX).
Keep the FolderX app open in the background; the panel uses it for the AI.

- **Sort project:** reads the clips in your project, makes bins like `FolderX / A-Roll / Pricing`,
  moves the clips in and renames them to their FolderX names. Only the Project panel changes:
  files on your drive stay where they are. **Undo last sort** puts everything back.
  Clips FolderX hasn't analyzed yet stay put, with a button to analyze their folders.
- **Search footage:** type what you need; click a result to open it in the Source Monitor
  with in/out set on the matching moment (imported into the project if it isn't there yet).
- **Name timeline:** gives unnamed items on the active timeline a short general name for what
  they do (`ADJ - Blur + Zoom`, `TEXT - "Book a call today"`, `NEST - Text slide "Leads doubled"`,
  `BROLL - Laptop typing`), and saves `<project> - <sequence> - timeline map.json` next to the
  project: every item with its time, text, effects and the words spoken under it, for other AIs.
  Clips FolderX hasn't analyzed are labelled by the local vision model from one frame. Undo included.

Without the installer: run `premiere\Install_Premiere_Panel.bat`, then restart Premiere.

## Develop

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe app\folderx_app.py          # opens the app window
```

More commands (speed test, headless run, search from the command line) are in
[app/README.md](app/README.md).

## Build and release

- **On your PC:** double-click `app\packaging\build_windows.bat` →
  `dist\FolderX_Setup.exe` (needs [Inno Setup](https://jrsoftware.org/isinfo.php); without it
  you get a zip).
- **On GitHub:** set the version in your head, then
  ```
  git tag v1.0.1
  git push origin v1.0.1
  ```
  GitHub Actions builds the installer on Windows and publishes the release
  (`.github/workflows/release.yml`). Installed copies then offer "Update to 1.0.1".

Updates are downloaded from this repository's Releases, so they only work for other people if
the releases are public. To keep the code private, publish releases to a separate public
repository: set the repository variable `RELEASES_REPO` (e.g. `your-name/folderx-releases`) and
a secret `RELEASES_TOKEN` that can write to it.

## Project layout

```
app/            the FolderX app (fx/ modules, ui/, packaging/)
premiere/       FolderX panel for Premiere Pro (CEP) and its installer script
src/            core analysis modules reused by the app
.github/        release build
```

Your library, settings, caches and downloaded models are never part of the repository
(see `.gitignore`).
