
import argparse
import json
import sys

from semantic_search import search_clips, search_footage


def main():
    parser = argparse.ArgumentParser(
        description="FolderX search interface for AI editing agents"
    )

    parser.add_argument(
        "query",
        help="Natural-language footage search query"
    )

    parser.add_argument(
        "--mode",
        choices=["clips", "frames"],
        default="clips"
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=10
    )

    args = parser.parse_args()

    try:
        if args.mode == "clips":
            results = search_clips(
                args.query,
                limit=args.limit
            )
        else:
            results = search_footage(
                args.query,
                limit=args.limit
            )

        output = {
            "query": args.query,
            "mode": args.mode,
            "result_count": len(results),
            "results": results
        }

        print(
            json.dumps(
                output,
                indent=2,
                ensure_ascii=False
            )
        )

    except Exception as error:
        print(
            json.dumps({
                "error": str(error)
            }),
            file=sys.stderr
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
