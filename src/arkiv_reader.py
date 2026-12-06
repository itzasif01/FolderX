import sqlite3
from pathlib import Path
from contextlib import closing

ARKIV_DB = (
    Path(__file__).resolve().parents[2]
    / "00_Original_Source"
    / "arkiv-main"
    / "arkiv-main"
    / ".arkiv"
    / "project.db"
)

def get_connection():
    print("Database path:", ARKIV_DB)
    print("Database exists:", ARKIV_DB.is_file())

    db_uri = ARKIV_DB.as_uri() + "?mode=ro"
    print("Database URI:", db_uri)

    conn = sqlite3.connect(db_uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def get_media_records():
    with closing(get_connection()) as conn:
        rows = conn.execute(
            "SELECT * FROM media ORDER BY id"
        ).fetchall()
        return [dict(row) for row in rows]

def get_media_record_by_path(video_path):
    target_path = Path(video_path).resolve()

    for record in get_media_records():
        arkiv_path = Path(record["path"]).resolve()

        if arkiv_path == target_path:
            return record

    return None


def get_frames(media_id):
    with closing(get_connection()) as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM frames
            WHERE media_id = ?
            ORDER BY frame_index
            """,
            (media_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def get_video_analysis(video_path):
    from scene_detector import detect_scenes

    record = get_media_record_by_path(video_path)

    if record is None:
        return None

    frames = get_frames(record["id"])
    segments = detect_scenes(video_path)

    # Attach Arkiv's analyzed frames to their corresponding segments
    for segment in segments:
        segment["frames"] = [
    {
        "source_frame_index": frame["frame_index"],
        "timestamp_s": frame["timestamp_s"],
        "description": frame["description"],
        "content_type": frame["content_type"],
        "tags": frame["tags"],
        "focus_score": frame["focus_score"],
        "exposure": frame["exposure"],
        "stability": frame["stability"],
        "audio_quality": frame["audio_quality"],
        "atmosphere": frame["atmosphere"],
        "energy": frame["energy"],
        "edit_position": frame["edit_position"],
        "edit_reason": frame["edit_reason"],
        "camera_motion": frame["camera_motion"],
        "thumbnail_path": frame["thumbnail_path"],
    }
    for frame in frames
    if segment["start_s"] <= frame["timestamp_s"] < segment["end_s"]
]

    return {
        "video": record,
        "segments": segments,
    }


def print_video_metadata(record):
    fields = [
        "content_type",
        "transcript",
        "lang",
        "frame_tags",
        "editability_score",
        "camera_make",
        "camera_model",
        "duration_s",
        "width",
        "height",
        "fps",
    ]

    for field in fields:
        print(f"{field}: {record.get(field)}")


if __name__ == "__main__":
    records = get_media_records()

    for record in records:
        print(f"\n{'=' * 60}")
        print(f"VIDEO: {record['filename']}")
        print(f"Duration: {record['duration_s']} sec")
        print_video_metadata(record)

        frames = get_frames(record["id"])

        for frame in frames:
            print(f"\nFrame {frame['frame_index']}")
            print(f"Timestamp: {frame['timestamp_s']} sec")
            print(f"Description: {frame['description']}")
            print(f"Content type: {frame['content_type']}")
            print(f"Tags: {frame['tags']}")
            print(f"Edit position: {frame['edit_position']}")