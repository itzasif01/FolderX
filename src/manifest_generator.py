
import csv
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "folderx.db"
OUTPUT_ROOT = ROOT.parent / "06_Organized_Footage"
MANIFEST_DIR = OUTPUT_ROOT / "00_Manifest"


def parse_json(value, default=None):
    if value is None:
        return default

    if not isinstance(value, str):
        return value

    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value


def parse_nested_metadata(metadata):
    metadata = parse_json(metadata, {})

    if not isinstance(metadata, dict):
        return {}

    metadata = dict(metadata)
    arkiv = metadata.get("arkiv_source")

    if isinstance(arkiv, dict):
        arkiv = dict(arkiv)

        for field in ("frame_tags", "segments_json", "words_json"):
            if arkiv.get(field):
                arkiv[field] = parse_json(arkiv[field], [])

        metadata["arkiv_source"] = arkiv

    return metadata


def row_to_dict(row):
    return dict(row) if row else None


def unique_strings(values):
    result = []
    seen = set()

    for value in values:
        if not isinstance(value, str):
            continue

        value = value.strip()

        if not value:
            continue

        key = " ".join(
            value.rstrip(" .,!?:;").casefold().split()
        )

        if key not in seen:
            seen.add(key)
            result.append(value)

    return result

def collect_strings(value):
    if isinstance(value, str):
        return [value]

    if isinstance(value, list):
        results = []

        for item in value:
            if isinstance(item, str):
                results.append(item)

            elif isinstance(item, dict):
                for key in ("description", "name", "subject", "action"):
                    candidate = item.get(key)

                    if isinstance(candidate, str):
                        results.append(candidate)

        return results

    return []


def get_shot_tags(conn, shot_id):
    rows = conn.execute(
        """
        SELECT tags.name
        FROM shot_tags
        JOIN tags ON tags.id = shot_tags.tag_id
        WHERE shot_tags.shot_id = ?
        ORDER BY tags.name
        """,
        (shot_id,),
    ).fetchall()

    return [row["name"] for row in rows]


def get_frames(conn, shot_id):
    rows = conn.execute(
        """
        SELECT *
        FROM frame_analyses
        WHERE shot_id = ?
        ORDER BY timestamp_seconds
        """,
        (shot_id,),
    ).fetchall()

    frames = []

    for row in rows:
        frame = row_to_dict(row)

        for field in (
            "ai_people",
            "ai_actions",
            "ai_tags",
            "ai_analysis_json",
        ):
            frame[field] = parse_json(frame.get(field))

        frames.append(frame)

    return frames


def get_shots(conn, asset_id):
    rows = conn.execute(
        """
        SELECT *
        FROM shots
        WHERE asset_id = ?
        ORDER BY start_seconds
        """,
        (asset_id,),
    ).fetchall()

    shots = []

    for row in rows:
        shot = row_to_dict(row)

        for field in ("subjects", "actions", "ai_analysis_json"):
            shot[field] = parse_json(shot.get(field))

        shot["tags"] = get_shot_tags(conn, shot["id"])
        shot["frames"] = get_frames(conn, shot["id"])

        shots.append(shot)

    return shots


def get_transcripts(conn, asset_id, metadata):
    rows = conn.execute(
        """
        SELECT *
        FROM transcripts
        WHERE asset_id = ?
        ORDER BY start_seconds
        """,
        (asset_id,),
    ).fetchall()

    if rows:
        return {
            "source": "folderx_transcripts",
            "segments": [row_to_dict(row) for row in rows],
        }

    arkiv = metadata.get("arkiv_source", {})

    if isinstance(arkiv, dict) and arkiv.get("transcript"):
        return {
            "source": "arkiv_source",
            "text": arkiv.get("transcript"),
            "language": arkiv.get("lang"),
            "segments": arkiv.get("segments_json", []),
            "words": arkiv.get("words_json", []),
        }

    return {
        "source": None,
        "segments": [],
    }


