import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "database" / "folderx.db"

DB.parent.mkdir(parents=True, exist_ok=True)

conn = sqlite3.connect(DB)
conn.execute("PRAGMA foreign_keys = ON")

conn.executescript("""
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

CREATE INDEX IF NOT EXISTS idx_shots_asset ON shots(asset_id);
CREATE INDEX IF NOT EXISTS idx_shots_classification ON shots(classification);
CREATE INDEX IF NOT EXISTS idx_transcripts_asset ON transcripts(asset_id);
CREATE INDEX IF NOT EXISTS idx_frame_analyses_shot
ON frame_analyses(shot_id);
CREATE INDEX IF NOT EXISTS idx_organization_logs_asset
ON organization_logs(asset_id);

CREATE INDEX IF NOT EXISTS idx_organization_logs_status
ON organization_logs(status);
""")
# Add new asset columns to existing databases
existing_columns = {
    row[1] for row in conn.execute("PRAGMA table_info(assets)")
}

new_columns = {
    "new_filename": "TEXT",
    "organized_path": "TEXT",
    "folder_category": "TEXT",
    "ai_description": "TEXT",
    "ai_metadata": "TEXT",
}

for column, data_type in new_columns.items():
    if column not in existing_columns:
        conn.execute(
            f"ALTER TABLE assets ADD COLUMN {column} {data_type}"
        )
        print(f"Added column: {column}")
# Add new shot AI columns to existing databases
existing_shot_columns = {
    row[1] for row in conn.execute("PRAGMA table_info(shots)")
}

new_shot_columns = {
    "ai_analysis_json": "TEXT",
    "ai_model": "TEXT",
    "ai_analysis_status": "TEXT DEFAULT 'pending'",
}

for column, data_type in new_shot_columns.items():
    if column not in existing_shot_columns:
        conn.execute(
            f"ALTER TABLE shots ADD COLUMN {column} {data_type}"
        )
        print(f"Added shot column: {column}")
conn.commit()

print("FolderX database initialized.")
print(f"Database: {DB}")

for row in conn.execute(
    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
):
    print(" -", row[0])

conn.close()
