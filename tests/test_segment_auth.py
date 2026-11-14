import io
import hashlib
from types import SimpleNamespace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request

from webapp.downloader import (
    DownloadError, DownloadPaused, Downloader, _Redirect,
    infer_segment_reference, segment_url, url_origin,
    playlist_identity, compatible_legacy_cache,
)


class SegmentReferenceTests(unittest.TestCase):
    def test_absolute_segments_keep_their_own_directory_and_signature(self):
        entry = 'https://cdn.example/clip-b/one.ts?sign=clip-b%2Ftoken&t=2'
        self.assertEqual(segment_url('https://cdn.example/list.m3u8', entry,
                         'https://cdn.example/clip-a/one.ts?sign=clip-a&t=1'), entry)
        self.assertEqual(segment_url('https://cdn.example/list.m3u8', '//other.example/b.ts?sign=own',
                         'https://cdn.example/clip-a/one.ts?sign=old'), 'https://other.example/b.ts?sign=own')
    def test_infers_real_cdn_folder_by_distinct_matching_names(self):
        reference = infer_segment_reference(
            ["video_000.ts", "video_001.ts", "video_002.ts"],
            ["https://preview.example/ad/video_000.ts?token=wrong",
             "https://cdn.example/app/actual/video_000.ts?sign=ok",
             "https://cdn.example/app/actual/video_001.ts?sign=ok",
             "https://cdn.example/unrelated/other.ts?sign=ignore"],
        )
        self.assertEqual(reference, "https://cdn.example/app/actual/video_001.ts?sign=ok")
        self.assertEqual(
            segment_url("https://cdn.example/confusion_index/video.m3u8", "video_002.ts", reference),
            "https://cdn.example/app/actual/video_002.ts?sign=ok",
        )

    def test_does_not_rewrite_from_unrelated_stream_or_private_candidate(self):
        self.assertIsNone(infer_segment_reference(
            ["lesson_001.ts"], ["https://cdn.example/ad/preview.ts", "https://127.0.0.1/lesson_001.ts"]))

    def test_ambiguous_groups_are_not_guessed(self):
        with self.assertRaisesRegex(DownloadError, "无法唯一确定"):
            infer_segment_reference(["001.ts"], ["https://cdn.example/course-a/001.ts",
                                                   "https://cdn.example/course-b/001.ts"])

    def test_signature_encoding_and_blank_values_survive_query_merge(self):
        target = segment_url(
            "https://cdn.example/confusion_index/video.m3u8",
            "video_001.ts?quality=2&part=1",
            "https://cdn.example/real/video_000.ts?sign=a%2Fb%3D&empty=&quality=1&token=a+b",
        )
        self.assertEqual(target, "https://cdn.example/real/video_001.ts?sign=a%2Fb%3D&empty=&token=a+b&quality=2&part=1")

    def test_no_reference_preserves_normal_relative_playlist_resolution(self):
        self.assertEqual(segment_url("https://cdn.example/a/video.m3u8", "../b/1.ts?token=ok"),
                         "https://cdn.example/b/1.ts?token=ok")


class CookieScopeTests(unittest.TestCase):
    def test_cookie_sent_only_to_selected_media_origin(self):
        downloader = Downloader(threading.Event(), lambda **_: None)
        downloader.cookie_origin = url_origin("https://cdn.example/a.m3u8")
        downloader.headers.update(Cookie="session=private", Origin="https://app.xiaoeknow.com")
        downloader.opener = Mock()
        with patch("webapp.downloader.public_url", side_effect=lambda url, **_: url):
            downloader.open("https://cdn.example/a.ts")
            first = downloader.opener.open.call_args.args[0]
            downloader.open("https://other.example/a.ts")
            second = downloader.opener.open.call_args.args[0]
        self.assertEqual(first.get_header("Cookie"), "session=private")
        self.assertIsNone(second.get_header("Cookie"))
        self.assertEqual(second.get_header("Origin"), "https://app.xiaoeknow.com")

    def test_redirect_strips_cookie_on_origin_change_but_keeps_same_origin(self):
        redirect = _Redirect(False)
        original = Request("https://cdn.example/a.ts", headers={"Cookie": "session=private"})
        with patch("webapp.downloader.public_url", side_effect=lambda url, **_: url):
            same = redirect.redirect_request(original, None, 302, "Found", {}, "https://cdn.example/b.ts")
            other = redirect.redirect_request(original, None, 302, "Found", {}, "https://other.example/b.ts")
            port = redirect.redirect_request(original, None, 302, "Found", {}, "https://cdn.example:8443/b.ts")
        self.assertEqual(same.get_header("Cookie"), "session=private")
        self.assertIsNone(other.get_header("Cookie"))
        self.assertIsNone(port.get_header("Cookie"))

    def test_run_forwards_captured_origin_header(self):
        downloader = Downloader(threading.Event(), lambda **_: None)
        with tempfile.TemporaryDirectory() as temporary, patch.object(downloader, "mp4") as mp4:
            downloader.run({"media_url": "https://cdn.example/video.mp4", "headers": {
                "Origin": "https://app.xiaoeknow.com", "Cookie": "session=private"}}, Path(temporary), "video")
        self.assertEqual(downloader.headers["Origin"], "https://app.xiaoeknow.com")
        self.assertEqual(downloader.cookie_origin, url_origin("https://cdn.example/video.mp4"))
        mp4.assert_called_once()


