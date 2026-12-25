"""Exercise JSONL through the public CLI."""
import json
import subprocess
import sys
import unittest


class JsonLinesTests(unittest.TestCase):
    def test_jsonl_command(self):
        records = [{"city": "西安"}, {"city": "杭州"}]
        result = subprocess.run(
            [sys.executable, "-B", "record_export.py", "--format", "jsonl"],
            input=json.dumps(records).encode("utf-8"), capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8"))
        self.assertEqual([json.loads(line) for line in result.stdout.splitlines()], records)