def build_search_index(asset, metadata, shots, transcripts):
    overall = metadata.get("overall_analysis", {})

    if not isinstance(overall, dict):
        overall = {}

    def extract_values(value, allowed_keys):
        results = []

        if isinstance(value, str):
            if value.strip():
                results.append(value.strip())

        elif isinstance(value, list):
            for item in value:
                results.extend(extract_values(item, allowed_keys))

        elif isinstance(value, dict):
            for key in allowed_keys:
                if key in value:
                    results.extend(
                        extract_values(value[key], allowed_keys)
                    )

        return results

    subjects = extract_values(
        overall.get("main_subjects"),
        ("name", "subject", "role"),
    )

    actions = extract_values(
        overall.get("main_activities"),
        ("description", "action"),
    )

    environments = extract_values(
        overall.get("environments"),
        ("name", "description"),
    )

    categories = extract_values(
        overall.get("content_categories"),
        ("name", "category"),
    )

    search_tags = extract_values(
        overall.get("search_tags"),
        ("name", "tag"),
    )

    shot_actions = []
    shot_types = []
    descriptions = [overall.get("description", "")]

    for shot in shots:
        descriptions.append(shot.get("description", ""))

        subjects.extend(
            extract_values(
                shot.get("subjects"),
                ("name", "subject", "role"),
            )
        )

        # Preserve detailed shot actions and timestamps.
        # Keep them separate from the concise search actions.
        for action in shot.get("actions", []):
            if not isinstance(action, dict):
                continue

            description = action.get("description", "").strip()

            if not description:
                continue

            shot_actions.append({
                "description": description,
                "observed_at": action.get("observed_at", []),
            })

        shot_types.extend(
            extract_values(
                shot.get("camera_shot"),
                ("name", "type"),
            )
        )

        search_tags.extend(
            extract_values(
                shot.get("tags", []),
                ("name", "tag"),
            )
        )

        for frame in shot.get("frames", []):
            descriptions.append(
                frame.get("ai_description", "")
            )

            # Add only concise frame-level actions.
            for action in frame.get("ai_actions", []):
                if isinstance(action, dict):
                    description = action.get(
                        "description", ""
                    ).strip()

                    if description and len(description.split()) <= 8:
                        actions.append(description)

            # Extract frame environment.
            environment = frame.get("ai_environment")

            if isinstance(environment, str):
                environment = environment.strip()

                if environment and len(environment.split()) <= 5:
                    environments.append(environment)

            # Extract frame camera shot type.
            shot_types.extend(
                extract_values(
                    frame.get("ai_camera_shot_type"),
                    ("name", "type"),
                )
            )

            search_tags.extend(
                extract_values(
                    frame.get("ai_tags"),
                    ("name", "tag"),
                )
            )

    # Prefer transcript segments when available.
    segments = transcripts.get("segments", [])

    segment_texts = [
        str(segment.get("text", "")).strip()
        for segment in segments
        if isinstance(segment, dict)
        and str(segment.get("text", "")).strip()
    ]

    if segment_texts:
        transcript_text = " ".join(segment_texts)
    else:
        transcript_text = str(
            transcripts.get("text", "")
        ).strip()

    subjects = unique_strings(subjects)
    actions = unique_strings(actions)
    environments = unique_strings(environments)
    categories = unique_strings(categories)
    shot_types = unique_strings(shot_types)

    shot_types = [
        shot_type
        for shot_type in shot_types
        if len(shot_type.split()) <= 4
    ]
    search_tags = unique_strings(search_tags)
    descriptions = unique_strings(descriptions)

    search_parts = [
        *descriptions,
        *subjects,
        *actions,
        *environments,
        *categories,
        *shot_types,
        *search_tags,
        transcript_text,
    ]

    search_text = " ".join(
        part.strip()
        for part in search_parts
        if isinstance(part, str) and part.strip()
    )

    return {
        "description": (
            overall.get("description")
            or asset["ai_description"]
        ),
        "subjects": subjects,
        "actions": actions,
        "action_segments": shot_actions,
        "environments": environments,
        "content_categories": categories,
        "shot_types": shot_types,
        "search_tags": search_tags,
        "transcript_text": transcript_text,
        "search_text": search_text,
    }


