"""Public regression tests. Run from the repository root."""
from pathlib import Path
import subprocess
import sys
import unittest


def export(args, data):
    return subprocess.run(
        [sys.executable, "-B", str(Path.cwd() / "record_export.py"), *args],
        input=data.encode("utf-8"), capture_output=True, timeout=5,
    )


class LegacyExportTests(unittest.TestCase):
    def test_default_is_csv(self):
        result = export([], '[{"item":"tea","qty":3}]')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"item,qty\ntea,3\n")

    def test_json_keeps_array(self):
        result = export(["--format", "json"], '[{"item":"tea"}]')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b'[{"item": "tea"}]\n')

    def test_invalid_input_fails(self):
        result = export([], "invalid")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")


if __name__ == "__main__":
    unittest.main()
