"""Optional, user-operated official login and authorized player URL discovery.

Playwright lives on one dedicated thread. The browser profile never leaves the
local download service, and an open browser is never treated as proof of login.
"""

from __future__ import annotations

import concurrent.futures
import importlib.util
import os
from pathlib import Path
import queue
import sys
import threading
import time
from urllib.parse import urlsplit, urlunsplit
import uuid
import webbrowser

from .metadata import live_metadata

COURSE_DOMAINS = ("xiaoe-tech.com", "xiaoeknow.com", "xiaoe-cloud.com", "xiaoetong.com", "xetslk.com")


class _LoginRequested(RuntimeError):
    """A user login request takes precedence over waiting for course playback."""


def validate_course_url(url: str) -> str:
    if (not isinstance(url, str) or len(url) > 16384
            or any(ord(character) < 32 or ord(character) == 127 for character in url)):
        raise ValueError("请输入有效的课程链接")
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError:
        raise ValueError("请输入有效的课程链接") from None
    host = (parsed.hostname or "").lower().rstrip(".")
    if (parsed.scheme != "https" or parsed.username or parsed.password
            or port not in (None, 443)
            or not any(host == domain or host.endswith("." + domain) for domain in COURSE_DOMAINS)):
        raise ValueError("请输入 HTTPS 小鹅通课程或分享链接（支持 xetslk.com 短链接）；其他域名请手动导入播放链接")
    return url.strip()


def public_url(url: str) -> str:
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


