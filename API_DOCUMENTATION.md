
# FolderX API Documentation

## Overview

FolderX provides a local HTTP API that allows external applications and AI editing agents to discover, search, and retrieve organized video footage.

Base URL:

`http://127.0.0.1:8765`

## 1. Health Check

**Endpoint:** `GET /health`

Checks whether the FolderX API is running.

Example response:

```json
{
  "status": "online",
  "service": "FolderX Search API"
}
```

## 2. List Assets

**Endpoint:** `GET /assets`

Lists organized footage in the FolderX database.

Default request:

`GET /assets`

Returns up to 20 assets by default.

### Query parameters

| Parameter | Type | Required | Description |
|---|---|---|---|
| limit | Integer | No | Number of assets per page. Range: 1–100. Default: 20 |
| offset | Integer | No | Number of assets to skip. Default: 0 |
| category | String | No | Exact folder category to filter by |

### Examples

List all assets:

`GET /assets`

List the first 10 assets:

`GET /assets?limit=10&offset=0`

Retrieve the next page:

`GET /assets?limit=10&offset=10`

Filter by category:

`GET /assets?category=01_A-Roll/Indoor/Medical-Health`

Combine pagination and category filtering:

`GET /assets?limit=5&offset=0&category=02_B-Roll/Indoor/Medical-Health`

### Response structure

```json
{
  "status": "success",
  "total": 3,
  "limit": 20,
  "offset": 0,
  "has_more": false,
  "next_offset": null,
  "category": null,
  "result_count": 3,
  "assets": [
    {
      "id": 1,
      "original_path": "C:/FolderX/02_Test_Footage/example.mp4",
      "filename": "example.mp4",
      "new_filename": "Dental-Clinic_Patient-Examination_001.mp4",
      "organized_path": "C:/FolderX/06_Organized_Footage/example.mp4",
      "folder_category": "02_B-Roll/Indoor/Medical-Health",
      "duration_seconds": 24.11,
      "width": 1920,
      "height": 1080,
      "fps": 30.0,
      "file_size_bytes": 17357832,
      "scan_status": "analyzed",
      "ai_description": "A dental office scene featuring a dentist and a patient."
    }
  ]
}
```

### Pagination fields

| Field | Description |
|---|---|
| total | Total number of matching assets |
| limit | Maximum number of assets requested |
| offset | Current starting position |
| has_more | Whether another page exists |
| next_offset | Offset to use for the next page, or null |
| category | Applied category filter, or null |
| result_count | Number of assets returned |
| assets | Array of asset records |

### Asset listing fields

- Asset ID
- Original filename and path
- New organized filename
- Organized video path
- Folder category
- Duration
- Width and height
- Frame rate
- File size
- Scan status
- AI description

The listing endpoint returns summary information. Use `GET /assets/{asset_id}` to retrieve complete analysis details.

## 3. Search Clips

**Endpoint:** `POST /search`

Searches for matching video clips using semantic similarity.

Request:

```json
{
  "query": "person pointing at a computer monitor",
  "mode": "clips",
  "limit": 3
}
```

Returns matching clips with:

- Asset ID
- Filename
- Original filename
- Organized video path
- Folder category
- Shot start and end timestamps
- AI description
- Best matching frame timestamp
- Similarity score
- Matching frames

## 4. Search Frames

**Endpoint:** `POST /search`

Searches individual video frames instead of grouping results by clips.

Request:

```json
{
  "query": "person pointing at a computer monitor",
  "mode": "frames",
  "limit": 3
}
```

Returns matching frames with:

- Frame ID
- Asset ID
- Video filename and path
- Exact frame timestamp
- Shot boundaries
- AI visual description
- Frame search text
- Similarity score

## 5. Search Request Parameters

| Parameter | Type | Required | Description |
|---|---|---|---|
| query | String | Yes | Natural-language search query |
| mode | String | No | `clips` or `frames`. Default: `clips` |
| limit | Integer | No | Maximum results, between 1 and 100. Default: 10 |

## 6. Retrieve Asset Details

**Endpoint:** `GET /assets/{asset_id}`

Retrieves complete information about a specific asset.

Example:

`GET /assets/2`

The response includes:

### Asset information

- Asset ID
- Original filename and path
- New organized filename
- Organized video path
- Folder category
- File size
- Duration
- Resolution
- Frame rate
- Video and audio codecs
- File hash
- Scan status
- AI description
- Parsed AI metadata

### Shot information

For every shot:

- Shot ID
- Start and end timestamps
- Classification and confidence
- Description
- Subjects
- Actions
- Camera shot and angle
- Visual quality
- Usability score
- Review status
- AI analysis
- Shot tags

### Frame information

For every frame:

- Frame ID
- Source frame index
- Exact timestamp
- Original frame description and tags
- AI description
- Detected people
- Detected actions
- Environment
- Camera shot type
- AI tags
- Thumbnail path
- AI analysis status

### Transcript information

- Transcript ID
- Start and end timestamps
- Text
- Speaker

If no transcript exists, the API returns an empty array.

### Example response structure

