import sqlite3

conn = sqlite3.connect("database/folderx_diverse_test.db")

print("TOTAL FRAMES:",
      conn.execute("SELECT COUNT(*) FROM frame_analyses").fetchone()[0])

print("COMPLETED:",
      conn.execute("""
          SELECT COUNT(*) FROM frame_analyses
          WHERE ai_analysis_status = 'completed'
      """).fetchone()[0])

print("DESCRIPTIONS SAVED:",
      conn.execute("""
          SELECT COUNT(*) FROM frame_analyses
          WHERE ai_description IS NOT NULL
          AND ai_description != ''
      """).fetchone()[0])

rows = conn.execute("""
    SELECT id, ai_description, ai_camera_shot_type, ai_model
    FROM frame_analyses
    ORDER BY id
""").fetchall()

for row in rows:
    print(f"\nFrame {row[0]} | {row[2]} | {row[3]}")
    print(row[1][:220] if row[1] else "NO DESCRIPTION")

conn.close()