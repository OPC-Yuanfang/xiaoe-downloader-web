#!/usr/bin/env python3
"""Verify one completed local replay, then remove only its temporary fragments."""
import argparse
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=pathlib.Path)
    parser.add_argument("--keep-parts", action="store_true")
    args = parser.parse_args()
    folder = args.folder.resolve()
    download = json.loads((folder / "下载检查.json").read_text())
    video = pathlib.Path(download["output"])
    print("Checking complete packet timeline and five audio windows...", flush=True)
    timeline = subprocess.run([
        sys.executable, str(pathlib.Path(__file__).with_name("check_replay_timeline.py")),
        str(video), str(folder / "音画同步检查.json"), "--expected-duration",
        str(download["expected_duration_seconds"])
    ], capture_output=True, text=True)
    if timeline.returncode:
        raise RuntimeError("Timeline inspection failed: " + timeline.stderr[-1000:])
    sync = json.loads((folder / "音画同步检查.json").read_text())
    print("Decoding the entire video and audio track...", flush=True)
    started = time.monotonic()
    with (folder / "全片解码检查.log").open("w") as handle:
        decode = subprocess.run([
            "ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-xerror", "-threads", "4",
            "-i", str(video), "-map", "0:v:0", "-map", "0:a:0",
            "-af", "silencedetect=noise=-50dB:d=10,volumedetect", "-fps_mode", "passthrough",
            "-enc_time_base:v", "1:90000", "-progress", str(folder / "解码进度.txt"),
            "-f", "null", "-"
        ], stdout=handle, stderr=subprocess.STDOUT)
    body = (folder / "全片解码检查.log").read_text()
    decoded = {
        "exit_code": decode.returncode,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "mean_volume_db": re.findall(r"mean_volume: ([\-\w.]+) dB", body),
        "max_volume_db": re.findall(r"max_volume: ([\-\w.]+) dB", body),
        "silence_events": [line for line in body.splitlines() if "silence_start:" in line or "silence_end:" in line],
        "error_lines": [line for line in body.splitlines() if any(word in line.lower() for word in
                        ["error", "corrupt", "invalid", "non monoton", "missing picture", "concealing", "decode_slice_header"])],
    }
    (folder / "全片解码检查.json").write_text(json.dumps(decoded, ensure_ascii=False, indent=2) + "\n")
    passed = (
        decode.returncode == 0 and not decoded["error_lines"]
        and sync["packet_probe_exit_code"] == 0
        and abs(sync["duration_difference_seconds"]) < 0.1
        and abs(sync["audio_minus_video_start_seconds"]) < 0.1
        and abs(sync["audio_minus_video_end_seconds"]) < 0.1
        and all(s["dts_regressions"] == 0 and s["dts_duplicates"] == 0
                and s["gaps_exceeding_threshold"] == 0 for s in sync["timeline"])
        and all(window["decode_exit_code"] == 0 and window["audio_samples"]
                for window in sync["audio_windows"])
    )
    digest = hashlib.sha256()
    with video.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    summary = {
        "status": "passed" if passed else "needs_review",
        "title": download["title"], "file": str(video), "size_bytes": video.stat().st_size,
        "sha256": digest.hexdigest(), "source_segment_count": download["segment_count"],
        "source_duration_seconds": download["expected_duration_seconds"],
        "file_duration_seconds": sync["file_duration_seconds"],
        "duration_difference_ms": round(sync["duration_difference_seconds"] * 1000, 3),
        "av_start_difference_ms": round(sync["audio_minus_video_start_seconds"] * 1000, 3),
        "av_end_difference_ms": round(sync["audio_minus_video_end_seconds"] * 1000, 3),
        "full_decode_exit_code": decode.returncode, "decode_errors": decoded["error_lines"],
        "audio_windows": sync["audio_windows"], "temporary_fragments_removed": False,
        "scope": "Complete decode, packet timestamps and audio signal checks; original lip/semantic synchronization was not manually reviewed throughout.",
    }
    if passed and not args.keep_parts:
        cache = folder / ".replay-parts"
        if cache.exists():
            files = list(cache.iterdir())
            expected = all(p.is_file() and (re.fullmatch(r"segment-\d{5}\.ts", p.name)
                           or p.name in {"identity.txt", "local.m3u8"}) for p in files)
            if expected:
                for part in files:
                    part.unlink()
                cache.rmdir()
                summary["temporary_fragments_removed"] = True
    (folder / "检查结果.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({key: summary[key] for key in ["status", "title", "size_bytes",
        "file_duration_seconds", "av_end_difference_ms", "temporary_fragments_removed"]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
