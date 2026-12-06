"""Database for the FolderX app.

Same tables and columns as the existing FolderX databases (init_db.py plus the
AI columns the analyzers added), so every existing module in src/ works on it
unchanged. Extra columns are only ever ADDED, never removed or renamed.
"""
import sqlite3
from pathlib import Path

BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    original_path TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    new_filename TEXT,
    organized_path TEXT,
    folder_category TEXT,
    ai_description TEXT,
    ai_metadata TEXT,
    file_size_bytes INTEGER,
    duration_seconds REAL,
    width INTEGER,
    height INTEGER,
    fps REAL,
    video_codec TEXT,
    audio_codec TEXT,
    has_audio INTEGER,
    file_hash TEXT,
    scan_status TEXT DEFAULT 'registered',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS shots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL,
    start_seconds REAL NOT NULL,
    end_seconds REAL NOT NULL,
    classification TEXT DEFAULT 'unclassified',
    classification_confidence REAL,
    description TEXT,
    subjects TEXT,
    actions TEXT,
    camera_shot TEXT,
    camera_angle TEXT,
    visual_quality TEXT,
    usability_score REAL,
    review_required INTEGER DEFAULT 0,
    analysis_status TEXT DEFAULT 'pending',
    FOREIGN KEY (asset_id) REFERENCES assets(id) ON DELETE CASCADE,
    UNIQUE(asset_id, start_seconds, end_seconds)
);

