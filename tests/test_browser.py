"""Browser integration contracts, exercised without a browser or network."""

from collections import defaultdict
import json
from pathlib import Path
import stat
import tempfile
import threading
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from webapp import browser


COURSE = "https://example.xiaoe-tech.com/detail/course?invite=private-value"
PLAYLIST = "https://media.example.com/course/720p/index.m3u8?sign=private-value"
SEGMENT = "https://media.example.com/course/720p/part-1.ts?sign=private-value"


class Clock:
    def __init__(self):
        self.value = 100.0

    def monotonic(self):
        return self.value


def response(url, *, status=200, content_type="application/octet-stream", resource_type="media"):
    return SimpleNamespace(url=url, status=status, headers={"content-type": content_type},
                           request=SimpleNamespace(resource_type=resource_type))


class Page:
    def __init__(self, clock, responses=(), on_wait=None):
        self.clock = clock
        self.responses = responses
        self.on_wait = on_wait
        self.listeners = defaultdict(list)
        self.closed = False

    def on(self, event, callback):
        self.listeners[event].append(callback)

    def remove_listener(self, event, callback):
        self.listeners[event].remove(callback)

    def goto(self, *args, **kwargs):
        for item in self.responses:
            for callback in self.listeners["response"]:
                callback(item)

    def locator(self, selector):
        return SimpleNamespace(first=SimpleNamespace(is_visible=lambda: False))

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True

    def bring_to_front(self):
        pass

    def title(self):
        return "测试课程"

    def set_default_timeout(self, timeout):
        pass

    def wait_for_timeout(self, milliseconds):
        self.clock.value += milliseconds / 1000
        if self.on_wait:
            self.on_wait()


class Context:
    def __init__(self):
        self.pages = []
        self.listeners = defaultdict(list)
        self.connected = True
        self.browser = SimpleNamespace(is_connected=lambda: self.connected)

    def on(self, event, callback):
        self.listeners[event].append(callback)

    def close(self):
        self.connected = False
        for callback in list(self.listeners["close"]):
            callback(self)

    def cookies(self, *args):
        raise AssertionError("Login cookies must remain in the local profile")

    def storage_state(self, *args, **kwargs):
        raise AssertionError("Login storage must not be exported")


