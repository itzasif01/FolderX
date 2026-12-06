
import argparse
import base64
import json
import sqlite3
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "folderx.db"

OLLAMA_URL = "http://localhost:11434/api/generate"
MODEL = "qwen2.5vl:7b"


PROMPT = """
You are analyzing a video frame for a professional video editor.

Describe only what is visibly supported by the image.

Return valid JSON only, using this structure:

{
  "description": "Detailed but concise description of the visible scene",
  "people": [
    {
      "position": "left, center, right, or another clear position",
      "description": "Visible appearance and activity"
    }
  ],
  "actions": [
    {
      "subject": "Person or object",
      "description": "Clearly visible action"
    }
  ],
  "environment": "Description of the visible setting",
  "camera_shot_type": "Camera framing and angle if identifiable",
  "tags": ["tag1", "tag2"]
}

Rules:
- Do not invent people, objects, actions, or context.
- Do not infer someone's profession unless visually supported.
- If no people are visible, return an empty people list.
- If no clear action is visible, return an empty actions list.
- Describe the environment using visible evidence.
- Include camera framing such as close-up, medium shot, or wide shot.
- Mention camera movement only if it can reasonably be identified.
- Use concise, useful English search tags.
- Preserve uncertainty.
"""


def call_ollama(image_path):
    image_path = Path(image_path).resolve()

    if not image_path.exists():
        raise FileNotFoundError(f"Thumbnail not found: {image_path}")

    image_base64 = base64.b64encode(
        image_path.read_bytes()
    ).decode("ascii")

    payload = {
        "model": MODEL,
        "prompt": PROMPT,
        "images": [image_base64],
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

    analysis = json.loads(result["response"])

    required = [
        "description",
        "people",
        "actions",
        "environment",
        "camera_shot_type",
        "tags",
    ]

    for key in required:
        if key not in analysis:
            raise ValueError(f"Missing AI field: {key}")

    if not isinstance(analysis["people"], list):
        raise ValueError("People must be a list.")

    if not isinstance(analysis["actions"], list):
        raise ValueError("Actions must be a list.")

    if not isinstance(analysis["tags"], list):
        raise ValueError("Tags must be a list.")

    return analysis


def analyze_frame(conn, frame, thumbnail_root):
    frame_id = frame["id"]

    print(
        f"\nAnalyzing frame {frame_id} "
        f"at {frame['timestamp_seconds']}s..."
    )

    try:
        thumbnail_path = Path(frame["thumbnail_path"])

        if not thumbnail_path.is_absolute():
            thumbnail_path = thumbnail_root / thumbnail_path

        analysis = call_ollama(thumbnail_path)

        with conn:
            conn.execute(
                """
                UPDATE frame_analyses
                SET
                    ai_description = ?,
                    ai_people = ?,
                    ai_actions = ?,
                    ai_environment = ?,
                    ai_camera_shot_type = ?,
                    ai_tags = ?,
                    ai_analysis_json = ?,
                    ai_model = ?,
                    ai_analysis_status = 'completed'
                WHERE id = ?
                """,
                (
                    analysis["description"],
                    json.dumps(analysis["people"], ensure_ascii=False),
                    json.dumps(analysis["actions"], ensure_ascii=False),
                    analysis["environment"],
                    analysis["camera_shot_type"],
                    json.dumps(analysis["tags"], ensure_ascii=False),
                    json.dumps(analysis, ensure_ascii=False),
                    MODEL,
                    frame_id,
                ),
            )

        print(f"Frame {frame_id}: completed")

    except Exception as error:
        with conn:
            conn.execute(
                """
                UPDATE frame_analyses
                SET ai_analysis_status = 'failed'
                WHERE id = ?
                """,
                (frame_id,),
            )

        print(f"Frame {frame_id}: FAILED - {error}")


def main():
    parser = argparse.ArgumentParser(
        description="Analyze FolderX video frames using Ollama vision."
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB,
        help="FolderX SQLite database path",
    )

    parser.add_argument(
        "--thumbnail-root",
        type=Path,
        required=True,
        help="Root directory containing the Arkiv thumbnail folder",
    )

    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Retry previously failed frames",
    )

    args = parser.parse_args()

    db_path = args.db.resolve()
    thumbnail_root = args.thumbnail_root.resolve()

    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    if not thumbnail_root.exists():
        raise FileNotFoundError(
            f"Thumbnail root not found: {thumbnail_root}"
        )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    try:
        statuses = ["pending"]

        if args.retry_failed:
            statuses.append("failed")

        placeholders = ",".join("?" for _ in statuses)

        frames = conn.execute(
            f"""
            SELECT
                id,
                timestamp_seconds,
                thumbnail_path
            FROM frame_analyses
            WHERE ai_analysis_status IN ({placeholders})
            ORDER BY id
            """,
            statuses,
        ).fetchall()

        print(f"Database: {db_path}")
        print(f"Model: {MODEL}")
        print(f"Thumbnail root: {thumbnail_root}")
        print(f"Frames to analyze: {len(frames)}")

        for frame in frames:
            analyze_frame(conn, frame, thumbnail_root)

        completed = conn.execute(
            """
            SELECT COUNT(*)
            FROM frame_analyses
            WHERE ai_analysis_status = 'completed'
            """
        ).fetchone()[0]

        failed = conn.execute(
            """
            SELECT COUNT(*)
            FROM frame_analyses
            WHERE ai_analysis_status = 'failed'
            """
        ).fetchone()[0]

        print("\nANALYSIS SUMMARY")
        print(f"Completed: {completed}")
        print(f"Failed: {failed}")

    finally:
        conn.close()


if __name__ == "__main__":
    main()
