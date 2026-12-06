import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "folderx.db"

sys.path.insert(0, str(ROOT / "src"))
from arkiv_reader import get_media_record_by_path


def restore_metadata():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        assets = conn.execute(
            "SELECT id, original_path, ai_metadata FROM assets"
        ).fetchall()

        restored = 0

        for asset in assets:
            arkiv = get_media_record_by_path(asset["original_path"])

            if arkiv is None:
                print(f"Asset {asset['id']}: Arkiv record not found")
                continue

            current = json.loads(asset["ai_metadata"] or "{}")

            # Preserve the existing FolderX AI analysis.
            overall_analysis = current.get("overall_analysis")
            shot_ids = current.get("shot_ids", [])
            model = current.get("model")

            # Restore the complete original Arkiv record.
            metadata = {
                "asset_id": asset["id"],
                "arkiv_source": arkiv,
                "overall_analysis": overall_analysis,
                "model": model,
                "shot_ids": shot_ids,
            }

            with conn:
                conn.execute(
                    """
                    UPDATE assets
                    SET ai_metadata = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        json.dumps(metadata, ensure_ascii=False),
                        asset["id"],
                    ),
                )

            print(
                f"Asset {asset['id']}: restored "
                f"({arkiv['filename']})"
            )
            restored += 1

        print(f"\nRestoration completed: {restored} assets")

    finally:
        conn.close()


if __name__ == "__main__":
    restore_metadata()