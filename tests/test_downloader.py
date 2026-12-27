from __future__ import annotations

import hashlib
import random
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from downloader import DownloadError, DownloadManager, sanitize_filename  # noqa: E402


class TestServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        server = self.server
        if self.path.startswith("/missing"):
            body = b"not found"
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        slow = self.path.startswith("/slow")
        data = server.payload
        rng = self.headers.get("Range")
        server.requests.append(rng)
        if server.support_range and rng:
            start_s, end_s = rng.replace("bytes=", "").split("-", 1)
            start = int(start_s)
            end = int(end_s) if end_s else len(data) - 1
            end = min(end, len(data) - 1)
            chunk = data[start:end + 1]
            self.send_response(206)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Content-Disposition", 'attachment; filename="server name.vpk"')
            self.end_headers()
            try:
                delay = server.range_delay
                if delay:
                    for pos in range(0, len(chunk), 16384):
                        self.wfile.write(chunk[pos:pos + 16384])
                        self.wfile.flush()
                        time.sleep(delay)
                else:
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", 'attachment; filename="server name.vpk"')
        if server.support_range:
            self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        try:
            if slow:
                for pos in range(0, len(data), 16384):
                    self.wfile.write(data[pos:pos + 16384])
                    self.wfile.flush()
                    time.sleep(0.03)
            else:
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return


class DownloaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.servers = []
        self.managers = []

    def tearDown(self):
        for manager in self.managers:
            manager.cancel_all(wait_seconds=1)
        for server in self.servers:
            server.shutdown()
            server.server_close()
            server.thread.join(timeout=2)
        self.tmp.cleanup()

    def serve(self, payload: bytes, supports_range: bool) -> str:
        server = TestServer(("127.0.0.1", 0), Handler)
        server.payload = payload
        server.support_range = supports_range
        server.requests = []
        server.range_delay = 0
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        thread.start()
        server.thread = thread
        self.servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def manager(self) -> DownloadManager:
        mgr = DownloadManager(self.root / "default", history_path=self.root / "history.jsonl")
        self.managers.append(mgr)
        return mgr

    def wait_done(self, mgr: DownloadManager, ident: str, timeout: float = 15) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            snap = mgr.snapshot(ident)
            if snap["status"] in {"completed", "error", "cancelled"}:
                return snap
            time.sleep(0.04)
        self.fail(f"download did not finish: {mgr.snapshot(ident)}")

    def test_sanitize_blocks_paths_and_invalid_names(self):
        self.assertEqual(sanitize_filename("../../evil?.vpk"), "_.._evil_.vpk")
        self.assertNotIn("/", sanitize_filename("a/b\\c:d*.bin"))
        self.assertEqual(sanitize_filename("CON.txt"), "_CON.txt")
        self.assertLessEqual(len(sanitize_filename("a" * 500 + ".vpk")), 180)

    def test_fast_range_download_verifies_bytes(self):
        rnd = random.Random(42)
        payload = rnd.randbytes(3 * 1024 * 1024 + 123)
        base = self.serve(payload, True)
        mgr = self.manager()
        out = self.root / "out"
        job = mgr.start(base + "/archive", directory=str(out), filename="加速 测试.vpk", connections=999)
        self.assertEqual(job["connections"], 64)
        done = self.wait_done(mgr, job["id"])
        self.assertEqual(done["status"], "completed", done)
        self.assertTrue(done["supports_range"])
        self.assertEqual(done["bytes_downloaded"], len(payload))
        self.assertEqual(done["percent"], 100.0)
        self.assertGreater(done["speed_bps"], 0)
        target = out / "加速 测试.vpk"
        self.assertEqual(target.read_bytes(), payload)
        self.assertFalse((out / "加速 测试.vpk.part").exists())
        # A fast first connection need not fan out; adaptive growth occurs only
        # when aggregate speed is below the target.
        self.assertGreaterEqual(done["threads_used"], 1)
        self.assertGreaterEqual(len(self.servers[0].requests), 2)

    def test_slow_single_connection_adaptively_splits_tail(self):
        payload = random.Random(31415).randbytes(3 * 1024 * 1024 + 891)
        base = self.serve(payload, True)
        self.servers[0].range_delay = 0.08  # ~200 KB/s per connection
        mgr = self.manager()
        out = self.root / "adaptive"
        job = mgr.start(base + "/adaptive", directory=str(out), filename="adaptive.bin", connections=8)
        done = self.wait_done(mgr, job["id"], 25)
        self.assertEqual(done["status"], "completed", done)
        self.assertGreaterEqual(done["threads_used"], 3)
        self.assertLessEqual(done["threads_used"], 8)
        self.assertEqual((out / "adaptive.bin").read_bytes(), payload)
        self.assertFalse((out / "adaptive.bin.part").exists())
        # First probe + initial open-ended request + at least two split requests.
        self.assertGreaterEqual(len(self.servers[0].requests), 4)

    def test_cancel_adaptive_multi_connection_cleans_part_file(self):
        payload = random.Random(2718).randbytes(3 * 1024 * 1024)
        base = self.serve(payload, True)
        self.servers[0].range_delay = 0.08
        mgr = self.manager()
        out = self.root / "cancel-adaptive"
        job = mgr.start(base + "/slow-adaptive.bin", directory=str(out), filename="slow-adaptive.bin", connections=8)
        deadline = time.time() + 6
        snap = mgr.snapshot(job["id"])
        while time.time() < deadline and not (snap["threads_used"] >= 2 and snap["bytes_downloaded"] > 0):
            time.sleep(0.04)
            snap = mgr.snapshot(job["id"])
        self.assertGreaterEqual(snap["threads_used"], 2)
        self.assertEqual(snap["status"], "downloading")
        mgr.cancel(job["id"])
        done = self.wait_done(mgr, job["id"], 6)
        self.assertEqual(done["status"], "cancelled", done)
        self.assertEqual(list(out.glob("*")), [])

    def test_fallback_to_single_stream_when_range_ignored(self):
        payload = random.Random(7).randbytes(1024 * 1024 + 57)
        base = self.serve(payload, False)
        mgr = self.manager()
        out = self.root / "fallback"
        job = mgr.start(base + "/file", directory=str(out), filename="fallback.vpk", connections=8)
        done = self.wait_done(mgr, job["id"])
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(done["threads_used"], 1)
        self.assertFalse(done["supports_range"])
        self.assertEqual((out / "fallback.vpk").read_bytes(), payload)

    def test_server_filename_and_default_directory(self):
        payload = b"small server-named file" * 100
        base = self.serve(payload, True)
        mgr = self.manager()
        job = mgr.start(base + "/download?id=7", connections=1)
        done = self.wait_done(mgr, job["id"])
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(done["filename"], "server name.vpk")
        self.assertEqual((Path(done["directory"]) / "server name.vpk").read_bytes(), payload)

    def test_existing_name_never_overwritten(self):
        payload = b"new content"
        base = self.serve(payload, True)
        out = self.root / "existing"
        out.mkdir()
        (out / "same.bin").write_bytes(b"old content")
        mgr = self.manager()
        job = mgr.start(base + "/x", directory=str(out), filename="same.bin", connections=1)
        done = self.wait_done(mgr, job["id"])
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(done["filename"], "same (1).bin")
        self.assertEqual((out / "same.bin").read_bytes(), b"old content")
        self.assertEqual((out / "same (1).bin").read_bytes(), payload)

    def test_cancel_removes_partial_file(self):
        payload = random.Random(99).randbytes(8 * 1024 * 1024)
        base = self.serve(payload, False)
        mgr = self.manager()
        out = self.root / "cancel"
        job = mgr.start(base + "/slow.bin", directory=str(out), filename="slow.bin", connections=4)
        deadline = time.time() + 5
        while time.time() < deadline and mgr.snapshot(job["id"])["bytes_downloaded"] == 0:
            time.sleep(0.03)
        mgr.cancel(job["id"])
        done = self.wait_done(mgr, job["id"], 5)
        self.assertEqual(done["status"], "cancelled", done)
        self.assertFalse((out / "slow.bin").exists())
        self.assertFalse((out / "slow.bin.part").exists())

    def test_http_error_is_reported_and_leaves_no_file(self):
        base = self.serve(b"x", True)
        mgr = self.manager()
        out = self.root / "err"
        job = mgr.start(base + "/missing", directory=str(out), filename="bad.vpk")
        done = self.wait_done(mgr, job["id"])
        self.assertEqual(done["status"], "error")
        self.assertIn("404", done["error"])
        self.assertEqual(list(out.glob("*")), [])

    def test_invalid_schemes_rejected(self):
        mgr = self.manager()
        for url in ("file:///etc/passwd", "ftp://example.com/a", "", "javascript:alert(1)"):
            with self.assertRaises(DownloadError):
                mgr.start(url)


if __name__ == "__main__":
    unittest.main(verbosity=2)
