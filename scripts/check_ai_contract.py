"""For Member 3: check that an AI endpoint works with this backend.

    py scripts/check_ai_contract.py --image leaf.jpg --url http://127.0.0.1:9000/identify

Without --url it uses AI_API_URL. The key always comes from AI_API_KEY in .env,
never from the command line, so it does not end up in shell history.
Exit code 0 = contract OK, 1 = problems found.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Settings, _load_dotenv  # noqa: E402
from app.models import ORGANS  # noqa: E402
from app.services.ai_client import identify_image  # noqa: E402


def find_problems(result: dict) -> list[str]:
    if result["ai_mode"] != "live":
        return [f"The call failed: {result['raw']}"]
    problems = []
    if not result["species_name"] and not result["scientific_name"]:
        problems.append("No species_name or scientific_name (non-empty text) in the response")
    if result["confidence"] is None:
        problems.append("confidence is missing or not a number")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check an AI endpoint against the contract")
    parser.add_argument("--image", required=True, type=Path)
    parser.add_argument("--organ", choices=ORGANS, default="leaf")
    parser.add_argument("--url", default=None)
    args = parser.parse_args(argv)
    _load_dotenv()
    settings = Settings(ai_api_url=args.url or os.getenv("AI_API_URL", "").strip(),
                        ai_api_key=os.getenv("AI_API_KEY", "").strip(),
                        ai_api_timeout=float(os.getenv("AI_API_TIMEOUT", "20")))
    if not settings.ai_api_url:
        print("No endpoint: pass --url or set AI_API_URL in .env")
        return 1
    content_type = {".png": "image/png", ".webp": "image/webp"}.get(
        args.image.suffix.lower(), "image/jpeg")
    result = identify_image(settings, args.image.read_bytes(), args.image.name,
                            content_type, args.organ)
    problems = find_problems(result)
    for problem in problems:
        print(f"PROBLEM: {problem}")
    if not problems:
        print(f"CONTRACT OK: species={result['species_name']!r} "
              f"scientific={result['scientific_name']!r} confidence={result['confidence']}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