class EmptyCacheTests(unittest.TestCase):
    playlist = b"#EXTM3U\n#EXTINF:1,\nvideo_000.ts\n#EXT-X-ENDLIST\n"
    fragment = (b"\x47" + b"\0" * 187) * 4

    def test_concatenated_playlist_resumes_matching_cache_and_preserves_discontinuity(self):
        first = 'https://cdn.example/clip-a/one.ts?sign=a'
        second = 'https://cdn.example/clip-b/one.ts?sign=b'
        playlist = f'#EXTM3U\n#EXTINF:1,\n{first}\n#EXT-X-DISCONTINUITY\n#EXTINF:1,\n{second}\n#EXT-X-ENDLIST\n'.encode()
        legacy = [(first, 1), (first, 1)]
        fetched, progress = [], []
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            cache = directory / '.replay-parts'
            cache.mkdir()
            (cache/'identity.txt').write_text(playlist_identity(legacy))
            (cache/'segment-00000.ts').write_bytes(self.fragment)
            (cache/'segment-00000.sha256').write_text(hashlib.sha256(self.fragment).hexdigest())
            downloader = Downloader(threading.Event(), lambda **state:progress.append(state))
            def fetch(url, *_):
                fetched.append(url)
                return (playlist if url.endswith('.m3u8') else self.fragment), {}
            downloader.fetch = fetch
            def merge(args, **kwargs):
                Path(args[-1]).write_bytes(b'mp4 fixture')
                return SimpleNamespace(poll=lambda:0, returncode=0)
            with patch('webapp.downloader.shutil.which', return_value='/fake/ffmpeg'), patch('webapp.downloader.subprocess.Popen', side_effect=merge):
                downloader.run({'media_url':'https://cdn.example/list.m3u8',
                                'segment_candidates':[first]}, directory, 'course', 1)
            self.assertIn(second, fetched)
            self.assertNotIn(first, fetched)
            self.assertEqual(max(state.get('reused_fragments',0) for state in progress), 1)
            self.assertIn('#EXT-X-DISCONTINUITY\n', (cache/'local.m3u8').read_text())

    def test_legacy_migration_rejects_cached_segment_from_wrong_clip(self):
        legacy = [('https://cdn.example/a/one.ts',1), ('https://cdn.example/a/one.ts',1)]
        corrected = [legacy[0], ('https://cdn.example/b/one.ts',1)]
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            (cache/'segment-00001.ts').write_bytes(self.fragment)
            self.assertFalse(compatible_legacy_cache(cache, playlist_identity(legacy), corrected, legacy))

    def downloader(self, stop, fetched):
        def progress(**values):
            if values.get("completed_segments") == 1:
                stop.set()
        downloader = Downloader(stop, progress)

        def fetch(url, *_args):
            fetched.append(url)
            return (self.playlist, {}) if ".m3u8" in url else (self.fragment, {})
        downloader.fetch = fetch
        return downloader

    def test_empty_cache_identity_is_replaced_after_actual_folder_discovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            cache = directory / ".replay-parts"
            cache.mkdir()
            (cache / "identity.txt").write_text("old-empty-cache-identity\n")
            fetched = []
            downloader = self.downloader(threading.Event(), fetched)
            with patch("webapp.downloader.shutil.which", return_value="/fake/ffmpeg"), self.assertRaises(DownloadPaused):
                downloader.run({"media_url": "https://cdn.example/confusion_index/video.m3u8",
                                "segment_candidates": ["https://cdn.example/real/video_000.ts?sign=ok"]},
                               directory, "video", 1)
            self.assertIn("https://cdn.example/real/video_000.ts?sign=ok", fetched)
            self.assertTrue((cache / "segment-00000.ts").exists())
            self.assertNotEqual((cache / "identity.txt").read_text().strip(), "old-empty-cache-identity")

    def test_different_identity_with_existing_fragments_is_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            cache = directory / ".replay-parts"
            cache.mkdir()
            (cache / "identity.txt").write_text("existing-video-identity\n")
            (cache / "segment-00000.ts").write_bytes(self.fragment)
            downloader = self.downloader(threading.Event(), [])
            with patch("webapp.downloader.shutil.which", return_value="/fake/ffmpeg"), self.assertRaisesRegex(DownloadError, "不匹配"):
                downloader.run({"media_url": "https://cdn.example/video.m3u8"}, directory, "video", 1)
            self.assertEqual((cache / "identity.txt").read_text().strip(), "existing-video-identity")
            self.assertEqual((cache / "segment-00000.ts").read_bytes(), self.fragment)

    def test_manual_reference_overrides_ambiguous_browser_candidates(self):
        with tempfile.TemporaryDirectory() as temporary:
            fetched = []
            downloader = self.downloader(threading.Event(), fetched)
            with patch("webapp.downloader.shutil.which", return_value="/fake/ffmpeg"), self.assertRaises(DownloadPaused):
                downloader.run({"media_url": "https://cdn.example/confusion_index/video.m3u8",
                                "segment_reference": "https://cdn.example/manual/video_000.ts?token=manual",
                                "segment_candidates": ["https://cdn.example/one/video_000.ts",
                                                       "https://cdn.example/two/video_000.ts"]},
                               Path(temporary), "video", 1)
            self.assertIn("https://cdn.example/manual/video_000.ts?token=manual", fetched)


if __name__ == "__main__":
    unittest.main()
