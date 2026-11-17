"""Durable single-user queue. A stopped process never loses completed fragments."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
from urllib import parse
import uuid

from .downloader import DownloadError, DownloadPaused, Downloader, NeedsAuth, public_url, safe_name, stable_url
from .browser import validate_course_url
from .metadata import normalize_datetime


ACTIVE = {"resolving", "downloading", "merging"}


def now():
    return datetime.now(timezone.utc).isoformat()


def safe_error(exc):
    if isinstance(exc, (DownloadError, NeedsAuth, ValueError, RuntimeError)):
        value = str(exc)
        value = re.sub(r"https?://[^\s\"'<>]+", "[媒体地址]", value)
        value = re.sub(r"(?i)(cookie|authorization|token)\s*[:=]\s*\S+", "登录信息已隐藏", value)
        return value[:600] or "任务失败，请重试"
    return f"任务失败（{type(exc).__name__}），已保留断点，请检查网络或更新播放链接后重试"


def normalize_source(url):
    parsed = parse.urlsplit(url)
    if parsed.path.lower().endswith((".mp4", ".m3u8")):
        return stable_url(url)
    return parse.urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, parsed.query, ""))


def display_url(value):
    try:
        return stable_url(value) if isinstance(value, str) else ""
    except ValueError:
        return "链接格式无效"


class TaskManager:
    def __init__(self, data_dir: Path, output_dir: Path, browser, *, downloader_factory=Downloader, start=True):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.data_dir, 0o700)
        self.browser = browser
        self.downloader_factory = downloader_factory
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.closing = False
        self.running = {}
        self.last_saved = {}
        database = self.data_dir / "tasks.sqlite3"
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db_closed = False
        os.chmod(database, 0o600)
        self.db.execute("CREATE TABLE IF NOT EXISTS state (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
        self.db.commit()
        stored = self.db.execute("SELECT payload FROM settings WHERE id=1").fetchone()
        self.settings = json.loads(stored[0]) if stored else {
            "output_dir": str(Path(output_dir).expanduser().resolve()), "parallel_downloads": 2, "segment_workers": 4,
        }
        self._validate_directory(self.settings["output_dir"])
        self.tasks = {key: json.loads(payload) for key, payload in self.db.execute("SELECT id,payload FROM state")}
        for task in self.tasks.values():
            if task["status"] in ACTIVE or task["status"] == "queued":
                final = Path(task["work_dir"]) / f"{safe_name(task['title'])}.mp4" if task.get("work_dir") else None
                if final and final.is_file() and final.stat().st_size:
                    task.update(status="completed", progress=100, speed=0, error="", output_path=str(final))
                else:
                    task.update(status="paused", speed=0, error="服务已重启；点击继续可从已有断点恢复")
                self._save(task)
        self._save_settings()
        self.scheduler = threading.Thread(target=self._schedule, name="download-queue", daemon=True)
        self.metadata_stop = threading.Event()
        self.metadata_worker = threading.Thread(target=self._backfill_metadata, name="course-dates", daemon=True)
        if start:
            self.scheduler.start()
            self.metadata_worker.start()

    @staticmethod
    def _validate_directory(value):
        if not isinstance(value, str) or not value.strip() or len(value) > 4000:
            raise ValueError("请输入有效的本地存储目录")
        directory = Path(value).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True)
        try:
            with tempfile.TemporaryFile(dir=directory):
                pass
        except OSError:
            raise ValueError("该目录不可写，请选择具有写入权限的目录") from None
        return str(directory)

    def _save(self, task):
        self.db.execute("INSERT OR REPLACE INTO state(id,payload) VALUES (?,?)", (task["id"], json.dumps(task, ensure_ascii=False)))
        self.db.commit()

    def _save_settings(self):
        self.db.execute("INSERT OR REPLACE INTO settings(id,payload) VALUES (1,?)", (json.dumps(self.settings, ensure_ascii=False),))
        self.db.commit()

    def public_task(self, task):
        hidden = {"media_url", "segment_reference", "segment_candidates", "headers", "work_dir", "source_key", "referer"}
        result = {key: value for key, value in task.items() if key not in hidden}
        result["url"] = display_url(task["url"])
        result["live_started_at"] = task.get("live_started_at", "")
        result["can_refresh"] = task["status"] in {"paused", "error", "needs_auth"}
        is_media = parse.urlsplit(task["url"]).path.lower().endswith((".m3u8", ".mp4"))
        try:
            validate_course_url(task["url"])
            result["can_login"] = not is_media
        except ValueError:
            result["can_login"] = False
        result["error_code"] = ""
        if task["status"] in {"error", "needs_auth"}:
            message = task.get("error", "")
            if not is_media and not result["can_login"]:
                result["error_code"] = "unsupported_url"
            elif any(fragment in message for fragment in ("无法启动登录浏览器", "浏览器连接", "资料目录被占用")):
                result["error_code"] = "browser_connection"
            elif any(fragment in message for fragment in ("浏览器支持", "没有桌面显示", "playwright install", "requirements-browser")):
                result["error_code"] = "browser_unavailable"
            elif task["status"] == "needs_auth":
                result["error_code"] = ('media_authorization' if task.get('media_url') and
                    '播放请求授权未通过' in message else 'login_required')
                # Older versions rejected official short links before opening
                # the browser. Present the actionable state after upgrading.
                if result["can_login"] and "官方课程链接；其他域名" in message:
                    result["error"] = "分享链接已支持，请打开课程页面登录后继续解析。"
            else:
                result["error_code"] = "download_error"
        return result

    def course_source(self, identifier):
        """Reveal a course link only on demand, behind the normal API gate.

        State snapshots keep URL queries redacted. A login request must still
        use the exact course URL, since queries can identify the lesson.
        """
        if not isinstance(identifier, str):
            raise ValueError("课程任务编号无效")
        with self.lock:
            task = self.tasks.get(identifier)
            if task is None:
                raise KeyError("任务不存在")
            url = task["url"]
            if parse.urlsplit(url).path.lower().endswith((".m3u8", ".mp4")):
                raise ValueError("此任务是媒体直链，请更新播放地址；登录请填写课程页面链接")
            return validate_course_url(url)

    def state(self):
        with self.lock:
            return {"settings": dict(self.settings), "tasks": [self.public_task(task) for task in sorted(
                self.tasks.values(), key=lambda item: (
                    bool(item.get("live_started_at")), item.get("live_started_at", ""), item["created_at"]), reverse=True)]}

    def _backfill_metadata(self):
        read = getattr(self.browser, "metadata", None)
        if not callable(read):
            return
        with self.lock:
            pending = [(task["id"], task["url"]) for task in self.tasks.values() if not task.get("live_started_at")]
        for identifier, url in pending:
            if self.metadata_stop.is_set():
                break
            try:
                validate_course_url(url)
                if parse.urlsplit(url).path.lower().endswith((".mp4", ".m3u8")):
                    continue
                metadata = read(url, self.metadata_stop)
                started = normalize_datetime(metadata.get("live_started_at"))
                if started:
                    with self.lock:
                        task = self.tasks.get(identifier)
                        if task is not None and not self.closing:
                            task["live_started_at"] = started
                            self._save(task)
            except Exception:
                # Date lookup never changes download progress or asks for login.
                continue

    def _continue_after_login(self):
        release = getattr(self.browser, "continue_after_login", None)
        if callable(release):
            release()

    def continue_login_tasks(self, identifier=None):
        """Use one shop's browser session for its pending courses together."""
        with self.changed:
            if identifier:
                source = self.course_source(identifier)
            else:
                auth = self.browser.status()
                source = (auth.get("login") or {}).get("url") or auth.get("current_url") or ""
            host = (parse.urlsplit(source).hostname or "").lower()
            self._continue_after_login()
            resumed = []
            skipped = 0
            for task in list(self.tasks.values()):
                if not host or (parse.urlsplit(task["url"]).hostname or "").lower() != host:
                    continue
                public = self.public_task(task)
                eligible = (public["can_login"] and (task["status"] == "needs_auth" or
                            (task["status"] == "error" and public["error_code"] in
                             {"browser_connection", "browser_unavailable", "login_required"})))
                if not eligible:
                    skipped += 1
                    continue
                resumed.append(self.action(task["id"], "retry"))
            return {"resumed": resumed, "skipped": skipped}

    def update_settings(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("设置必须是对象")
        if set(payload) - {"output_dir", "parallel_downloads", "segment_workers"}:
            raise ValueError("包含不支持的设置")
        changed = {}
        for key, maximum in (("parallel_downloads", 8), ("segment_workers", 16)):
            if key in payload:
                value = payload[key]
                if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                    raise ValueError(f"{key} 必须为 1–{maximum} 的整数")
                changed[key] = value
        if "output_dir" in payload:
            changed["output_dir"] = self._validate_directory(payload["output_dir"])
        with self.changed:
            self.settings.update(changed)
            self._save_settings()
            self.changed.notify_all()
            return dict(self.settings)

    def add(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("请求内容必须是对象")
        urls = payload.get("urls", payload.get("text", ""))
        if isinstance(urls, str):
            urls = [line.strip() for line in urls.splitlines() if line.strip()]
        if not urls and payload.get("media_url"):
            urls = [payload["media_url"]]
        if not isinstance(urls, list) or not urls or len(urls) > 1000:
            raise ValueError("请提供 1–1000 个链接，每行一个")
        if payload.get("media_url") and len(urls) != 1:
            raise ValueError("手动播放地址一次只能关联一个课程链接")
        media_url = payload.get("media_url", "")
        segment_reference = payload.get("segment_reference", "")
        referer = payload.get("referer", "")
        for value in (media_url, segment_reference, referer):
            if value:
                public_url(value)
        if "title" in payload and not isinstance(payload["title"], str):
            raise ValueError("标题必须是文字")
        result = {"added": [], "duplicates": [], "rejected": []}
        with self.changed:
            known = {task["source_key"] for task in self.tasks.values()}
            for url in urls:
                try:
                    url = url.strip() if isinstance(url, str) else url
                    public_url(url)
                    key = normalize_source(url)
                    if key in known:
                        result["duplicates"].append(stable_url(url))
                        continue
                    identifier = uuid.uuid4().hex[:16]
                    path = parse.urlsplit(url).path
                    guessed = parse.unquote(path.rsplit("/", 1)[-1]).rsplit(".", 1)[0]
                    if not guessed or len(guessed) < 4 or re.fullmatch(r"[0-9a-f_-]{12,}", guessed, re.I):
                        guessed = "课程回放"
                    task = {
                        "id": identifier, "url": url, "title": safe_name(payload.get("title") or guessed),
                        "source_key": key, "status": "queued", "progress": 0, "downloaded_bytes": 0,
                        "total_bytes": 0, "speed": 0, "error": "", "output_path": "", "work_dir": "",
                        "output_dir": self.settings["output_dir"], "created_at": now(), "updated_at": now(),
                        "live_started_at": "",
                        "media_url": media_url, "referer": referer, "segment_reference": segment_reference,
                        "segment_candidates": [],
                    }
                    self.tasks[identifier] = task
                    self._save(task)
                    known.add(key)
                    result["added"].append(self.public_task(task))
                except (ValueError, AttributeError) as exc:
                    result["rejected"].append({"url": display_url(url), "error": safe_error(exc)})
            if result["added"]:
                self._continue_after_login()
            self.changed.notify_all()
        return result

    def action(self, identifier, action, payload=None):
        payload = payload or {}
        with self.changed:
            task = self.tasks.get(identifier)
            if task is None:
                raise KeyError("任务不存在")
            if action == "pause":
                if task["status"] == "completed":
                    raise ValueError("已完成任务无需暂停")
                if identifier in self.running:
                    self.running[identifier][0].set()
                task.update(status="paused", speed=0, error="")
            elif action in {"resume", "retry", "refresh"}:
                if task["status"] in ACTIVE or task["status"] == "completed":
                    raise ValueError("请先暂停任务，或选择尚未完成的任务")
                if action == "refresh":
                    if not isinstance(payload.get("media_url"), str) or not payload["media_url"]:
                        raise ValueError("请输入新的媒体播放地址")
                    for key in ("media_url", "referer", "segment_reference"):
                        if payload.get(key):
                            public_url(payload[key])
                        if key in payload:
                            task[key] = payload[key]
                    task.pop("headers", None)
                    task.pop("segment_candidates", None)
                elif task["status"] == "needs_auth" and not parse.urlsplit(task["url"]).path.lower().endswith((".m3u8", ".mp4")):
                    # Re-resolve a course after the user logs in; never keep
                    # replaying an expired signature from an earlier session.
                    task["media_url"] = ""
                    task["segment_reference"] = ""
                    task.pop("segment_candidates", None)
                    task.pop("headers", None)
                self._continue_after_login()
                task.update(status="queued", error="", speed=0)
            else:
                raise ValueError("不支持的任务操作")
            task["updated_at"] = now()
            self._save(task)
            self.changed.notify_all()
            return self.public_task(task)

    def remove(self, identifier):
        with self.changed:
            task = self.tasks.get(identifier)
            if task is None:
                raise KeyError("任务不存在")
            if identifier in self.running:
                raise ValueError("任务仍在停止中，请稍后移除")
            if task["status"] in ACTIVE:
                raise ValueError("请先暂停任务")
            self.tasks.pop(identifier)
            self.db.execute("DELETE FROM state WHERE id=?", (identifier,))
            self.db.commit()
            self.changed.notify_all()

    def completed_file(self, identifier):
        with self.lock:
            task = self.tasks.get(identifier)
            if task is None:
                raise KeyError("任务不存在")
            if task["status"] != "completed" or not task["output_path"]:
                raise ValueError("任务尚未完成")
            path = Path(task["output_path"]).resolve()
            directory = Path(task["work_dir"]).resolve()
            if path.parent != directory or not path.is_file():
                raise FileNotFoundError("视频文件已移动或删除")
            return path

    def _schedule(self):
        with self.changed:
            while not self.closing:
                capacity = self.settings["parallel_downloads"] - len(self.running)
                for task in list(self.tasks.values()):
                    if capacity <= 0:
                        break
                    if task["status"] != "queued" or task["id"] in self.running:
                        continue
                    stop = threading.Event()
                    thread = threading.Thread(target=self._run, args=(task["id"], stop), daemon=True, name=f"download-{task['id']}")
                    self.running[task["id"]] = (stop, thread)
                    task.update(status="resolving", error="", updated_at=now())
                    self._save(task)
                    thread.start()
                    capacity -= 1
                self.changed.wait(timeout=.5)

    def _progress(self, identifier, **values):
        with self.lock:
            task = self.tasks.get(identifier)
            if task is None or task["status"] in {"paused", "queued"} or self.closing:
                return
            prior_status = task["status"]
            task.update(values, updated_at=now())
            if task["progress"] > 99:
                task["progress"] = 99
            current = time.monotonic()
            if current - self.last_saved.get(identifier, 0) >= .5 or prior_status != task["status"]:
                self._save(task)
                self.last_saved[identifier] = current

    def _run(self, identifier, stop):
        try:
            with self.lock:
                task = dict(self.tasks[identifier])
                workers = self.settings["segment_workers"]
            media = {key: task.get(key) for key in ("media_url", "referer", "segment_reference", "segment_candidates", "headers")}
            if not media["media_url"]:
                if parse.urlsplit(task["url"]).path.lower().endswith((".m3u8", ".mp4")):
                    media["media_url"] = task["url"]
                    media["referer"] = task["referer"] or stable_url(task["url"])
                else:
                    try:
                        resolved = self.browser.resolve(task["url"], stop)
                    except DownloadPaused:
                        raise
                    except ValueError as exc:
                        if stop.is_set():
                            raise DownloadPaused() from None
                        raise DownloadError(safe_error(exc)) from None
                    except Exception as exc:
                        if stop.is_set():
                            raise DownloadPaused() from None
                        raise NeedsAuth(safe_error(exc)) from None
                    if not isinstance(resolved, dict) or not resolved.get("media_url"):
                        raise NeedsAuth("未找到可下载媒体，请打开课程官方页面登录并播放后继续")
                    media.update(resolved)
            if stop.is_set():
                raise DownloadPaused()
            media["referer"] = media.get("referer") or task["referer"] or task["url"]
            public_url(media["media_url"])
            with self.lock:
                if stop.is_set():
                    raise DownloadPaused()
                current = self.tasks[identifier]
                if media.get("title") and not current["work_dir"]:
                    current["title"] = safe_name(media["title"])
                started = normalize_datetime(media.get("live_started_at"))
                if started:
                    current["live_started_at"] = started
                for key in ("media_url", "referer", "segment_reference", "segment_candidates", "headers"):
                    current[key] = media.get(key) or ({} if key == "headers" else [] if key == "segment_candidates" else "")
                if not current["work_dir"]:
                    current["work_dir"] = str(Path(current["output_dir"]) / f"{safe_name(current['title'])}_{identifier[:8]}")
                title, directory = current["title"], Path(current["work_dir"])
                self._save(current)
            downloader = self.downloader_factory(stop, lambda **values: self._progress(identifier, **values))
            output = downloader.run(media, directory, title, workers)
            with self.lock:
                # Completion wins a simultaneous pause once the final atomic
                # rename has succeeded: replaying it would risk overwriting.
                self.tasks[identifier].update(status="completed", progress=100, speed=0, error="",
                                              output_path=str(output), updated_at=now())
        except DownloadPaused:
            with self.lock:
                task = self.tasks[identifier]
                if task["status"] != "queued":
                    task.update(status="paused", speed=0, updated_at=now())
        except Exception as exc:
            with self.lock:
                task = self.tasks[identifier]
                if stop.is_set():
                    if task["status"] != "queued":
                        task.update(status="paused", speed=0, updated_at=now())
                else:
                    task.update(status="needs_auth" if isinstance(exc, NeedsAuth) else "error",
                                error=safe_error(exc), speed=0, updated_at=now())
        finally:
            with self.changed:
                self._save(self.tasks[identifier])
                self.running.pop(identifier, None)
                if self.closing and not self.running and not self.db_closed:
                    self.db.close()
                    self.db_closed = True
                self.changed.notify_all()

    def shutdown(self):
        with self.changed:
            if self.db_closed:
                return
            self.closing = True
            self.metadata_stop.set()
            for identifier, (stop, thread) in self.running.items():
                stop.set()
                task = self.tasks[identifier]
                task.update(status="paused", speed=0, updated_at=now())
                self._save(task)
            workers = [thread for _, thread in self.running.values()]
            self.changed.notify_all()
        # Daemon workers are interruptible, but an in-flight socket may still be
        # finishing its timeout. Do not close SQLite underneath those workers.
        for thread in workers:
            thread.join(timeout=.2)
        if self.scheduler.is_alive():
            self.scheduler.join(timeout=1)
        if self.metadata_worker.is_alive():
            self.metadata_worker.join(timeout=1)
        with self.lock:
            if not self.running and not self.db_closed:
                self.db.close()
                self.db_closed = True
