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
SHARE = "https://zg371.xetslk.com/sl/3a40ht?invite=private-value"
PLAYLIST = "https://media.example.com/course/720p/index.m3u8?sign=private-value"
SEGMENT = "https://media.example.com/course/720p/part-1.ts?sign=private-value"


class Clock:
    def __init__(self):
        self.value = 100.0

    def monotonic(self):
        return self.value


def response(url, *, status=200, content_type="application/octet-stream", resource_type="media", request_headers=None):
    return SimpleNamespace(url=url, status=status, headers={"content-type": content_type},
                           request=SimpleNamespace(resource_type=resource_type, all_headers=lambda: request_headers or {}))


class Page:
    def __init__(self, clock, responses=(), on_wait=None):
        self.clock = clock
        self.responses = responses
        self.on_wait = on_wait
        self.listeners = defaultdict(list)
        self.closed = False
        self.url = ""
        self.main_frame = SimpleNamespace()

    def on(self, event, callback):
        self.listeners[event].append(callback)

    def remove_listener(self, event, callback):
        self.listeners[event].remove(callback)

    def goto(self, *args, **kwargs):
        self.url = self.url or args[0]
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

    def test_metadata_lookup_reads_live_base_info_without_playing(self):
        metadata_response = response("https://app123.h5.xiaoeknow.com/_alive/v3/base_info", content_type="application/json")
        metadata_response.json = lambda: {"data": {"alive_info": {"zb_start_at": 1783425600}}}
        page = Page(Clock(), [metadata_response])
        with patch.object(self.service, "_new_page", return_value=page):
            result = self.service._metadata(SHARE, threading.Event(), self.service._login["id"])
        self.assertEqual(result, {"live_started_at": "2026-07-07T12:00:00+00:00"})
        self.assertTrue(page.closed)
        self.assertEqual(page.listeners["response"], [])
        metadata_response.url = "https://untrusted.example/v3/base_info"
        self.assertEqual(self.service._response_metadata(metadata_response), {})
        metadata_response.url = "https://app123.h5.xiaoeknow.com/_alive/comments"
        self.assertEqual(self.service._response_metadata(metadata_response), {})

    def test_playback_resolution_also_keeps_live_time(self):
        metadata_response = response("https://app123.h5.xiaoeknow.com/_alive/v3/base_info", content_type="application/json")
        metadata_response.json = lambda: {"data": {"alive_info": {"zb_start_at": 1783425600}}}
        result = self.run_capture([metadata_response, response(PLAYLIST)])
        self.assertEqual(result["live_started_at"], "2026-07-07T12:00:00+00:00")

    def test_official_short_shares_are_accepted_but_lookalikes_are_rejected(self):
        self.assertEqual(browser.validate_course_url(SHARE), SHARE)
        for url in ("https://xetslk.com.evil.test/sl/3a40ht", "https://xetslk.com@evil.test/sl/3a40ht",
                    "http://zg371.xetslk.com/sl/3a40ht", "https://[", "https://zg371.xetslk.com:wrong/sl/a"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                browser.validate_course_url(url)

    def test_short_share_uses_actual_official_redirect_as_media_referer(self):
        clock = Clock()
        page = Page(clock, [response(PLAYLIST)])
        page.url = COURSE
        with patch.object(self.service, "_new_page", return_value=page), \
                patch.object(browser.time, "monotonic", clock.monotonic):
            result = self.service._resolve(SHARE, threading.Event())
        self.assertEqual(result["referer"], COURSE)
        self.assertNotIn("private-value", json.dumps(self.service.status()))

    def test_share_cannot_supply_media_from_an_unrecognized_redirect_page(self):
        clock = Clock()
        page = Page(clock, [response(PLAYLIST)])
        page.url = "https://unrelated.example.net/course"
        with patch.object(self.service, "_new_page", return_value=page), \
                patch.object(browser.time, "monotonic", clock.monotonic):
            with self.assertRaisesRegex(RuntimeError, "跳转到了未支持"):
                self.service._resolve(SHARE, threading.Event())

    def test_explicit_login_preempts_playback_wait_and_queued_resolutions(self):
        waiting, release, login_opened = threading.Event(), threading.Event(), threading.Event()
        clock = Clock()
        order = []

        def on_wait():
            waiting.set()
            release.wait(timeout=2)

        resolving_page = Page(clock, on_wait=on_wait)
        login_page = Page(clock)
        login_page.bring_to_front = lambda: (order.append("login"), login_opened.set())
        with patch.object(self.service, "_new_page", side_effect=[resolving_page, login_page]):
            resolving = self.service._submit(self.service._resolve, COURSE, threading.Event())
            self.assertTrue(waiting.wait(timeout=2))
            queued = self.service._submit(lambda: order.append("queued"))
            status = self.service.open_login(SHARE)
            self.assertEqual(status["login"]["state"], "opening")
            release.set()
            with self.assertRaisesRegex(RuntimeError, "请先在课程窗口完成登录"):
                resolving.result(timeout=2)
            self.assertTrue(login_opened.wait(timeout=2))
            self.service._login_future.result(timeout=2)
            queued.result(timeout=2)
        self.assertEqual(order, ["login", "queued"])
        self.assertEqual(self.service.status()["login"]["state"], "ready")
        self.assertIsNone(self.service.status()["authenticated"])

    def test_login_window_holds_course_resolution_until_explicit_continue(self):
        page = Page(Clock())
        with patch.object(self.service, "_new_page", return_value=page):
            self.service.open_login(COURSE)
            self.service._login_future.result(timeout=2)
        self.assertTrue(self.service.status()["login"]["waiting_for_user"])
        with patch.object(self.service, "_new_page") as new_page:
            with self.assertRaisesRegex(RuntimeError, "请先在课程窗口完成登录"):
                self.service.resolve(SHARE, threading.Event())
        new_page.assert_not_called()
        self.service.continue_after_login()
        self.assertFalse(self.service.status()["login"]["waiting_for_user"])
        with patch.object(self.service, "_resolve", return_value={"media_url": PLAYLIST}):
            self.assertEqual(self.service.resolve(COURSE, threading.Event()), {"media_url": PLAYLIST})

    def test_old_queued_resolution_cannot_steal_focus_after_continue(self):
        page = Page(Clock())
        with patch.object(self.service, "_new_page", return_value=page):
            self.service.open_login(COURSE)
            self.service._login_future.result(timeout=2)
        self.service.continue_after_login()
        with patch.object(self.service, "_new_page") as new_page:
            with self.assertRaisesRegex(RuntimeError, "请先在课程窗口完成登录"):
                self.service._resolve(SHARE, threading.Event(), "old-login-generation")
        new_page.assert_not_called()

    def test_repeated_login_reuses_open_tab_and_failure_reports_operation_error(self):
        page = Page(Clock())
        with patch.object(self.service, "_new_page", return_value=page) as new_page:
            self.service.open_login(COURSE)
            self.service._login_future.result(timeout=2)
            self.service.open_login(COURSE)
            self.service._login_future.result(timeout=2)
        new_page.assert_called_once()
        self.assertEqual(self.service.status()["login"]["state"], "ready")
        self.assertNotIn("private-value", json.dumps(self.service.status()))

        page.closed = True
        with patch.object(self.service, "_new_page", side_effect=RuntimeError("无法启动课程浏览器")):
            self.service.open_login(SHARE)
            with self.assertRaisesRegex(RuntimeError, "无法启动"):
                self.service._login_future.result(timeout=2)
        status = self.service.status()
        self.assertEqual(status["login"]["state"], "error")
        self.assertEqual(status["state"], "error")
        self.assertIn("无法启动", status["login"]["message"])

    def test_login_navigation_exposes_current_page_and_title_without_signed_queries(self):
        page = Page(Clock())
        page.url = COURSE
        with patch.object(self.service, "_new_page", return_value=page):
            self.service.open_login(SHARE)
            self.service._login_future.result(timeout=2)
        status = self.service.status()["login"]
        self.assertEqual(status["url"], browser.public_url(SHARE))
        self.assertEqual(status["current_url"], browser.public_url(COURSE))
        self.assertEqual(status["title"], "测试课程")
        page.url = "https://open.weixin.qq.com/connect/qrconnect?appid=private-value#private-value"
        page.title = lambda: "微信登录\n"
        for callback in page.listeners["framenavigated"]:
            callback(page.main_frame)
        for callback in page.listeners["domcontentloaded"]:
            callback()
        status = self.service.status()
        self.assertEqual(status["login"]["current_url"], "https://open.weixin.qq.com/connect/qrconnect")
        self.assertEqual(status["login"]["title"], "微信登录")
        self.assertNotIn("private-value", json.dumps(status))
        self.assertIsNone(status["authenticated"])

    def test_browser_error_and_blank_pages_never_report_login_ready(self):
        for target in ("chrome-error://chromewebdata/", "about:blank"):
            with self.subTest(target=target):
                self.service._login_page = None
                page = Page(Clock())
                page.url = target
                with patch.object(self.service, "_new_page", return_value=page):
                    self.service.open_login(COURSE)
                    self.service._login_future.result(timeout=2)
                status = self.service.status()["login"]
                self.assertEqual(status["state"], "error")
                self.assertIn("未能加载", status["message"])
                self.assertEqual(status["current_url"], target)

    def test_later_main_document_network_failure_is_reported_but_assets_do_not_fail_login(self):
        page = Page(Clock())
        with patch.object(self.service, "_new_page", return_value=page):
            self.service.open_login(COURSE)
            self.service._login_future.result(timeout=2)
        asset = SimpleNamespace(is_navigation_request=lambda: False, frame=page.main_frame)
        for callback in page.listeners["requestfailed"]:
            callback(asset)
        self.assertEqual(self.service.status()["login"]["state"], "ready")
        document = SimpleNamespace(is_navigation_request=lambda: True, frame=page.main_frame)
        for callback in page.listeners["requestfailed"]:
            callback(document)
        self.assertEqual(self.service.status()["login"]["state"], "error")
        self.assertIn("连接失败", self.service.status()["login"]["message"])

    def test_closing_one_tab_does_not_lose_context_or_launch_a_locked_profile(self):
        clock = Clock()
        context = Context()
        initial_tab, course_tab = Page(clock), Page(clock)
        context.pages = [initial_tab, course_tab]
        self.service._context = context
        self.service._opened = True
        self.service._pages = [initial_tab, course_tab]
        self.service._login_page = course_tab
        self.service._login_page_source = COURSE
        course_tab.url = COURSE

        def closing_wait(_milliseconds):
            initial_tab.closed = True
            raise RuntimeError("Target page has been closed")

        initial_tab.wait_for_timeout = closing_wait
        with patch.object(course_tab, "wait_for_timeout", wraps=course_tab.wait_for_timeout) as pumped:
            self.service._pump_context()
        pumped.assert_called_once_with(50)
        self.assertIs(self.service._context, context)
        self.assertTrue(self.service.status()["opened"])
        with patch.object(self.service, "_new_page", side_effect=AssertionError("Must reuse the live profile")):
            self.service.open_login(COURSE)
            self.service._login_future.result(timeout=2)
        self.assertIs(self.service._context, context)
        self.assertEqual(self.service.status()["login"]["state"], "ready")

    def test_disconnected_browser_is_cleared_but_errors_keep_auth_status_consistent(self):
        context = Context()
        context.connected = False
        self.service._context = context
        self.service._opened = True
        self.service._pump_context()
        self.assertIsNone(self.service._context)
        self.assertFalse(self.service.status()["opened"])
        self.assertEqual(self.service.status()["state"], "idle")
        self.assertEqual(self.service.status()["login"]["state"], "idle")

        def unavailable():
            raise RuntimeError("无法启动登录浏览器")

        with self.assertRaisesRegex(RuntimeError, "无法启动"):
            self.service._submit(unavailable).result(timeout=2)
        self.assertEqual(self.service.status()["state"], "error")
        self.assertEqual(self.service.status()["login"]["state"], "error")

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

    def test_only_selected_successful_media_request_supplies_private_authorized_headers(self):
        result = self.run_capture([
            response(PLAYLIST, request_headers={"user-agent": "Player UA", "referer": COURSE,
                     "origin": "https://example.xiaoe-tech.com", "cookie": "session=private-cookie",
                     "authorization": "must-not-copy", "x-irrelevant": "must-not-copy"}),
            response(SEGMENT),
            response("https://other.example.net/preview.mp4", request_headers={"cookie": "wrong-preview-cookie"}),
            response("https://other.example.net/blocked.m3u8", status=403, request_headers={"cookie": "wrong-denied-cookie"}),
        ])
        self.assertEqual(result["headers"], {"User-Agent": "Player UA", "Referer": COURSE,
                         "Origin": "https://example.xiaoe-tech.com", "Cookie": "session=private-cookie"})
        self.assertEqual(result["referer"], COURSE)
        self.assertNotIn("Cookie", json.dumps(self.service.status()))
        self.assertNotIn("private-cookie", json.dumps(self.service.status()))

    def test_delayed_signed_ts_from_other_cdn_is_available_for_playlist_correlation(self):
        clock = Clock()
        observed = "https://segments.example.net/app/video/part-1.ts?sign=private-ts"
        page = Page(clock, [response(PLAYLIST)])
        delivered = False

        def on_wait():
            nonlocal delivered
            if not delivered and clock.value >= 103:
                delivered = True
                for callback in page.listeners["response"]:
                    callback(response(observed))

        page.on_wait = on_wait
        with patch.object(self.service, "_new_page", return_value=page), \
                patch.object(browser.time, "monotonic", clock.monotonic):
            result = self.service._resolve(COURSE, threading.Event())
        self.assertTrue(delivered)
        self.assertEqual(result["segment_candidates"], [observed])
        self.assertNotIn("segment_reference", result)
        self.assertNotIn("private-ts", json.dumps(self.service.status()))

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
            self.assertFalse(self.service.status()["opened"])
            self.assertIsNone(self.service.status()["authenticated"])
            self.service._login.update(state="ready", message="课程窗口已打开")
            self.service._login_hold = True
            first.close()
            self.assertFalse(self.service.status()["opened"])
            self.assertEqual(self.service.status()["state"], "idle")
            self.assertEqual(self.service.status()["login"]["state"], "idle")
            self.assertFalse(self.service.status()["login"]["waiting_for_user"])
            second = self.service._ensure_context()
            self.assertIsNot(second, first)
        self.assertEqual(len(launches), 2)
        self.assertEqual(Path(launches[0][0]), self.service.profile)
        self.assertTrue(launches[0][1]["headless"])
        self.assertFalse(launches[0][1]["accept_downloads"])
        self.assertEqual(stat.S_IMODE(self.service.profile.stat().st_mode), 0o700)

    def test_background_login_background_switch_closes_profile_before_relaunch(self):
        contexts, launches = [], []

        def launch(profile, **options):
            self.assertTrue(all(not context.connected for context in contexts))
            context = Context()
            contexts.append(context)
            launches.append((profile, options['headless']))
            return context

        fake_api = ModuleType('playwright.sync_api')
        fake_api.sync_playwright = lambda: SimpleNamespace(start=lambda: SimpleNamespace(
            chromium=SimpleNamespace(launch_persistent_context=launch), stop=lambda: None))
        with patch.dict('sys.modules', {'playwright.sync_api': fake_api}), patch.object(browser.sys, 'platform', 'darwin'):
            self.service._ensure_context()
            self.service._visible_requested = True
            self.service._ensure_context()
            self.assertTrue(self.service.status()['opened'])
            self.service._visible_requested = False
            self.service._ensure_context()
            self.assertFalse(self.service.status()['opened'])
        self.assertEqual([headless for _, headless in launches], [True, False, True])
        self.assertEqual(len({profile for profile, _ in launches}), 1)


if __name__ == "__main__":
    unittest.main()