CREATE TABLE IF NOT EXISTS frame_analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shot_id INTEGER NOT NULL,
    source_frame_index INTEGER,
    timestamp_seconds REAL NOT NULL,
    description TEXT,
    classification TEXT,
    tags TEXT,
    focus_score INTEGER,
    exposure TEXT,
    stability TEXT,
    audio_quality TEXT,
    atmosphere TEXT,
    energy TEXT,
    edit_position TEXT,
    edit_reason TEXT,
    camera_motion TEXT,
    thumbnail_path TEXT,
    FOREIGN KEY (shot_id) REFERENCES shots(id) ON DELETE CASCADE,
    UNIQUE(shot_id, timestamp_seconds)
);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS shot_tags (
    shot_id INTEGER NOT NULL,
    tag_id INTEGER NOT NULL,
    PRIMARY KEY (shot_id, tag_id),
    FOREIGN KEY (shot_id) REFERENCES shots(id) ON DELETE CASCADE,
    FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS transcripts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL,
    start_seconds REAL,
    end_seconds REAL,
    text TEXT NOT NULL,
    speaker TEXT,
    FOREIGN KEY (asset_id) REFERENCES assets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS analysis_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL,
    model_name TEXT,
    status TEXT DEFAULT 'pending',
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY (asset_id) REFERENCES assets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS organization_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL,
    original_path TEXT NOT NULL,
    destination_path TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    new_filename TEXT NOT NULL,
    operation TEXT DEFAULT 'move',
    status TEXT DEFAULT 'pending',
    error TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS transcript_search_index (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL,
    start_seconds REAL NOT NULL,
    end_seconds REAL NOT NULL,
    text TEXT NOT NULL,
    embedding BLOB NOT NULL,
    dimensions INTEGER NOT NULL,
    model_name TEXT NOT NULL,
    FOREIGN KEY (asset_id) REFERENCES assets(id) ON DELETE CASCADE
);

-- tiny picture fingerprints, kept out of frame_analyses so exports stay plain JSON
CREATE TABLE IF NOT EXISTS frame_fingerprints (
    frame_id INTEGER PRIMARY KEY,
    fingerprint BLOB NOT NULL,
    FOREIGN KEY (frame_id) REFERENCES frame_analyses(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_shots_asset ON shots(asset_id);
CREATE INDEX IF NOT EXISTS idx_shots_classification ON shots(classification);
CREATE INDEX IF NOT EXISTS idx_transcripts_asset ON transcripts(asset_id);
CREATE INDEX IF NOT EXISTS idx_frame_analyses_shot ON frame_analyses(shot_id);
CREATE INDEX IF NOT EXISTS idx_organization_logs_asset ON organization_logs(asset_id);
CREATE INDEX IF NOT EXISTS idx_organization_logs_status ON organization_logs(status);
CREATE INDEX IF NOT EXISTS idx_tsi_asset ON transcript_search_index(asset_id);
"""

# Columns the existing analyzers expect (added by them over time) plus the
# app's own bookkeeping. Added only if missing.
EXTRA_COLUMNS = {
    "assets": {
        "file_mtime": "REAL",
        "quick_hash": "TEXT",
        "source_root": "TEXT",
        "media_kind": "TEXT",              # video | audio
        "pipeline_stage": "TEXT DEFAULT 'new'",
        "pipeline_error": "TEXT",
        "duplicate_of": "INTEGER",
        "speech_ratio": "REAL",
        "sampling_info": "TEXT",
    },
    "shots": {
        "ai_analysis_json": "TEXT",
        "ai_model": "TEXT",
        "ai_analysis_status": "TEXT DEFAULT 'pending'",
    },
    "frame_analyses": {
        "ai_description": "TEXT",
        "ai_people": "TEXT",
        "ai_actions": "TEXT",
        "ai_environment": "TEXT",
        "ai_camera_shot_type": "TEXT",
        "ai_tags": "TEXT",
        "ai_analysis_json": "TEXT",
        "ai_model": "TEXT",
        "ai_analysis_status": "TEXT DEFAULT 'pending'",
        "moment_start": "REAL",
        "moment_end": "REAL",
        "reused_from": "INTEGER",
    },
}

# Pipeline stages in order. An asset only moves forward.
STAGES = ["new", "sampled", "transcribed", "described", "analyzed", "indexed", "classified", "named"]


def connect(db_path, check_same_thread=True):
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=60, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 60000")
    return conn


def ensure_schema(db_path):
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(BASE_SCHEMA)
        for table, columns in EXTRA_COLUMNS.items():
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            for column, kind in columns.items():
                if column not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_assets_stage ON assets(pipeline_stage)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_assets_hash ON assets(quick_hash)")
        conn.commit()
    finally:
        conn.close()


def stage_at_least(stage, target):
    try:
        return STAGES.index(stage or "new") >= STAGES.index(target)
    except ValueError:
        return False


def set_stage(conn, asset_id, stage, error=None):
    conn.execute(
        "UPDATE assets SET pipeline_stage = ?, pipeline_error = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (stage, error, asset_id),
    )
    conn.commit()


def library_stats(conn, folders=None):
    """Totals for the whole library, or (with folders) only for clips in those folders that still exist."""
    if folders is None:
        ids_sql, ids = "", []
    else:
        from . import media
        ids = [a["id"] for a in media.assets_in_folders(conn, folders, where="1=1")]
        ids_sql = " AND id IN (%s)" % ",".join(str(i) for i in ids) if ids else " AND 0"
    asset_ids_sql = ids_sql.replace(" id IN", " asset_id IN")
    stats = {}
    stats["assets"] = conn.execute("SELECT COUNT(*) FROM assets WHERE duplicate_of IS NULL" + ids_sql).fetchone()[0]
    stats["images"] = conn.execute(
        "SELECT COUNT(*) FROM assets WHERE duplicate_of IS NULL AND media_kind = 'image'" + ids_sql).fetchone()[0]
    stats["duplicates"] = conn.execute(
        "SELECT COUNT(*) FROM assets WHERE duplicate_of IS NOT NULL" + ids_sql).fetchone()[0]
    stats["hours"] = round((conn.execute(
        "SELECT COALESCE(SUM(duration_seconds),0) FROM assets WHERE duplicate_of IS NULL" + ids_sql
    ).fetchone()[0]) / 3600, 2)
    stats["shots"] = conn.execute("SELECT COUNT(*) FROM shots WHERE 1=1" + asset_ids_sql).fetchone()[0]
    stats["frames_described"] = conn.execute(
        "SELECT COUNT(*) FROM frame_analyses WHERE ai_analysis_status = 'completed'"
        + (" AND shot_id IN (SELECT id FROM shots WHERE 1=1" + asset_ids_sql + ")" if asset_ids_sql else "")).fetchone()[0]
    stats["transcript_segments"] = conn.execute(
        "SELECT COUNT(*) FROM transcripts WHERE 1=1" + asset_ids_sql).fetchone()[0]
    stats["by_stage"] = {r[0] or "new": r[1] for r in conn.execute(
        "SELECT pipeline_stage, COUNT(*) FROM assets WHERE duplicate_of IS NULL" + ids_sql + " GROUP BY pipeline_stage")}
    stats["errors"] = conn.execute(
        "SELECT COUNT(*) FROM assets WHERE pipeline_error IS NOT NULL AND pipeline_error != ''" + ids_sql).fetchone()[0]
    stats["organized"] = conn.execute(
        "SELECT COUNT(*) FROM assets WHERE organized_path IS NOT NULL" + ids_sql).fetchone()[0]
    if folders is not None:
        stats["library_assets"] = conn.execute(
            "SELECT COUNT(*) FROM assets WHERE duplicate_of IS NULL").fetchone()[0]
    return stats
