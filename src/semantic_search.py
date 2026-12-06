
import argparse
import json
import sqlite3
import urllib.request

from pathlib import Path
from collections import defaultdict

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "folderx.db"

OLLAMA_URL = "http://localhost:11434/api/embed"
MODEL = "bge-m3:latest"


def generate_query_embedding(query):
    payload = {
        "model": MODEL,
        "input": [query]
    }

    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        result = json.loads(response.read().decode("utf-8"))

    embeddings = result.get("embeddings", [])

    if not embeddings:
        raise RuntimeError("Ollama returned no query embedding.")

    vector = np.asarray(embeddings[0], dtype=np.float32)

    if vector.ndim != 1 or not np.isfinite(vector).all():
        raise RuntimeError("Query embedding is invalid.")

    return vector


def cosine_similarity(query_vector, stored_vector):
    query_norm = np.linalg.norm(query_vector)
    stored_norm = np.linalg.norm(stored_vector)

    if query_norm == 0 or stored_norm == 0:
        return 0.0

    return float(
        np.dot(query_vector, stored_vector)
        / (query_norm * stored_norm)
    )


def rank_matching_frames(query, db_path=DB_PATH):
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Please enter a search query.")

    db_path = Path(db_path).resolve()

    if not db_path.is_file():
        raise FileNotFoundError(f"Database does not exist: {db_path}")

    query_vector = generate_query_embedding(query.strip())

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    try:
        rows = conn.execute("""
            SELECT
                fsi.frame_id,
                fsi.asset_id,
                fsi.timestamp_seconds,
                fsi.search_text,
                fsi.embedding,
                fsi.dimensions,

                a.filename,
                a.new_filename,
                a.original_path,
                a.organized_path,
                a.folder_category,
                a.duration_seconds,

                s.start_seconds AS shot_start,
                s.end_seconds AS shot_end,
                s.description AS shot_description,
                s.classification AS shot_classification,
                s.camera_shot,
                s.camera_angle,

                fa.ai_camera_shot_type AS camera_shot_type

            FROM frame_search_index AS fsi

            JOIN assets AS a
                ON a.id = fsi.asset_id

            JOIN frame_analyses AS fa
                ON fa.id = fsi.frame_id

            JOIN shots AS s
                ON s.id = fa.shot_id

            ORDER BY fsi.frame_id
        """).fetchall()

        results = []

        for row in rows:
            stored_vector = np.frombuffer(
                row["embedding"],
                dtype=np.float32
            )

            if len(stored_vector) != row["dimensions"]:
                continue

            if len(stored_vector) != len(query_vector):
                continue

            if not np.isfinite(stored_vector).all():
                continue

            score = cosine_similarity(
                query_vector,
                stored_vector
            )

            current_path = (
                row["organized_path"]
                or row["original_path"]
            )

            results.append({
                "frame_id": row["frame_id"],
                "asset_id": row["asset_id"],
                "filename": row["new_filename"] or row["filename"],
                "original_filename": row["filename"],
                "video_path": current_path,
                "folder_category": row["folder_category"],
                "duration_seconds": row["duration_seconds"],
                "timestamp_seconds": row["timestamp_seconds"],
                "shot_start": row["shot_start"],
                "shot_end": row["shot_end"],
                "description": row["shot_description"],
                "shot_classification": row["shot_classification"],
                "camera_shot": row["camera_shot"],
                "camera_angle": row["camera_angle"],
                "camera_shot_type": row["camera_shot_type"],
                "frame_search_text": row["search_text"],
                "similarity": score
            })

        results.sort(
            key=lambda item: item["similarity"],
            reverse=True
        )

        return results

    finally:
        conn.close()


def filter_search_results(
    results,
    min_duration=None,
    max_duration=None,
    start_time=None,
    end_time=None,
    shot_classification=None,
    camera_shot_type=None,
    min_similarity=None
):
    filtered = []

    for result in results:
        duration = result.get("duration_seconds")
        timestamp = result.get("timestamp_seconds")

        if min_duration is not None:
            if duration is None or duration < min_duration:
                continue

        if max_duration is not None:
            if duration is None or duration > max_duration:
                continue

        if start_time is not None:
            if timestamp is None or timestamp < start_time:
                continue

        if end_time is not None:
            if timestamp is None or timestamp > end_time:
                continue

        if shot_classification is not None:
            actual = result.get("shot_classification") or ""
            if actual.casefold() != shot_classification.casefold():
                continue

        if camera_shot_type is not None:
            actual = result.get("camera_shot_type") or ""
            if camera_shot_type.casefold() not in actual.casefold():
                continue

        if min_similarity is not None:
            if result.get("similarity", 0) < min_similarity:
                continue

        filtered.append(result)

    return filtered


def search_footage(
    query,
    limit=10,
    min_duration=None,
    max_duration=None,
    start_time=None,
    end_time=None,
    shot_classification=None,
    camera_shot_type=None,
    min_similarity=None,
    db_path=DB_PATH
):
    """
    Frame-level search.
    Returns individual matching frames after applying filters.
    """

    results = rank_matching_frames(query, db_path=db_path)

    results = filter_search_results(
        results,
        min_duration=min_duration,
        max_duration=max_duration,
        start_time=start_time,
        end_time=end_time,
        shot_classification=shot_classification,
        camera_shot_type=camera_shot_type,
        min_similarity=min_similarity
    )

    return results[:max(1, int(limit))]


