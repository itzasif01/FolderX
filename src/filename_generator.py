
import argparse
import json
import re
import sqlite3
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "folderx.db"

OLLAMA_URL = "http://localhost:11434/api/generate"
MODEL = "qwen2.5:14b"


def generate_ai_name(asset, shots):
    metadata = json.loads(asset["ai_metadata"] or "{}")
    analysis = metadata.get("overall_analysis", {})

    footage_context = {
        "description": analysis.get("description"),
        "main_subjects": analysis.get("main_subjects", []),
        "main_activities": analysis.get("main_activities", []),
        "environments": analysis.get("environments", []),
        "content_categories": analysis.get("content_categories", []),
        "search_tags": analysis.get("search_tags", []),
        "shot_analysis": shots,
    }

    prompt = f"""
You are a professional video asset naming assistant.

Generate ONE concise, descriptive filename for this footage.

Naming format:
Environment_MainSubject-MainActivity

Examples:
Dental-Clinic_Patient-Examination
Office_Hands-Typing
Studio_Person-Portrait
Outdoor_People-Conversing
Indoor_Dog-Barking

Rules:
- Use only details supported by the metadata.
- Use English and meaningful words.
- Keep the filename under 65 characters.
- Use hyphens between words.
- Do not use generic names like Video, Footage or Clip.
- Do not invent details.
- Do not include file extension or numbering.
- Return valid JSON with a "filename" field only.

Footage metadata:
{json.dumps(footage_context, ensure_ascii=False)}
"""

    payload = {
        "model": MODEL,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.2},
    }

    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=180) as response:
        result = json.loads(response.read().decode("utf-8"))

    ai_result = json.loads(result["response"])
    filename = ai_result.get("filename", "")

    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("AI returned an empty filename.")

    return filename.strip()


def clean_name(text):
    text = re.sub(r"[^a-zA-Z0-9_-]+", "-", text)
    text = re.sub(r"-+", "-", text)
    text = re.sub(r"_+", "_", text)
    return text.strip("-_")


def preview_filenames(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    completed = 0
    failed = 0
    used_names = set()

    try:
        assets = conn.execute(
            "SELECT id, filename, ai_metadata FROM assets ORDER BY id"
        ).fetchall()

        print("Database:", db_path.resolve())
        print("Assets:", len(assets))
        print("\n========== AI FILENAME GENERATOR ==========\n")

        for asset in assets:
            shots = conn.execute(
                """
                SELECT start_seconds, end_seconds, classification,
                       description, subjects, actions, ai_analysis_json
                FROM shots
                WHERE asset_id = ?
                ORDER BY start_seconds
                """,
                (asset["id"],),
            ).fetchall()

            shot_data = []

            for shot in shots:
                shot_data.append({
                    "start_seconds": shot["start_seconds"],
                    "end_seconds": shot["end_seconds"],
                    "classification": shot["classification"],
                    "description": shot["description"],
                    "subjects": shot["subjects"],
                    "actions": shot["actions"],
                    "ai_analysis": (
                        json.loads(shot["ai_analysis_json"])
                        if shot["ai_analysis_json"] else None
                    ),
                })

            print(f"Generating name for asset {asset['id']}...")

            try:
                if not asset["ai_metadata"]:
                    raise ValueError("Missing asset AI metadata.")

                ai_name = generate_ai_name(asset, shot_data)
                base_name = clean_name(ai_name)

                if not base_name:
                    raise ValueError("Generated filename is invalid.")

                base_name = base_name[:65].rstrip("-_")
                extension = Path(asset["filename"]).suffix.lower()

                number = 1
                new_filename = f"{base_name}_{number:03d}{extension}"

                while new_filename.lower() in used_names:
                    number += 1
                    new_filename = f"{base_name}_{number:03d}{extension}"

                used_names.add(new_filename.lower())

                conn.execute(
                    """
                    UPDATE assets
                    SET new_filename = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (new_filename, asset["id"]),
                )
                conn.commit()

                completed += 1
                print("Original:", asset["filename"])
                print("New name:", new_filename)
                print("Saved to database.\n")

            except Exception as error:
                failed += 1
                print("Original:", asset["filename"])
                print("ERROR:", error, "\n")

        print("FILENAME GENERATION SUMMARY")
        print("Completed:", completed)
        print("Failed:", failed)
        print("Original video files and paths were not modified.")

    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()

    if not args.db.exists():
        raise FileNotFoundError(args.db)

    preview_filenames(args.db)


if __name__ == "__main__":
    main()