```json
{
  "status": "success",
  "asset": {
    "id": 2,
    "filename": "6755023-hd_1920_1080_25fps.mp4",
    "new_filename": "Dental-Office_Dentist-Patient-Consultation_001.mp4",
    "organized_path": "C:/FolderX/06_Organized_Footage/example.mp4",
    "duration_seconds": 12.92,
    "width": 1920,
    "height": 1080,
    "ai_metadata": {}
  },
  "shots": [
    {
      "id": 2,
      "start_seconds": 0.0,
      "end_seconds": 12.92,
      "classification": "A-Roll",
      "subjects": ["patient", "dentist"],
      "actions": [],
      "tags": [],
      "frames": [
        {
          "id": 6,
          "timestamp_seconds": 2.15,
          "ai_description": "Two individuals are examining a computer screen.",
          "ai_people": [],
          "ai_actions": [],
          "ai_tags": []
        }
      ]
    }
  ],
  "transcripts": []
}
```

This is an illustrative response structure. Actual asset fields and frame contents depend on the database records.

## 7. Asset Error Responses

Asset not found:

HTTP 404

```json
{
  "error": "Asset not found"
}
```

Invalid listing parameters:

HTTP 400

Example:

```json
{
  "error": "Limit must be between 1 and 100"
}
```

Unknown listing query parameter:

HTTP 400

## 8. General Error Responses

Empty query:

```json
{
  "error": "A search query is required"
}
```

Invalid mode:

```json
{
  "error": "Mode must be 'clips' or 'frames'"
}
```

Invalid JSON:

```json
{
  "error": "Invalid JSON"
}
```

Unknown endpoint:

```json
{
  "error": "Endpoint not found"
}
```

## 9. Python Client Integration

FolderX includes a Python client:

`src/folderx_client.py`

No additional HTTP package is required.

### List assets

```python
from folderx_client import FolderXClient

client = FolderXClient()

result = client.list_assets(limit=20)

print("Total assets:", result["total"])

for asset in result["assets"]:
    print(asset["id"], asset["new_filename"])
```

### Paginate through assets

```python
result = client.list_assets(limit=10, offset=0)

for asset in result["assets"]:
    print(asset["new_filename"])

if result["has_more"]:
    next_page = client.list_assets(
        limit=10,
        offset=result["next_offset"]
    )
```

### Filter by category

```python
result = client.list_assets(
    limit=20,
    category="01_A-Roll/Indoor/Medical-Health"
)

for asset in result["assets"]:
    print(asset["new_filename"])
```

### Search for footage

```python
results = client.search(
    query="person pointing at a computer monitor",
    mode="clips",
    limit=5
)

for result in results["results"]:
    print("Video:", result["filename"])
    print("Path:", result["video_path"])
    print("Timestamp:", result["best_match_timestamp"])
```

### Retrieve complete asset details

```python
asset_data = client.get_asset(2)

asset = asset_data["asset"]

print("Asset:", asset["new_filename"])
print("Duration:", asset["duration_seconds"])

for shot in asset_data["shots"]:
    print("Shot:", shot["id"])
    print("Start:", shot["start_seconds"])
    print("End:", shot["end_seconds"])

    for frame in shot["frames"]:
        print(
            "Frame:",
            frame["id"],
            "Timestamp:",
            frame["timestamp_seconds"]
        )
```

## 10. Current Limitations

- API runs locally on `127.0.0.1`.
- Requires the FolderX API server and Ollama embedding service to be running.
- Search results depend on the indexed footage.
- Similarity scores are ranking signals, not guaranteed relevance.
- Category filtering currently uses exact category matching.
- No authentication or remote access is currently implemented.

## 11. Project Structure

API implementation:

`src/search_api.py`

Semantic search engine:

`src/semantic_search.py`

Embedding indexer:

`src/search_indexer.py`

Python API client:

`src/folderx_client.py`

Database:

`database/folderx.db`

## Search Filters

The POST `/search` endpoint supports these optional filters:

| Filter | Type | Description |
|---|---|---|
| `min_duration` | Number | Minimum video duration in seconds |
| `max_duration` | Number | Maximum video duration in seconds |
| `start_time` | Number | Minimum matching frame timestamp |
| `end_time` | Number | Maximum matching frame timestamp |
| `shot_classification` | String | Exact classification, e.g. `B-Roll` |
| `camera_shot_type` | String | Case-insensitive partial camera shot match |
| `min_similarity` | Number | Minimum similarity score (0–1) |

### Example

{
  "query": "person pointing at a computer monitor",
  "mode": "clips",
  "limit": 10,
  "min_duration": 15,
  "start_time": 5,
  "end_time": 20,
  "shot_classification": "B-Roll",
  "camera_shot_type": "medium",
  "min_similarity": 0.60
}

### Validation

- Numeric filters must be non-negative.
- `min_duration` cannot exceed `max_duration`.
- `start_time` cannot exceed `end_time`.
- `min_similarity` must be between 0 and 1.
- Text filters cannot be empty.

### Behavior

- Timestamp filters apply to matching frame timestamps, not video trimming.
- Clip results retain their original shot boundaries.
- Camera shot type supports partial text matching.
- Shot classification uses exact, case-insensitive matching.
