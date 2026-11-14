#!/usr/bin/env python3
"""Download an authorized, ordinary TS/HLS replay and remux it without re-encoding.

Read the signed playlist URL from stdin. Credentials are never written to reports.
Downloaded fragments are retained for resumability until verification is complete.
"""

import argparse
import base64
import concurrent.futures
import hashlib
import http.client
import json
import math
import pathlib
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


def log(message):
    print(message, flush=True)


def decode_playlist(text, app_id):
    """Read the text wrapper used by the site's published HLS player."""
    if not text.startswith("[xiaoe]"):
        return text
    encoded = urllib.parse.unquote(text[len("[xiaoe]"):])
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="
    indices = {character: index for index, character in enumerate(alphabet)}
    skip = int(encoded[-2])
    first = encoded[0]
    start = alphabet.index(first) % 8
    app_hash = hashlib.md5(app_id.encode()).hexdigest()
    key_text = hashlib.md5((app_hash + first).encode()).hexdigest()[start:start + start + 7]
    key = [ord(character) for character in key_text]
    body = encoded[1:-3]
    result = []
    position = key_position = 0
    while position < len(body):
        if key_position == len(key):
            key_position = 0
        value = (indices[body[position]] - key_position - key[key_position]) % 65
        key_position += 1
        result.append(alphabet[value])
        if skip:
            result.append(body[position + 1:position + 1 + skip])
            position += skip
        position += 1
    decoded = base64.b64decode("".join(result)).decode("utf-8-sig")
    # The published player also discards this empty placeholder declaration.
    return decoded.replace('#EXT-X-KEY:METHOD=AES-128,URI=""', "")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True, type=pathlib.Path)
    parser.add_argument("--name", required=True)
    parser.add_argument("--referer", required=True)
    parser.add_argument("--workers", default=1, type=int)
    parser.add_argument("--request-interval", default=0.3, type=float)
    parser.add_argument("--segment-reference", help="A segment URL already observed in the authorized player")
    args = parser.parse_args()
    url = sys.stdin.read().strip()
    if not url.startswith("https://"):
        raise ValueError("Expected an HTTPS playlist URL on stdin")

    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    cache = output_dir / ".replay-parts"
    cache.mkdir(exist_ok=True)
    headers = {"Referer": args.referer, "User-Agent": "Mozilla/5.0"}
    connections = threading.local()

    def fetch(target, redirects=0):
        parsed = urllib.parse.urlsplit(target)
        if parsed.scheme != "https" or redirects > 3:
            raise ValueError("Expected an HTTPS media resource")
        if not hasattr(connections, "pool"):
            connections.pool = {}
            connections.last_request = 0.0
        time.sleep(max(0, args.request_interval - (time.monotonic() - connections.last_request)))
        origin = (parsed.hostname, parsed.port or 443)
        connection = connections.pool.get(origin)
        if connection is None:
            connection = http.client.HTTPSConnection(*origin, timeout=45)
            connections.pool[origin] = connection
        path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
        try:
            connections.last_request = time.monotonic()
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            body = response.read(64 * 1024 * 1024 + 1)
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location:
                    raise ValueError("Redirect missing location")
                return fetch(urllib.parse.urljoin(target, location), redirects + 1)
            if response.status != 200:
                raise urllib.error.HTTPError(target, response.status, response.reason, {}, None)
            expected = response.getheader("Content-Length")
            if len(body) > 64 * 1024 * 1024:
                raise ValueError("Resource exceeds sample-fragment size limit")
            if expected and len(body) != int(expected):
                raise ValueError("Incomplete HTTP response")
            return body
        except Exception:
            connection.close()
            connections.pool.pop(origin, None)
            raise

    playlist = fetch(url).decode("utf-8-sig")
    playlist_format = "xiaoe-text-wrapper" if playlist.startswith("[xiaoe]") else "hls"
    app_id = urllib.parse.urlsplit(args.referer).hostname.split(".")[0]
    playlist = decode_playlist(playlist, app_id)
    if not playlist.startswith("#EXTM3U") or "#EXT-X-ENDLIST" not in playlist:
        raise ValueError("Expected a complete HLS VOD playlist")
    if "#EXT-X-KEY" in playlist or "#EXT-X-MAP" in playlist:
        raise ValueError("This downloader expects ordinary unencrypted TS segments")
    segments = []
    duration = None
    for line in playlist.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            duration = float(line.split(":", 1)[1].split(",", 1)[0])
        elif line and not line.startswith("#"):
            if duration is None:
                raise ValueError("Missing segment duration")
            target = urllib.parse.urljoin(url, line)
            if args.segment_reference:
                reference = urllib.parse.urlsplit(args.segment_reference)
                relative = urllib.parse.urlsplit(line)
                query = dict(urllib.parse.parse_qsl(reference.query))
                query.update(urllib.parse.parse_qsl(relative.query))
                segment_path = reference.path.rsplit("/", 1)[0] + "/" + relative.path.rsplit("/", 1)[-1]
                target = urllib.parse.urlunsplit((reference.scheme, reference.netloc, segment_path,
                                                 urllib.parse.urlencode(query), ""))
            segments.append((target, duration))
            duration = None
    if not segments:
        raise ValueError("Empty playlist")

    identity = hashlib.sha256("\n".join(
        f"{urllib.parse.urlsplit(target).path}:{seconds}"
        for target, seconds in segments
    ).encode()).hexdigest()
    identity_file = cache / "identity.txt"
    if identity_file.exists() and identity_file.read_text().strip() != identity and any(cache.glob("segment-*.ts")):
        raise ValueError("Existing fragments belong to a different playlist")
    identity_file.write_text(identity + "\n")

    expected_duration = sum(seconds for _, seconds in segments)
    report = {
        "title": args.name,
        "source_host": urllib.parse.urlsplit(url).hostname,
        "playlist_format": playlist_format,
        "playlist_identity": identity,
        "segment_count": len(segments),
        "expected_duration_seconds": round(expected_duration, 6),
        "discontinuities": playlist.count("#EXT-X-DISCONTINUITY\n"),
    }
    report_path = output_dir / "下载检查.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    log(f"Playlist: {len(segments)} fragments, {expected_duration:.3f} seconds")

    def valid_ts(body):
        return len(body) >= 188 and len(body) % 188 == 0 and all(
            body[position] == 0x47 for position in range(0, min(len(body), 188 * 12), 188)
        )

    stop = threading.Event()

    def download(index):
        target, _ = segments[index]
        path = cache / f"segment-{index:05d}.ts"
        if path.exists():
            with path.open("rb") as handle:
                beginning = handle.read(188 * 12)
            if path.stat().st_size % 188 == 0 and valid_ts(beginning):
                return path.stat().st_size, True
        for attempt in range(7):
            if stop.is_set():
                return 0, False
            try:
                body = fetch(target)
                if not valid_ts(body):
                    raise ValueError("Invalid MPEG-TS fragment")
                partial = path.with_suffix(".part")
                partial.write_bytes(body)
                partial.replace(path)
                return len(body), False
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    stop.set()
                    raise RuntimeError(f"Fragment {index}: HTTP {exc.code}; refresh playback URL") from None
                error = f"HTTP {exc.code}"
            except Exception as exc:
                error = type(exc).__name__
            if attempt < 6:
                stop.wait(min(2 ** attempt, 20))
        stop.set()
        raise RuntimeError(f"Fragment {index}: failed after retries ({error})")

    started = time.monotonic()
    total_bytes = completed = reused = 0
    last_log = started
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(download, index): index for index in range(len(segments))}
        for future in concurrent.futures.as_completed(futures):
            try:
                size, was_reused = future.result()
            except Exception:
                stop.set()
                for pending in futures:
                    pending.cancel()
                raise
            total_bytes += size
            completed += 1
            reused += was_reused
            now = time.monotonic()
            if now - last_log >= 10 or completed == len(segments):
                log(f"Downloaded {completed}/{len(segments)} ({100*completed/len(segments):.1f}%), "
                    f"{total_bytes / 1048576:.1f} MiB, {now-started:.0f}s elapsed")
                last_log = now
    if stop.is_set() or completed != len(segments):
        raise RuntimeError("Download did not complete")

    local_playlist = cache / "local.m3u8"
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-PLAYLIST-TYPE:VOD",
             f"#EXT-X-TARGETDURATION:{math.ceil(max(seconds for _, seconds in segments))}",
             "#EXT-X-MEDIA-SEQUENCE:0"]
    for index, (_, seconds) in enumerate(segments):
        lines.extend([f"#EXTINF:{seconds:.6f},", f"segment-{index:05d}.ts"])
    lines.append("#EXT-X-ENDLIST")
    local_playlist.write_text("\n".join(lines) + "\n")

    output = output_dir / f"{args.name}.mp4"
    partial_output = output_dir / f"{args.name}.partial.mp4"
    if output.exists():
        raise FileExistsError("Final MP4 already exists; it has not been overwritten")
    log("All fragments complete. Remuxing to MP4 without re-encoding...")
    remux_log = output_dir / "封装日志.txt"
    with remux_log.open("w") as handle:
        remux = subprocess.run([
            "/opt/homebrew/bin/ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin", "-y",
            "-i", str(local_playlist), "-map", "0:v:0", "-map", "0:a:0",
            "-c", "copy", "-movflags", "+faststart", str(partial_output)
        ], stdout=handle, stderr=subprocess.STDOUT)
    if remux.returncode:
        raise RuntimeError("Remux failed; see the local remux log")
    partial_output.replace(output)
    probe = subprocess.run([
        "/opt/homebrew/bin/ffprobe", "-v", "error", "-show_format", "-show_streams",
        "-of", "json", str(output)
    ], check=True, capture_output=True, text=True)
    report.update({
        "output": str(output), "downloaded_bytes": total_bytes,
        "reused_fragments": reused, "download_elapsed_seconds": round(time.monotonic() - started, 2),
        "media": json.loads(probe.stdout),
    })
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    log(f"COMPLETE: {output}")
    log(f"MP4: {output.stat().st_size / 1048576:.1f} MiB; report: {report_path}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"ERROR: {exc}")
        sys.exit(1)