class BrowserService:
    def __init__(self, data_dir: str | Path):
        self.profile = Path(data_dir).resolve() / "browser-profile"
        self._lock = threading.RLock()
        self._state = "idle" if self._installed() else "unavailable"
        self._message = ("打开课程官方页面后，请自行完成微信扫码或手动登录。"
                         if self._installed() else
                         "未安装浏览器支持。可安装 requirements-browser.txt，或直接导入已授权的 m3u8 / MP4 播放链接。")
        self._opened = False
        self._current_url = ""
        self._jobs: queue.PriorityQueue = queue.PriorityQueue()
        self._job_sequence = 0
        self._login_requested = threading.Event()
        self._login_future = None
        self._login_source = ""
        self._login_page = None
        self._login_page_source = ""
        self._login_hold = False
        self._login = {"id": "", "state": "idle", "message": "", "url": "", "current_url": "", "title": ""}
        self._thread = None
        self._closing = threading.Event()
        self._context = None
        self._context_visible = None
        self._visible_requested = False
        self._playwright = None
        self._pages = []

    @staticmethod
    def _installed() -> bool:
        return importlib.util.find_spec("playwright") is not None

    def _set(self, state, message, url=None):
        with self._lock:
            self._state, self._message = state, message
            if url is not None:
                self._current_url = public_url(url)

    def status(self) -> dict:
        with self._lock:
            return {"state": self._state, "message": self._message,
                    "available": self._installed(), "opened": self._opened,
                    "authenticated": None, "current_url": self._current_url,
                    "login": {**self._login, "waiting_for_user": self._login_hold}}

    def _submit(self, action, *args, priority=1):
        if self._closing.is_set():
            raise RuntimeError("浏览器服务正在关闭")
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="official-login", daemon=True)
                self._thread.start()
            self._job_sequence += 1
            sequence = self._job_sequence
        future = concurrent.futures.Future()
        self._jobs.put((priority, sequence, action, args, future))
        return future

    def open_login(self, url: str) -> dict:
        url = validate_course_url(url)
        with self._lock:
            if self._login_source == url and self._login_future is not None and not self._login_future.done():
                return self.status()
            operation = uuid.uuid4().hex
            self._login_source = url
            self._login_hold = True
            self._login = {"id": operation, "state": "opening", "message": "正在打开课程登录窗口…",
                           "url": public_url(url), "current_url": "", "title": ""}
        if not self._installed():
            # This fallback helps a manual login without claiming its cookies
            # can be read by this service.
            try:
                opened = webbrowser.open(url, new=2)
            except Exception:
                opened = False
            message = ("已请求系统浏览器打开课程。自动捕获需安装浏览器支持；也可登录并播放后，手动导入 m3u8 / MP4 播放链接。"
                       if opened else "未能唤起系统浏览器。请手动打开课程链接，或安装浏览器支持后重试。")
            self._set_login(operation, "unavailable" if opened else "error", message, url)
            return self.status()
        self._set("opening", "正在打开独立的课程登录窗口…", url)
        # Resolving a course can wait 90 seconds for the user to press Play.
        # Never put an explicit login click behind that wait or queued courses.
        self._login_requested.set()
        with self._lock:
            self._login_future = self._submit(self._open, url, operation, priority=0)
        return self.status()

    def _set_login(self, operation, state, message, url):
        with self._lock:
            if self._login["id"] != operation:
                return
            self._login.update(state=state, message=message, url=public_url(url))
            self._set(state, message, url)

    def continue_after_login(self):
        """Release the visible login window only after an explicit user action."""
        with self._lock:
            self._login_hold = False
        return self.status()

    def _check_resolution(self, stop_event, generation=None):
        if stop_event.is_set() or self._closing.is_set():
            raise RuntimeError("任务已暂停")
        with self._lock:
            waiting = self._login_hold or (generation is not None and generation != self._login["id"])
        if self._login_requested.is_set() or waiting:
            raise _LoginRequested("请先在课程窗口完成登录并播放；回到工作台点击此任务的“登录后继续”或“重试”即可继续下载")

    def _browser_closed(self):
        message = "课程浏览器已关闭，可重新打开登录窗口。"
        with self._lock:
            self._opened = False
            self._login_hold = False
            self._login_page = None
            self._login_page_source = ""
            self._login.update(state="idle", message=message)
        self._set("idle", message)

    def resolve(self, url: str, stop_event: threading.Event) -> dict:
        url = validate_course_url(url)
        if not self._installed():
            raise RuntimeError("自动解析需要浏览器支持：安装 requirements-browser.txt 并运行 playwright install chromium；或手动导入授权播放链接")
        with self._lock:
            generation = self._login["id"]
        self._check_resolution(stop_event, generation)
        future = self._submit(self._resolve, url, stop_event, generation)
        while True:
            if stop_event.is_set() or self._closing.is_set():
                future.cancel()
                raise RuntimeError("任务已暂停")
            try:
                return future.result(timeout=0.25)
            except concurrent.futures.TimeoutError:
                continue

    def metadata(self, url: str, stop_event: threading.Event) -> dict:
        """Read dates in the background without playing or downloading a video."""
        url = validate_course_url(url)
        if not self._installed():
            return {}
        with self._lock:
            generation = self._login["id"]
        self._check_resolution(stop_event, generation)
        future = self._submit(self._metadata, url, stop_event, generation, priority=2)
        while True:
            if stop_event.is_set() or self._closing.is_set():
                future.cancel()
                return {}
            try:
                return future.result(timeout=.25)
            except concurrent.futures.TimeoutError:
                continue

    @staticmethod
    def _response_metadata(response):
        # Other course APIs contain purchase, token and comment timestamps.
        # Only the live room base-info response describes this broadcast.
        try:
            validate_course_url(response.url)
            if response.status == 200 and urlsplit(response.url).path.rstrip("/").endswith("/v3/base_info"):
                return live_metadata(response.json())
        except Exception:
            pass
        return {}

    def _metadata(self, url, stop_event, generation):
        self._check_resolution(stop_event, generation)
        self._visible_requested = False
        page = self._new_page()
        result = {}

        def seen(response):
            result.update(self._response_metadata(response))

        page.on("response", seen)
        try:
            try:
                page.goto(url, wait_until="commit", timeout=8000)
            except Exception:
                if page.is_closed():
                    return {}
            deadline = time.monotonic() + 8
            while not result and time.monotonic() < deadline and not page.is_closed():
                self._check_resolution(stop_event, generation)
                page.wait_for_timeout(200)
            return result
        finally:
            page.remove_listener("response", seen)
            try:
                page.close()
            except Exception:
                pass

    def _ensure_context(self):
        if self._context is not None:
            if self._context_alive(self._context):
                if self._context_visible is None or self._context_visible == self._visible_requested:
                    return self._context
                # The profile is exclusive: close and flush it before changing
                # between background parsing and an explicit login window.
                previous, self._context = self._context, None
                self._pages = []
                self._login_page = None
                self._login_page_source = ""
                previous.close()
                self._opened = False
            else:
                self._context = None
                self._browser_closed()
        if self._visible_requested and sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise RuntimeError("此环境没有桌面显示。请在本机运行以完成微信/手动登录，容器中可导入授权播放链接")
        from playwright.sync_api import sync_playwright
        if self._playwright is None:
            self._playwright = sync_playwright().start()
        self.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.profile.chmod(0o700)
        options = {"headless": not self._visible_requested, "viewport": {"width": 1200, "height": 820}, "timeout": 15000,
                   "accept_downloads": False}
        # Prefer an existing Chrome installation; do not modify the user's
        # normal Chrome profile. Bundled Chromium is the portable fallback.
        chrome = (Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome").exists()
                  or os.path.exists("/usr/bin/google-chrome"))
        try:
            self._context = self._playwright.chromium.launch_persistent_context(
                str(self.profile), **options, **({"channel": "chrome"} if chrome else {}))
        except Exception:
            try:
                self._context = self._playwright.chromium.launch_persistent_context(str(self.profile), **options)
            except Exception:
                raise RuntimeError("无法启动登录浏览器。请运行 python -m playwright install chromium；若无桌面环境请手动导入播放链接") from None
        context = self._context

        def context_closed(*_):
            # Persistent contexts can report an empty pages list after they
            # close. Do not mistake that for a usable logged-in browser.
            if self._context is context:
                self._context = None
                self._opened = False
                self._pages = []
                self._login_page = None
                if not self._closing.is_set():
                    self._browser_closed()

        context.on("close", context_closed)
        self._context_visible = self._visible_requested
        self._opened = self._visible_requested
        return self._context

    @staticmethod
    def _context_alive(context):
        if context is None:
            return False
        try:
            browser = context.browser
            return browser is None or browser.is_connected()
        except Exception:
            # A transient page/event race is not evidence that the persistent
            # context disconnected. Its close event remains authoritative.
            return True

    def _pump_context(self):
        context = self._context
        if context is None:
            return
        if not self._context_alive(context):
            self._context = None
            self._browser_closed()
            return
        try:
            pages = context.pages
        except Exception:
            return
        for page in pages:
            try:
                if page.is_closed():
                    continue
                page.wait_for_timeout(50)
                return
            except Exception:
                # Closing a single tab can interrupt this wait even though the
                # profile and other course tabs remain open. Retain ownership
                # of that context instead of launching a second locked profile.
                if self._context is not context:
                    return
                if not self._context_alive(context):
                    self._context = None
                    self._browser_closed()
                    return
        if not pages:
            try:
                # Pump close/page events even if the browser has no tabs yet.
                context.wait_for_event("page", timeout=50)
            except Exception:
                if self._context is context and not self._context_alive(context):
                    self._context = None
                    self._browser_closed()

    def _new_page(self):
        context = self._ensure_context()
        self._pages = [page for page in self._pages if not page.is_closed()]
        while len(self._pages) >= 6:
            oldest = next((page for page in self._pages if page is not self._login_page), self._pages[0])
            self._pages.remove(oldest)
            oldest.close()
        page = context.new_page()
        page.set_default_timeout(1500)
        self._pages.append(page)
        return page

    def _refresh_login_page(self, page, *, mark_ready=False):
        """Publish the visible login page's navigation outcome, never its tokens."""
        if page is not self._login_page or page.is_closed():
            return
        current = getattr(page, "url", "")
        parsed = urlsplit(current)
        with self._lock:
            operation, requested = self._login["id"], self._login_source
        if parsed.scheme in {"chrome-error", "edge-error"} or current in {"", "about:blank"}:
            if mark_ready or parsed.scheme in {"chrome-error", "edge-error"}:
                with self._lock:
                    self._login.update(current_url=public_url(current), title="")
                self._set_login(operation, "error", "课程页面未能加载，请检查网络后重试，或使用备用入口打开课程。", requested)
            return
        if parsed.scheme not in {"https", "http"}:
            return
        try:
            title = page.title()
        except Exception:
            title = ""
        title = "".join(character for character in title if ord(character) >= 32 and ord(character) != 127)[:180]
        with self._lock:
            if page is not self._login_page or self._login["id"] != operation:
                return
            self._login.update(current_url=public_url(current), title=title)
            self._current_url = public_url(current)
            if mark_ready:
                message = "课程窗口已打开。请在 Chrome 中完成微信扫码或手动登录；随后回到工作台继续下载。"
                self._login.update(state="ready", message=message)
                self._state, self._message = "ready", message

    def _watch_login_page(self, page):
        def navigated(frame):
            if frame == page.main_frame:
                self._refresh_login_page(page, mark_ready=self._login["state"] != "opening")

        def loaded():
            self._refresh_login_page(page, mark_ready=self._login["state"] != "opening")

        def failed(request):
            try:
                main_document = request.is_navigation_request() and request.frame == page.main_frame
            except Exception:
                return
            if main_document and page is self._login_page:
                with self._lock:
                    operation, source = self._login["id"], self._login_source
                self._set_login(operation, "error", "课程网页连接失败，请检查网络后重试，或使用备用入口打开课程。", source)

        page.on("framenavigated", navigated)
        page.on("domcontentloaded", loaded)
        page.on("requestfailed", failed)

    def _open(self, url, operation):
        self._login_requested.clear()
        self._visible_requested = True
        try:
            reuse = self._login_page is not None and not self._login_page.is_closed()
            page = self._login_page if reuse else self._new_page()
            self._login_page = page
            if not reuse:
                self._watch_login_page(page)
            page.bring_to_front()
            if not reuse or self._login_page_source != url:
                self._login_page_source = ""
                # Commit is enough to expose the official page. Waiting for
                # analytics/media DOM readiness made login appear unresponsive.
                page.goto(url, wait_until="commit", timeout=8000)
                self._login_page_source = url
            self._refresh_login_page(page, mark_ready=True)
        except Exception as exc:
            message = (str(exc) if isinstance(exc, RuntimeError) else
                       "课程窗口未能打开，请检查网络后重试；也可以使用备用入口在浏览器打开课程。")
            self._set_login(operation, "error", message, url)
            raise RuntimeError(message) from None

    def _resolve(self, url, stop_event, generation=None):
        if generation is None:
            with self._lock:
                generation = self._login["id"]
        self._check_resolution(stop_event, generation)
        self._visible_requested = False
        self._set("resolving", "正在课程官方窗口中查找授权播放链接；需要时请登录并点击播放。", url)
        page = self._new_page()
        playlists, videos, segments = [], [], []
        media_headers = {}
        metadata = {}

        def authorized_headers(response):
            try:
                headers = response.request.all_headers()
            except Exception:
                return {}
            result = {}
            for wire_name, name in (("user-agent", "User-Agent"), ("referer", "Referer"),
                                    ("origin", "Origin"), ("cookie", "Cookie")):
                value = headers.get(wire_name, headers.get(name, ""))
                if isinstance(value, str) and value and "\r" not in value and "\n" not in value:
                    result[name] = value
            return result

        def response_seen(response):
            metadata.update(self._response_metadata(response))
            try:
                if response.status not in (200, 206):
                    return
                target = response.url
                parsed = urlsplit(target)
                if parsed.scheme != "https":
                    return
                path = parsed.path.lower()
                content_type = response.headers.get("content-type", "").lower()
                if ".m3u8" in path or "mpegurl" in content_type:
                    if target not in playlists:
                        playlists.append(target)
                    media_headers[target] = authorized_headers(response)
                elif path.endswith(".ts"):
                    if target not in segments:
                        segments.append(target)
                elif path.endswith(".mp4") and response.request.resource_type == "media":
                    if target not in videos:
                        videos.append(target)
                    media_headers[target] = authorized_headers(response)
            except Exception:
                pass

        page.on("response", response_seen)
        resolved = False
        try:
            try:
                page.goto(url, wait_until="commit", timeout=8000)
            except Exception:
                if page.is_closed():
                    raise RuntimeError("课程窗口已关闭") from None
            # Only operate playback controls. Login, consent and payment are
            # always completed by the user in the official page.
            for selector in (".vjs-big-play-button", ".prism-big-play-btn", ".xgplayer-start", "video"):
                self._check_resolution(stop_event, generation)
                try:
                    control = page.locator(selector).first
                    if control.is_visible():
                        control.click(timeout=1500)
                        break
                except Exception:
                    continue
            deadline = time.monotonic() + 90
            first_media_at = None
            while time.monotonic() < deadline:
                self._check_resolution(stop_event, generation)
                if page.is_closed():
                    raise RuntimeError("课程窗口已关闭，请打开登录窗口后重试")
                if playlists or videos:
                    first_media_at = first_media_at or time.monotonic()
                    # Some authorized players fetch the signed playlist from
                    # confusion_index/ and TS from another directory/CDN. Give
                    # playback a short grace period to reveal its real signed
                    # segment requests before resolving the course.
                    grace = 1.5 if not playlists or segments else 8
                    if time.monotonic() - first_media_at >= grace:
                        title = page.title().strip() or "课程回放"
                        selected = (playlists or videos)[-1]
                        # Short sharing links redirect to the app's actual
                        # course host. Its hostname is also needed to decode
                        # the published player's playlist text wrapper.
                        final_url = getattr(page, "url", url)
                        try:
                            final_url = validate_course_url(final_url)
                        except ValueError:
                            raise RuntimeError("分享链接跳转到了未支持的页面，请复制浏览器中的小鹅通课程地址后重试") from None
                        result = {"media_url": selected, "referer": final_url, "title": title[:180], **metadata}
                        if media_headers.get(selected):
                            result["headers"] = media_headers[selected]
                        if playlists and segments:
                            # These remain private session material. The
                            # downloader must correlate them with its parsed
                            # playlist before choosing a URL/query template.
                            result["segment_candidates"] = segments[-32:]
                        # A page may play previews, ads or multiple renditions.
                        # Never rewrite a playlist using a different stream's
                        # most recently observed TS URL.
                        selected_url = urlsplit(selected)
                        selected_dir = selected_url.path.rsplit("/", 1)[0]
                        matching_segments = [segment for segment in segments
                                             if urlsplit(segment).netloc == selected_url.netloc
                                             and urlsplit(segment).path.rsplit("/", 1)[0] == selected_dir]
                        if playlists and matching_segments:
                            result["segment_reference"] = matching_segments[-1]
                        self._set("ready", "已从课程官方播放器获取播放链接。登录状态仅保存在本机独立浏览器中。", url)
                        resolved = True
                        return result
                page.wait_for_timeout(200)
            raise RuntimeError("未捕获播放链接。请在课程窗口完成登录并点击播放后重试，或手动导入授权的 m3u8 / MP4 链接")
        finally:
            page.remove_listener("response", response_seen)
            if resolved and page is not self._login_page:
                try:
                    page.close()
                except Exception:
                    pass
            if self._state == "resolving":
                self._set("ready", "课程窗口仍可操作；请完成登录和播放后继续任务。", url)

    def _run(self):
        try:
            while not self._closing.is_set():
                try:
                    _priority, _sequence, action, args, future = self._jobs.get(timeout=0.05)
                except queue.Empty:
                    self._pump_context()
                    continue
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    future.set_result(action(*args))
                except Exception as exc:
                    message = str(exc) if isinstance(exc, (RuntimeError, ValueError)) else "浏览器操作失败，请重新打开课程登录窗口"
                    if not isinstance(exc, _LoginRequested) and action != self._open:
                        if not self._context_alive(self._context):
                            with self._lock:
                                operation, source = self._login["id"], self._login_source
                            self._set_login(operation, "error", message, source)
                        elif self._state == "resolving":
                            self._set("ready", "课程浏览器仍可使用，请完成登录或播放后继续任务。")
                    future.set_exception(RuntimeError(message))
        finally:
            if self._context is not None:
                try:
                    self._context.close()
                except Exception:
                    pass
            if self._playwright is not None:
                try:
                    self._playwright.stop()
                except Exception:
                    pass

    def shutdown(self):
        self._closing.set()
        if self._thread:
            self._thread.join(timeout=3)
