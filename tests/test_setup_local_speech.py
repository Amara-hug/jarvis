"""Offline release-download tests using real temporary files, including on Windows."""
import hashlib
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import setup_local_speech as setup


URL = "https://github.com/example/project/releases/download/tag/test.bin"
DATA = b"abcdef"
SHA256 = hashlib.sha256(DATA).hexdigest()


def response(data=DATA, status=200, **headers):
    stream = io.BytesIO(data)
    stream.status = status
    stream.headers = headers
    return stream


class DownloadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dest = self.root / "test.bin"
        self.part = self.root / "test.bin.part"
        self.http = self.start_patch(patch.object(setup.urllib.request, "urlopen"))
        self.start_patch(patch.object(setup.time, "sleep"))
        self.start_patch(patch.dict(os.environ, JARVIS_GITHUB_MIRROR=""))

    def start_patch(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def download(self, *responses):
        self.http.side_effect = responses
        with redirect_stdout(io.StringIO()):
            setup._download(URL, self.dest, len(DATA), SHA256, max_retries=max(0, len(responses) - 1))
        self.assertEqual(self.dest.read_bytes(), DATA)
        self.assertFalse(self.part.exists())

    def ranges(self):
        return [call.args[0].get_header("Range") for call in self.http.call_args_list]

    def test_official_by_default_and_verified_cache_reused(self):
        self.download(response())
        self.assertEqual(self.http.call_args.args[0].full_url, URL)
        self.download()
        self.http.assert_called_once()

    def test_mirror_is_opt_in(self):
        with patch.dict(os.environ, JARVIS_GITHUB_MIRROR="https://mirror.example/"):
            self.download(response())
        self.assertEqual(self.http.call_args.args[0].full_url, "https://mirror.example/" + URL)

    def test_short_read_resumes_and_closes_writer_before_rename(self):
        self.download(response(b"abc", **{"Content-Length": "6"}),
                      response(b"def", 206, **{"Content-Range": "bytes 3-5/6", "Content-Length": "3"}))
        self.assertEqual(self.ranges(), [None, "bytes=3-"])

    def test_truncated_preserves_prefix_only(self):
        with self.assertRaises(EOFError):
            self.download(response(b"abc"))
        self.assertEqual(self.part.read_bytes(), b"abc")
        self.assertFalse(self.dest.exists())

    def test_range_ignored_replaces_prefix(self):
        self.part.write_bytes(b"xyz")
        self.download(response())
        self.assertEqual(self.ranges(), ["bytes=3-"])

    def test_bad_headers_and_oversized_body_never_published(self):
        for reply in (
            response(b"def", 206, **{"Content-Range": "bytes 0-2/6"}),
            response(b"def", 206, **{"Content-Range": "bytes 3-5/9"}),
            response(b"def", 206),
            response(DATA, **{"Content-Length": "3"}),
            response(DATA + b"!"),
        ):
            with self.subTest(headers=reply.headers):
                self.part.write_bytes(b"abc")
                with self.assertRaises(ValueError):
                    self.download(reply)
                self.assertFalse(self.dest.exists())
                self.assertFalse(self.part.exists())

    def test_416_restarts_cleanly(self):
        self.part.write_bytes(b"abc")
        self.download(HTTPError(URL, 416, "Range Not Satisfiable", {}, None), response())
        self.assertEqual(self.ranges(), ["bytes=3-", None])

    def test_complete_partial_recovers_without_request(self):
        self.part.write_bytes(DATA)
        self.download()
        self.http.assert_not_called()

    def test_wrong_digest_does_not_replace_existing_file(self):
        self.dest.write_bytes(b"oldold")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.download(response(b"xxxdef"))
        self.assertEqual(self.dest.read_bytes(), b"oldold")
        self.assertFalse(self.part.exists())

    def test_corrupt_partial_retries_from_zero(self):
        self.part.write_bytes(b"xxx")
        self.download(response(b"def", 206, **{"Content-Range": "bytes 3-5/6"}), response())
        self.assertEqual(self.ranges(), ["bytes=3-", None])

    def test_custom_vad_not_overwritten(self):
        vad = self.root / "silero_vad.onnx"
        vad.write_bytes(b"custom")
        with patch.object(setup, "MODEL_ROOT", self.root), self.assertRaises(RuntimeError):
            setup.install_vad()
        self.assertEqual(vad.read_bytes(), b"custom")
        self.http.assert_not_called()
