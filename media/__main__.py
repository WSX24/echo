"""JSON file/stdio adapter for independent P3 smoke tests."""
import argparse
import json
import sys
from pathlib import Path

from . import Journal, analyze, generate_log, search, transcribe


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["generate", "validate", "search", "photo", "asr"])
    parser.add_argument("file", type=Path)
    parser.add_argument("--query")
    args = parser.parse_args()
    if args.action == "photo":
        result = analyze(args.file)
    elif args.action == "asr":
        # Third-party model progress must not corrupt JSON stdout.
        import contextlib
        with contextlib.redirect_stdout(sys.stderr):
            result = transcribe(args.file)
    else:
        payload = json.loads(args.file.read_text("utf-8-sig"))
        if args.action == "generate":
            result = generate_log(payload)
        elif args.action == "validate":
            result = Journal.model_validate(payload).model_dump(mode="json")
        else:
            if not args.query:
                parser.error("search needs --query")
            result = search(payload if isinstance(payload, list) else [payload], args.query)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
