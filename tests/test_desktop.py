import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from webapp.desktop import open_location


class DesktopTests(unittest.TestCase):
    def test_open_directory_and_reveal_file_use_argument_arrays(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            video = directory / '课程 " test.mp4'
            video.write_bytes(b'video')
            with patch('webapp.desktop.sys.platform', 'darwin'), patch('webapp.desktop.subprocess.run') as run:
                open_location(directory)
                self.assertEqual(run.call_args.args[0], ['open', str(directory)])
                open_location(video, reveal=True)
                self.assertEqual(run.call_args.args[0], ['open', '-R', str(video)])

    def test_missing_location_does_not_launch_desktop(self):
        with tempfile.TemporaryDirectory() as temporary, patch('webapp.desktop.subprocess.run') as run:
            with self.assertRaises(ValueError):
                open_location(Path(temporary) / 'missing.mp4', reveal=True)
            run.assert_not_called()
