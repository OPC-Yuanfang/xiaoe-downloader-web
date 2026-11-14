"""Run with ``python -m webapp.server``; dependencies are optional for login only."""

from __future__ import annotations

import argparse
import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import webbrowser
from urllib import parse

from .browser import BrowserService
from .audio import AudioExports
from .desktop import open_location
from .manager import TaskManager, safe_error


STATIC = Path(__file__).parent / "static"


def loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def valid_origin(origin):
    try:
        parsed = parse.urlsplit(origin)
        _port = parsed.port
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username and not parsed.password and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment
    except ValueError:
        return False


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, manager, browser, *, token="", allowed_origins=()):
        self.manager = manager
        self.browser = browser
        self.api_token = token
        self.allowed_origins = {origin.rstrip("/") for origin in allowed_origins}
        self.local_only = loopback(address[0])
        super().__init__(address, Handler)
        self.audio = AudioExports(manager.data_dir)

    def server_close(self):
        if hasattr(self, 'audio'):
            self.audio.shutdown()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server_version = "ReplayDesk/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        # Request targets can contain signed playback URLs. Do not log them.
        pass

    def _host_allowed(self):
        raw_host = self.headers.get("Host", "")
        if not raw_host or "\n" in raw_host or "\r" in raw_host:
            return False
        try:
            hostname = parse.urlsplit("http://" + raw_host).hostname
        except ValueError:
            return False
        # A token-protected local service may sit behind a Cloudflare Tunnel,
        # whose Host is a generated public name. Every API request still needs
        # the token; an unprotected local service only accepts loopback Hosts.
        if not self.server.local_only or len(self.server.api_token) >= 16:
            return True
        trusted = {"localhost", "127.0.0.1", "::1"}
        trusted.update(parse.urlsplit(origin).hostname for origin in self.server.allowed_origins)
        return hostname in trusted

    def _origin_allowed(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        if not valid_origin(origin):
            return False
        origin = origin.rstrip("/")
        if origin in self.server.allowed_origins:
            return True
        parsed = parse.urlsplit(origin)
        # Respect the tunneled HTTPS Host when it has been explicitly trusted.
        return parsed.netloc.lower() == self.headers.get("Host", "").lower() and self._host_allowed()

    def _headers(self, code=200, content_type="application/json; charset=utf-8", length=0, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store" if self.path.startswith("/api") else "no-cache")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self' http://127.0.0.1:* http://localhost:* https:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
        origin = self.headers.get("Origin")
        if origin and self._origin_allowed():
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Expose-Headers", "Content-Disposition,Content-Range,Accept-Ranges")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def _json(self, value, code=200):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self._headers(code, length=len(body))
        self.wfile.write(body)

    def _body(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("请求长度无效") from None
        if size < 0 or size > 1024 * 1024:
            raise ValueError("请求内容过大")
        if size and self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise ValueError("请使用 application/json 请求")
        try:
            value = json.loads(self.rfile.read(size)) if size else {}
        except (ValueError, UnicodeError):
            raise ValueError("JSON 请求格式无效") from None
        if not isinstance(value, dict):
            raise ValueError("JSON 请求必须是对象")
        return value

    def _authorized(self):
        if not self._host_allowed() or not self._origin_allowed():
            self.close_connection = True
            self._json({"error": "请求来源未被允许，请在服务端配置 XET_ALLOWED_ORIGINS"}, 403)
            return False
        if self.server.api_token:
            token = self.headers.get("X-API-Token", "")
            if not hmac.compare_digest(token.encode(), self.server.api_token.encode()):
                self.close_connection = True
                self._json({"error": "连接密钥无效或尚未填写，请检查后重新连接"}, 401)
                return False
        return True

    def do_OPTIONS(self):
        if not self._host_allowed() or not self._origin_allowed():
            self._json({"error": "请求来源未被允许"}, 403)
            return
        self._headers(204, length=0, extra={
            "Access-Control-Allow-Methods": "GET,POST,PATCH,DELETE,OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type,X-API-Token",
            "Access-Control-Allow-Private-Network": "true", "Access-Control-Max-Age": "600",
        })

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_POST(self):
        self._dispatch("POST")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        try:
            path = parse.urlsplit(self.path).path
            if path == "/healthz" and method in {"GET", "HEAD"}:
                if method == "HEAD":
                    self._headers(length=len(b'{"ok": true}'))
                else:
                    self._json({"ok": True})
                return
            if not path.startswith("/api/"):
                if method not in {"GET", "HEAD"}:
                    self._json({"error": "接口不存在"}, 404)
                    return
                self._static(path, method)
                return
            if not self._authorized():
                return
            if method == "GET" and path == "/api/state":
                state = self.server.manager.state()
                auth = self.server.browser.status()
                for task in state['tasks']:
                    task.update(self.server.audio.snapshot(task['id']))
                auth["recovery_needed"] = bool(not auth.get("opened") and
                    (auth.get("state") == "error" or (auth.get("login") or {}).get("state") == "error"))
                state.update(auth=auth, capabilities={"ffmpeg": bool(shutil.which("ffmpeg")), "browser": bool(auth.get("available")),
                                                       "folder_picker": sys.platform == "darwin"})
                self._json(state)
            elif method == "GET" and path == "/api/auth/status":
                self._json(self.server.browser.status())
            elif method == "POST" and path == "/api/tasks":
                self._json(self.server.manager.add(self._body()), 201)
            elif method == "PATCH" and path == "/api/settings":
                self._json(self.server.manager.update_settings(self._body()))
            elif method == "POST" and path == "/api/auth/open":
                payload = self._body()
                if payload.get("task_id"):
                    url = self.server.manager.course_source(payload["task_id"])
                else:
                    url = payload.get("url")
                    if not url:
                        raise ValueError("请选择需要登录的课程，或填写课程/分享链接")
                self._json(self.server.browser.open_login(url))
            elif method == "POST" and path == "/api/auth/continue":
                payload = self._body()
                self._json(self.server.manager.continue_login_tasks(payload.get("task_id")))
            elif method == "POST" and path == "/api/folders/pick":
                self._body()
                self._json(self._pick_folder())
            elif method == "POST" and path == "/api/folders/open":
                self._body()
                self._json(open_location(self.server.manager.state()["settings"]["output_dir"]))
            else:
                match = re.fullmatch(r"/api/tasks/([0-9a-f]{16})(?:/(pause|resume|retry|refresh|file|source|reveal|watch|audio|audio-reveal))?", path)
                if not match:
                    self._json({"error": "接口不存在"}, 404)
                    return
                identifier, action = match.groups()
                if action == "file" and method in {"GET", "HEAD"}:
                    self._file(self.server.manager.completed_file(identifier), method)
                elif action == "source" and method == "GET":
                    self._json({"url": self.server.manager.course_source(identifier)})
                elif action == 'audio' and method == 'POST':
                    self._body()
                    self._json(self.server.audio.submit(identifier, self.server.manager.completed_file(identifier)))
                elif action == 'audio-reveal' and method == 'POST':
                    self._body()
                    self.server.manager.completed_file(identifier)
                    self._json(open_location(self.server.audio.completed_file(identifier), reveal=True))
                elif action == "reveal" and method == "POST":
                    self._body()
                    self._json(open_location(self.server.manager.completed_file(identifier), reveal=True))
                elif action == "watch" and method == "POST":
                    self._body()
                    url = self.server.manager.course_source(identifier)
                    if not webbrowser.open(url, new=2):
                        raise ValueError("无法打开默认浏览器，请复制课程链接手动打开")
                    self._json({"opened": True})
                elif not action and method == "DELETE":
                    if self.server.audio.snapshot(identifier)['audio_status'] in {'queued', 'exporting'}:
                        raise ValueError('音频正在导出，请完成后再移除任务')
                    self.server.manager.remove(identifier)
                    self._json({"removed": identifier, "files_kept": True})
                elif action in {"pause", "resume", "retry", "refresh"} and method == "POST":
                    self._json(self.server.manager.action(identifier, action, self._body()))
                else:
                    self._json({"error": "接口不存在"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except KeyError:
            self._json({"error": "任务不存在"}, 404)
        except FileNotFoundError:
            self._json({"error": "文件不存在或已移动"}, 404)
        except (ValueError, RuntimeError) as exc:
            self._json({"error": safe_error(exc)}, 400)
        except Exception as exc:
            self._json({"error": safe_error(exc)}, 500)

    def _static(self, requested, method):
        if not self._host_allowed():
            self._json({"error": "主机名未被允许"}, 403)
            return
        relative = parse.unquote(requested).lstrip("/") or "index.html"
        path = (STATIC / relative).resolve()
        if not path.is_relative_to(STATIC.resolve()) or not path.is_file():
            self._json({"error": "页面不存在"}, 404)
            return
        content = path.read_bytes()
        content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript"}:
            content_type += "; charset=utf-8"
        self._headers(content_type=content_type, length=len(content))
        if method != "HEAD":
            self.wfile.write(content)

    def _file(self, path, method):
        size = path.stat().st_size
        start, end, code = 0, size - 1, 200
        extra = {"Accept-Ranges": "bytes", "Content-Disposition": f"attachment; filename=\"replay.mp4\"; filename*=UTF-8''{parse.quote(path.name)}"}
        requested = self.headers.get("Range")
        if requested:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested)
            try:
                if not match or (not match[1] and not match[2]):
                    raise ValueError()
                if match[1]:
                    start = int(match[1])
                    end = min(int(match[2]), size - 1) if match[2] else size - 1
                else:
                    count = int(match[2])
                    if count <= 0:
                        raise ValueError()
                    start = max(0, size - count)
                if not 0 <= start <= end < size:
                    raise ValueError()
            except ValueError:
                self._headers(416, length=0, extra={"Content-Range": f"bytes */{size}"})
                return
            code = 206
            extra["Content-Range"] = f"bytes {start}-{end}/{size}"
        self._headers(code, "video/mp4", end - start + 1, extra)
        if method == "HEAD":
            return
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = handle.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _pick_folder(self):
        if sys.platform != "darwin":
            return {"supported": False, "cancelled": False, "path": "", "message": "请在存储目录输入框中填写服务运行机器上的绝对路径"}
        try:
            result = subprocess.run(["osascript", "-e", 'POSIX path of (choose folder with prompt "选择课程下载的存储目录")'],
                                    capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            return {"supported": False, "cancelled": False, "path": "", "message": "目录选择器不可用，请手动填写绝对路径"}
        if result.returncode:
            return {"supported": True, "cancelled": True, "path": ""}
        return {"supported": True, "cancelled": False, "path": result.stdout.strip()}


def main(argv=None):
    parser = argparse.ArgumentParser(description="课程回放 Web 下载服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data-dir", type=Path, default=Path(".webapp-data"))
    parser.add_argument("--output-dir", type=Path, default=Path("课程下载/Web"))
    parser.add_argument("--allow-origin", action="append", default=[])
    args = parser.parse_args(argv)
    token = os.environ.get("XET_API_TOKEN", "")
    origins = args.allow_origin + [part.strip() for part in os.environ.get("XET_ALLOWED_ORIGINS", "").split(",") if part.strip()]
    if any(not valid_origin(origin) for origin in origins):
        parser.error("允许来源必须是完整的 http(s)://域名[:端口]，不支持通配符或路径")
    if not loopback(args.host) and len(token) < 16:
        parser.error("对外监听时必须设置至少 16 位的 XET_API_TOKEN 环境变量")
    browser = BrowserService(args.data_dir)
    manager = TaskManager(args.data_dir, args.output_dir, browser)
    server = None
    try:
        server = AppServer((args.host, args.port), manager, browser, token=token, allowed_origins=origins)
        print(f"课程下载台已启动：http://{args.host}:{server.server_port}", flush=True)
        print("关闭服务会保存任务和分片；重启后点击继续即可恢复。", flush=True)
        server.serve_forever(poll_interval=.3)
    except KeyboardInterrupt:
        pass
    finally:
        manager.shutdown()
        browser.shutdown()
        if server is not None:
            server.server_close()


if __name__ == "__main__":
    main()
