import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from webapp.downloader import DownloadError, DownloadPaused, Downloader, NeedsAuth, public_url, safe_name
from webapp.manager import TaskManager
from webapp.server import AppServer


class BrowserStub:
    def status(self):
        return {"state": "idle", "available": False, "authenticated": None}

    def resolve(self, url, stop):
        return {"media_url": "https://media.example.com/video.mp4", "referer": url, "title": "课程标题"}

    def open_login(self, url):
        return self.status()


def wait_for(predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError("condition did not become true")


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.managers = []

    def tearDown(self):
        for manager in self.managers:
            manager.shutdown()
        self.temporary.cleanup()

    def manager(self, **kwargs):
        manager = TaskManager(self.root / "data", self.root / "downloads", BrowserStub(), **kwargs)
        self.managers.append(manager)
        return manager

    def test_batch_validation_deduplication_and_private_url_rejection(self):
        manager = self.manager(start=False)
        result = manager.add({"urls": ["https://a.example/lesson?id=1", "https://a.example/lesson?id=1",
                                        "https://127.0.0.1/a.mp4", "https://[", "javascript:alert(1)"]})
        self.assertEqual(len(result["added"]), 1)
        self.assertEqual(len(result["duplicates"]), 1)
        self.assertEqual(len(result["rejected"]), 3)
        task = result["added"][0]
        self.assertEqual(task["url"], "https://a.example/lesson")
        self.assertNotIn("media_url", task)

    def test_course_login_preserves_query_without_exposing_media_credentials(self):
        manager = self.manager(start=False)
        course_url = "https://app123.h5.xiaoeknow.com/course?resource_id=lesson-123&channel=wechat"
        task = manager.add({"urls": [course_url]})["added"][0]
        self.assertNotIn("resource_id", task["url"])
        self.assertTrue(task["can_login"])
        self.assertEqual(manager.course_source(task["id"]), course_url)
        media = manager.add({"urls": ["https://media.example/video.mp4?signature=private"]})["added"][0]
        self.assertFalse(media["can_login"])
        with self.assertRaises(ValueError):
            manager.course_source(media["id"])
        manager.tasks[task["id"]].update(status="needs_auth", error="登录和自动解析需要 HTTPS 小鹅通官方课程链接；其他域名请手动导入播放链接")
        display = manager.public_task(manager.tasks[task["id"]])
        self.assertEqual(display["error_code"], "login_required")
        self.assertNotIn("其他域名", display["error"])

    def test_unsupported_course_is_not_reported_as_missing_login(self):
        manager = self.manager(start=False)
        task = manager.add({"urls": ["https://unknown.example/course"]})["added"][0]
        with patch.object(manager.browser, "resolve", side_effect=ValueError("不支持此课程域名")):
            manager._run(task["id"], threading.Event())
        display = manager.state()["tasks"][0]
        self.assertEqual(display["status"], "error")
        self.assertEqual(display["error_code"], "unsupported_url")

    def test_login_hold_releases_only_on_new_task_or_explicit_continue(self):
        manager = self.manager(start=False)
        with patch.object(manager.browser, "continue_after_login", create=True) as release:
            task = manager.add({"urls": ["https://app123.h5.xiaoeknow.com/course"]})["added"][0]
            release.assert_called_once_with()
            release.reset_mock()
            manager.add({"urls": ["https://app123.h5.xiaoeknow.com/course"]})
            manager.state()
            manager.action(task["id"], "pause")
            release.assert_not_called()
            manager.action(task["id"], "resume")
            release.assert_called_once_with()

    def test_one_shop_login_continues_pending_courses_without_other_tasks(self):
        manager = self.manager(start=False)
        sources = ["https://zg371.xetslk.com/sl/first", "https://zg371.xetslk.com/sl/second",
                   "https://other.xetslk.com/sl/third", "https://zg371.xetslk.com/sl/paused"]
        tasks = manager.add({"urls": sources})["added"]
        for task in tasks:
            manager.tasks[task["id"]].update(status="needs_auth", error="请登录课程")
        manager.tasks[tasks[3]["id"]]["status"] = "paused"
        with patch.object(manager.browser, "open_login") as opened:
            result = manager.continue_login_tasks(tasks[0]["id"])
            opened.assert_not_called()
        self.assertEqual({task["id"] for task in result["resumed"]}, {tasks[0]["id"], tasks[1]["id"]})
        self.assertEqual(manager.tasks[tasks[2]["id"]]["status"], "needs_auth")
        self.assertEqual(manager.tasks[tasks[3]["id"]]["status"], "paused")

    def test_player_segment_signatures_reach_downloader_but_not_public_state(self):
        received = []

        class CaptureDownload:
            def __init__(self, *_):
                pass

            def run(self, media, directory, title, workers):
                received.append(media)
                directory.mkdir(parents=True, exist_ok=True)
                output = directory / "fixture.mp4"
                output.write_bytes(b"fixture")
                return output

        manager = self.manager(start=False, downloader_factory=CaptureDownload)
        task = manager.add({"urls": ["https://zg371.xetslk.com/sl/first"]})["added"][0]
        resolved = {"media_url":"https://cdn.example/confusion_index/video.m3u8?sign=playlist-secret",
                    "live_started_at":"2026-07-07T20:00:00+08:00",
                    "referer":"https://app123.h5.xiaoeknow.com/course",
                    "segment_candidates":["https://cdn.example/real-video/0.ts?sign=segment-secret"],
                    "headers":{"Cookie":"session=private-cookie", "Origin":"https://app123.h5.xiaoeknow.com"}}
        with patch.object(manager.browser, "resolve", return_value=resolved):
            manager._run(task["id"], threading.Event())
        self.assertEqual(received[0]["segment_candidates"], resolved["segment_candidates"])
        self.assertEqual(manager.state()["tasks"][0]["live_started_at"], "2026-07-07T12:00:00+00:00")
        public = json.dumps(manager.state())
        for private in ("playlist-secret", "segment-secret", "private-cookie", "segment_candidates"):
            self.assertNotIn(private, public)
        manager.tasks[task["id"]]["status"] = "needs_auth"
        manager.action(task["id"], "retry")
        self.assertNotIn("segment_candidates", manager.tasks[task["id"]])

    def test_live_dates_sort_newest_first_and_missing_dates_follow(self):
        manager = self.manager(start=False)
        tasks = manager.add({"urls": [f"https://zg371.xetslk.com/sl/{name}" for name in ("old", "new", "unknown", "unknown-latest")]})["added"]
        for task, created in zip(tasks, ("2026-11-17", "2026-11-16", "2026-11-18", "2026-11-19")):
            manager.tasks[task["id"]]["created_at"] = created + "T00:00:00+00:00"
        manager.tasks[tasks[0]["id"]]["live_started_at"] = "2026-07-07T12:00:00+00:00"
        manager.tasks[tasks[1]["id"]]["live_started_at"] = "2026-07-08T12:00:00+00:00"
        self.assertEqual([t["id"] for t in manager.state()["tasks"]], [tasks[i]["id"] for i in (1, 0, 3, 2)])

    def test_backfill_preserves_existing_downloads_and_survives_restart(self):
        manager = self.manager(start=False)
        task = manager.add({"urls": ["https://zg371.xetslk.com/sl/old"]})["added"][0]
        manager.tasks[task["id"]].update(status="completed", progress=100, downloaded_bytes=1234, output_path="/existing/video.mp4")
        with patch.object(manager.browser, "metadata", create=True, return_value={"live_started_at": "2026-07-07 20:00:00"}):
            manager._backfill_metadata()
        restarted = self.manager(start=False)
        public = restarted.state()["tasks"][0]
        self.assertEqual(public["live_started_at"], "2026-07-07T12:00:00+00:00")
        self.assertEqual((public["status"], public["progress"], public["downloaded_bytes"], public["output_path"]),
                         ("completed", 100, 1234, "/existing/video.mp4"))

    def test_restart_recovers_active_and_queued_tasks_as_paused(self):
        manager = self.manager(start=False)
        result = manager.add({"urls": ["https://a.example/lesson1", "https://a.example/lesson2"]})
        first = result["added"][0]["id"]
        manager.tasks[first].update(status="downloading", progress=42, downloaded_bytes=500)
        manager._save(manager.tasks[first])
        restarted = self.manager(start=False)
        tasks = restarted.state()["tasks"]
        self.assertEqual({task["status"] for task in tasks}, {"paused"})
        task = next(task for task in tasks if task["id"] == first)
        self.assertEqual(task["progress"], 42)
        self.assertEqual(task["downloaded_bytes"], 500)
        self.assertTrue((self.root / "data" / "tasks.sqlite3").stat().st_mode & 0o777 == 0o600)

    def test_output_directory_change_only_affects_new_tasks(self):
        manager = self.manager(start=False)
        before = manager.add({"urls": ["https://a.example/lesson1"]})["added"][0]
        new_directory = str(self.root / "other")
        manager.update_settings({"output_dir": new_directory, "parallel_downloads": 3, "segment_workers": 7})
        after = manager.add({"urls": ["https://a.example/lesson2"]})["added"][0]
        self.assertEqual(before["output_dir"], str(self.root / "downloads"))
        self.assertEqual(after["output_dir"], new_directory)
        with self.assertRaises(ValueError):
            manager.update_settings({"parallel_downloads": True})
        with self.assertRaises(ValueError):
            manager.update_settings({"segment_workers": 0})

    def test_concurrency_limit_pause_and_resume(self):
        release = threading.Event()
        counter_lock = threading.Lock()
        active = 0
        maximum = 0

        class BlockingDownload:
            def __init__(self, stop, progress):
                self.stop, self.progress = stop, progress

            def run(self, media, directory, title, workers):
                nonlocal active, maximum
                with counter_lock:
                    active += 1
                    maximum = max(maximum, active)
                try:
                    self.progress(status="downloading", progress=25)
                    while not release.is_set():
                        if self.stop.wait(.01):
                            raise DownloadPaused()
                    directory.mkdir(parents=True, exist_ok=True)
                    output = directory / (title + ".mp4")
                    output.write_bytes(b"video")
                    return output
                finally:
                    with counter_lock:
                        active -= 1

        manager = self.manager(downloader_factory=BlockingDownload)
        result = manager.add({"urls": [f"https://a.example/lesson{index}" for index in range(4)]})
        wait_for(lambda: len(manager.running) == 2 and active == 2)
        first = result["added"][0]["id"]
        manager.action(first, "pause")
        wait_for(lambda: first not in manager.running)
        self.assertEqual(manager.tasks[first]["status"], "paused")
        manager.action(first, "resume")
        release.set()
        wait_for(lambda: all(task["status"] == "completed" for task in manager.tasks.values()))
        self.assertEqual(maximum, 2)
        self.assertEqual(len({task["work_dir"] for task in manager.tasks.values()}), 4)

    def test_remove_preserves_files_and_refresh_hides_signed_queries(self):
        manager = self.manager(start=False)
        added = manager.add({"urls": ["https://a.example/lesson"], "media_url": "https://cdn.example/a.m3u8?token=secret"})["added"][0]
        identifier = added["id"]
        manager.action(identifier, "pause")
        updated = manager.action(identifier, "refresh", {"media_url": "https://cdn.example/a.m3u8?token=new"})
        self.assertEqual(updated["status"], "queued")
        self.assertNotIn("secret", json.dumps(manager.state()))
        file = self.root / "downloads" / "keep.mp4"
        file.write_bytes(b"video")
        manager.action(identifier, "pause")
        manager.remove(identifier)
        self.assertTrue(file.exists())

    def test_refresh_during_resolver_shutdown_cannot_restore_stale_signature(self):
        manager = self.manager(start=False)
        old_url = "https://media.example.com/a.mp4?signature=old"
        new_url = "https://media.example.com/a.mp4?signature=new"
        identifier = manager.add({"urls": [old_url]})["added"][0]["id"]
        barrier, release, stop = threading.Event(), threading.Event(), threading.Event()

        def intercept(url, **kwargs):
            if threading.current_thread().name == "race-worker":
                barrier.set()
                if not release.wait(3):
                    raise AssertionError("race barrier timed out")
            return public_url(url, **kwargs)

        thread = threading.Thread(target=manager._run, args=(identifier, stop), name="race-worker")
        manager.tasks[identifier]["status"] = "resolving"
        manager.running[identifier] = (stop, thread)
        with patch("webapp.manager.public_url", side_effect=intercept):
            thread.start()
            self.assertTrue(barrier.wait(3))
            manager.action(identifier, "pause")
            manager.action(identifier, "refresh", {"media_url": new_url})
            release.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(manager.tasks[identifier]["media_url"], new_url)
        self.assertEqual(manager.tasks[identifier]["status"], "queued")


class MediaFixture(BaseHTTPRequestHandler):
    body = b"\x00\x00\x00\x18ftypisom" + b"a" * (800 * 1024)
    requests = []
    mode = "range"
    etag = '"one"'
    paths = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.__class__.requests.append(self.headers.get("Range"))
        self.__class__.paths.append(self.path)
        start = int(self.headers.get("Range", "bytes=0-").split("=", 1)[1].split("-", 1)[0])
        if self.mode == "ignore":
            start = 0
        if self.path.startswith("/encrypted.m3u8"):
            body = b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key"\n#EXTINF:1,\na.ts\n#EXT-X-ENDLIST\n'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith(("/plain.m3u8", "/blocked.m3u8")):
            filename = "blocked.ts" if self.path.startswith("/blocked") else "segment.ts"
            body = f"#EXTM3U\n#EXTINF:1,\n{filename}\n#EXT-X-ENDLIST\n".encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/blocked.ts":
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/segment.ts":
            body = (b"\x47" + b"\0" * 187) * 4
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(206 if start else 200)
        self.send_header("ETag", self.etag)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(self.body) - start))
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(self.body) - 1}/{len(self.body)}")
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(self.body[start:])


class DownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), MediaFixture)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/video.mp4"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        MediaFixture.mode, MediaFixture.etag, MediaFixture.requests = "range", '"one"', []
        MediaFixture.paths = []

    def tearDown(self):
        self.temporary.cleanup()

    def paused_download(self):
        stop = threading.Event()

        def progress(**values):
            if values.get("downloaded_bytes", 0) > 0:
                stop.set()

        downloader = Downloader(stop, progress, allow_private=True)
        with self.assertRaises(DownloadPaused):
            downloader.run({"media_url": self.url}, self.directory, "sample")
        return (self.directory / "sample.partial.mp4").stat().st_size

    def test_mp4_resume_range_produces_exact_original_bytes(self):
        size = self.paused_download()
        self.assertGreater(size, 0)
        self.assertLess(size, len(MediaFixture.body))
        downloader = Downloader(threading.Event(), lambda **_: None, allow_private=True)
        output = downloader.run({"media_url": self.url + "?refreshed=signature"}, self.directory, "sample")
        self.assertEqual(output.read_bytes(), MediaFixture.body)
        self.assertIn(f"bytes={size}-", MediaFixture.requests)

    def test_server_ignoring_range_restarts_without_duplicate_bytes(self):
        self.paused_download()
        MediaFixture.mode = "ignore"
        downloader = Downloader(threading.Event(), lambda **_: None, allow_private=True)
        output = downloader.run({"media_url": self.url}, self.directory, "sample")
        self.assertEqual(output.read_bytes(), MediaFixture.body)

    def test_server_returning_changed_validator_cannot_append(self):
        size = self.paused_download()
        MediaFixture.etag = '"two"'
        downloader = Downloader(threading.Event(), lambda **_: None, allow_private=True)
        with self.assertRaisesRegex(DownloadError, "视频源已变化"):
            downloader.run({"media_url": self.url}, self.directory, "sample")
        self.assertEqual((self.directory / "sample.partial.mp4").stat().st_size, size)

    def test_encrypted_media_is_rejected_without_requesting_key(self):
        downloader = Downloader(threading.Event(), lambda **_: None, allow_private=True)
        with self.assertRaisesRegex(DownloadError, "加密媒体"):
            downloader.run({"media_url": self.url.replace("video.mp4", "encrypted.m3u8")}, self.directory, "sample")
        self.assertEqual(len(MediaFixture.requests), 1)

    def test_hls_authorization_failure_does_not_masquerade_as_user_pause(self):
        stop = threading.Event()
        downloader = Downloader(stop, lambda **_: None, allow_private=True)
        with self.assertRaises(NeedsAuth):
            downloader.run({"media_url": self.url.replace("video.mp4", "blocked.m3u8")}, self.directory, "sample", 1)
        self.assertFalse(stop.is_set())

    def test_hls_resume_reuses_only_fragments_passing_checksum(self):
        reused = []

        def download_one():
            stop = threading.Event()

            def progress(**values):
                if values.get("completed_segments") == 1:
                    reused.append(values["reused_fragments"])
                    stop.set()

            downloader = Downloader(stop, progress, allow_private=True)
            with self.assertRaises(DownloadPaused):
                downloader.run({"media_url": self.url.replace("video.mp4", "plain.m3u8")}, self.directory, "sample", 1)

        download_one()
        fragment = self.directory / ".replay-parts" / "segment-00000.ts"
        # Damage a byte beyond the packet sync markers: the checksum, rather
        # than just file size or the first sync byte, must trigger a redownload.
        damaged = bytearray(fragment.read_bytes())
        damaged[-1] = 1
        fragment.write_bytes(damaged)
        download_one()
        download_one()
        self.assertEqual(MediaFixture.paths.count("/segment.ts"), 2)
        self.assertEqual(reused, [0, 0, 1])


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.browser = BrowserStub()
        self.manager = TaskManager(self.root / "data", self.root / "out", self.browser, start=False)
        self.server = AppServer(("127.0.0.1", 0), self.manager, self.browser, token="a" * 32,
                                allowed_origins=["https://desk.example.com"])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.manager.shutdown()
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        merged = {"X-API-Token": "a" * 32, **(headers or {})}
        if body is not None:
            merged["Content-Type"] = "application/json"
            body = json.dumps(body)
        connection.request(method, path, body, merged)
        response = connection.getresponse()
        value = response.read()
        result = response.status, dict(response.getheaders()), value
        connection.close()
        return result

    def test_token_and_origin_gate_reads_and_mutations(self):
        self.assertEqual(self.request("GET", "/api/state", headers={"X-API-Token": ""})[0], 401)
        self.assertEqual(self.request("GET", "/api/state")[0], 200)
        self.assertEqual(self.request("POST", "/api/tasks", {"urls": ["https://a.example/lesson"]},
                                      {"Origin": "https://attacker.example"})[0], 403)
        status, headers, _ = self.request("GET", "/api/state", headers={"Origin": "https://desk.example.com"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "https://desk.example.com")
        status, headers, _ = self.request("OPTIONS", "/api/tasks", headers={"Origin": "https://desk.example.com"})
        self.assertEqual(status, 204)
        self.assertEqual(headers["Access-Control-Allow-Private-Network"], "true")

    def test_task_login_and_source_use_original_course_url_with_api_protection(self):
        course_url = "https://app123.h5.xiaoeknow.com/course?resource_id=lesson-123"
        task = self.manager.add({"urls": [course_url]})["added"][0]
        path = f"/api/tasks/{task['id']}/source"
        self.assertEqual(self.request("GET", path, headers={"X-API-Token": ""})[0], 401)
        status, _, body = self.request("GET", path)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["url"], course_url)
        with patch('webapp.server.webbrowser.open', return_value=True) as watching:
            self.assertEqual(self.request('POST', f"/api/tasks/{task['id']}/watch", {})[0], 200)
            watching.assert_called_once_with(course_url, new=2)
        with patch.object(self.browser, "open_login", wraps=self.browser.open_login) as opened:
            self.assertEqual(self.request("POST", "/api/auth/open", {"task_id": task["id"]})[0], 200)
            opened.assert_called_once_with(course_url)
        self.assertEqual(self.request("POST", "/api/auth/open", {"task_id": "0" * 16})[0], 404)
        self.assertEqual(self.request("POST", "/api/auth/open", {})[0], 400)
        media = self.manager.add({"urls": ["https://media.example/video.mp4?signature=private"]})["added"][0]
        self.assertEqual(self.request("GET", f"/api/tasks/{media['id']}/source")[0], 400)

    def test_browser_errors_stay_task_specific_and_legacy_continue_still_works(self):
        tasks = self.manager.add({"urls": ["https://zg371.xetslk.com/sl/first", "https://zg371.xetslk.com/sl/second"]})["added"]
        self.manager.tasks[tasks[0]["id"]].update(status="needs_auth", error="无法启动登录浏览器")
        self.manager.tasks[tasks[1]["id"]].update(status="needs_auth", error="请登录课程")
        with patch.object(self.browser, "status", return_value={"state":"error", "opened":False, "available":True, "login":{"state":"error"}}):
            status, _, body = self.request("GET", "/api/state")
        snapshot = json.loads(body)
        self.assertEqual(status, 200)
        self.assertTrue(snapshot["auth"]["recovery_needed"])
        self.assertEqual({task["error_code"] for task in snapshot["tasks"]}, {"browser_connection", "login_required"})
        with patch.object(self.browser, "open_login") as opened:
            status, _, body = self.request("POST", "/api/auth/continue", {"task_id":tasks[0]["id"]})
            opened.assert_not_called()
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)["resumed"]), 2)

    def test_protected_tunnel_host_and_unprotected_rebinding_host(self):
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "course-tunnel.example.com"})[0], 200)
        self.server.api_token = ""
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "attacker.example"})[0], 403)
        self.assertEqual(self.request("GET", "/api/state")[0], 200)

    def test_completed_file_range_and_record_deletion_keep_media(self):
        added = self.manager.add({"urls": ["https://a.example/lesson"]})["added"][0]
        identifier = added["id"]
        directory = self.root / "out" / identifier
        directory.mkdir()
        file = directory / "课程.mp4"
        file.write_bytes(b"0123456789")
        self.manager.tasks[identifier].update(status="completed", work_dir=str(directory), output_path=str(file))
        status, headers, body = self.request("GET", f"/api/tasks/{identifier}/file", headers={"Range": "bytes=2-5"})
        self.assertEqual((status, body), (206, b"2345"))
        self.assertEqual(headers["Content-Range"], "bytes 2-5/10")
        with patch.object(self.server.audio, 'submit', return_value={'audio_status':'queued'}) as export:
            self.assertEqual(self.request('POST', f'/api/tasks/{identifier}/audio', {})[0], 200)
            export.assert_called_once_with(identifier, file.resolve())
            self.assertEqual(self.request('POST', f'/api/tasks/{identifier}/audio', {}, {'X-API-Token':''})[0], 401)
        with patch("webapp.server.open_location", return_value={"opened":True}) as opened:
            self.assertEqual(self.request("POST", f"/api/tasks/{identifier}/reveal", {})[0], 200)
            opened.assert_called_once_with(file.resolve(), reveal=True)
        with patch("webapp.server.open_location", return_value={"opened":True}) as opened:
            self.assertEqual(self.request("POST", "/api/folders/open", {"path":"/ignored"})[0], 200)
            opened.assert_called_once_with(str(self.root / "out"))
        self.assertEqual(self.request("GET", f"/api/tasks/{identifier}/file", headers={"Range": "bytes=20-"})[0], 416)
        self.assertEqual(self.request("DELETE", f"/api/tasks/{identifier}")[0], 200)
        self.assertTrue(file.exists())


class ValidationTests(unittest.TestCase):
    def test_safe_filename_and_private_ip_blocks(self):
        self.assertNotIn("/", safe_name("../../a\\b:?"))
        self.assertTrue(safe_name("..."))
        for url in ("http://a.example/a.mp4", "https://user:pass@a.example/a.mp4", "https://169.254.169.254/a", "https://[::1]/a", "https://localhost/a", "https://[broken"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                public_url(url)


if __name__ == "__main__":
    unittest.main()
