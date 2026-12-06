
import json
import re
import sqlite3

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from semantic_search import search_clips, search_footage


HOST = "127.0.0.1"
PORT = 8765

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "folderx.db"


def parse_json(value, fallback=None):
    if fallback is None:
        fallback = {}

    if not value:
        return fallback

    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return fallback


def get_assets(limit=20, offset=0, category=None):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        where_clause = ""
        params = []

        if category:
            where_clause = "WHERE folder_category = ?"
            params.append(category)

        total = conn.execute(
            f"SELECT COUNT(*) FROM assets {where_clause}",
            params
        ).fetchone()[0]

        rows = conn.execute(
            f"""
            SELECT
                id,
                original_path,
                filename,
                new_filename,
                organized_path,
                folder_category,
                duration_seconds,
                width,
                height,
                fps,
                file_size_bytes,
                scan_status,
                ai_description
            FROM assets
            {where_clause}
            ORDER BY id
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset]
        ).fetchall()

        assets = [dict(row) for row in rows]

        has_more = offset + len(assets) < total

        return {
            "status": "success",
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": has_more,
            "next_offset": offset + len(assets) if has_more else None,
            "category": category,
            "result_count": len(assets),
            "assets": assets
        }

    finally:
        conn.close()


def get_asset_details(asset_id):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        asset = conn.execute(
            "SELECT * FROM assets WHERE id = ?",
            (asset_id,)
        ).fetchone()

        if asset is None:
            return None

        asset = dict(asset)

        asset["ai_metadata"] = parse_json(
            asset.get("ai_metadata")
        )

        shots = conn.execute(
            """
            SELECT *
            FROM shots
            WHERE asset_id = ?
            ORDER BY start_seconds
            """,
            (asset_id,)
        ).fetchall()

        shot_results = []

        for shot_row in shots:
            shot = dict(shot_row)

            shot["subjects"] = parse_json(
                shot.get("subjects"), []
            )

            shot["actions"] = parse_json(
                shot.get("actions"), []
            )

            shot["ai_analysis_json"] = parse_json(
                shot.get("ai_analysis_json")
            )

            shot["review_required"] = bool(
                shot.get("review_required")
            )

            frames = conn.execute(
                """
                SELECT *
                FROM frame_analyses
                WHERE shot_id = ?
                ORDER BY timestamp_seconds
                """,
                (shot["id"],)
            ).fetchall()

            frame_results = []

            for frame_row in frames:
                frame = dict(frame_row)

                frame["ai_people"] = parse_json(
                    frame.get("ai_people"), []
                )

                frame["ai_actions"] = parse_json(
                    frame.get("ai_actions"), []
                )

                frame["ai_tags"] = parse_json(
                    frame.get("ai_tags"), []
                )

                frame["ai_analysis_json"] = parse_json(
                    frame.get("ai_analysis_json")
                )

                frame["tags"] = [
                    tag.strip()
                    for tag in (frame.get("tags") or "").split(",")
                    if tag.strip()
                ]

                frame_results.append(frame)

            shot["frames"] = frame_results

            tags = conn.execute(
                """
                SELECT t.name
                FROM shot_tags st
                JOIN tags t ON t.id = st.tag_id
                WHERE st.shot_id = ?
                ORDER BY t.name
                """,
                (shot["id"],)
            ).fetchall()

            shot["tags"] = [
                row["name"] for row in tags
            ]

            shot_results.append(shot)

        transcripts = conn.execute(
            """
            SELECT id, start_seconds, end_seconds, text, speaker
            FROM transcripts
            WHERE asset_id = ?
            ORDER BY start_seconds
            """,
            (asset_id,)
        ).fetchall()

        return {
            "status": "success",
            "asset": asset,
            "shots": shot_results,
            "transcripts": [
                dict(row) for row in transcripts
            ]
        }

    finally:
        conn.close()


class FolderXHandler(BaseHTTPRequestHandler):

    def send_json(self, status_code, data):
        response = json.dumps(
            data,
            indent=2,
            ensure_ascii=False
        ).encode("utf-8")

        self.send_response(status_code)
        self.send_header(
            "Content-Type",
            "application/json; charset=utf-8"
        )
        self.send_header(
            "Content-Length",
            str(len(response))
        )
        self.end_headers()
        self.wfile.write(response)

    def do_GET(self):
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        query_params = parse_qs(
            parsed_url.query,
            keep_blank_values=True
        )

        if path == "/health":
            self.send_json(200, {
                "status": "online",
                "service": "FolderX Search API"
            })
            return

        if path == "/assets":
            try:
                allowed_params = {"limit", "offset", "category"}

                unknown_params = set(query_params) - allowed_params

                if unknown_params:
                    self.send_json(400, {
                        "error": "Unknown query parameter",
                        "parameters": sorted(unknown_params)
                    })
                    return

                for key, values in query_params.items():
                    if len(values) != 1:
                        self.send_json(400, {
                            "error": f"Parameter '{key}' must appear only once"
                        })
                        return

                limit = 20
                offset = 0
                category = None

                if "limit" in query_params:
                    try:
                        limit = int(query_params["limit"][0])
                    except ValueError:
                        self.send_json(400, {
                            "error": "Limit must be an integer"
                        })
                        return

                if "offset" in query_params:
                    try:
                        offset = int(query_params["offset"][0])
                    except ValueError:
                        self.send_json(400, {
                            "error": "Offset must be an integer"
                        })
                        return

                if limit < 1 or limit > 100:
                    self.send_json(400, {
                        "error": "Limit must be between 1 and 100"
                    })
                    return

                if offset < 0:
                    self.send_json(400, {
                        "error": "Offset cannot be negative"
                    })
                    return

                if "category" in query_params:
                    category = query_params["category"][0].strip()

                    if not category:
                        self.send_json(400, {
                            "error": "Category cannot be empty"
                        })
                        return

                result = get_assets(
                    limit=limit,
                    offset=offset,
                    category=category
                )

                self.send_json(200, result)

            except Exception as error:
                self.send_json(500, {
                    "error": str(error)
                })

            return

        match = re.fullmatch(r"/assets/(\d+)", path)

        if match:
            asset_id = int(match.group(1))

            try:
                result = get_asset_details(asset_id)

                if result is None:
                    self.send_json(404, {
                        "error": "Asset not found"
                    })
                    return

                self.send_json(200, result)

            except Exception as error:
                self.send_json(500, {
                    "error": str(error)
                })

            return

        self.send_json(404, {
            "error": "Endpoint not found"
        })

   
    def do_POST(self):
        parsed_url = urlparse(self.path)

        if parsed_url.path != "/search":
            self.send_json(404, {
                "error": "Endpoint not found"
            })
            return

        try:
            content_length = int(
                self.headers.get("Content-Length", 0)
            )

            if content_length <= 0 or content_length > 1024 * 1024:
                self.send_json(400, {
                    "error": "Invalid request body size"
                })
                return

            body = self.rfile.read(content_length)
            payload = json.loads(body.decode("utf-8"))

            if not isinstance(payload, dict):
                self.send_json(400, {
                    "error": "Request body must be a JSON object"
                })
                return

            query = payload.get("query", "")
            mode = payload.get("mode", "clips")
            limit = payload.get("limit", 10)

            if not isinstance(query, str) or not query.strip():
                self.send_json(400, {
                    "error": "A search query is required"
                })
                return

            if mode not in ("clips", "frames"):
                self.send_json(400, {
                    "error": "Mode must be 'clips' or 'frames'"
                })
                return

            if isinstance(limit, bool) or not isinstance(limit, int):
                self.send_json(400, {
                    "error": "Limit must be an integer"
                })
                return

            limit = max(1, min(limit, 100))

            numeric_filters = (
                "min_duration",
                "max_duration",
                "start_time",
                "end_time",
                "min_similarity"
            )

            filters = {}

            for name in numeric_filters:
                value = payload.get(name)

                if value is None:
                    filters[name] = None
                    continue

                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    self.send_json(400, {
                        "error": f"{name} must be a number"
                    })
                    return

                if value < 0:
                    self.send_json(400, {
                        "error": f"{name} cannot be negative"
                    })
                    return

                filters[name] = float(value)

            if filters["min_similarity"] is not None:
                if filters["min_similarity"] > 1:
                    self.send_json(400, {
                        "error": "min_similarity must be between 0 and 1"
                    })
                    return

            if (
                filters["min_duration"] is not None
                and filters["max_duration"] is not None
                and filters["min_duration"] > filters["max_duration"]
            ):
                self.send_json(400, {
                    "error": "min_duration cannot exceed max_duration"
                })
                return

            if (
                filters["start_time"] is not None
                and filters["end_time"] is not None
                and filters["start_time"] > filters["end_time"]
            ):
                self.send_json(400, {
                    "error": "start_time cannot exceed end_time"
                })
                return

            text_filters = (
                "shot_classification",
                "camera_shot_type"
            )

            for name in text_filters:
                value = payload.get(name)

                if value is not None:
                    if not isinstance(value, str) or not value.strip():
                        self.send_json(400, {
                            "error": f"{name} must be a non-empty string"
                        })
                        return

                    filters[name] = value.strip()
                else:
                    filters[name] = None

            if mode == "clips":
                results = search_clips(
                    query,
                    limit=limit,
                    **filters
                )
            else:
                results = search_footage(
                    query,
                    limit=limit,
                    **filters
                )

            self.send_json(200, {
                "status": "success",
                "query": query,
                "mode": mode,
                "filters": filters,
                "result_count": len(results),
                "results": results
            })

        except json.JSONDecodeError:
            self.send_json(400, {
                "error": "Invalid JSON"
            })

        except Exception as error:
            self.send_json(500, {
                "error": str(error)
            })

        parsed_url = urlparse(self.path)

        if parsed_url.path != "/search":
            self.send_json(404, {
                "error": "Endpoint not found"
            })
            return

        try:
            content_length = int(
                self.headers.get("Content-Length", 0)
            )

            if content_length <= 0 or content_length > 1024 * 1024:
                self.send_json(400, {
                    "error": "Invalid request body size"
                })
                return

            body = self.rfile.read(content_length)
            payload = json.loads(body.decode("utf-8"))

            if not isinstance(payload, dict):
                self.send_json(400, {
                    "error": "Request body must be a JSON object"
                })
                return

            query = payload.get("query", "")
            mode = payload.get("mode", "clips")
            limit = payload.get("limit", 10)

            if not isinstance(query, str) or not query.strip():
                self.send_json(400, {
                    "error": "A search query is required"
                })
                return

            if mode not in ("clips", "frames"):
                self.send_json(400, {
                    "error": "Mode must be 'clips' or 'frames'"
                })
                return

            if isinstance(limit, bool) or not isinstance(limit, int):
                self.send_json(400, {
                    "error": "Limit must be an integer"
                })
                return

            limit = max(1, min(limit, 100))

            if mode == "clips":
                results = search_clips(query, limit=limit)
            else:
                results = search_footage(query, limit=limit)

            self.send_json(200, {
                "status": "success",
                "query": query,
                "mode": mode,
                "result_count": len(results),
                "results": results
            })

        except json.JSONDecodeError:
            self.send_json(400, {
                "error": "Invalid JSON"
            })

        except Exception as error:
            self.send_json(500, {
                "error": str(error)
            })

    def log_message(self, format, *args):
        print("[FolderX API]", format % args)


def main():
    server = ThreadingHTTPServer(
        (HOST, PORT),
        FolderXHandler
    )

    print("=" * 45)
    print("FOLDERX SEARCH API")
    print("=" * 45)
    print(f"Server: http://{HOST}:{PORT}")
    print(f"Health: http://{HOST}:{PORT}/health")
    print(f"Search: http://{HOST}:{PORT}/search")
    print(f"Assets: http://{HOST}:{PORT}/assets")
    print(f"Details: http://{HOST}:{PORT}/assets/2")
    print("\nPress CTRL+C to stop the server.")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping FolderX API...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