class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.installed = patch.object(browser.BrowserService, "_installed", return_value=True)
        self.installed.start()
        self.addCleanup(self.installed.stop)
        self.service = browser.BrowserService(self.temporary.name)
        self.addCleanup(self.service.shutdown)

    def run_capture(self, responses):
        clock = Clock()
        page = Page(clock, responses)
        with patch.object(self.service, "_new_page", return_value=page), \
                patch.object(browser.time, "monotonic", clock.monotonic):
            result = self.service._resolve(COURSE, threading.Event())
        self.assertEqual(page.listeners["response"], [])
        return result

    def test_official_url_validation_does_not_accept_host_spoofing(self):
        self.assertEqual(browser.validate_course_url(COURSE), COURSE)
        for url in ("http://example.xiaoe-tech.com/course", "https://xiaoe-tech.com.evil.test/",
                    "https://xiaoe-tech.com@evil.test/", "https://user:pass@xiaoe-tech.com/",
                    "https://example.xiaoe-tech.com:8443/", "https://127.0.0.1/",
                    "https://example.xiaoe-tech.com/\ncourse"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                browser.validate_course_url(url)

    def test_system_browser_fallback_does_not_claim_authenticated_session(self):
        with patch.object(browser.BrowserService, "_installed", return_value=False), \
                patch.object(browser.webbrowser, "open", return_value=True) as opened:
            status = self.service.open_login(COURSE)
        opened.assert_called_once_with(COURSE, new=2)
        self.assertEqual(status["state"], "unavailable")
        self.assertIsNone(status["authenticated"])
        self.assertFalse(status["opened"])
        self.assertNotIn("private-value", json.dumps(status))
        self.assertFalse(self.service.profile.exists())

    def test_successful_hls_preferred_over_preview_and_failed_requests(self):
        result = self.run_capture([
            response(PLAYLIST, content_type="application/vnd.apple.mpegurl"),
            response(SEGMENT),
            response("https://media.example.com/course/blocked.m3u8?secret=x", status=403),
            response("https://media.example.com/preview.mp4", status=206),
        ])
        self.assertEqual(result["media_url"], PLAYLIST)
        self.assertEqual(result["segment_reference"], SEGMENT)
        self.assertEqual(result["referer"], COURSE)
        self.assertEqual(result["title"], "测试课程")
        status = self.service.status()
        self.assertIsNone(status["authenticated"])
        self.assertNotIn("private-value", json.dumps(status))

    def test_unrelated_segment_does_not_poison_selected_playlist(self):
        for segment in ("https://ad.example.com/course/720p/ad.ts?key=x",
                        "https://media.example.com/another-course/ad.ts?key=x"):
            with self.subTest(segment=segment):
                result = self.run_capture([response(PLAYLIST), response(segment)])
                self.assertNotIn("segment_reference", result)

    def test_successful_mp4_media_response_is_supported(self):
        media = "https://media.example.com/lesson.mp4?sign=private-value"
        result = self.run_capture([response(media, status=206)])
        self.assertEqual(result["media_url"], media)
        self.assertNotIn("segment_reference", result)

    def test_failed_or_non_media_responses_are_not_authorized_playback(self):
        for item in (response(PLAYLIST, status=403), response(PLAYLIST, status=401),
                     response("http://media.example.com/course/index.m3u8"),
                     response("https://media.example.com/asset.mp4", resource_type="fetch")):
            with self.subTest(url=item.url, status=item.status):
                clock = Clock()
                page = Page(clock, [item])
                with patch.object(self.service, "_new_page", return_value=page), \
                        patch.object(browser.time, "monotonic", clock.monotonic):
                    with self.assertRaisesRegex(RuntimeError, "未捕获播放链接"):
                        self.service._resolve(COURSE, threading.Event())
                self.assertEqual(page.listeners["response"], [])

    def test_cancellation_while_waiting_removes_capture_listener(self):
        stop = threading.Event()
        clock = Clock()
        page = Page(clock, on_wait=stop.set)
        with patch.object(self.service, "_new_page", return_value=page), \
                patch.object(browser.time, "monotonic", clock.monotonic):
            with self.assertRaisesRegex(RuntimeError, "已暂停"):
                self.service._resolve(COURSE, stop)
        self.assertEqual(page.listeners["response"], [])

    def test_already_cancelled_resolution_never_opens_a_page(self):
        stop = threading.Event()
        stop.set()
        with patch.object(self.service, "_new_page") as new_page:
            with self.assertRaisesRegex(RuntimeError, "已暂停"):
                self.service.resolve(COURSE, stop)
        new_page.assert_not_called()

    def test_browser_actions_share_one_worker_thread(self):
        seen = []
        for _ in range(3):
            self.service._submit(lambda: seen.append(threading.get_ident())).result(timeout=2)
        self.assertEqual(len(set(seen)), 1)
        self.assertNotEqual(seen[0], threading.get_ident())

    def test_profile_is_private_and_closed_context_can_be_reopened(self):
        contexts, launches = [], []

        def launch(profile, **options):
            launches.append((profile, options))
            context = Context()
            contexts.append(context)
            return context

        fake_api = ModuleType("playwright.sync_api")
        fake_api.sync_playwright = lambda: SimpleNamespace(start=lambda: SimpleNamespace(
            chromium=SimpleNamespace(launch_persistent_context=launch), stop=lambda: None))
        with patch.dict("sys.modules", {"playwright.sync_api": fake_api}), \
                patch.object(browser.sys, "platform", "darwin"):
            first = self.service._ensure_context()
            self.assertTrue(self.service.status()["opened"])
            self.assertIsNone(self.service.status()["authenticated"])
            first.close()
            self.assertFalse(self.service.status()["opened"])
            self.assertEqual(self.service.status()["state"], "idle")
            second = self.service._ensure_context()
            self.assertIsNot(second, first)
        self.assertEqual(len(launches), 2)
        self.assertEqual(Path(launches[0][0]), self.service.profile)
        self.assertFalse(launches[0][1]["headless"])
        self.assertFalse(launches[0][1]["accept_downloads"])
        self.assertEqual(stat.S_IMODE(self.service.profile.stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