def build_asset(conn, asset_row):
    asset = row_to_dict(asset_row)

    metadata = parse_nested_metadata(
        asset.get("ai_metadata")
    )

    shots = get_shots(conn, asset["id"])

    transcripts = get_transcripts(
        conn,
        asset["id"],
        metadata,
    )

    search_index = build_search_index(
        asset,
        metadata,
        shots,
        transcripts,
    )

    return {
        "asset_id": asset["id"],

        "file": {
            "original_filename": asset["filename"],
            "organized_filename": asset["new_filename"],
            "original_path": asset["original_path"],
            "organized_path": asset["organized_path"],
            "folder_category": asset["folder_category"],
            "file_size_bytes": asset["file_size_bytes"],
            "file_hash": asset["file_hash"],
        },

        "technical_metadata": {
            "duration_seconds": asset["duration_seconds"],
            "width": asset["width"],
            "height": asset["height"],
            "fps": asset["fps"],
            "video_codec": asset["video_codec"],
            "audio_codec": asset["audio_codec"],
            "has_audio": bool(asset["has_audio"]),
        },

        "analysis": {
            "description": asset["ai_description"],
            "overall_metadata": metadata.get("overall_analysis"),
            "arkiv_source": metadata.get("arkiv_source"),
            "model": metadata.get("model"),
            "scan_status": asset["scan_status"],
        },

        "search_index": search_index,

        "transcription": transcripts,

        "shots": shots,

        "organization": {
            "status": (
                "organized"
                if asset["organized_path"]
                else "not_organized"
            ),
        },
    }

def generate_manifest(db_path=DB_PATH, output_root=OUTPUT_ROOT):
    db_path = Path(db_path).resolve()
    output_root = Path(output_root).resolve()
    manifest_dir = output_root / "00_Manifest"

    if not db_path.is_file():
        raise FileNotFoundError(db_path)

    manifest_dir.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    try:
        asset_rows = conn.execute(
            "SELECT * FROM assets ORDER BY id"
        ).fetchall()

        assets = [
            build_asset(conn, row)
            for row in asset_rows
        ]

        manifest = {
            "folderx_manifest_version": "1.1",
            "generated_at": datetime.now(
                timezone.utc
            ).isoformat(),

            "project": {
                "name": "FolderX",
                "asset_count": len(assets),
            },

            "assets": assets,
        }

        manifest_path = manifest_dir / "manifest.json"

        with manifest_path.open(
            "w",
            encoding="utf-8",
        ) as file:
            json.dump(
                manifest,
                file,
                indent=2,
                ensure_ascii=False,
            )

        report_path = manifest_dir / "report.csv"

        columns = [
            "asset_id",
            "original_filename",
            "organized_filename",
            "folder_category",
            "organized_path",
            "duration_seconds",
            "width",
            "height",
            "fps",
            "video_codec",
            "ai_description",
            "shot_count",
            "transcript_source",
            "organization_status",
        ]

        with report_path.open(
            "w",
            newline="",
            encoding="utf-8-sig",
        ) as file:
            writer = csv.DictWriter(
                file,
                fieldnames=columns,
            )

            writer.writeheader()

            for asset in assets:
                writer.writerow({
                    "asset_id": asset["asset_id"],
                    "original_filename": asset["file"]["original_filename"],
                    "organized_filename": asset["file"]["organized_filename"],
                    "folder_category": asset["file"]["folder_category"],
                    "organized_path": asset["file"]["organized_path"],
                    "duration_seconds": asset["technical_metadata"]["duration_seconds"],
                    "width": asset["technical_metadata"]["width"],
                    "height": asset["technical_metadata"]["height"],
                    "fps": asset["technical_metadata"]["fps"],
                    "video_codec": asset["technical_metadata"]["video_codec"],
                    "ai_description": asset["analysis"]["description"],
                    "shot_count": len(asset["shots"]),
                    "transcript_source": asset["transcription"]["source"],
                    "organization_status": asset["organization"]["status"],
                })

        print("\n========== FOLDERX MANIFEST GENERATOR ==========")
        print(f"Assets exported: {len(assets)}")
        print(f"Manifest: {manifest_path}")
        print(f"CSV report: {report_path}")
        print("\nManifest generation completed.")

    finally:
        conn.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="FolderX manifest generator"
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DB_PATH,
        help="SQLite database path.",
    )

    parser.add_argument(
        "--output-root",
        type=Path,
        default=OUTPUT_ROOT,
        help="Manifest output directory.",
    )

    args = parser.parse_args()

    generate_manifest(
        db_path=args.db,
        output_root=args.output_root,
    )
