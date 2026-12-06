"""Used by the release build: write the version (from the git tag) and the update source into fx/version.py.

    python app/packaging/set_version.py 1.2.3 owner/repo
"""
import re
import sys
from pathlib import Path

version, repo = sys.argv[1].lstrip("vV"), (sys.argv[2] if len(sys.argv) > 2 else "")
if not re.fullmatch(r"\d+(\.\d+){1,3}", version):
    sys.exit(f"version must look like 1.2.3, got {version!r}")
path = Path(__file__).resolve().parents[1] / "fx" / "version.py"
text = path.read_text(encoding="utf-8")
text = re.sub(r'^VERSION = ".*"$', f'VERSION = "{version}"', text, flags=re.M)
if repo:
    text = re.sub(r'^UPDATE_REPO = ".*"$', f'UPDATE_REPO = "{repo}"', text, flags=re.M)
path.write_text(text, encoding="utf-8")
print(f"FolderX {version}, updates from {repo or '(unchanged)'}")
