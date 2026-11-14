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
import webbrowser


COURSE_DOMAINS = ("xiaoe-tech.com", "xiaoeknow.com", "xiaoe-cloud.com", "xiaoetong.com")


def validate_course_url(url: str) -> str:
    if (not isinstance(url, str) or len(url) > 16384
            or any(ord(character) < 32 or ord(character) == 127 for character in url)):
        raise ValueError("请输入有效的课程链接")
    parsed = urlsplit(url.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if (parsed.scheme != "https" or parsed.username or parsed.password
            or parsed.port not in (None, 443)
            or not any(host == domain or host.endswith("." + domain) for domain in COURSE_DOMAINS)):
        raise ValueError("登录和自动解析需要 HTTPS 小鹅通官方课程链接；其他域名请手动导入播放链接")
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
        self._jobs: queue.Queue = queue.Queue()
        self._thread = None
        self._closing = threading.Event()
        self._context = None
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
                    "authenticated": None, "current_url": self._current_url}

    def _submit(self, action, *args):
        if self._closing.is_set():
            raise RuntimeError("浏览器服务正在关闭")
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="official-login", daemon=True)
                self._thread.start()
        future = concurrent.futures.Future()
        self._jobs.put((action, args, future))
        return future

    def open_login(self, url: str) -> dict:
        url = validate_course_url(url)
        if not self._installed():
            # This fallback helps a manual login without claiming its cookies
            # can be read by this service.
            webbrowser.open(url, new=2)
            self._set("unavailable", "已请求系统浏览器打开课程。自动捕获需安装浏览器支持；也可登录并播放后，手动导入 m3u8 / MP4 播放链接。", url)
            return self.status()
        self._set("opening", "正在打开独立的课程登录窗口…", url)
        self._submit(self._open, url)
        return self.status()

    def resolve(self, url: str, stop_event: threading.Event) -> dict:
        url = validate_course_url(url)
        if not self._installed():
            raise RuntimeError("自动解析需要浏览器支持：安装 requirements-browser.txt 并运行 playwright install chromium；或手动导入授权播放链接")
        future = self._submit(self._resolve, url, stop_event)
        while True:
            if stop_event.is_set() or self._closing.is_set():
                future.cancel()
                raise RuntimeError("任务已暂停")
            try:
                return future.result(timeout=0.25)
            except concurrent.futures.TimeoutError:
                continue

    def _ensure_context(self):
        if self._context is not None:
            try:
                browser = self._context.browser
                if browser is not None and not browser.is_connected():
                    raise RuntimeError("课程浏览器已关闭")
                self._context.pages
                return self._context
            except Exception:
                self._context = None
                self._opened = False
        if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise RuntimeError("此环境没有桌面显示。请在本机运行以完成微信/手动登录，容器中可导入授权播放链接")
        from playwright.sync_api import sync_playwright
        if self._playwright is None:
            self._playwright = sync_playwright().start()
        self.profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.profile.chmod(0o700)
        options = {"headless": False, "viewport": {"width": 1200, "height": 820},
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
                if not self._closing.is_set():
                    self._set("idle", "课程浏览器已关闭，可重新打开登录窗口。")

        context.on("close", context_closed)
        self._opened = True
        return self._context

    def _new_page(self):
        context = self._ensure_context()
        self._pages = [page for page in self._pages if not page.is_closed()]
        while len(self._pages) >= 6:
            self._pages.pop(0).close()
        page = context.new_page()
        page.set_default_timeout(1500)
        self._pages.append(page)
        return page

    def _open(self, url):
        page = self._new_page()
        # A navigation timeout can simply mean the course keeps analytics or
        # media connections open. The visible window remains usable.
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception:
            if page.is_closed():
                raise RuntimeError("课程窗口已关闭，请重新打开") from None
        page.bring_to_front()
        self._set("ready", "课程窗口已打开。请完成微信扫码或手动登录，并播放课程；此状态不代表登录已验证。", url)

    def _resolve(self, url, stop_event):
        if stop_event.is_set():
            raise RuntimeError("任务已暂停")
        self._set("resolving", "正在课程官方窗口中查找授权播放链接；需要时请登录并点击播放。", url)
        page = self._new_page()
        playlists, videos, segments = [], [], []

        def response_seen(response):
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
                elif path.endswith(".ts"):
                    if target not in segments:
                        segments.append(target)
                elif path.endswith(".mp4") and response.request.resource_type == "media":
                    if target not in videos:
                        videos.append(target)
            except Exception:
                pass

        page.on("response", response_seen)
        try:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except Exception:
                if page.is_closed():
                    raise RuntimeError("课程窗口已关闭") from None
            page.bring_to_front()
            # Only operate playback controls. Login, consent and payment are
            # always completed by the user in the official page.
            for selector in (".vjs-big-play-button", ".prism-big-play-btn", ".xgplayer-start", "video"):
                if stop_event.is_set():
                    raise RuntimeError("任务已暂停")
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
                if stop_event.is_set() or self._closing.is_set():
                    raise RuntimeError("任务已暂停")
                if page.is_closed():
                    raise RuntimeError("课程窗口已关闭，请打开登录窗口后重试")
                if playlists or videos:
                    first_media_at = first_media_at or time.monotonic()
                    if time.monotonic() - first_media_at >= 1.5:
                        title = page.title().strip() or "课程回放"
                        selected = (playlists or videos)[-1]
                        result = {"media_url": selected, "referer": url, "title": title[:180]}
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
                        return result
                page.wait_for_timeout(200)
            raise RuntimeError("未捕获播放链接。请在课程窗口完成登录并点击播放后重试，或手动导入授权的 m3u8 / MP4 链接")
        finally:
            page.remove_listener("response", response_seen)
            if self._state == "resolving":
                self._set("ready", "课程窗口仍可操作；请完成登录和播放后继续任务。", url)

    def _run(self):
        try:
            while not self._closing.is_set():
                try:
                    action, args, future = self._jobs.get(timeout=0.05)
                except queue.Empty:
                    if self._context is not None:
                        try:
                            pages = self._context.pages
                            if pages:
                                pages[0].wait_for_timeout(50)
                        except Exception:
                            self._context = None
                            self._opened = False
                            self._set("idle", "课程浏览器已关闭，可重新打开登录窗口。")
                    continue
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    future.set_result(action(*args))
                except Exception as exc:
                    message = str(exc) if isinstance(exc, (RuntimeError, ValueError)) else "浏览器操作失败，请重新打开课程登录窗口"
                    self._set("error", message)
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
