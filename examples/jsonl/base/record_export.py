"""Export a UTF-8 JSON array of records from stdin."""
import argparse
import json
import sys

from record_formats import FORMATTERS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=FORMATTERS, default="csv")
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read().decode("utf-8")
        records = json.loads(raw) if raw.strip() else []
        if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
            raise ValueError("input must be an array of objects")
        output = FORMATTERS[args.format](records)
    except (UnicodeError, ValueError) as error:
        print(f"Invalid input: {error}", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(output.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
