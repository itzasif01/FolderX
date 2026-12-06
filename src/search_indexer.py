
import json
import sqlite3
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "folderx.db"

OLLAMA_URL = "http://localhost:11434/api/embed"
MODEL = "bge-m3:latest"


def parse_json(value):
    if not value:
        return value

    if isinstance(value, str):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return value

    return value


def extract_text(value):
    results = []

    if isinstance(value, str):
        value = value.strip()

        if value:
            results.append(value)

    elif isinstance(value, list):
        for item in value:
            results.extend(extract_text(item))

    elif isinstance(value, dict):
        preferred_keys = (
            "description",
            "subject",
            "name",
            "role",
            "tag",
            "action",
            "position",
        )

        for key in preferred_keys:
            if key in value:
                results.extend(extract_text(value[key]))

    return results


def unique_text(values):
    results = []
    seen = set()

    for value in values:
        value = " ".join(value.split())
        key = value.casefold()

        if value and key not in seen:
            seen.add(key)
            results.append(value)

    return results


def build_frame_text(frame):
    parts = []

    description = frame["ai_description"]

    if description:
        parts.append("Visual description: " + description.strip())

    people = extract_text(
        parse_json(frame["ai_people"])
    )

    if people:
        parts.append("People: " + "; ".join(people))

    actions = extract_text(
        parse_json(frame["ai_actions"])
    )

    if actions:
        parts.append("Actions: " + "; ".join(actions))

    environment = frame["ai_environment"]

    if environment:
        parts.append("Environment: " + environment.strip())

    camera_type = extract_text(
        parse_json(frame["ai_camera_shot_type"])
    )

    if camera_type:
        parts.append("Camera shot: " + "; ".join(camera_type))

    tags = extract_text(
        parse_json(frame["ai_tags"])
    )

    if tags:
        parts.append("Tags: " + "; ".join(tags))

    return "\n".join(unique_text(parts))


def create_search_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS frame_search_index (
            frame_id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL,
            timestamp_seconds REAL NOT NULL,
            search_text TEXT NOT NULL,
            embedding BLOB NOT NULL,
            dimensions INTEGER NOT NULL,
            model_name TEXT NOT NULL,
            created_at TEXT NOT NULL,

            FOREIGN KEY (frame_id)
                REFERENCES frame_analyses(id)
                ON DELETE CASCADE,

            FOREIGN KEY (asset_id)
                REFERENCES assets(id)
                ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS
        idx_frame_search_asset
        ON frame_search_index(asset_id)
    """)

    conn.commit()


def get_frames(conn):
    return conn.execute("""
        SELECT
            f.id AS frame_id,
            f.timestamp_seconds,
            f.ai_description,
            f.ai_people,
            f.ai_actions,
            f.ai_environment,
            f.ai_camera_shot_type,
            f.ai_tags,
            s.asset_id
        FROM frame_analyses f
        JOIN shots s ON s.id = f.shot_id
        WHERE f.ai_description IS NOT NULL
          AND TRIM(f.ai_description) != ''
        ORDER BY s.asset_id, f.timestamp_seconds
    """).fetchall()


def get_existing_index(conn, frame_id):
    return conn.execute("""
        SELECT search_text, model_name
        FROM frame_search_index
        WHERE frame_id = ?
    """, (frame_id,)).fetchone()


def generate_embeddings(texts):
    payload = {
        "model": MODEL,
        "input": texts,
    }

    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(
        request,
        timeout=300,
    ) as response:
        result = json.loads(
            response.read().decode("utf-8")
        )

    embeddings = result.get("embeddings", [])

    if len(embeddings) != len(texts):
        raise RuntimeError(
            "Embedding count does not match input count."
        )

    return embeddings


def save_embedding(conn, frame, search_text, embedding):
    vector = np.asarray(
        embedding,
        dtype=np.float32,
    )

    if vector.ndim != 1:
        raise ValueError("Invalid embedding dimensions.")

    conn.execute("""
        INSERT INTO frame_search_index (
            frame_id,
            asset_id,
            timestamp_seconds,
            search_text,
            embedding,
            dimensions,
            model_name,
            created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)

        ON CONFLICT(frame_id)
        DO UPDATE SET
            asset_id = excluded.asset_id,
            timestamp_seconds = excluded.timestamp_seconds,
            search_text = excluded.search_text,
            embedding = excluded.embedding,
            dimensions = excluded.dimensions,
            model_name = excluded.model_name,
            created_at = excluded.created_at
    """, (
        frame["frame_id"],
        frame["asset_id"],
        frame["timestamp_seconds"],
        search_text,
        vector.tobytes(),
        len(vector),
        MODEL,
        datetime.now(timezone.utc).isoformat(),
    ))

def run_indexer(db_path=DB_PATH):
    db_path = Path(db_path).resolve()

    print("Database:", db_path)

    if not db_path.exists():
        raise FileNotFoundError(
            f"Database does not exist: {db_path}"
        )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    try:
        create_search_table(conn)

        frames = get_frames(conn)

        print("\n========== FOLDERX SEARCH INDEXER ==========")
        print("Frames found:", len(frames))
        print("Embedding model:", MODEL)

        pending = []

        for frame in frames:
            frame = dict(frame)
            search_text = build_frame_text(frame)

            if not search_text:
                print("Skipping empty frame:", frame["frame_id"])
                continue

            existing = get_existing_index(
                conn,
                frame["frame_id"],
            )

            if (
                existing
                and existing["search_text"] == search_text
                and existing["model_name"] == MODEL
            ):
                continue

            pending.append({
                "frame": frame,
                "search_text": search_text,
            })

        print("Frames needing indexing:", len(pending))

        if not pending:
            print("All frames are already indexed.")
            return

        texts = [
            item["search_text"]
            for item in pending
        ]

        embeddings = generate_embeddings(texts)

        for item, embedding in zip(pending, embeddings):
            save_embedding(
                conn,
                item["frame"],
                item["search_text"],
                embedding,
            )

        conn.commit()

        print("Successfully indexed:", len(pending))
        print("Embedding dimensions:", len(embeddings[0]))

        total = conn.execute("""
            SELECT COUNT(*)
            FROM frame_search_index
            WHERE model_name = ?
        """, (MODEL,)).fetchone()[0]

        print("Total indexed frames:", total)
        print("Search index generation completed.")

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="FolderX semantic search indexer"
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DB_PATH,
        help="Path to FolderX SQLite database",
    )

    args = parser.parse_args()

    run_indexer(db_path=args.db)