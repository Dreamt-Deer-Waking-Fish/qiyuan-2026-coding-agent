"""Built-in export formats and their command-line names."""
import csv
import io
import json

from .jsonl import render_jsonl


def render_csv(records):
    if not records:
        return ""
    columns = list(dict.fromkeys(key for row in records for key in row))
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    return stream.getvalue()


def render_json(records):
    return json.dumps(records, ensure_ascii=False) + "\n"


FORMATTERS = {"csv": render_csv, "json": render_json, "jsonl": render_jsonl}
