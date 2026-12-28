import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from powerkit.cli import main


class CleanerCliTests(unittest.TestCase):
    def test_dry_run(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            redirect_stdout(io.StringIO()) as buf,
        ):
            path = Path(temp) / "fixed.csv"
            args = ["clean", "--sample", "broken96", "--out", str(path), "--json"]
            self.assertEqual(main(args + ["--dry-run"]), 0)
            self.assertFalse(path.exists())
            self.assertEqual(json.loads(buf.getvalue())["rows"], 96)
            self.assertEqual(main(args), 0)
            self.assertEqual(len(path.read_text().splitlines()), 97)
