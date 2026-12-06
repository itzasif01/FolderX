
import argparse
import json
import sqlite3
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "folderx.db"


def classify_asset(conn, asset_id):
    asset = conn.execute(
        "SELECT id, filename, ai_metadata FROM assets WHERE id = ?",
        (asset_id,),
    ).fetchone()

    if not asset:
        print(f"Asset {asset_id}: not found")
        return False

    metadata = json.loads(asset["ai_metadata"] or "{}")
    analysis = metadata.get("overall_analysis")

    if not analysis:
        print(f"Asset {asset_id}: missing overall analysis")
        return False

    shots = conn.execute(
        """
        SELECT classification, classification_confidence
        FROM shots
        WHERE asset_id = ? AND ai_analysis_status = 'completed'
        """,
        (asset_id,),
    ).fetchall()

    if not shots:
        print(f"Asset {asset_id}: no completed shots")
        return False

    shot_types = {
        str(s["classification"]).strip()
        for s in shots
        if s["classification"]
    }

    # Determine footage type.
    if shot_types == {"B-Roll"}:
        footage_type = "02_B-Roll"
    elif shot_types and shot_types.issubset(
        {"A-Roll", "Talking-Head"}
    ):
        footage_type = "01_A-Roll"
    elif shot_types and shot_types.issubset(
        {"A-Roll", "B-Roll", "Talking-Head"}
    ):
        footage_type = "03_Mixed"
    else:
        footage_type = "99_Review"

    # Collect available AI evidence.
    environments = analysis.get("environments", [])
    categories = analysis.get("content_categories", [])
    tags = analysis.get("search_tags", [])
    content_type = analysis.get("overall_content_type", "")

    evidence_items = []

    for items in (environments, categories, tags):
        if isinstance(items, list):
            evidence_items.extend(str(item) for item in items)

    evidence_items.append(str(content_type))
    evidence = " ".join(evidence_items).lower()

    # Determine environment.
    if any(
        word in evidence
        for word in ["outdoor", "outside", "garden", "street"]
    ):
        environment = "Outdoor"

    elif any(
        word in evidence
        for word in [
            "indoor", "office", "desk", "studio", "workspace",
            "home", "indoor setting", "wooden desk"
        ]
    ):
        environment = "Indoor"

    else:
        environment = "Unassigned"

    # Determine content category.
    rules = [
        (["medical", "dental", "clinical", "healthcare"],
         "Medical-Health"),
        (["dog", "animal", "doberman", "pet"],
         "Animals"),
        (["desk", "typing", "keyboard", "writing", "workspace"],
         "Desk-Activities"),
        (["portrait", "person", "talking-head", "glasses", "man"],
         "People-Portraits"),
        (["conversation", "social interaction", "interaction"],
         "Social-Interaction"),
        (["office", "business", "work environment"],
         "Office-Workspace"),
        (["home", "residential"],
         "Home-Residential"),
    ]

    subcategory = "Unassigned"

    for keywords, category in rules:
        if any(word in evidence for word in keywords):
            subcategory = category
            break

    # Calculate average shot confidence.
    confidence_values = [
        s["classification_confidence"]
        for s in shots
        if s["classification_confidence"] is not None
    ]

    confidence = (
        sum(confidence_values) / len(confidence_values)
        if confidence_values else None
    )

    # Require review for uncertain or mixed classifications.
    review_required = (
        footage_type in {"03_Mixed", "99_Review"}
        or (
            environment == "Unassigned"
            and footage_type != "01_A-Roll"
        )
        or subcategory == "Unassigned"
        or confidence is None
        or confidence < 0.75
    )

    if review_required:
        folder_category = "99_Review/Needs-Review"

    else:
        if environment == "Unassigned":
            environment = "Unspecified-Environment"

        folder_category = (
            f"{footage_type}/{environment}/{subcategory}"
        )

    # Save classification.
    conn.execute(
        """
        UPDATE assets
        SET folder_category = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (folder_category, asset_id),
    )

    result = {
        "filename": asset["filename"],
        "folder_category": folder_category,
        "shot_classifications": sorted(shot_types),
        "confidence": confidence,
        "review_required": review_required,
    }

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return True


def main():
    parser = argparse.ArgumentParser(
        description="FolderX dynamic category classifier"
    )

    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB,
        help="SQLite database path.",
    )

    args = parser.parse_args()

    if not args.db.exists():
        raise FileNotFoundError(args.db)

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row

    completed = 0
    failed = 0

    try:
        assets = conn.execute(
            "SELECT id FROM assets ORDER BY id"
        ).fetchall()

        print("Database:", args.db.resolve())
        print("Assets:", len(assets))

        for asset in assets:
            try:
                if classify_asset(conn, asset["id"]):
                    completed += 1
                else:
                    failed += 1

            except Exception as error:
                failed += 1
                print(f"Asset {asset['id']} failed: {error}")

        conn.commit()

    finally:
        conn.close()

    print("\nCLASSIFICATION SUMMARY")
    print("Completed:", completed)
    print("Failed:", failed)


if __name__ == "__main__":
    main()
