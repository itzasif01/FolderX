
import argparse
import json
import sqlite3
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "folderx.db"

OLLAMA_URL = "http://localhost:11434/api/generate"
MODEL = "qwen2.5:14b"


PROMPT = """
You are analyzing a complete video asset for a professional video editor.

You will receive analyzed shots from one video.

Create an accurate overall summary using ONLY the information provided.

Return valid JSON only, using this structure:

{
    "description": "Overall video description",
    "main_subjects": ["subject 1"],
    "main_activities": ["activity 1"],
    "environments": ["environment 1"],
    "content_categories": ["category 1"],
    "search_tags": ["tag 1"],
    "overall_content_type": "A-Roll, B-Roll, Mixed, or Undefined"
}

Rules:
- Summarize the complete video.
- Use only supported information.
- Do not invent people, professions, locations, or actions.
- Preserve uncertainty.
- Do not reinterpret individual shot classifications.
- If classifications differ, consider Mixed.
- Do not invent confidence scores.
"""


def call_ollama(shots):
    payload = {
        "model": MODEL,
        "prompt": PROMPT + "\n\nSHOT ANALYSES:\n" + json.dumps(
            shots, ensure_ascii=False, indent=2
        ),
        "stream": False,
        "format": "json",
    }

    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )

    with urllib.request.urlopen(request, timeout=300) as response:
        result = json.loads(response.read().decode("utf-8"))

    return json.loads(result["response"])


def analyze_asset(conn, asset_id):
    asset = conn.execute(
        "SELECT * FROM assets WHERE id = ?", (asset_id,)
    ).fetchone()

    if asset is None:
        print(f"Asset {asset_id}: not found")
        return False

    rows = conn.execute(
        """
        SELECT id, start_seconds, end_seconds, description,
               classification, classification_confidence,
               subjects, actions, camera_shot, camera_angle
        FROM shots
        WHERE asset_id = ?
        AND ai_analysis_status = 'completed'
        ORDER BY start_seconds
        """,
        (asset_id,),
    ).fetchall()

    if not rows:
        print(f"Asset {asset_id}: no completed shot analyses")
        return False

    shots = []

    for row in rows:
        shots.append({
            "shot_id": row["id"],
            "start_seconds": row["start_seconds"],
            "end_seconds": row["end_seconds"],
            "description": row["description"],
            "classification": row["classification"],
            "classification_confidence": row["classification_confidence"],
            "subjects": json.loads(row["subjects"] or "[]"),
            "actions": json.loads(row["actions"] or "[]"),
            "camera_shot": row["camera_shot"],
            "camera_angle": row["camera_angle"],
        })

    print(f"\nAnalyzing {asset['filename']} using {len(shots)} shots...")

    analysis = call_ollama(shots)

    required = [
        "description", "main_subjects", "main_activities",
        "environments", "content_categories", "search_tags",
        "overall_content_type",
    ]

    for key in required:
        if key not in analysis:
            raise ValueError(f"Missing AI field: {key}")

    allowed_types = {"A-Roll", "B-Roll", "Mixed", "Undefined"}

    if analysis["overall_content_type"] not in allowed_types:
        raise ValueError("Invalid overall content type")

    for key in [
        "main_subjects", "main_activities", "environments",
        "content_categories", "search_tags",
    ]:
        if not isinstance(analysis[key], list):
            raise ValueError(f"Invalid field type: {key}")

    metadata = json.loads(asset["ai_metadata"] or "{}")

    metadata.update({
        "asset_id": asset_id,
        "model": MODEL,
        "overall_analysis": analysis,
        "shot_ids": [shot["shot_id"] for shot in shots],
    })

    with conn:
        conn.execute(
            """
            UPDATE assets
            SET ai_description = ?,
                ai_metadata = ?,
                scan_status = 'analyzed',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                analysis["description"],
                json.dumps(metadata, ensure_ascii=False),
                asset_id,
            ),
        )

    print(f"Asset {asset_id}: completed")
    print(json.dumps(analysis, indent=2, ensure_ascii=False))
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()

    if not args.db.exists():
        raise FileNotFoundError(f"Database not found: {args.db}")

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row

    completed = 0
    failed = 0

    try:
        assets = conn.execute(
            "SELECT id FROM assets ORDER BY id"
        ).fetchall()

        print("Database:", args.db.resolve())
        print("Assets to analyze:", len(assets))

        for asset in assets:
            try:
                if analyze_asset(conn, asset["id"]):
                    completed += 1
                else:
                    failed += 1
            except Exception as error:
                failed += 1
                print(f"Asset {asset['id']}: FAILED - {error}")

    finally:
        conn.close()

    print("\nASSET ANALYSIS SUMMARY")
    print("Completed:", completed)
    print("Failed:", failed)


if __name__ == "__main__":
    main()
