"""Run the distribution-specific launcher checks in the project regression suite."""

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DistributionTests(unittest.TestCase):
    def test_isolated_invocation_uses_bundled_libraries(self):
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-X", "utf8", ROOT / "launch.py", "--setup"],
            cwd=ROOT.parent,
            env={**os.environ, "PYTHONPATH": str(ROOT.parent)},
            capture_output=True,
            encoding="utf-8",
            timeout=35,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("is ready with Python", result.stdout)

    def test_npm_launcher(self):
        result = subprocess.run(
            ["node", "--test", "tests/npm.test.cjs"],
            cwd=ROOT,
            capture_output=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
