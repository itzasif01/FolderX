"""Put footage into the organized folder tree without copying it.

Link mode (default): adds a second name for the same file (an NTFS hard link)
inside the organized folder. The original stays exactly where it was, so
Premiere projects don't break, and no extra disk space is used.
Move mode: renames the file into the organized folder (same drive only).

FolderX never copies footage: a move or link across drives is refused,
because it would mean copying the whole file.
Every operation is logged and can be undone.
"""
import errno
import json
import os
from pathlib import Path

from . import config, media

import manifest_generator   # noqa: E402  (from src/)

MODES = ("link", "move")


def _existing_ancestor(path):
    path = Path(path).absolute()
    while not path.exists() and path.parent != path:
        path = path.parent
    return path


def same_drive(a, b):
    try:
        return os.stat(a).st_dev == os.stat(_existing_ancestor(b)).st_dev
    except OSError:
        return False


def _is_same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def build_plan(conn, root, mode="link", folders=None):
    """folders: only plan clips from these footage folders (None = whole library)."""
    if mode not in MODES:
        raise ValueError("mode must be link or move")
    root = Path(root).absolute()
    items, planned = [], set()
    assets = conn.execute(
        """SELECT * FROM assets WHERE pipeline_stage IN ('classified', 'named') OR duplicate_of IS NOT NULL
           ORDER BY folder_category, new_filename""").fetchall()
    if folders:
        assets = [a for a in assets if media.in_folders(a["original_path"], folders)]
    for asset in assets:
        item = {"asset_id": asset["id"], "original": asset["original_path"], "filename": asset["filename"],
                "new_filename": asset["new_filename"], "category": asset["folder_category"]}
        if asset["duplicate_of"]:
            item.update(status="skip", reason=f"duplicate of asset {asset['duplicate_of']}")
            items.append(item)
            continue
        if not asset["folder_category"] or not asset["new_filename"]:
            item.update(status="skip", reason="not classified or named yet")
            items.append(item)
            continue
        source = media.current_path(asset)
        if not source and folders:
            item.update(status="skip", reason="no longer in the footage folder")
            items.append(item)
            continue
        if not source:
            item.update(status="error", reason="file not found at its original or organized path")
            items.append(item)
            continue
        parts = asset["folder_category"].replace("\\", "/").split("/")
        if any(p in ("", ".", "..") for p in parts) or Path(asset["new_filename"]).name != asset["new_filename"]:
            item.update(status="error", reason="unsafe folder or file name")
            items.append(item)
            continue
        destination = root.joinpath(*parts, asset["new_filename"])
        item.update(source=source, destination=str(destination))
        key = os.path.normcase(str(destination))
        if key in planned:
            item.update(status="error", reason="two clips would get the same destination")
        elif asset["organized_path"] and os.path.normcase(asset["organized_path"]) == key and os.path.exists(destination):
            original = asset["original_path"]
            if mode == "move" and original and os.path.normcase(original) != key and os.path.exists(original) \
                    and _is_same_file(original, destination):
                # linked earlier: moving now just removes the original name, the file stays here
                item.update(source=original, status="ready", reason="linked earlier; Move removes the original")
            else:
                item.update(status="done", reason="already organized")
        elif destination.exists() and not _is_same_file(source, destination):
            item.update(status="error", reason="a different file already exists at the destination")
        elif not same_drive(source, root):
            item.update(status="error", reason="footage is on a different drive than the organized folder; "
                                               "choose an organized folder on the same drive")
        else:
            item.update(status="ready", reason="update location" if asset["organized_path"] else "")
        planned.add(key)
        items.append(item)
    summary = {s: sum(1 for i in items if i["status"] == s) for s in ("ready", "done", "skip", "error")}
    return {"root": str(root), "mode": mode, "summary": summary, "items": items}


def _log(conn, asset, item, operation):
    cursor = conn.execute(
        """INSERT INTO organization_logs (asset_id, original_path, destination_path, original_filename,
           new_filename, operation, status) VALUES (?, ?, ?, ?, ?, ?, 'in_progress')""",
        (asset["id"], item["source"], item["destination"], asset["filename"], asset["new_filename"], operation))
    conn.commit()
    return cursor.lastrowid


def _finish_log(conn, log_id, status, error=None):
    conn.execute("UPDATE organization_logs SET status = ?, error = ?, completed_at = CURRENT_TIMESTAMP WHERE id = ?",
                 (status, error, log_id))
    conn.commit()


