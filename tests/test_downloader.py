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
from unittest import mock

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

    def manager(self, max_concurrent: int = 2) -> DownloadManager:
        mgr = DownloadManager(self.root / "default", history_path=self.root / "history.jsonl", max_concurrent=max_concurrent)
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

    def test_queue_runs_only_the_configured_number_of_jobs_and_starts_waiters(self):
        mgr = self.manager(max_concurrent=2)
        out = self.root / "queue-out"
        gate = threading.Event()
        two_started = threading.Event()
        started = []
        lock = threading.Lock()

        def fake_run(ident):
            with lock:
                started.append(ident)
                if len(started) == 2:
                    two_started.set()
            gate.wait(5)
            mgr._update(ident, status="completed", phase="下载完成", percent=100.0, finished_at="test")

        with mock.patch.object(mgr, "_run", side_effect=fake_run):
            ids = [mgr.start(f"http://example.test/{i}.vpk", directory=str(out), filename=f"{i}.vpk", origin="batch")["id"] for i in range(3)]
            self.assertTrue(two_started.wait(3), "first two queued jobs did not start")
            self.assertEqual(len(started), 2)
            third = mgr.snapshot(ids[2])
            self.assertEqual(third["status"], "queued")
            self.assertEqual(third["queue_position"], 1)
            listing = mgr.list_jobs()
            self.assertEqual(listing["max_concurrent"], 2)
            self.assertEqual(listing["queued_count"], 1)
            self.assertEqual([job["id"] for job in listing["jobs"] if job["status"] == "queued"], [ids[2]])
            self.assertEqual(listing["jobs"][-1]["origin"], "batch")
            gate.set()
            deadline = time.time() + 3
            while time.time() < deadline and mgr.snapshot(ids[2])["status"] != "completed":
                time.sleep(0.03)
            self.assertEqual(mgr.snapshot(ids[2])["status"], "completed")
            self.assertEqual(set(started), set(ids))
            self.assertEqual(mgr.list_jobs()["queued_count"], 0)

    def test_cancelling_a_queued_job_is_immediate_and_raising_concurrency_starts_another(self):
        mgr = self.manager(max_concurrent=1)
        out = self.root / "queue-cancel-out"
        gate = threading.Event()
        one_started = threading.Event()
        two_started = threading.Event()
        started = []
        lock = threading.Lock()

        def fake_run(ident):
            with lock:
                started.append(ident)
                if len(started) == 1:
                    one_started.set()
                if len(started) == 2:
                    two_started.set()
            gate.wait(5)
            mgr._update(ident, status="cancelled", phase="已取消", finished_at="test")

        with mock.patch.object(mgr, "_run", side_effect=fake_run):
            first = mgr.start("http://example.test/first.vpk", directory=str(out))["id"]
            second = mgr.start("http://example.test/second.vpk", directory=str(out))["id"]
            third = mgr.start("http://example.test/third.vpk", directory=str(out))["id"]
            self.assertTrue(one_started.wait(3))
            self.assertEqual(mgr.snapshot(second)["status"], "queued")
            cancelled = mgr.cancel(second)
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertEqual(mgr.snapshot(third)["queue_position"], 1)
            self.assertEqual(mgr.set_max_concurrent(2), 2)
            self.assertTrue(two_started.wait(3), "raising concurrency did not start a waiting job")
            self.assertNotIn(second, started)
            self.assertIn(third, started)
            gate.set()
            deadline = time.time() + 3
            while time.time() < deadline and any(mgr.snapshot(ident)["status"] not in {"completed", "error", "cancelled"} for ident in (first, third)):
                time.sleep(0.03)
            self.assertEqual(mgr.snapshot(first)["status"], "cancelled")
            self.assertEqual(mgr.snapshot(third)["status"], "cancelled")
            removed = mgr.clear_finished()
            self.assertGreaterEqual(removed, 3)
            self.assertEqual(mgr.list_jobs()["jobs"], [])

    def test_workshop_preview_is_saved_next_to_vpk_and_failures_do_not_fail_the_download(self):
        payload = b"VPK-PREVIEW-TEST" * 800
        base = self.serve(payload, False)
        mgr = self.manager()
        out = self.root / "preview-out"
        preview = b"\xff\xd8\xff\xe0workshop-preview"
        preview_url = "https://images.steamusercontent.com/ugc/123/preview.jpg"
        with mock.patch("downloader.fetch_image", return_value=(preview, "https://cdn.steamusercontent.com/ugc/123/preview.jpg")) as fetch:
            job = mgr.start(base + "/mod", directory=str(out), filename="mod.vpk", connections=1,
                            origin="workshop", preview_url=preview_url)
            done = self.wait_done(mgr, job["id"])
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual((out / "mod.vpk").read_bytes(), payload)
        self.assertEqual((out / "mod.jpg").read_bytes(), preview)
        self.assertEqual(done["preview_filename"], "mod.jpg")
        self.assertEqual(Path(done["preview_path"]), out / "mod.jpg")
        self.assertEqual(done["preview_error"], None)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[0], preview_url)
        self.assertEqual(fetch.call_args.kwargs.get("timeout"), 4)

        # A preview failure leaves the VPK successful and never creates a partial jpg.
        with mock.patch("downloader.fetch_image", return_value=None):
            job = mgr.start(base + "/mod2", directory=str(out), filename="no-preview.vpk", connections=1,
                            origin="workshop", preview_url=preview_url)
            failed = self.wait_done(mgr, job["id"])
        self.assertEqual(failed["status"], "completed", failed)
        self.assertTrue((out / "no-preview.vpk").is_file())
        self.assertFalse((out / "no-preview.jpg").exists())
        self.assertTrue(failed["preview_error"])

        # Untrusted preview URLs are dropped before any network request.
        with mock.patch("downloader.fetch_image") as forbidden:
            job = mgr.start(base + "/mod3", directory=str(out), filename="untrusted.vpk", connections=1,
                            preview_url="http://evil.example/preview.jpg")
            done = self.wait_done(mgr, job["id"])
            forbidden.assert_not_called()
        self.assertEqual(done["status"], "completed", done)
        self.assertIsNone(done["preview_url"])
        self.assertFalse((out / "untrusted.jpg").exists())

    def test_slow_preview_fetch_never_holds_the_vpk_job_at_100_percent(self):
        base = self.serve(b"VPK-SLOW-PREVIEW" * 500, False)
        mgr = self.manager()
        out = self.root / "slow-preview-out"
        entered = threading.Event()
        release = threading.Event()

        def slow_fetch(url, timeout=0):
            entered.set()
            release.wait(5)
            return (b"\xff\xd8\xff\xe0late-preview", "https://cdn.steamusercontent.com/ugc/1/p.jpg")

        with mock.patch("downloader.fetch_image", side_effect=slow_fetch):
            job = mgr.start(base + "/slow", directory=str(out), filename="slow.vpk", connections=1,
                            origin="batch", preview_url="https://images.steamusercontent.com/ugc/1/p.jpg")
            self.assertTrue(entered.wait(2), "preview worker did not start")
            started = time.time()
            done = self.wait_done(mgr, job["id"], timeout=3)
            elapsed = time.time() - started
            release.set()
            time.sleep(0.05)
        self.assertEqual(done["status"], "completed", done)
        self.assertLess(elapsed, 2.5, "VPK job waited for the slow preview source")
        self.assertTrue((out / "slow.vpk").is_file())
        self.assertFalse((out / "slow.jpg").exists())
        self.assertIn("后台", done["preview_error"] or "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
