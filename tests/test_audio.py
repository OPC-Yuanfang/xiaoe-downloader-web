import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

from webapp.audio import AudioExports


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required')
class AudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.exporter = AudioExports(self.root)

    def tearDown(self):
        self.exporter.shutdown()
        self.temp.cleanup()

    def wait_export(self, identifier):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = self.exporter.snapshot(identifier)
            if state['audio_status'] in {'completed', 'error'}:
                return state
            time.sleep(.02)
        self.fail('Export did not finish')

    def make_source(self):
        source = self.root / '中文课程.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1',
                        '-c:a', 'aac', str(source)], check=True, capture_output=True)
        return source

    def test_real_mp3_export_and_repeat_preserve_video_and_audio(self):
        source = self.make_source()
        digest = hashlib.sha256(source.read_bytes()).digest()
        self.exporter.submit('course', source)
        state = self.wait_export('course')
        self.assertEqual(state['audio_status'], 'completed', state)
        output = self.exporter.completed_file('course')
        media = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(output)]))
        self.assertEqual([stream['codec_name'] for stream in media['streams']], ['mp3'])
        self.assertAlmostEqual(float(media['format']['duration']), 1, delta=.15)
        self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), digest)
        before = output.stat().st_mtime_ns
        self.assertEqual(self.exporter.submit('course', source)['audio_status'], 'completed')
        self.assertEqual(output.stat().st_mtime_ns, before)
        output.unlink()
        self.assertEqual(self.exporter.snapshot('course')['audio_status'], 'error')
        self.exporter.submit('course', source)
        self.assertEqual(self.wait_export('course')['audio_status'], 'completed')

    def test_existing_user_mp3_is_not_overwritten(self):
        source = self.make_source()
        output = source.with_suffix('.mp3')
        output.write_bytes(b'keep')
        with self.assertRaisesRegex(ValueError, '已存在'):
            self.exporter.submit('course', source)
        self.assertEqual(output.read_bytes(), b'keep')

    def test_video_without_audio_has_specific_error_and_no_output(self):
        source = self.root / 'silent.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x64:duration=0.2',
                        '-an', str(source)], check=True, capture_output=True)
        self.exporter.submit('silent', source)
        state = self.wait_export('silent')
        self.assertEqual(state['audio_status'], 'error')
        self.assertIn('没有音轨', state['audio_error'])
        self.assertFalse(source.with_suffix('.mp3').exists())

    def test_restart_recovers_interrupted_export_as_retryable(self):
        self.exporter.shutdown()
        (self.root / 'audio-jobs.json').write_text(json.dumps({'course': {'source':str(self.root/'a.mp4'),
            'output':str(self.root/'a.mp3'), 'status':'exporting', 'progress':30, 'error':''}}))
        self.exporter = AudioExports(self.root)
        state = self.exporter.snapshot('course')
        self.assertEqual(state['audio_status'], 'error')
        self.assertIn('重新导出', state['audio_error'])