def execute(conn, db_path, root, mode="link", cancelled=lambda: False, progress=None, log=print, folders=None):
    plan = build_plan(conn, root, mode, folders)
    ready = [i for i in plan["items"] if i["status"] == "ready"]
    results = {"done": 0, "failed": 0, "errors": []}
    for index, item in enumerate(ready, 1):
        if cancelled():
            break
        asset = conn.execute("SELECT * FROM assets WHERE id = ?", (item["asset_id"],)).fetchone()
        source, destination = Path(item["source"]), Path(item["destination"])
        log_id = _log(conn, asset, item, mode)
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            previous_link = asset["organized_path"] if mode == "link" else None
            if mode == "link":
                os.link(source, destination)
                if not _is_same_file(source, destination):
                    raise RuntimeError("link check failed")
                if previous_link and os.path.normcase(previous_link) != os.path.normcase(str(destination)) \
                        and _is_same_file(asset["original_path"], previous_link):
                    os.unlink(previous_link)          # old link from an earlier layout
            elif destination.exists() and _is_same_file(source, destination):
                os.unlink(source)                     # already linked here: drop the original name = a move
                if not destination.exists():
                    raise RuntimeError("organized file missing after removing the original name")
            else:
                os.rename(source, destination)        # same drive: instant, never a copy
                if destination.stat().st_size != asset["file_size_bytes"] or \
                        media.quick_hash(destination) != asset["quick_hash"]:
                    os.rename(destination, source)
                    raise RuntimeError("file check after move failed; moved back")
            conn.execute("UPDATE assets SET organized_path = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                         (str(destination), asset["id"]))
            _finish_log(conn, log_id, "completed")
            results["done"] += 1
        except OSError as error:
            message = str(error)
            if mode == "link" and error.errno in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, 1) or \
                    getattr(error, "winerror", None) in (1, 17, 50):
                message = ("this drive can't hold links (often exFAT/FAT32 external drives, or a different drive). "
                           "Use Move mode or an NTFS drive. " + message)
            _finish_log(conn, log_id, "failed", message)
            results["failed"] += 1
            results["errors"].append(f"{asset['filename']}: {message}")
        except Exception as error:
            _finish_log(conn, log_id, "failed", str(error))
            results["failed"] += 1
            results["errors"].append(f"{asset['filename']}: {error}")
        if progress:
            progress(index, len(ready))
    write_manifest(db_path, root)
    return results


def write_manifest(db_path, root):
    manifest_generator.print = lambda *a, **k: None
    manifest_generator.generate_manifest(db_path=db_path, output_root=root)
    readme = Path(root) / "00_Manifest" / "README.txt"
    readme.write_text(
        "This folder was organized by FolderX.\n\n"
        "In Link mode each file here is a second name for your original file (a hard link):\n"
        "it uses no extra disk space and your original files were not moved.\n"
        "Deleting a file here does not delete the original, and the other way round.\n"
        "Editing a file's contents changes both names, because they are the same file.\n\n"
        "manifest.json holds every clip's analysis; report.csv is a quick overview.\n",
        encoding="utf-8")


def undo(conn, db_path, root=None, log=print):
    logs = conn.execute(
        """SELECT * FROM organization_logs WHERE status = 'completed' AND operation IN ('link', 'move')
           ORDER BY id DESC""").fetchall()
    undone, problems = 0, []
    roots = set()
    for entry in logs:
        destination = entry["destination_path"]
        asset = conn.execute("SELECT * FROM assets WHERE id = ?", (entry["asset_id"],)).fetchone()
        try:
            if entry["operation"] == "link":
                if os.path.exists(destination):
                    if not _is_same_file(entry["original_path"], destination):
                        raise RuntimeError("the organized file is no longer the same file as the original; left it")
                    os.unlink(destination)
            else:
                if os.path.exists(entry["original_path"]):
                    raise RuntimeError("something already exists at the original location; left it")
                if os.path.exists(destination):
                    os.makedirs(os.path.dirname(entry["original_path"]), exist_ok=True)
                    os.rename(destination, entry["original_path"])
            if asset and asset["organized_path"] and os.path.normcase(asset["organized_path"]) == os.path.normcase(destination):
                conn.execute("UPDATE assets SET organized_path = NULL WHERE id = ?", (entry["asset_id"],))
            _finish_log(conn, entry["id"], "undone")
            undone += 1
            roots.add(str(Path(destination).parent))
        except Exception as error:
            problems.append(f"{destination}: {error}")
    # Remove folders that are now empty (only ones FolderX filled).
    for folder in sorted(roots, key=len, reverse=True):
        path = Path(folder)
        stop = Path(root).absolute() if root else None
        while path.exists() and path.is_dir() and not any(path.iterdir()):
            if stop and path == stop:
                break
            path.rmdir()
            path = path.parent
    return {"undone": undone, "problems": problems}
