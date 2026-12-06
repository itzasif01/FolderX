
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
You are analyzing video footage for a professional video editor.

You will receive observations from multiple frames of one continuous video shot.

Combine them into one accurate shot-level analysis.

Return valid JSON only, using this structure:

{
  "description": "Overall description of the shot",
  "classification": "A-Roll, B-Roll, Talking-Head, Product-Shot, Transition, Establishing, or Undefined",
  "classification_confidence": 0.0,
  "subjects": ["subject 1", "subject 2"],
  "actions": [
    {
      "description": "Observed action",
      "observed_at": [4.02, 8.04]
    }
  ],
  "camera_shot": "Camera framing",
  "camera_angle": "Camera angle if identifiable",
  "tags": ["tag1", "tag2"]
}

Rules:
- Classify footage based on visible content, not Arkiv's classification.
- A-Roll means primary footage where a person directly communicates to the audience or participates in an interview or conversation.
- B-Roll means supporting visual footage used to illustrate a subject or activity.
- Do not classify every shot containing people as A-Roll.
- Do not invent actions between sampled frames.
- Preserve uncertainty.
- Use only information supported by the observations.
- Confidence must be between 0 and 1.
- Keep tags concise and useful for footage search.
"""


def call_ollama(frame_observations):
    payload = {
        "model": MODEL,
        "prompt": PROMPT + "\n\nFRAME OBSERVATIONS:\n" + json.dumps(
            frame_observations,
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


def analyze_shot(conn, shot_id):
    try:
        shot = conn.execute(
            "SELECT * FROM shots WHERE id = ?",
            (shot_id,),
        ).fetchone()

        if shot is None:
            raise ValueError(f"Shot {shot_id} not found.")

        frames = conn.execute(
            """
            SELECT
                timestamp_seconds,
                ai_description,
                ai_people,
                ai_actions,
                ai_environment,
                ai_camera_shot_type,
                ai_tags
            FROM frame_analyses
            WHERE shot_id = ?
            AND ai_analysis_status = 'completed'
            ORDER BY timestamp_seconds
            """,
            (shot_id,),
        ).fetchall()

        if not frames:
            raise ValueError("No completed AI frame analyses found.")

        observations = []

        for frame in frames:
            observations.append({
                "timestamp": frame["timestamp_seconds"],
                "description": frame["ai_description"],
                "people": json.loads(frame["ai_people"] or "[]"),
                "actions": json.loads(frame["ai_actions"] or "[]"),
                "environment": frame["ai_environment"],
                "camera_shot_type": frame["ai_camera_shot_type"],
                "tags": json.loads(frame["ai_tags"] or "[]"),
            })

        print(
            f"\nAnalyzing shot {shot_id} "
            f"using {len(observations)} frames..."
        )

        analysis = call_ollama(observations)

        allowed_classifications = {
            "A-Roll",
            "B-Roll",
            "Talking-Head",
            "Product-Shot",
            "Transition",
            "Establishing",
            "Undefined",
        }

        if analysis.get("classification") not in allowed_classifications:
            raise ValueError("Invalid shot classification.")

        confidence = float(analysis["classification_confidence"])

        if not 0 <= confidence <= 1:
            raise ValueError(
                "Classification confidence must be between 0 and 1."
            )

        required = [
            "description",
            "subjects",
            "actions",
            "camera_shot",
            "camera_angle",
            "tags",
        ]

        for key in required:
            if key not in analysis:
                raise ValueError(f"Missing AI field: {key}")

        if not isinstance(analysis["subjects"], list):
            raise ValueError("Subjects must be a list.")

        if not isinstance(analysis["actions"], list):
            raise ValueError("Actions must be a list.")

        if not isinstance(analysis["tags"], list):
            raise ValueError("Tags must be a list.")

        with conn:
            conn.execute(
                """
                UPDATE shots
                SET
                    description = ?,
                    classification = ?,
                    classification_confidence = ?,
                    subjects = ?,
                    actions = ?,
                    camera_shot = ?,
                    camera_angle = ?,
                    ai_analysis_json = ?,
                    ai_model = ?,
                    ai_analysis_status = 'completed',
                    analysis_status = 'analyzed'
                WHERE id = ?
                """,
                (
                    analysis["description"],
                    analysis["classification"],
                    confidence,
                    json.dumps(analysis["subjects"], ensure_ascii=False),
                    json.dumps(analysis["actions"], ensure_ascii=False),
                    analysis["camera_shot"],
                    analysis["camera_angle"],
                    json.dumps(analysis, ensure_ascii=False),
                    MODEL,
                    shot_id,
                ),
            )

        print(f"Shot {shot_id}: completed")
        print(json.dumps(analysis, indent=2, ensure_ascii=False))

        return True

    except Exception as error:
        with conn:
            conn.execute(
                """
                UPDATE shots
                SET ai_analysis_status = 'failed'
                WHERE id = ?
                """,
                (shot_id,),
            )

        print(f"Shot {shot_id}: FAILED - {error}")
        return False


def main():
    parser = argparse.ArgumentParser(
        description="Analyze FolderX shots using Ollama."
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB,
        help="FolderX SQLite database path",
    )

    args = parser.parse_args()
    db_path = args.db.resolve()

    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    try:
        shots = conn.execute(
            """
            SELECT id
            FROM shots
            WHERE ai_analysis_status IS NULL
               OR ai_analysis_status IN ('pending', 'failed')
            ORDER BY id
            """
        ).fetchall()

        print(f"Database: {db_path}")
        print(f"Model: {MODEL}")
        print(f"Shots to analyze: {len(shots)}")

        completed = 0
        failed = 0

        for shot in shots:
            if analyze_shot(conn, shot["id"]):
                completed += 1
            else:
                failed += 1

        print("\nSHOT ANALYSIS SUMMARY")
        print(f"Completed this run: {completed}")
        print(f"Failed this run: {failed}")

    finally:
        conn.close()


if __name__ == "__main__":
    main()
