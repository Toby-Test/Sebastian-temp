import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
class PageVoiceTests(unittest.TestCase):
    def test_reading_aloud_on_the_page(self):
        result = subprocess.run(["node", str(Path(__file__).with_name("page_voice.js"))],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
