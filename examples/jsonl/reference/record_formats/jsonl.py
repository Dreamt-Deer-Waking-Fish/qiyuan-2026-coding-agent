"""Render one UTF-8-compatible JSON object on each line."""
import json


def render_jsonl(records):
    return "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
