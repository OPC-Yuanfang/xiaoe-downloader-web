"""Resumable, bounded downloads for authorized MP4 and ordinary TS/HLS media."""

from __future__ import annotations

import concurrent.futures
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time
from urllib import error, parse, request

from tools.download_replay import decode_playlist


class DownloadPaused(Exception):
    pass


class NeedsAuth(Exception):
    pass


class DownloadError(Exception):
    pass


def safe_name(value: str) -> str:
    name = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "_", str(value))
    name = name.strip(" .")[:100].strip(" .")
    return name or "课程回放"


def public_url(value: str, *, allow_private: bool = False, resolve: bool = False) -> str:
    """Validate before every network request, including redirects."""
    if not isinstance(value, str) or not value or len(value) > 16000:
        raise ValueError("链接为空或过长")
    try:
        parsed = parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("链接格式无效") from None
    if parsed.scheme != "https" and not (allow_private and parsed.scheme == "http"):
        raise ValueError("仅支持 HTTPS 链接")
    if not parsed.hostname or parsed.username or parsed.password or any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("链接格式无效")
    host = parsed.hostname.lower().rstrip(".")
    if not allow_private:
        if host in ("localhost", "metadata.google.internal") or host.endswith((".localhost", ".local", ".internal")):
            raise ValueError("不支持访问本地或内网地址")
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            addresses = []
        if resolve:
            try:
                addresses = [ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)]
            except socket.gaierror:
                raise DownloadError("无法解析媒体服务器，请检查网络后重试") from None
        if any(not item.is_global for item in addresses):
            raise ValueError("不支持访问本地或内网地址")
    return value


def stable_url(value: str) -> str:
    parsed = parse.urlsplit(value)
    return parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def url_origin(value: str) -> tuple:
    parsed = parse.urlsplit(value)
    return (parsed.scheme.lower(), (parsed.hostname or "").lower().rstrip("."),
            parsed.port or (443 if parsed.scheme.lower() == "https" else 80))


def infer_segment_reference(entries, candidates, *, allow_private=False):
    """Correlate observed requests with this playlist, never with an ad stream.

    A wrapping playlist can live in a different CDN directory from its TS
    resources. Successful requests from the same page supply that directory
    and its authorization query, but only matching filenames count as evidence.
    """
    filenames = {parse.urlsplit(entry).path.rsplit("/", 1)[-1]
                 for entry in entries if isinstance(entry, str)}
    filenames.discard("")
    groups = {}
    for candidate in candidates if isinstance(candidates, (list, tuple)) else ():
        try:
            public_url(candidate, allow_private=allow_private)
            parsed = parse.urlsplit(candidate)
            filename = parsed.path.rsplit("/", 1)[-1]
            if filename not in filenames:
                continue
            key = (url_origin(candidate), parsed.path.rsplit("/", 1)[0])
            names, _latest = groups.get(key, (set(), None))
            names.add(filename)
            groups[key] = (names, candidate)
        except (ValueError, TypeError):
            continue
    if not groups:
        return None
    best_score = max(len(names) for names, _reference in groups.values())
    best = [reference for names, reference in groups.values() if len(names) == best_score]
    if len(best) != 1:
        raise DownloadError("无法唯一确定课程分片地址，请在课程窗口播放视频后重试，或填写实际播放的分片参考链接")
    return best[0]


def segment_url(playlist_url: str, entry: str, reference_url=None, *, preserve_absolute=True) -> str:
    relative = parse.urlsplit(entry)
    if preserve_absolute and (relative.scheme or relative.netloc):
        # Concatenated replays may span multiple video directories and tokens.
        # Their fully specified segment URLs are authoritative.
        return parse.urljoin(playlist_url, entry)
    if not reference_url:
        return parse.urljoin(playlist_url, entry)
    reference, relative = parse.urlsplit(reference_url), parse.urlsplit(entry)
    # Keep the observed signature's exact encoding. A playlist's own query
    # parameters replace same-named reference parameters without re-encoding
    # unrelated signed values or dropping blank values.
    relative_keys = {parse.unquote_plus(part.split("=", 1)[0])
                     for part in relative.query.split("&") if part}
    query_parts = [part for part in reference.query.split("&")
                   if part and parse.unquote_plus(part.split("=", 1)[0]) not in relative_keys]
    if relative.query:
        query_parts.append(relative.query)
    path = reference.path.rsplit("/", 1)[0] + "/" + relative.path.rsplit("/", 1)[-1]
    return parse.urlunsplit((reference.scheme, reference.netloc, path, "&".join(query_parts), ""))


