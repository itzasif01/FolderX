
import json
import sqlite3
from pathlib import Path

from arkiv_reader import get_video_analysis


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "folderx.db"


def import_video(video_path):
    video_path = Path(video_path).resolve()

    if not video_path.is_file():
        raise FileNotFoundError(video_path)

    result = get_video_analysis(video_path)

    if result is None:
        raise ValueError(f"No Arkiv record found: {video_path}")

    record = result["video"]
    segments = result["segments"]

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        # Register the asset without replacing existing metadata.
        conn.execute(
            """
            INSERT OR IGNORE INTO assets (
                original_path,
                filename,
                file_size_bytes,
                duration_seconds,
                width,
                height,
                fps,
                video_codec,
                has_audio,
                file_hash,
                scan_status,
                ai_metadata
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'registered', ?)
            """,
            (
                str(video_path),
                record["filename"],
                video_path.stat().st_size,
                record.get("duration_s"),
                record.get("width"),
                record.get("height"),
                record.get("fps"),
                record.get("codec"),
                record.get("has_audio"),
                record.get("file_hash"),
                json.dumps(
                    {
                        "arkiv_source": record,
                        "asset_id": None,
                    },
                    ensure_ascii=False,
                ),
            ),
        )

        asset = conn.execute(
            "SELECT id FROM assets WHERE original_path = ?",
            (str(video_path),),
        ).fetchone()

        asset_id = asset["id"]

        # Insert detected segments as shots.
        for segment in segments:
            conn.execute(
                """
                INSERT OR IGNORE INTO shots (
                    asset_id,
                    start_seconds,
                    end_seconds,
                    classification,
                    analysis_status
                )
                VALUES (?, ?, ?, 'unclassified', 'imported')
                """,
                (
                    asset_id,
                    segment["start_s"],
                    segment["end_s"],
                ),
            )

            shot = conn.execute(
                """
                SELECT id FROM shots
                WHERE asset_id = ?
                AND start_seconds = ?
                AND end_seconds = ?
                """,
                (
                    asset_id,
                    segment["start_s"],
                    segment["end_s"],
                ),
            ).fetchone()

            shot_id = shot["id"]

            # Import Arkiv frame observations.
            for frame in segment.get("frames", []):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO frame_analyses (
                        shot_id,
                        source_frame_index,
                        timestamp_seconds,
                        description,
                        classification,
                        tags,
                        focus_score,
                        exposure,
                        stability,
                        audio_quality,
                        atmosphere,
                        energy,
                        edit_position,
                        edit_reason,
                        camera_motion,
                        thumbnail_path
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        shot_id,
                        frame.get("source_frame_index"),
                        frame.get("timestamp_s"),
                        frame.get("description"),
                        frame.get("content_type"),
                        frame.get("tags"),
                        frame.get("focus_score"),
                        frame.get("exposure"),
                        frame.get("stability"),
                        frame.get("audio_quality"),
                        frame.get("atmosphere"),
                        frame.get("energy"),
                        frame.get("edit_position"),
                        frame.get("edit_reason"),
                        frame.get("camera_motion"),
                        frame.get("thumbnail_path"),
                    ),
                )

        conn.commit()

        print(f"Imported: {record['filename']}")
        print(f"Asset ID: {asset_id}")
        print(f"Detected segments: {len(segments)}")

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: python arkiv_importer.py <video_path>")
        raise SystemExit(1)

    import_video(sys.argv[1])
