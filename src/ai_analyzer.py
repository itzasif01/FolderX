
import json
import sqlite3
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "folderx.db"

OLLAMA_URL = "http://localhost:11434/api/generate"
MODEL = "qwen2.5:14b"


PROMPT = """
You are analyzing a complete video asset for a professional video editor.

You will receive analyzed shots from one video.

Create an accurate overall summary of the video using ONLY the
information provided in those shot analyses.

Return valid JSON only, using this structure:

{
    "description": "Overall video description",
    "main_subjects": ["subject 1", "subject 2"],
    "main_activities": ["activity 1", "activity 2"],
    "environments": ["environment 1"],
    "content_categories": ["category 1"],
    "search_tags": ["tag 1", "tag 2"],
    "overall_content_type": "A-Roll, B-Roll, Mixed, or Undefined"
}

Rules:
- Summarize the complete video, not just one shot.
- Use only information supported by the shot analyses.
- Do not invent people, professions, locations, or actions.
- Preserve uncertainty when the observations are uncertain.
- Do not assume that every person is a professional or client.
- Use concise, useful descriptions for footage search.
- Do not change or reinterpret individual shot classifications.
- If shots have different classifications, consider Mixed.
- Confidence or certainty must not be invented.
"""


def call_ollama(shots):
    payload = {
        "model": MODEL,
        "prompt": PROMPT + "\n\nSHOT ANALYSES:\n" + json.dumps(
            shots,
            ensure_ascii=False,
            indent=2,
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


def analyze_asset(asset_id):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        asset = conn.execute(
            "SELECT * FROM assets WHERE id = ?",
            (asset_id,),
        ).fetchone()

        if asset is None:
            raise ValueError(f"Asset {asset_id} not found.")

        rows = conn.execute(
            """
            SELECT
                id,
                start_seconds,
                end_seconds,
                description,
                classification,
                classification_confidence,
                subjects,
                actions,
                camera_shot,
                camera_angle,
                ai_analysis_status
            FROM shots
            WHERE asset_id = ?
            AND ai_analysis_status = 'completed'
            ORDER BY start_seconds
            """,
            (asset_id,),
        ).fetchall()

        if not rows:
            raise ValueError("No completed shot analyses found.")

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

        print(
            f"Analyzing asset {asset_id} "
            f"using {len(shots)} completed shots..."
        )

        analysis = call_ollama(shots)

        required = [
            "description",
            "main_subjects",
            "main_activities",
            "environments",
            "content_categories",
            "search_tags",
            "overall_content_type",
        ]

        for key in required:
            if key not in analysis:
                raise ValueError(f"Missing AI field: {key}")

        allowed_types = {"A-Roll", "B-Roll", "Mixed", "Undefined"}

        if analysis["overall_content_type"] not in allowed_types:
            raise ValueError("Invalid overall content type.")

        metadata = {
            "asset_id": asset_id,
            "model": MODEL,
            "overall_analysis": analysis,
            "shot_ids": [shot["shot_id"] for shot in shots],
        }

        with conn:
            conn.execute(
                """
                UPDATE assets
                SET
                    ai_description = ?,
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

    finally:
        conn.close()


if __name__ == "__main__":
    analyze_asset(1)
