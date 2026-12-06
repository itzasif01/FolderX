
import json
import urllib.request
import urllib.error
from urllib.parse import urlencode


class FolderXClient:

    def __init__(self, base_url="http://127.0.0.1:8765", timeout=60):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(self, endpoint, method="GET", data=None):
        url = f"{self.base_url}{endpoint}"

        headers = {
            "Content-Type": "application/json"
        }

        body = None

        if data is not None:
            body = json.dumps(data).encode("utf-8")

        request = urllib.request.Request(
            url=url,
            data=body,
            headers=headers,
            method=method
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=self.timeout
            ) as response:

                return json.loads(
                    response.read().decode("utf-8")
                )

        except urllib.error.HTTPError as error:
            error_body = error.read().decode("utf-8")

            try:
                details = json.loads(error_body)
            except json.JSONDecodeError:
                details = {"error": error_body}

            raise RuntimeError(
                f"FolderX API error ({error.code}): {details}"
            ) from error

        except urllib.error.URLError as error:
            raise ConnectionError(
                f"Cannot connect to FolderX API: {error.reason}"
            ) from error

    def health(self):
        return self._request("/health")

    
    def search(
        self,
        query,
        mode="clips",
        limit=10,
        min_duration=None,
        max_duration=None,
        start_time=None,
        end_time=None,
        shot_classification=None,
        camera_shot_type=None,
        min_similarity=None
    ):

        if not isinstance(query, str) or not query.strip():
            raise ValueError("Search query cannot be empty.")

        if mode not in ("clips", "frames"):
            raise ValueError("Mode must be 'clips' or 'frames'.")

        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("Limit must be an integer.")

        if not 1 <= limit <= 100:
            raise ValueError("Limit must be between 1 and 100.")

        numeric_filters = {
            "min_duration": min_duration,
            "max_duration": max_duration,
            "start_time": start_time,
            "end_time": end_time,
            "min_similarity": min_similarity
        }

        for name, value in numeric_filters.items():
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"{name} must be a number.")

                if value < 0:
                    raise ValueError(f"{name} cannot be negative.")

        if min_similarity is not None and min_similarity > 1:
            raise ValueError("min_similarity must be between 0 and 1.")

        if min_duration is not None and max_duration is not None:
            if min_duration > max_duration:
                raise ValueError("min_duration cannot exceed max_duration.")

        if start_time is not None and end_time is not None:
            if start_time > end_time:
                raise ValueError("start_time cannot exceed end_time.")

        text_filters = {
            "shot_classification": shot_classification,
            "camera_shot_type": camera_shot_type
        }

        for name, value in text_filters.items():
            if value is not None:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{name} must be a non-empty string.")

        payload = {
            "query": query,
            "mode": mode,
            "limit": limit
        }

        for name, value in numeric_filters.items():
            if value is not None:
                payload[name] = value

        for name, value in text_filters.items():
            if value is not None:
                payload[name] = value.strip()

        return self._request(
            "/search",
            method="POST",
            data=payload
        )

    def list_assets(self, limit=20, offset=0, category=None):

        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("Limit must be an integer.")

        if not 1 <= limit <= 100:
            raise ValueError("Limit must be between 1 and 100.")

        if isinstance(offset, bool) or not isinstance(offset, int):
            raise ValueError("Offset must be an integer.")

        if offset < 0:
            raise ValueError("Offset cannot be negative.")

        if category is not None:
            if not isinstance(category, str) or not category.strip():
                raise ValueError("Category must be a non-empty string.")

        params = {
            "limit": limit,
            "offset": offset
        }

        if category is not None:
            params["category"] = category

        endpoint = "/assets?" + urlencode(params)

        return self._request(endpoint, method="GET")

    def get_asset(self, asset_id):

        if isinstance(asset_id, bool) or not isinstance(asset_id, int):
            raise ValueError("Asset ID must be an integer.")

        if asset_id <= 0:
            raise ValueError("Asset ID must be greater than zero.")

        return self._request(
            f"/assets/{asset_id}",
            method="GET"
        )


if __name__ == "__main__":

    client = FolderXClient()

    print("API HEALTH:")
    print(json.dumps(client.health(), indent=2))

    print("\nASSET LIST:")

    asset_list = client.list_assets(limit=20)

    print("Total assets:", asset_list["total"])

    for asset in asset_list["assets"]:
        print(
            f"ID: {asset['id']} | "
            f"Name: {asset['new_filename']} | "
            f"Category: {asset['folder_category']}"
        )

    print("\nSEARCH RESULTS:")

    results = client.search(
        query="person pointing at a computer monitor",
        mode="clips",
        limit=3
    )

    for result in results["results"]:
        print(f"\nVideo: {result['filename']}")
        print(f"Path: {result['video_path']}")
        print(f"Timestamp: {result['best_match_timestamp']} seconds")
        print(f"Similarity: {result['similarity']:.4f}")

    print("\nASSET DETAILS:")

    asset_data = client.get_asset(2)

    asset = asset_data["asset"]

    print("Filename:", asset["new_filename"])
    print("Duration:", asset["duration_seconds"])
    print("Shots:", len(asset_data["shots"]))
    print("Transcripts:", len(asset_data["transcripts"]))
