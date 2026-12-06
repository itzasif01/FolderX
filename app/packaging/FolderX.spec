# PyInstaller recipe for the FolderX desktop app (Windows).
# Built by packaging\build_windows.bat - you don't need to run this by hand.
#
# Output: dist\FolderX\
#   FolderX.exe          the app (own window, no console)
#   folderx-helper.exe   speech helper started by the app (hidden console, talks over pipes)
import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

APP = os.path.abspath(os.path.join(SPECPATH, ".."))
WORKSPACE = os.path.dirname(APP)
SRC = os.path.join(WORKSPACE, "src")
ICON = os.path.join(SPECPATH, "folderx.ico")

# FolderX modules reused from src/ (only these are needed by the app)
SRC_MODULES = ["frame_analyzer", "shot_analyzer", "asset_analyzer", "filename_generator",
               "search_indexer", "semantic_search", "manifest_generator"]

datas = [(os.path.join(APP, "ui"), "ui")]
binaries = []
hidden = list(SRC_MODULES) + collect_submodules("fx") + ["csv", "sqlite3", "numpy"]

# speech (faster-whisper and its engine) + the window library
for package in ("faster_whisper", "ctranslate2", "tokenizers", "onnxruntime", "av", "webview", "clr_loader",
                "pythonnet"):
    try:
        d, b, h = collect_all(package)
        datas += d
        binaries += b
        hidden += h
    except Exception as error:      # a missing optional package only removes that feature
        print(f"note: {package} not collected ({error})")
hidden += collect_submodules("huggingface_hub")

a = Analysis(
    [os.path.join(APP, "folderx_app.py")],
    pathex=[APP, SRC],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "scipy", "pandas", "torch", "tensorflow"],
    noarchive=False,
)
pyz = PYZ(a.pure)

app = EXE(pyz, a.scripts, [], exclude_binaries=True, name="FolderX", icon=ICON,
          console=False, upx=False)
helper = EXE(pyz, a.scripts, [], exclude_binaries=True, name="folderx-helper", icon=ICON,
             console=True, upx=False)

coll = COLLECT(app, helper, a.binaries, a.datas, upx=False, name="FolderX")
