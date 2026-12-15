"""Find footage in folders, read technical metadata, register it."""
import hashlib
import json
import os
import subprocess
from pathlib import Path

from . import config

CHUNK = 1024 * 1024


def quick_hash(path, size=None):
    """Fingerprint of a file from its size and three 1 MB samples.

    Reading a whole 300 GB library to hash it would take hours, so this is used
    to spot duplicate copies and to check a file is unchanged after organizing.
    """
    size = os.path.getsize(path) if size is None else size
    digest = hashlib.sha1(str(size).encode())
    with open(path, "rb") as handle:
        for offset in (0, max(0, size // 2 - CHUNK // 2), max(0, size - CHUNK)):
            handle.seek(offset)
            digest.update(handle.read(CHUNK))
    return "qh1:" + digest.hexdigest()


def _fraction(value):
    try:
        if not value or value in ("0/0", "N/A"):
            return None
        if "/" in value:
            num, den = value.split("/", 1)
            den = float(den)
            return round(float(num) / den, 3) if den else None
        return round(float(value), 3)
    except (TypeError, ValueError):
        return None


def probe(path):
    result = subprocess.run(
        [config.ffprobe_bin(), "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or "ffprobe failed").strip()[-300:])
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format", {})
    duration = None
    for candidate in (fmt.get("duration"), (video or {}).get("duration"), (audio or {}).get("duration")):
        try:
            duration = float(candidate)
            if duration > 0:
                break
        except (TypeError, ValueError):
            continue
    width = (video or {}).get("width")
    height = (video or {}).get("height")
    rotation = 0
    for side in (video or {}).get("side_data_list", []) or []:
        if "rotation" in side:
            try:
                rotation = int(side["rotation"])
            except (TypeError, ValueError):
                pass
    if abs(rotation) in (90, 270) and width and height:
        width, height = height, width
    return {
        "duration": duration or 0.0,
        "width": width,
        "height": height,
        "fps": _fraction((video or {}).get("avg_frame_rate")) or _fraction((video or {}).get("r_frame_rate")),
        "video_codec": (video or {}).get("codec_name"),
        "pix_fmt": (video or {}).get("pix_fmt"),
        "audio_codec": (audio or {}).get("codec_name"),
        "has_audio": 1 if audio else 0,
        "has_video": bool(video),
    }


def clean_path(path):
    """Windows long-path spelling (\\\\?\\C:\\..., as Premiere writes it) -> normal path."""
    path = str(path or "")
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\") or path.startswith("//?/"):
        return path[4:]
    return path


def _norm(path):
    return os.path.normcase(os.path.abspath(clean_path(path))).rstrip("\\/")


def is_inside(path, folder):
    """True if path is folder itself or somewhere under it (whole folder names only,
    so "Long test 2" is NOT inside "Long test")."""
    path, folder = _norm(path), _norm(folder)
    return path == folder or path.startswith(folder + os.sep)


def in_folders(path, folders):
    return bool(path) and any(is_inside(path, f) for f in folders)


def iter_media_files(folders, exclude_roots=()):
    for folder in folders:
        folder = os.path.abspath(clean_path(folder))
        if os.path.isfile(folder):       # a single file (e.g. only the files of a Premiere project)
            name = os.path.basename(folder)
            ext = os.path.splitext(name)[1].lower()
            if (ext in config.VIDEO_EXTENSIONS or ext in config.AUDIO_EXTENSIONS or ext in config.IMAGE_EXTENSIONS) \
                    and not name.startswith("._"):
                yield folder, os.path.dirname(folder)
            continue
        if not os.path.isdir(folder):
            continue
        # An output folder is only skipped when it sits INSIDE the footage folder.
        # If the footage folder is inside (or equal to) it, the footage is still scanned.
        exclude = [_norm(e) for e in exclude_roots if e and not is_inside(folder, e)]
        for root, dirs, files in os.walk(folder):
            dirs[:] = [
                d for d in dirs
                if d.lower() not in config.SKIP_DIR_NAMES and not d.startswith(".")
                and not any(is_inside(os.path.join(root, d), e) for e in exclude)
            ]
            if any(is_inside(root, e) for e in exclude):
                continue
            for name in files:
                ext = os.path.splitext(name)[1].lower()
                if ext in config.VIDEO_EXTENSIONS or ext in config.AUDIO_EXTENSIONS or ext in config.IMAGE_EXTENSIONS:
                    if name.startswith("._"):
                        continue  # macOS metadata files on shared drives
                    yield os.path.join(root, name), folder


def assets_in_folders(conn, folders, present_only=True, where="duplicate_of IS NULL"):
    """Clips whose original location is inside the given folders (and, by default, still exist)."""
    rows = [a for a in conn.execute(f"SELECT * FROM assets WHERE {where} ORDER BY id")
            if in_folders(a["original_path"], folders)]
    if present_only:
        rows = [a for a in rows if current_path(a)]
    return rows


def register_folders(conn, folders, exclude_roots=(), progress=None, cancelled=lambda: False):
    """Add new files, refresh changed ones, flag duplicates. Returns a summary."""
    summary = {"found": 0, "new": 0, "changed": 0, "unchanged": 0, "duplicates": 0, "errors": []}
    organized = {
        os.path.normcase(r[0]) for r in conn.execute(
            "SELECT organized_path FROM assets WHERE organized_path IS NOT NULL")
    }
    files = list(iter_media_files(folders, exclude_roots))
    summary["found"] = len(files)
    summary["missing"] = sum(1 for a in assets_in_folders(conn, folders, present_only=False) if not current_path(a))
    for index, (path, root) in enumerate(files, 1):
        if cancelled():
            break
        if progress:
            progress(index, len(files), path)
        if os.path.normcase(path) in organized:
            continue  # FolderX's own organized copy/link of a known asset
        try:
            stat = os.stat(path)
            row = conn.execute(
                "SELECT id, file_size_bytes, file_mtime FROM assets WHERE original_path = ?", (path,)
            ).fetchone()
            if row and row["file_size_bytes"] == stat.st_size and abs((row["file_mtime"] or 0) - stat.st_mtime) < 2:
                summary["unchanged"] += 1
                continue
            is_image = os.path.splitext(path)[1].lower() in config.IMAGE_EXTENSIONS
            if is_image:
                try:
                    info = probe(path)
                except Exception:   # e.g. HEIC on an older FFmpeg; the image step tries other readers
                    info = {"duration": 0.0, "width": None, "height": None, "fps": None, "video_codec": None,
                            "audio_codec": None, "has_audio": 0, "has_video": 1, "pix_fmt": None}
                info.update(duration=0.0, fps=None, audio_codec=None, has_audio=0)
            else:
                info = probe(path)
            qhash = quick_hash(path, stat.st_size)
            kind = "image" if is_image else ("video" if info["has_video"] else "audio")
            values = (
                os.path.basename(path), stat.st_size, info["duration"], info["width"], info["height"],
                info["fps"], info["video_codec"], info["audio_codec"], info["has_audio"],
                stat.st_mtime, qhash, root, kind,
                json.dumps({"pix_fmt": info["pix_fmt"]}),
            )
            if row:
                # File was replaced or edited: forget the old analysis of it.
                conn.execute("DELETE FROM shots WHERE asset_id = ?", (row["id"],))
                conn.execute("DELETE FROM transcripts WHERE asset_id = ?", (row["id"],))
                conn.execute("DELETE FROM transcript_search_index WHERE asset_id = ?", (row["id"],))
                conn.execute(
                    """UPDATE assets SET filename=?, file_size_bytes=?, duration_seconds=?, width=?, height=?,
                       fps=?, video_codec=?, audio_codec=?, has_audio=?, file_mtime=?, quick_hash=?,
                       source_root=?, media_kind=?, sampling_info=?, pipeline_stage='new', pipeline_error=NULL,
                       duplicate_of=NULL, ai_description=NULL, ai_metadata=NULL, folder_category=NULL,
                       new_filename=NULL, scan_status='registered', updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                    values + (row["id"],),
                )
                asset_id = row["id"]
                summary["changed"] += 1
            else:
                cursor = conn.execute(
                    """INSERT INTO assets (filename, file_size_bytes, duration_seconds, width, height, fps,
                       video_codec, audio_codec, has_audio, file_mtime, quick_hash, source_root, media_kind,
                       sampling_info, original_path, pipeline_stage, scan_status)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'new', 'registered')""",
                    values + (path,),
                )
                asset_id = cursor.lastrowid
                summary["new"] += 1
            twin = conn.execute(
                """SELECT id FROM assets WHERE quick_hash = ? AND file_size_bytes = ? AND id != ?
                   AND duplicate_of IS NULL ORDER BY id LIMIT 1""",
                (qhash, stat.st_size, asset_id),
            ).fetchone()
            if twin:
                conn.execute("UPDATE assets SET duplicate_of = ? WHERE id = ?", (twin["id"], asset_id))
                summary["duplicates"] += 1
            conn.commit()
        except Exception as error:  # one bad file must not stop a 300 GB scan
            conn.rollback()
            summary["errors"].append(f"{path}: {error}")
    return summary


def current_path(asset):
    """Where the file physically is now (moved files live at organized_path)."""
    for key in ("original_path", "organized_path"):
        value = asset[key] if key in asset.keys() else None
        if value and os.path.isfile(value):
            return value
    return None
