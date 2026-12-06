import sqlite3
from pathlib import Path

db = Path("database/folderx_diverse_test.db")
conn = sqlite3.connect(db)
conn.row_factory = sqlite3.Row

rows = conn.execute("""
    SELECT
        a.filename,
        f.id AS frame_id,
        f.timestamp_seconds,
        f.thumbnail_path,
        f.description
    FROM frame_analyses f
    JOIN shots s ON f.shot_id = s.id
    JOIN assets a ON s.asset_id = a.id
    ORDER BY a.id, f.id
""").fetchall()

for row in rows:
    thumbnail = Path(row["thumbnail_path"])
    if not thumbnail.is_absolute():
        thumbnail = Path("..") / "03_Diverse_Test_Footage" / thumbnail

    print(
        row["filename"],
        "| Frame:", row["frame_id"],
        "| Time:", row["timestamp_seconds"],
        "| Thumbnail:", row["thumbnail_path"],
        "| Exists:", thumbnail.exists()
    )

print("\nTotal frames:", len(rows))
conn.close()