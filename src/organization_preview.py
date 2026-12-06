
import sqlite3
from pathlib import Path
from collections import defaultdict


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "folderx.db"


def generate_preview():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        assets = conn.execute(
            """
            SELECT id, filename, new_filename, original_path,
                   folder_category, scan_status
            FROM assets
            ORDER BY folder_category, filename
            """
        ).fetchall()

        folders = defaultdict(list)
        review_files = []
        missing_data = []
        planned_paths = set()

        for asset in assets:
            category = asset["folder_category"]
            new_filename = asset["new_filename"]

            if not category or category.startswith("99_Review"):
                review_files.append(asset)
                continue

            if not new_filename:
                missing_data.append(asset)
                continue

            destination = Path(category) / new_filename
            destination_key = str(destination).lower()

            if destination_key in planned_paths:
                missing_data.append(asset)
                print(
                    f"COLLISION: Asset {asset['id']} "
                    f"has duplicate destination: {destination}"
                )
                continue

            planned_paths.add(destination_key)

            folders[category].append({
                "asset": asset,
                "destination": destination,
            })

        print("\n========== FOLDERX ORGANIZATION PREVIEW ==========\n")

        print("FOLDERS AND DESTINATIONS:\n")

        if not folders:
            print("No folders to create.")

        for category, files in sorted(folders.items()):
            print(f"{category}/")

            for item in files:
                asset = item["asset"]

                print(f"    Original: {asset['filename']}")
                print(f"    New name: {asset['new_filename']}")
                print(f"    Destination: {item['destination']}")
                print()

            print(f"    Total files: {len(files)}\n")

        print("\n========== REVIEW REQUIRED ==========\n")

        if review_files:
            for asset in review_files:
                print(
                    f"{asset['filename']} "
                    f"(Asset ID: {asset['id']})"
                )
        else:
            print("No files currently assigned to review.")

        print("\n========== MISSING DATA / COLLISIONS ==========\n")

        if missing_data:
            for asset in missing_data:
                print(
                    f"{asset['filename']} "
                    f"(Asset ID: {asset['id']})"
                )
        else:
            print("No missing filenames or unresolved entries.")

        print("\n========== SUMMARY ==========\n")

        print(f"Total assets: {len(assets)}")
        print(f"Folders to create: {len(folders)}")
        print(
            "Assets assigned to folders: "
            f"{sum(len(v) for v in folders.values())}"
        )
        print(f"Assets needing review: {len(review_files)}")
        print(f"Assets with missing data: {len(missing_data)}")

        print("\nNOTE: Preview only.")
        print("No folders created.")
        print("No files renamed or moved.")
        print("Database unchanged.")

    finally:
        conn.close()


if __name__ == "__main__":
    generate_preview()
