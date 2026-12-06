
import subprocess
from pathlib import Path


def detect_scenes(
    video_path: str,
    threshold: float = 0.3,
    timeout: int = 1800,
) -> list[dict]:
    """
    Detect potential shot boundaries using FFmpeg.

    Returns segments with start time, end time, and duration.
    Does not modify the source video.
    """

    video = Path(video_path)

    if not video.is_file():
        raise FileNotFoundError(f"Video not found: {video}")

    if not 0 < threshold <= 1:
        raise ValueError("Threshold must be between 0 and 1.")

    # Get video duration with ffprobe
    probe = subprocess.run(
        [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(video),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=True,
    )

    duration = float(probe.stdout.strip())

    if duration <= 0:
        raise ValueError("Invalid video duration.")

    # Detect scene changes
    result = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-i", str(video),
            "-vf", f"select='gt(scene,{threshold})',showinfo",
            "-fps_mode", "vfr",
            "-f", "null",
            "-",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )

    if result.returncode != 0:
        raise RuntimeError(
            f"FFmpeg scene detection failed:\n{result.stderr[-1000:]}"
        )

    # Extract every detected timestamp
    timestamps = []

    for line in result.stderr.splitlines():
        if "pts_time:" in line:
            try:
                timestamp = float(
                    line.split("pts_time:")[1].split()[0]
                )

                if 0 < timestamp < duration:
                    timestamps.append(timestamp)

            except (ValueError, IndexError):
                continue

    # Remove duplicate timestamps and sort
    boundaries = sorted(set(timestamps))

    # Add video start and end
    boundaries = [0.0] + boundaries + [duration]

    # Build segments
    segments = []

    for index in range(len(boundaries) - 1):
        start = boundaries[index]
        end = boundaries[index + 1]

        if end <= start:
            continue

        segments.append({
            "segment_index": index,
            "start_s": round(start, 3),
            "end_s": round(end, 3),
            "duration_s": round(end - start, 3),
        })

    return segments
