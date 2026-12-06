import sqlite3
import json

conn = sqlite3.connect("database/folderx.db")
conn.row_factory = sqlite3.Row

rows = conn.execute("""
    SELECT *
    FROM frame_analyses
    ORDER BY id
    LIMIT 1
""").fetchall()

for row in rows:
    for key, value in dict(row).items():
        if key == "thumbnail_path":
            print(f"{key}: {value}")
        elif key == "ai_analysis_json":
            print(f"{key}: {value}")
        else:
            print(f"{key}: {value}")

conn.close()