def search_clips(
    query,
    limit=10,
    min_duration=None,
    max_duration=None,
    start_time=None,
    end_time=None,
    shot_classification=None,
    camera_shot_type=None,
    min_similarity=None,
    db_path=DB_PATH
):
    """
    Clip-level search.
    Filters matching frames before grouping them into clips.
    """

    frame_results = rank_matching_frames(query, db_path=db_path)

    frame_results = filter_search_results(
        frame_results,
        min_duration=min_duration,
        max_duration=max_duration,
        start_time=start_time,
        end_time=end_time,
        shot_classification=shot_classification,
        camera_shot_type=camera_shot_type,
        min_similarity=min_similarity
    )

    grouped_results = defaultdict(list)

    for frame in frame_results:
        group_key = (
            frame["asset_id"],
            frame["shot_start"],
            frame["shot_end"]
        )

        grouped_results[group_key].append(frame)

    clip_results = []

    for frames in grouped_results.values():
        frames.sort(
            key=lambda item: item["similarity"],
            reverse=True
        )

        best_match = frames[0]

        clip_results.append({
            "asset_id": best_match["asset_id"],
            "filename": best_match["filename"],
            "original_filename": best_match["original_filename"],
            "video_path": best_match["video_path"],
            "folder_category": best_match["folder_category"],
            "duration_seconds": best_match["duration_seconds"],
            "shot_start": best_match["shot_start"],
            "shot_end": best_match["shot_end"],
            "description": best_match["description"],
            "shot_classification": best_match["shot_classification"],
            "camera_shot": best_match["camera_shot"],
            "camera_angle": best_match["camera_angle"],
            "camera_shot_type": best_match["camera_shot_type"],
            "best_match_timestamp": best_match["timestamp_seconds"],
            "similarity": best_match["similarity"],
            "matching_frames": frames
        })

    clip_results.sort(
        key=lambda item: item["similarity"],
        reverse=True
    )

    return clip_results[:max(1, int(limit))]


def format_timestamp(seconds):
    total_seconds = int(seconds)

    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    remaining_seconds = total_seconds % 60

    return (
        f"{hours:02d}:"
        f"{minutes:02d}:"
        f"{remaining_seconds:02d}"
    )


def print_frame_results(results):
    print(f"\nMatching frames: {len(results)}")

    for index, result in enumerate(results, start=1):
        print("\n" + "=" * 60)
        print(f"FRAME RESULT {index}")
        print("=" * 60)

        print(f"Similarity: {result['similarity']:.4f}")
        print(f"Filename: {result['filename']}")

        print(
            "Timestamp:",
            format_timestamp(result["timestamp_seconds"])
        )

        print(f"Duration: {result['duration_seconds']}")
        print(f"Shot classification: {result['shot_classification']}")
        print(f"Camera shot: {result['camera_shot']}")
        print(f"Camera angle: {result['camera_angle']}")
        print(f"Camera shot type: {result['camera_shot_type']}")

        print(f"Description: {result['description']}")
        print(f"Frame details: {result['frame_search_text']}")
        print(f"Video path: {result['video_path']}")


def print_clip_results(results):
    print(f"\nMatching clips: {len(results)}")

    for index, result in enumerate(results, start=1):
        print("\n" + "=" * 60)
        print(f"CLIP RESULT {index}")
        print("=" * 60)

        print(f"Similarity: {result['similarity']:.4f}")
        print(f"Filename: {result['filename']}")
        print(f"Original filename: {result['original_filename']}")
        print(f"Category: {result['folder_category']}")
        print(f"Duration: {result['duration_seconds']}")

        print(f"Shot classification: {result['shot_classification']}")
        print(f"Camera shot: {result['camera_shot']}")
        print(f"Camera angle: {result['camera_angle']}")
        print(f"Camera shot type: {result['camera_shot_type']}")

        print(
            "Shot range:",
            f"{format_timestamp(result['shot_start'])} - "
            f"{format_timestamp(result['shot_end'])}"
        )

        print(
            "Best matching timestamp:",
            format_timestamp(result["best_match_timestamp"])
        )

        print(f"Description: {result['description']}")
        print(f"Video path: {result['video_path']}")

        print(
            f"\nMatching frames ({len(result['matching_frames'])}):"
        )

        for frame in result["matching_frames"]:
            print(
                f"  {format_timestamp(frame['timestamp_seconds'])}"
                f" | Similarity: {frame['similarity']:.4f}"
            )


def main():
    parser = argparse.ArgumentParser(
        description="FolderX semantic footage search"
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DB_PATH,
        help="Path to FolderX SQLite database"
    )

    args = parser.parse_args()
    db_path = args.db.resolve()

    if not db_path.is_file():
        raise FileNotFoundError(
            f"Database does not exist: {db_path}"
        )

    print("Database:", db_path)
    print("\n========== FOLDERX SEMANTIC SEARCH ==========")

    print("\nSelect search mode:")
    print("1. Clip search (group matching frames)")
    print("2. Frame search (individual frames)")

    mode = input("\nMode [1]: ").strip()

    if mode == "":
        mode = "1"

    if mode not in ("1", "2"):
        print("Invalid mode.")
        return

    query = input("\nSearch footage: ").strip()

    if not query:
        print("No search query entered.")
        return

    print("\nSearching...")

    if mode == "1":
        results = search_clips(
            query,
            limit=10,
            db_path=db_path
        )

        if not results:
            print("\nNo matching clips found.")
            return

        print_clip_results(results)

    else:
        results = search_footage(
            query,
            limit=10,
            db_path=db_path
        )

        if not results:
            print("\nNo matching frames found.")
            return

        print_frame_results(results)


if __name__ == "__main__":
    main()