def playlist_identity(segments):
    return hashlib.sha256("\n".join(f"{stable_url(target)}:{duration:.6f}"
                                  for target, duration in segments).encode()).hexdigest()


def compatible_legacy_cache(cache, stored_identity, segments, legacy_segments):
    """Upgrade only the old rewrite bug, and only for proven matching files."""
    if stored_identity != playlist_identity(legacy_segments):
        return False
    for fragment in cache.glob('segment-*.ts'):
        match = re.fullmatch(r'segment-(\d+)\.ts', fragment.name)
        if not match or int(match[1]) >= len(segments):
            return False
        index = int(match[1])
        if (stable_url(segments[index][0]), segments[index][1]) != (stable_url(legacy_segments[index][0]), legacy_segments[index][1]):
            return False
    return True


def atomic_json(path: Path, value) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


class _Redirect(request.HTTPRedirectHandler):
    def __init__(self, allow_private):
        self.allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        public_url(newurl, allow_private=self.allow_private, resolve=True)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and url_origin(req.full_url) != url_origin(newurl):
            for mapping in (redirected.headers, redirected.unredirected_hdrs):
                for name in list(mapping):
                    if name.lower() in {"cookie", "cookie2"}:
                        del mapping[name]
        return redirected


class Downloader:
    def __init__(self, stop: threading.Event, progress, *, allow_private=False):
        self.stop = stop
        self.abort = threading.Event()
        self.progress = progress
        self.allow_private = allow_private
        self.opener = request.build_opener(_Redirect(allow_private))
        self.headers = {"User-Agent": "Mozilla/5.0"}
        self.cookie_origin = None
        self.started = time.monotonic()
        self.new_bytes = 0
        self.progress_lock = threading.Lock()

    def check(self):
        if self.stop.is_set() or self.abort.is_set():
            raise DownloadPaused()

    def open(self, url, headers=None):
        self.check()
        public_url(url, allow_private=self.allow_private, resolve=True)
        outbound = {**self.headers, **(headers or {})}
        if self.cookie_origin != url_origin(url):
            outbound = {key: value for key, value in outbound.items()
                        if key.lower() not in {"cookie", "cookie2"}}
        try:
            return self.opener.open(request.Request(url, headers=outbound), timeout=20)
        except error.HTTPError as exc:
            if exc.code in (401, 403):
                exc.close()
                raise NeedsAuth("播放请求授权未通过，请重新解析课程播放地址后继续；已下载内容会保留") from None
            raise

    def fetch(self, url, limit=64 * 1024 * 1024):
        for attempt in range(4):
            self.check()
            try:
                with self.open(url) as response:
                    body = bytearray()
                    while True:
                        self.check()
                        chunk = response.read(min(256 * 1024, limit + 1 - len(body)))
                        if not chunk:
                            break
                        body.extend(chunk)
                        if len(body) > limit:
                            raise DownloadError("媒体分片超过大小限制")
                    expected = response.headers.get("Content-Length")
                    if expected and len(body) != int(expected):
                        raise DownloadError("媒体响应不完整")
                    return bytes(body), response.headers
            except (NeedsAuth, DownloadPaused, ValueError):
                raise
            except (OSError, error.URLError, DownloadError) as exc:
                if isinstance(exc, error.HTTPError):
                    exc.close()
                if attempt == 3:
                    raise DownloadError("媒体请求多次失败，请检查网络后重试") from None
                if self.stop.wait(min(2 ** attempt, 5)):
                    raise DownloadPaused()

    def run(self, media: dict, directory: Path, title: str, workers: int = 4) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        self.headers["Referer"] = media.get("referer", media["media_url"])
        self.cookie_origin = url_origin(media["media_url"])
        for key in ("User-Agent", "Referer", "Origin", "Cookie"):
            value = (media.get("headers") or {}).get(key)
            if isinstance(value, str) and value and not any(ord(character) < 32 or ord(character) == 127 for character in value):
                self.headers[key] = value
        output = directory / f"{safe_name(title)}.mp4"
        if output.exists():
            raise DownloadError("目标文件已存在；为避免覆盖，请保留原文件并重新创建任务")
        path = parse.urlsplit(media["media_url"]).path.lower()
        if path.endswith(".mp4") or media.get("kind") == "mp4":
            return self.mp4(media["media_url"], output)
        return self.hls(media, output, workers)

    def mp4(self, url: str, output: Path) -> Path:
        partial = output.with_suffix(".partial.mp4")
        metadata_path = output.parent / ".mp4-resume.json"
        metadata = {}
        try:
            metadata = json.loads(metadata_path.read_text())
        except (OSError, ValueError):
            pass
        identity = stable_url(url)
        if partial.exists() and metadata.get("identity") != identity:
            raise DownloadError("新链接与已下载文件不匹配，请使用同一视频的新播放链接")
        size = partial.stat().st_size if partial.exists() else 0
        headers = {}
        if size:
            headers["Range"] = f"bytes={size}-"
            validator = metadata.get("etag") or metadata.get("last_modified")
            if validator:
                headers["If-Range"] = validator
        try:
            response = self.open(url, headers)
        except error.HTTPError as exc:
            exc.close()
            if exc.code != 416 or not size:
                raise DownloadError(f"下载失败（HTTP {exc.code}）") from None
            # A server rejecting Range is retried as a full transfer. Never assume
            # that a same-size stale partial is the new complete resource.
            response = self.open(url)
            size = 0
        with response:
            status = response.status
            content_range = response.headers.get("Content-Range", "")
            if status == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
                if not match or int(match[1]) != size:
                    raise DownloadError("服务器返回的续传范围无效；已下载内容已保留")
                total = int(match[3])
                expected = int(match[2]) - size + 1
                if int(match[2]) >= total or expected <= 0:
                    raise DownloadError("服务器返回的续传长度无效")
                for key, header in (("etag", "ETag"), ("last_modified", "Last-Modified")):
                    if size and metadata.get(key) and response.headers.get(header) and metadata[key] != response.headers[header]:
                        raise DownloadError("视频源已变化；续传已停止，避免拼接不同版本的视频")
            elif status == 200:
                size = 0
                length = response.headers.get("Content-Length")
                total = int(length) if length else 0
                expected = total
            else:
                raise DownloadError(f"下载失败（HTTP {status}）")
            content_type = response.headers.get("Content-Type", "").lower()
            if any(item in content_type for item in ("text/html", "application/json")):
                raise NeedsAuth("服务器返回了登录页面，请更新可播放的视频地址")
            atomic_json(metadata_path, {"identity": identity, "etag": response.headers.get("ETag"),
                                      "last_modified": response.headers.get("Last-Modified"), "total": total})
            received = 0
            self.progress(status="downloading", progress=(size / total * 99 if total else 0), downloaded_bytes=size, total_bytes=total)
            with partial.open("ab" if size else "wb") as handle:
                while True:
                    self.check()
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    received += len(chunk)
                    done = size + received
                    self.progress(status="downloading", progress=(done / total * 99 if total else 0),
                                  downloaded_bytes=done, total_bytes=total,
                                  speed=received / max(time.monotonic() - self.started, .01))
            if expected and received != expected:
                raise DownloadError("连接提前结束，请继续任务以断点续传")
            if total and size + received != total:
                raise DownloadError("视频尚未下载完整，请继续任务")
            if not partial.stat().st_size:
                raise DownloadError("视频文件为空")
        self.check()
        # The 'ftyp' marker is mandatory for the MP4 sources supported here.
        with partial.open("rb") as handle:
            if b"ftyp" not in handle.read(4096):
                raise DownloadError("响应不是有效的 MP4 视频；请检查播放地址")
        partial.replace(output)
        return output

    @staticmethod
    def valid_ts(body: bytes) -> bool:
        return len(body) >= 188 and len(body) % 188 == 0 and all(
            body[position] == 0x47 for position in range(0, min(len(body), 188 * 12), 188))

    def hls(self, media: dict, output: Path, workers: int) -> Path:
        if not shutil.which("ffmpeg"):
            raise DownloadError("尚未安装 ffmpeg；安装后可继续合并已下载的分片")
        url = media["media_url"]
        for _ in range(4):
            raw, _headers = self.fetch(url, 8 * 1024 * 1024)
            try:
                playlist = raw.decode("utf-8-sig")
                app_id = (parse.urlsplit(media.get("referer", url)).hostname or "").split(".")[0]
                playlist = decode_playlist(playlist, app_id)
            except (ValueError, UnicodeError, IndexError, KeyError):
                raise DownloadError("无法解析播放列表，请更新播放地址") from None
            if not playlist.startswith("#EXTM3U"):
                raise DownloadError("链接未返回 HLS 播放列表，请使用课程登录或手动导入媒体地址")
            lines = [line.strip() for line in playlist.splitlines()]
            variants = []
            for index, line in enumerate(lines):
                if line.startswith("#EXT-X-STREAM-INF:") and index + 1 < len(lines):
                    bandwidth = re.search(r"BANDWIDTH=(\d+)", line)
                    variants.append((int(bandwidth[1]) if bandwidth else 0, parse.urljoin(url, lines[index + 1])))
            if not variants:
                break
            url = max(variants)[1]
        else:
            raise DownloadError("播放列表嵌套层数过多")
        if "#EXT-X-ENDLIST" not in playlist:
            raise DownloadError("当前只支持已结束的完整回放，不支持正在直播的视频")
        if any(line.startswith("#EXT-X-KEY:") and "METHOD=NONE" not in line for line in lines):
            raise DownloadError("此视频使用加密媒体；本工具仅支持普通未加密回放")
        if any(line.startswith(("#EXT-X-MAP:", "#EXT-X-BYTERANGE:")) for line in lines):
            raise DownloadError("此回放不是普通 TS 分片，暂不支持该封装方式")
        entries = [line for line in lines if line and not line.startswith('#')]
        relative_entries = [entry for entry in entries if not parse.urlsplit(entry).scheme and not parse.urlsplit(entry).netloc]
        reference_url = media.get("segment_reference") or infer_segment_reference(
            relative_entries,
            media.get("segment_candidates", []), allow_private=self.allow_private)
        segments = []
        discontinuities = set()
        seconds = None
        for line in lines:
            if line == '#EXT-X-DISCONTINUITY':
                discontinuities.add(len(segments))
            elif line.startswith("#EXTINF:"):
                try:
                    seconds = float(line.split(":", 1)[1].split(",", 1)[0])
                except ValueError:
                    raise DownloadError("分片时长无效") from None
                if not math.isfinite(seconds) or seconds <= 0:
                    raise DownloadError("分片时长无效")
            elif line and not line.startswith("#"):
                if seconds is None:
                    raise DownloadError("播放列表缺少分片时长")
                target = segment_url(url, line, reference_url)
                public_url(target, allow_private=self.allow_private)
                segments.append((target, seconds))
                seconds = None
                if len(segments) > 100000:
                    raise DownloadError("播放列表分片数量超过限制")
        if not segments:
            raise DownloadError("播放列表为空")
        identity = playlist_identity(segments)
        cache = output.parent / ".replay-parts"
        cache.mkdir(exist_ok=True)
        identity_file = cache / "identity.txt"
        if (identity_file.exists() and identity_file.read_text().strip() != identity
                and any(cache.glob("segment-*.ts"))):
            try:
                legacy_reference = media.get('segment_reference') or infer_segment_reference(
                    entries, media.get('segment_candidates', []), allow_private=self.allow_private)
                legacy = [(segment_url(url, entry, legacy_reference, preserve_absolute=False), seconds)
                          for entry, (_, seconds) in zip(entries, segments)]
                compatible = compatible_legacy_cache(cache, identity_file.read_text().strip(), segments, legacy)
            except (DownloadError, ValueError):
                compatible = False
            if not compatible:
                raise DownloadError("更新链接与已有分片不匹配；请使用同一视频的新播放链接")
        identity_file.write_text(identity + "\n", encoding="utf-8")
        total_bytes = completed = reused = 0

        def download(index):
            self.check()
            path = cache / f"segment-{index:05d}.ts"
            checksum = path.with_suffix(".sha256")
            if path.exists() and checksum.exists():
                body = path.read_bytes()
                if self.valid_ts(body) and hashlib.sha256(body).hexdigest() == checksum.read_text().strip():
                    return len(body), True
            body, _headers = self.fetch(segments[index][0])
            if not self.valid_ts(body):
                raise DownloadError(f"第 {index + 1} 个分片校验失败，请刷新链接后继续")
            self.check()
            temporary = path.with_suffix(".part")
            temporary.write_bytes(body)
            temporary.replace(path)
            checksum.write_text(hashlib.sha256(body).hexdigest() + "\n", encoding="utf-8")
            return len(body), False

        self.progress(status="downloading", progress=0, segment_count=len(segments), completed_segments=0)
        # Bound outstanding futures: a playlist with many hours must not allocate
        # one Future per segment, and pause must not wait on queued work.
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            pending = {}
            next_index = 0
            try:
                while next_index < len(segments) or pending:
                    self.check()
                    while next_index < len(segments) and len(pending) < workers * 2:
                        pending[executor.submit(download, next_index)] = next_index
                        next_index += 1
                    done, _ = concurrent.futures.wait(pending, timeout=.2, return_when=concurrent.futures.FIRST_COMPLETED)
                    for future in done:
                        pending.pop(future)
                        size, was_reused = future.result()
                        total_bytes += size
                        completed += 1
                        reused += int(was_reused)
                        if not was_reused:
                            self.new_bytes += size
                        self.progress(status="downloading", progress=completed / len(segments) * 95,
                                      downloaded_bytes=total_bytes, segment_count=len(segments),
                                      completed_segments=completed, reused_fragments=reused,
                                      speed=self.new_bytes / max(time.monotonic() - self.started, .01))
            except BaseException:
                self.abort.set()
                for future in pending:
                    future.cancel()
                raise
        self.check()
        local_playlist = cache / "local.m3u8"
        lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-PLAYLIST-TYPE:VOD",
                 f"#EXT-X-TARGETDURATION:{math.ceil(max(seconds for _, seconds in segments))}", "#EXT-X-MEDIA-SEQUENCE:0"]
        for index, (_, duration) in enumerate(segments):
            if index in discontinuities:
                lines.append('#EXT-X-DISCONTINUITY')
            lines.extend([f"#EXTINF:{duration:.6f},", f"segment-{index:05d}.ts"])
        lines.append("#EXT-X-ENDLIST")
        local_playlist.write_text("\n".join(lines) + "\n", encoding="utf-8")
        partial = output.with_suffix(".partial.mp4")
        self.progress(status="merging", progress=96, speed=0)
        with (output.parent / "封装日志.txt").open("w") as log:
            process = subprocess.Popen([shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "warning", "-nostdin", "-y",
                                        "-protocol_whitelist", "file,crypto,data", "-i", str(local_playlist),
                                        "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(partial)],
                                       stdout=log, stderr=subprocess.STDOUT)
            while process.poll() is None:
                if self.stop.wait(.2):
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                    raise DownloadPaused()
            if process.returncode or not partial.exists() or not partial.stat().st_size:
                raise DownloadError("视频合并失败；已保留分片，可重试。详情见任务目录中的封装日志.txt")
        self.check()
        partial.replace(output)
        atomic_json(output.parent / "下载检查.json", {
            "title": output.stem, "segment_count": len(segments), "reused_fragments": reused,
            "expected_duration_seconds": sum(duration for _, duration in segments),
            "downloaded_bytes": total_bytes, "playlist_identity": identity, "output": output.name,
        })
        return output
