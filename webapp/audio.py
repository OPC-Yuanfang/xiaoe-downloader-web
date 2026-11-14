"""Persistent, single-worker MP3 exports from completed local videos."""
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import time

from .downloader import atomic_json


class AudioExports:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / 'audio-jobs.json'
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.queue = queue.Queue()
        self.process = None
        try:
            self.jobs = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.jobs = {}
        for job in self.jobs.values():
            if job['status'] in {'queued', 'exporting'}:
                if Path(job['output']).is_file() and Path(job['output']).stat().st_size:
                    job.update(status='completed', progress=100, error='')
                else:
                    job.update(status='error', error='服务已重启，请重新导出音频')
        self._save()
        self.worker = threading.Thread(target=self._run, name='mp3-export', daemon=True)
        self.worker.start()

    def _save(self):
        atomic_json(self.path, self.jobs)

    def snapshot(self, identifier):
        with self.lock:
            job = self.jobs.get(identifier, {})
            if job.get('status') == 'completed' and not Path(job['output']).is_file():
                job = {**job, 'status': 'error', 'error': 'MP3 已移动或删除，可重新导出'}
            return {'audio_status': job.get('status', ''), 'audio_progress': job.get('progress', 0),
                    'audio_path': job.get('output', '') if job.get('status') == 'completed' else '',
                    'audio_error': job.get('error', '')}

    def submit(self, identifier, source):
        source = Path(source).resolve()
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            raise ValueError('导出 MP3 需要安装 ffmpeg 和 ffprobe')
        with self.lock:
            if self.stopping.is_set():
                raise ValueError('服务正在关闭，请稍后重试')
            prior = self.jobs.get(identifier)
            if prior and prior['status'] in {'queued', 'exporting'}:
                return self.snapshot(identifier)
            output = source.with_suffix('.mp3')
            if output.exists():
                if prior and prior['status'] == 'completed' and prior['output'] == str(output):
                    return self.snapshot(identifier)
                raise ValueError('同名 MP3 已存在，未覆盖原文件')
            self.jobs[identifier] = {'source': str(source), 'output': str(output), 'status': 'queued', 'progress': 0, 'error': ''}
            self._save()
            self.queue.put(identifier)
            return self.snapshot(identifier)

    def completed_file(self, identifier):
        with self.lock:
            job = self.jobs.get(identifier)
            if not job or job['status'] != 'completed':
                raise ValueError('音频尚未导出完成')
            path = Path(job['output']).resolve()
            if path != Path(job['source']).resolve().with_suffix('.mp3') or not path.is_file():
                raise ValueError('音频文件已移动或删除')
            return path

    def _update(self, identifier, **changes):
        with self.lock:
            self.jobs[identifier].update(changes)
            self._save()

    def _export(self, identifier):
        if self.stopping.is_set():
            raise ValueError('服务已停止，请重新导出')
        with self.lock:
            job = dict(self.jobs[identifier])
        source, output = Path(job['source']), Path(job['output'])
        probe = subprocess.run([shutil.which('ffprobe'), '-v', 'error', '-select_streams', 'a:0',
                                '-show_entries', 'stream=codec_type:format=duration', '-of', 'json', str(source)],
                               capture_output=True, text=True, timeout=30, check=True)
        info = json.loads(probe.stdout)
        if not info.get('streams'):
            raise ValueError('此视频没有音轨，无法导出 MP3')
        if self.stopping.is_set():
            raise ValueError('服务已停止，请重新导出')
        duration = float(info.get('format', {}).get('duration') or 0)
        self._update(identifier, status='exporting', progress=0)
        # A new temporary file per attempt prevents collisions with user files.
        fd, temporary = tempfile.mkstemp(prefix='.audio-', suffix='.mp3', dir=output.parent)
        os.close(fd)
        partial = Path(temporary)
        process = None
        try:
            with tempfile.TemporaryFile() as errors:
                process = subprocess.Popen([shutil.which('ffmpeg'), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
                    '-i', str(source), '-map', '0:a:0', '-vn', '-c:a', 'libmp3lame', '-b:a', '192k', '-threads', '2',
                    '-id3v2_version', '3', '-progress', 'pipe:1', '-nostats', str(partial)],
                    stdout=subprocess.PIPE, stderr=errors, text=True)
                with self.lock:
                    self.process = process
                    if self.stopping.is_set():
                        process.terminate()
                last_save = 0
                for line in process.stdout:
                    if line.startswith('out_time_us=') and duration:
                        try:
                            progress = min(99, max(0, int(line.split('=', 1)[1]) / 1_000_000 / duration * 100))
                        except ValueError:
                            continue
                        if time.monotonic() - last_save >= 1:
                            self._update(identifier, progress=round(progress, 1))
                            last_save = time.monotonic()
                process.stdout.close()
                code = process.wait()
                if self.stopping.is_set():
                    raise ValueError('导出已中断，请重新导出音频')
                if code or not partial.stat().st_size:
                    raise ValueError('音频导出失败，请确认视频可正常播放后重试')
            # Atomic publication without overwriting an existing MP3.
            os.link(partial, output)
            self._update(identifier, status='completed', progress=100, error='')
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            if process is not None and process.stdout is not None:
                process.stdout.close()
            partial.unlink(missing_ok=True)
            with self.lock:
                self.process = None

    def _run(self):
        while not self.stopping.is_set():
            try:
                identifier = self.queue.get(timeout=.2)
            except queue.Empty:
                continue
            try:
                self._export(identifier)
            except Exception as exc:
                message = str(exc) if isinstance(exc, ValueError) else '导出失败，请检查原视频和目录权限后重试'
                self._update(identifier, status='error', error=message, progress=0)

    def shutdown(self):
        self.stopping.set()
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
            for job in self.jobs.values():
                if job['status'] == 'queued':
                    job.update(status='error', error='服务已停止，请重新导出')
            self._save()
        self.worker.join(timeout=5)
