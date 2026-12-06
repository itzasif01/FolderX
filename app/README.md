# FolderX app

Local AI footage organizer. Analyzes folders of raw footage on this PC, sorts it into
A-Roll / B-Roll / topic folders with descriptive names, and makes it searchable by what
is seen and what is said.

## Installable app (for anyone)

Build once on this PC: double-click `app\packaging\build_windows.bat`.
It makes `dist\FolderX_Setup.exe` (with [Inno Setup 6](https://jrsoftware.org/isinfo.php) installed)
or `dist\FolderX_Windows.zip` (without it). Share that one file.

The person installing it:
1. Runs `FolderX_Setup.exe` (no admin rights needed) and opens FolderX from the desktop.
2. The **Set up FolderX** screen opens. Each part shows its size and an Install button:
   FFmpeg (~100 MB), Ollama (~1 GB, its own installer), the default AI model
   `qwen3-vl:4b-instruct` (3.3 GB), the search model `bge-m3` (1.2 GB), and optionally the
   speech model (1.6 GB) and NVIDIA speech libraries. Downloads can be cancelled and resumed.
3. Other models (Qwen3-VL 2B/8B, Qwen2.5-VL 7B, Gemma 3 4B) can be installed any time from
   **Models & setup** in the top right.

The app stores its library, settings and downloaded tools in `%LOCALAPPDATA%\FolderX`
(kept when FolderX is uninstalled). It runs in its own window (Microsoft Edge WebView2,
included in Windows 10/11); if WebView2 is missing it opens in the browser instead.

## Start (developer copy)

Double-click `app\Start_FolderX.bat`, or from `01_FolderX_Workspace`:

```
.\.venv\Scripts\python.exe .\app\folderx_app.py
```

The app opens in its own window (`... folderx_app.py ui` opens it in the browser instead).
Ollama must be running.

Other commands (run from `01_FolderX_Workspace`):

```
.\.venv\Scripts\python.exe .\app\folderx_app.py bench "D:\path\video.mp4"   # speed test, changes nothing
.\.venv\Scripts\python.exe .\app\folderx_app.py run "D:\Footage"             # analyze without the UI
.\.venv\Scripts\python.exe .\app\folderx_app.py search "dog barking"         # search, prints JSON
```

## How analysis stays fast

1. **Reading the video**: FolderX checks how the file is stored and tests the possible reading
   methods on the first 20 s of the first file of each camera format, then remembers the fastest
   (in `cache\decode_choices.json`). Frame images are saved during the same read, so the video
   is only read once. The GPU is skipped for formats it can't decode (4:2:2, 10-bit H.264).
2. **Finding shots**: big picture changes are checked by decoding only the short stretch around
   them, so cuts are frame-accurate.
3. **Choosing frames**: similar frames inside a shot are grouped into moments; one frame per
   moment goes to the vision AI, at least one per shot, within a per-minute budget
   (Fast 5, Balanced 10, Detailed 30 per minute of footage). Repeated angles reuse a description.
4. **Vision AI**: several frames go into one grid image and one call, with short answers.
5. **Shots** are summarized from the frame answers without extra AI calls.
6. **One reasoning call per clip** writes the summary, picks the folder and suggests the name.
7. **Speech** is transcribed with faster-whisper (from Arkiv's environment).

**Images** (png, jpg, webp, heic, gif, bmp, tiff, avif) in the same folders get one vision call
each at readable size. Social proof is sorted into `07_Social-Proof` (Client-Reviews,
Client-Messages, Payment-Proof, Results); other images into `08_Images` (Screenshots, Documents,
Photos, Graphics, Other). Social proof names lead with the client: `ABC-Co_Cash-Receipt-500-USD_2026-10`,
`John-Smith_5-Star_Fiverr`, `YouTube_Subscriber-Growth-1.2M_2026-11`. A client (or, without a name, a
platform seen 3+ times) with several items gets its own subfolder. `_Vertical` marks portrait images
and phone videos, `_Cutout` marks see-through PNG/WebP. Vague words (Scene, Shot, Footage, Stuff…)
are never used in names. The text in images is searchable. Account, card and phone numbers, IBANs
and email addresses are masked (last 4 digits kept) before anything is saved.

Run the speed test with `--save` once: it measures 1, 4 and 6 frames per call (and two calls at
once) on your PC and keeps the fastest.

```
.\.venv\Scripts\python.exe .\app\folderx_app.py bench "D:\path\video.mp4" --save
```

Analysis can be stopped any time; starting again continues where it left off.
Unchanged files are skipped on later runs; edited files are re-analyzed; exact copies are
marked as duplicates and analyzed once.

## Safety

- Uses its own database: `database\folderx_library.db`. The older `folderx.db` and
  `folderx_diverse_test.db` are never opened.
- Analysis never changes footage. Organizing happens only when you press Organize and confirm.
- **Link mode** (default) adds the clip to the organized folder as a hard link: same file,
  no extra space, original stays in place. Needs an NTFS drive.
- **Move mode** renames files into the organized folder (same drive only, never copies).
- Organizing across drives is refused, because it would mean copying the footage.
- Every operation is logged; "Undo last organizing" reverses it.

## Reused from `src\`

frame_analyzer, shot_analyzer, asset_analyzer, filename_generator, search_indexer,
semantic_search and manifest_generator are imported unchanged.

## Files

- `fx\sampler.py`: fast pass, cut detection, moments, frame extraction
- `fx\analyze.py`: runs the existing analyzers, batches embeddings
- `fx\transcribe.py`, `fx\whisper_helper.py`: speech-to-text
- `fx\classify.py`: content type, topic folders, names
- `fx\organize.py`: link/move, logging, undo, manifest
- `fx\search.py`: picture + speech search
- `fx\pipeline.py`: runs the steps, progress, stop/resume
- `fx\server.py`, `ui\index.html`: the app UI (local only)
