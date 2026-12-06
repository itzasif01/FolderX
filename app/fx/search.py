"""Natural-language search over what the footage shows and what is said in it.

Uses the same bge-m3 embeddings as semantic_search.py (its query-embedding
function is reused). Vectors are loaded once and kept in memory, so searching a
large library doesn't re-read every vector for each query.
"""
import os
import threading

import numpy as np

from . import analyze  # noqa: F401  (configures the reused modules)

import semantic_search   # noqa: E402  (from src/)

MIN_SCORE = 0.40          # below this a result is hidden (bge-m3 scores; tune on real footage)
STRONG_SCORE = 0.55       # below this a result is shown as a weak match
_cache = {}
_lock = threading.Lock()


def _signature(conn):
    frames = conn.execute("SELECT COUNT(*), MAX(frame_id), MAX(created_at) FROM frame_search_index").fetchone()
    speech = conn.execute("SELECT COUNT(*), MAX(id) FROM transcript_search_index").fetchone()
    return tuple(frames) + tuple(speech)


def _table_exists(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _load(conn, db_path):
    if not _table_exists(conn, "frame_search_index"):
        return None
    signature = (os.path.abspath(db_path),) + _signature(conn)
    with _lock:
        cached = _cache.get("data")
        if cached and cached["signature"] == signature:
            return cached
        frames = conn.execute(
            """SELECT fsi.frame_id, fsi.asset_id, fsi.embedding, fsi.dimensions,
                      f.timestamp_seconds, f.moment_start, f.moment_end, f.thumbnail_path,
                      f.ai_description, s.start_seconds AS shot_start, s.end_seconds AS shot_end,
                      s.classification AS shot_type, s.description AS shot_description, s.id AS shot_id
               FROM frame_search_index fsi
               JOIN frame_analyses f ON f.id = fsi.frame_id
               JOIN shots s ON s.id = f.shot_id""").fetchall()
        speech = conn.execute(
            "SELECT id, asset_id, start_seconds, end_seconds, text, embedding, dimensions FROM transcript_search_index"
        ).fetchall()

        def matrix(rows):
            vectors = [np.frombuffer(r["embedding"], dtype=np.float32) for r in rows]
            if not vectors:
                return np.zeros((0, 1), dtype=np.float32)
            dims = max(set(len(v) for v in vectors), key=[len(v) for v in vectors].count)
            keep = [i for i, v in enumerate(vectors) if len(v) == dims]
            m = np.stack([vectors[i] for i in keep])
            m /= np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-9)
            return m, keep

        data = {"signature": signature}
        if frames:
            m, keep = matrix(frames)
            data["frame_matrix"], data["frames"] = m, [dict(frames[i]) for i in keep]
        else:
            data["frame_matrix"], data["frames"] = None, []
        if speech:
            m, keep = matrix(speech)
            data["speech_matrix"], data["speech"] = m, [dict(speech[i]) for i in keep]
        else:
            data["speech_matrix"], data["speech"] = None, []
        _cache["data"] = data
        return data


def _asset_info(conn, asset_ids):
    info = {}
    for asset_id in set(asset_ids):
        row = conn.execute(
            """SELECT id, filename, new_filename, original_path, organized_path, folder_category,
                      duration_seconds, ai_description, has_audio FROM assets WHERE id = ?""", (asset_id,)).fetchone()
        if row:
            info[asset_id] = dict(row)
    return info


def search(conn, db_path, query, limit=12, kind="all", min_score=MIN_SCORE, roll=None):
    query = (query or "").strip()
    if not query:
        raise ValueError("Type something to search for.")
    data = _load(conn, db_path)
    if not data or (data["frame_matrix"] is None and data["speech_matrix"] is None):
        return {"query": query, "results": [], "note": "The library has no searchable footage yet."}
    vector = semantic_search.generate_query_embedding(query)
    vector = vector / max(np.linalg.norm(vector), 1e-9)
    candidates = []

    if kind in ("all", "visual") and data["frame_matrix"] is not None and data["frame_matrix"].shape[1] == len(vector):
        scores = data["frame_matrix"] @ vector
        best_per_shot = {}
        for index in np.argsort(-scores)[: max(200, limit * 20)]:
            frame = data["frames"][index]
            score = float(scores[index])
            key = frame["shot_id"]
            if key not in best_per_shot or score > best_per_shot[key]["score"]:
                best_per_shot[key] = {
                    "kind": "visual", "score": score, "asset_id": frame["asset_id"],
                    "start": frame["moment_start"] if frame["moment_start"] is not None else frame["shot_start"],
                    "end": frame["moment_end"] if frame["moment_end"] is not None else frame["shot_end"],
                    "shot_start": frame["shot_start"], "shot_end": frame["shot_end"],
                    "timestamp": frame["timestamp_seconds"], "frame_id": frame["frame_id"],
                    "shot_type": frame["shot_type"],
                    "description": frame["ai_description"] or frame["shot_description"],
                }
        candidates.extend(best_per_shot.values())

    if kind in ("all", "speech") and data["speech_matrix"] is not None and data["speech_matrix"].shape[1] == len(vector):
        scores = data["speech_matrix"] @ vector
        for index in np.argsort(-scores)[: limit * 3]:
            chunk = data["speech"][index]
            candidates.append({
                "kind": "speech", "score": float(scores[index]), "asset_id": chunk["asset_id"],
                "start": chunk["start_seconds"], "end": chunk["end_seconds"], "timestamp": chunk["start_seconds"],
                "frame_id": None, "shot_type": None, "transcript": chunk["text"],
            })

    assets = _asset_info(conn, [c["asset_id"] for c in candidates])
    if roll:
        candidates = [c for c in candidates
                      if (assets.get(c["asset_id"], {}).get("folder_category") or "").startswith(roll)]
    candidates.sort(key=lambda c: c["score"], reverse=True)
    best = candidates[0]["score"] if candidates else 0.0
    results = []
    for candidate in candidates:
        if candidate["score"] < min_score or len(results) >= limit:
            continue
        asset = assets.get(candidate["asset_id"])
        if not asset:
            continue
        if candidate["kind"] == "visual" and candidate["frame_id"] is None:
            continue
        path = next((p for p in (asset["organized_path"], asset["original_path"]) if p and os.path.isfile(p)),
                    asset["organized_path"] or asset["original_path"])
        candidate.update({
            "score": round(candidate["score"], 4),
            "strength": "strong" if candidate["score"] >= STRONG_SCORE else "weak",
            "filename": asset["new_filename"] or asset["filename"],
            "original_filename": asset["filename"], "path": path,
            "original_path": asset["original_path"], "organized_path": asset["organized_path"],
            "folder_category": asset["folder_category"], "clip_description": asset["ai_description"],
            "duration": asset["duration_seconds"],
        })
        results.append(candidate)
    note = None
    if not results:
        note = "No clear match. The footage may not contain this, or try other words."
    elif best < STRONG_SCORE:
        note = "Only weak matches found. Check them before using."
    return {"query": query, "results": results, "note": note,
            "scores_note": "Scores compare results within this search; they are not percentages."}
