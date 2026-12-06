
import argparse
import shutil
import sqlite3
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "folderx.db"
ORGANIZED_ROOT = ROOT.parent / "06_Organized_Footage"


def get_destination(category, filename):
    category_parts = category.replace("\\", "/").split("/")

    if (
        not category_parts
        or any(part in ("", ".", "..") for part in category_parts)
        or Path(category).is_absolute()
    ):
        raise ValueError(f"Invalid folder category: {category}")

    if (
        not filename
        or filename in (".", "..")
        or Path(filename).name != filename
        or "/" in filename
        or "\\" in filename
    ):
        raise ValueError(f"Invalid filename: {filename}")

    destination = ORGANIZED_ROOT.joinpath(*category_parts, filename)

    if not destination.resolve().is_relative_to(
        ORGANIZED_ROOT.resolve()
    ):
        raise ValueError("Destination is outside organization root.")

    return destination


def get_current_source(asset):
    original_path = Path(asset["original_path"])

    if asset["organized_path"]:
        organized_path = Path(asset["organized_path"])

        if organized_path.is_file():
            return organized_path

    if original_path.is_file():
        return original_path

    return None


def create_organization_log(conn, asset, destination):
    cursor = conn.execute(
        """
        INSERT INTO organization_logs (
            asset_id,
            original_path,
            destination_path,
            original_filename,
            new_filename,
            operation,
            status
        )
        VALUES (?, ?, ?, ?, ?, 'move', 'in_progress')
        """,
        (
            asset["id"],
            asset["original_path"],
            str(destination),
            asset["filename"],
            asset["new_filename"],
        ),
    )

    conn.commit()
    return cursor.lastrowid


def mark_log_failed(conn, log_id, error):
    conn.execute(
        """
        UPDATE organization_logs
        SET status = 'failed',
            error = ?,
            completed_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (str(error), log_id),
    )
    conn.commit()


def execute_move(conn, asset, source, destination):
    log_id = create_organization_log(conn, asset, destination)

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))

    except Exception as error:
        mark_log_failed(conn, log_id, error)
        raise

    try:
        conn.execute(
            """
            UPDATE assets
            SET organized_path = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (str(destination), asset["id"]),
        )

        conn.execute(
            """
            UPDATE organization_logs
            SET status = 'completed',
                error = NULL,
                completed_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (log_id,),
        )

        conn.commit()

    except Exception as error:
        conn.rollback()

        try:
            if destination.exists() and not source.exists():
                shutil.move(str(destination), str(source))

        except Exception as recovery_error:
            conn.execute(
                """
                UPDATE organization_logs
                SET status = 'recovery_required',
                    error = ?,
                    completed_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    f"Database update failed: {error}. "
                    f"File restoration failed: {recovery_error}",
                    log_id,
                ),
            )
            conn.commit()

            raise RuntimeError(
                "Database update and file restoration both failed. "
                f"Check organization log ID {log_id}."
            ) from error

        mark_log_failed(
            conn,
            log_id,
            f"Database update failed; file restored: {error}",
        )
        raise


def organize_assets(execute=False, asset_id=None):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    try:
        query = """
            SELECT id, filename, new_filename,
                   original_path, organized_path,
                   folder_category
            FROM assets
        """

        params = ()

        if asset_id is not None:
            query += " WHERE id = ?"
            params = (asset_id,)

        query += " ORDER BY id"

        assets = conn.execute(query, params).fetchall()

        print("\n========== FOLDERX ORGANIZATION ENGINE ==========\n")
        print(f"Mode: {'EXECUTE' if execute else 'DRY RUN'}")

        if asset_id is not None:
            print(f"Selected asset ID: {asset_id}")
        
        print(f"Destination root: {ORGANIZED_ROOT}\n")

        if not assets:
            print("No matching assets found.")
            return

        planned_destinations = set()

        moved = 0
        skipped = 0
        errors = 0

        for asset in assets:
            print(f"Asset {asset['id']}: {asset['filename']}")

            try:
                category = asset["folder_category"]
                new_filename = asset["new_filename"]

                if not category or category.startswith("99_Review"):
                    print("SKIPPED: Review category or missing category.\n")
                    skipped += 1
                    continue

                if not new_filename:
                    print("SKIPPED: Missing generated filename.\n")
                    skipped += 1
                    continue

                source = get_current_source(asset)

                if source is None:
                    raise FileNotFoundError(
                        "Original and organized files were not found."
                    )

                destination = get_destination(category, new_filename)
                destination_key = str(destination).lower()

                if destination_key in planned_destinations:
                    raise FileExistsError(
                        "Duplicate destination in this organization run."
                    )

                planned_destinations.add(destination_key)

                if source.resolve() == destination.resolve():
                    print("Already at the correct destination.")

                    if asset["organized_path"] != str(destination):
                        conn.execute(
                            """
                            UPDATE assets
                            SET organized_path = ?,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = ?
                            """,
                            (str(destination), asset["id"]),
                        )
                        conn.commit()

                    skipped += 1
                    print()
                    continue

                if destination.exists():
                    raise FileExistsError(
                        f"Destination already exists: {destination}"
                    )

                print(f"Source:      {source}")
                print(f"Destination: {destination}")

                if not execute:
                    print("DRY RUN: No changes made.\n")
                    skipped += 1
                    continue

                execute_move(
                    conn,
                    asset,
                    source,
                    destination,
                )

                moved += 1
                print("SUCCESS: File moved and operation logged.\n")

            except Exception as error:
                conn.rollback()
                errors += 1
                print(f"ERROR: {error}\n")

        print("\n========== SUMMARY ==========\n")
        print(f"Total assets: {len(assets)}")
        print(f"Files moved: {moved}")
        print(f"Skipped: {skipped}")
        print(f"Errors: {errors}")

        if not execute:
            print("\nDRY RUN COMPLETE.")
            print("No files or database records changed.")
            print("No organization logs created.")
        else:
            print("\nORGANIZATION COMPLETE.")
            print("Original filenames and paths preserved.")

    finally:
        conn.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="FolderX organization engine"
    )

    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually move and rename files.",
    )

    parser.add_argument(
        "--asset-id",
        type=int,
        help="Organize only the specified asset ID.",
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DB_PATH,
        help="SQLite database path.",
    )

    parser.add_argument(
        "--organized-root",
        type=Path,
        default=ORGANIZED_ROOT,
        help="Destination root for organized footage.",
    )

    args = parser.parse_args()

    DB_PATH = args.db.resolve()
    ORGANIZED_ROOT = args.organized_root.resolve()

    organize_assets(
        execute=args.execute,
        asset_id=args.asset_id,
    )