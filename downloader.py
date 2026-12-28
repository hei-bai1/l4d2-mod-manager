#!/usr/bin/env python3
"""Small, dependency-free, multi-connection HTTP file downloader for MOD DECK.

Implemented from scratch with Python's standard library. It uses HTTP Range
requests only when the server advertises a 206/total-length response; otherwise
it transparently falls back to one connection. Files are written to .part and
only renamed to their final name after a complete, size-checked download.
"""

from __future__ import annotations

import collections
import os
import re
import secrets
import threading
import time
import unicodedata
from datetime import datetime
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from image_sources import fetch_image, trusted_preview_url

USER_AGENT = "L4D2ModDeck/1.2 (local file downloader)"
DEFAULT_CONCURRENT_DOWNLOADS = 2
MAX_CONCURRENT_DOWNLOADS = 4
INVALID_WINDOWS = '<>:"/\\|?*'
RESERVED_WINDOWS = {
    "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10)),
}


class DownloadError(Exception):
    pass


class DownloadCancelled(Exception):
    pass


class _RangeRejected(Exception):
    pass


def sanitize_filename(name: str, fallback: str = "download.bin") -> str:
    name = unicodedata.normalize("NFC", str(name or "")).replace("\x00", "")
    name = name.replace("/", "_").replace("\\", "_").strip().strip(" .")
    for ch in INVALID_WINDOWS:
        name = name.replace(ch, "_")
    name = "".join(c for c in name if ord(c) >= 32)
    if not name:
        name = fallback
    if Path(name).stem.upper() in RESERVED_WINDOWS:
        name = "_" + name
    if len(name) > 180:
        stem, suffix = os.path.splitext(name)
        suffix = suffix[:24]
        name = stem[: 180 - len(suffix)].rstrip(" .") + suffix
    return name or fallback


def _filename_from_disposition(headers) -> str | None:
    raw = headers.get("Content-Disposition") if headers else None
    if not raw:
        return None
    try:
        msg = Message()
        msg["content-disposition"] = raw
        name = msg.get_filename()
        if name:
            return str(name)
    except Exception:
        pass
    match = re.search(r"(?i)filename\*?=(?:UTF-8''|[\"'])?([^\"';]+)", raw)
    return unquote(match.group(1)) if match else None


def _filename_from_url(url: str) -> str:
    path = unquote(urlsplit(url).path)
    name = path.rstrip("/").rsplit("/", 1)[-1] if path.rstrip("/") else ""
    return name or "download.bin"


def _iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _clamp_concurrency(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = DEFAULT_CONCURRENT_DOWNLOADS
    return max(1, min(MAX_CONCURRENT_DOWNLOADS, number))


class DownloadManager:
    def __init__(self, default_directory: Path | str, history_path: Path | str | None = None, max_concurrent: int = DEFAULT_CONCURRENT_DOWNLOADS):
        self.default_directory = Path(default_directory)
        self.history_path = Path(history_path) if history_path is not None else Path(__file__).resolve().parent / "history.jsonl"
        self.lock = threading.RLock()
        self.jobs: dict[str, dict] = {}
        self.reserved: set[str] = set()
        self._max_concurrent = _clamp_concurrency(max_concurrent)
        self._pending: collections.deque[str] = collections.deque()
        self._active: set[str] = set()
        self._sequence = 0

    # ------------------------------------------------------------- public API
    def start(self, url: str, directory: str | None = None, filename: str | None = None, connections: int = 64,
              origin: str = "manual", preview_url: str | None = None) -> dict:
        url = str(url or "").strip()
        if len(url) > 4096:
            raise DownloadError("下载地址过长。")
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise DownloadError("只支持 http:// 或 https:// 开头的下载地址。")
        preview = str(preview_url or "").strip()
        if len(preview) > 4096 or not trusted_preview_url(preview):
            preview = ""
        try:
            connections = int(connections)
        except (TypeError, ValueError):
            connections = 64
        # Match the scale of PCL's default downloader pool (its setting 63 is
        # added to 1 internally). Threads are opened adaptively, not all at once.
        connections = max(1, min(64, connections))
        raw_dir = str(directory or "").strip() or str(self.default_directory)
        folder = Path(os.path.expandvars(os.path.expanduser(raw_dir)))
        if not folder.is_absolute():
            folder = (Path.cwd() / folder).resolve()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DownloadError(f"无法创建保存目录：{exc}") from exc
        if not folder.is_dir():
            raise DownloadError("保存路径不是文件夹。")
        ident = secrets.token_hex(8)
        job = {
            "id": ident, "url": url, "directory": str(folder),
            "requested_filename": str(filename or "").strip() or None,
            "connections": connections, "status": "probing", "phase": "正在连接服务器…",
            "filename": None, "path": None, "bytes_downloaded": 0, "total_bytes": None,
            "percent": None, "speed_bps": 0, "threads_used": 0, "supports_range": False,
            "started_at": _iso_now(), "finished_at": None, "error": None,
            "elapsed_seconds": 0, "cancellable": True,
            "origin": str(origin or "manual").strip()[:32] or "manual",
            "preview_url": preview or None, "preview_filename": None, "preview_path": None,
            "preview_error": None,
            "_cancel": threading.Event(), "_part": None, "_final": None,
            "_preview_ready": None, "_preview_bytes": None, "_preview_fetch_error": None,
            "_sample_time": None, "_sample_bytes": 0, "_started_monotonic": None,
        }
        start_now = False
        with self.lock:
            self._sequence += 1
            job["_seq"] = self._sequence
            self.jobs[ident] = job
            if len(self._active) < self._max_concurrent:
                self._active.add(ident)
                start_now = True
            else:
                job.update(status="queued", phase="排队等待空闲下载位…")
                self._pending.append(ident)
        if start_now:
            self._launch([ident])
        return self.snapshot(ident)

    def snapshot(self, ident: str) -> dict:
        with self.lock:
            job = self.jobs.get(ident)
            if not job:
                raise DownloadError("找不到这个下载任务。")
            out = {k: v for k, v in job.items() if not k.startswith("_")}
            if job["status"] in {"downloading", "probing"} and job["_started_monotonic"]:
                out["elapsed_seconds"] = round(time.monotonic() - job["_started_monotonic"], 2)
            elif job["finished_at"] and job.get("_finished_monotonic"):
                out["elapsed_seconds"] = round(job["_finished_monotonic"] - (job["_started_monotonic"] or job["_finished_monotonic"]), 2)
            if job["status"] == "queued":
                waiting = [jid for jid in self._pending if self.jobs.get(jid, {}).get("status") == "queued"]
                out["queue_position"] = waiting.index(ident) + 1 if ident in waiting else None
            out["cancellable"] = job["status"] in {"probing", "queued", "downloading", "cancelling"}
            return out

    def list_jobs(self) -> dict:
        with self.lock:
            self._pending = collections.deque(jid for jid in self._pending if self.jobs.get(jid, {}).get("status") == "queued")
            jobs = [self.snapshot(job["id"]) for job in sorted(self.jobs.values(), key=lambda item: item.get("_seq", 0))]
            return {
                "jobs": jobs,
                "max_concurrent": self._max_concurrent,
                "active_count": sum(1 for job in self.jobs.values() if job["status"] in {"probing", "downloading", "cancelling"}),
                "queued_count": sum(1 for job in self.jobs.values() if job["status"] == "queued"),
            }

    def set_max_concurrent(self, value) -> int:
        limit = _clamp_concurrency(value)
        with self.lock:
            self._max_concurrent = limit
            starts = self._fill_slots_locked()
        self._launch(starts)
        return limit

    def clear_finished(self) -> int:
        with self.lock:
            finished = [ident for ident, job in self.jobs.items() if job["status"] in {"completed", "error", "cancelled"}]
            for ident in finished:
                self.jobs.pop(ident, None)
            return len(finished)

    def cancel(self, ident: str) -> dict:
        with self.lock:
            job = self.jobs.get(ident)
            if not job:
                raise DownloadError("找不到这个下载任务。")
            if job["status"] == "queued":
                job.update(status="cancelled", phase="已取消", finished_at=_iso_now(), cancellable=False,
                           _finished_monotonic=time.monotonic())
                return self.snapshot(ident)
            if job["status"] in {"probing", "downloading"}:
                job["phase"] = "正在取消…"
                job["status"] = "cancelling"
                job["_cancel"].set()
            return self.snapshot(ident)

    def cancel_all(self, wait_seconds: float = 3.0) -> None:
        with self.lock:
            for job in self.jobs.values():
                if job["status"] == "queued":
                    job.update(status="cancelled", phase="已取消", finished_at=_iso_now(), cancellable=False,
                               _finished_monotonic=time.monotonic())
                elif job["status"] in {"probing", "downloading"}:
                    job["status"] = "cancelling"
                    job["phase"] = "正在取消…"
                    job["_cancel"].set()
            self._pending.clear()
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            with self.lock:
                if not any(j["status"] in {"probing", "queued", "downloading", "cancelling"} for j in self.jobs.values()):
                    break
            time.sleep(0.05)

    # --------------------------------------------------------------- internals
    def _update(self, ident: str, **changes) -> None:
        with self.lock:
            self.jobs[ident].update(changes)

    def _allocate(self, directory: Path, filename: str) -> Path:
        filename = sanitize_filename(filename)
        stem, suffix = os.path.splitext(filename)
        with self.lock:
            n = 0
            while True:
                candidate = directory / (filename if n == 0 else f"{stem} ({n}){suffix}")
                key = str(candidate).lower()
                if not candidate.exists() and key not in self.reserved and not Path(str(candidate) + ".part").exists():
                    self.reserved.add(key)
                    return candidate
                n += 1

    def _release(self, path: Path | str | None) -> None:
        if not path:
            return
        with self.lock:
            self.reserved.discard(str(path).lower())

    def _progress_add(self, ident: str, amount: int) -> None:
        with self.lock:
            job = self.jobs[ident]
            job["bytes_downloaded"] += amount
            now = time.monotonic()
            if job["_sample_time"] is None:
                job["_sample_time"], job["_sample_bytes"] = now, job["bytes_downloaded"]
            elif now - job["_sample_time"] >= 0.2:
                speed = (job["bytes_downloaded"] - job["_sample_bytes"]) / max(now - job["_sample_time"], 0.001)
                job["speed_bps"] = max(0, int(speed))
                job["_sample_time"], job["_sample_bytes"] = now, job["bytes_downloaded"]
            if job["total_bytes"]:
                job["percent"] = min(100.0, job["bytes_downloaded"] * 100.0 / job["total_bytes"])

    def _request(self, url: str, extra: dict | None = None, method: str | None = None) -> Request:
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Encoding": "identity"}
        if extra:
            headers.update(extra)
        return Request(url, headers=headers, method=method)

    def _probe(self, job: dict) -> dict:
        url = job["url"]
        cancel = job["_cancel"]
        if cancel.is_set():
            raise DownloadCancelled()
        req = self._request(url, {"Range": "bytes=0-0"})
        try:
            with urlopen(req, timeout=20) as resp:
                if cancel.is_set():
                    raise DownloadCancelled()
                status = getattr(resp, "status", 200)
                headers = resp.headers
                final_url = resp.geturl()
                if status == 206:
                    match = re.match(r"bytes\s+0-0/(\d+)", headers.get("Content-Range", ""), re.I)
                    total = int(match.group(1)) if match else None
                    return {"final_url": final_url, "total": total, "supports": bool(match), "headers": headers}
                if status == 200:
                    cl = headers.get("Content-Length")
                    total = int(cl) if cl and cl.isdigit() else None
                    return {"final_url": final_url, "total": total, "supports": False, "headers": headers}
                raise DownloadError(f"服务器返回 HTTP {status}。")
        except HTTPError as exc:
            # A zero-byte resource answers 416 to bytes=0-0 with "bytes */0".
            if exc.code == 416 and re.search(r"bytes\s+\*/0\s*$", exc.headers.get("Content-Range", ""), re.I):
                return {"final_url": exc.geturl() or url, "total": 0, "supports": False, "headers": exc.headers}
            raise DownloadError(f"下载地址返回 HTTP {exc.code}（{exc.reason}）。") from exc
        except URLError as exc:
            raise DownloadError(f"无法连接下载服务器：{exc.reason}") from exc
        except TimeoutError as exc:
            raise DownloadError("连接下载服务器超时。") from exc

    def _run(self, ident: str) -> None:
        job = self.jobs[ident]
        cancel = job["_cancel"]
        try:
            self._begin_preview(job)
            probe = self._probe(job)
            final_url = probe["final_url"]
            if urlsplit(final_url).scheme.lower() not in {"http", "https"}:
                raise DownloadError("重定向后的地址不是 HTTP/HTTPS。")
            headers = probe["headers"]
            requested = job.get("requested_filename")
            derived = _filename_from_disposition(headers) or _filename_from_url(final_url)
            filename = sanitize_filename(requested or derived)
            final = self._allocate(Path(job["directory"]), filename)
            part = Path(str(final) + ".part")
            with self.lock:
                job.update(filename=final.name, path=str(final), _part=str(part), _final=str(final),
                           total_bytes=probe["total"], supports_range=bool(probe["supports"] and probe["total"]))
            if cancel.is_set():
                raise DownloadCancelled()
            if probe["total"] == 0:
                part.write_bytes(b"")
                os.replace(part, final)
                self._release(final)
                finished = time.monotonic()
                with self.lock:
                    job.update(status="completed", phase="下载完成", percent=100.0, finished_at=_iso_now(),
                               _finished_monotonic=finished, speed_bps=0, bytes_downloaded=0, _started_monotonic=finished)
                return
            with self.lock:
                job.update(status="downloading", phase="正在下载…", _started_monotonic=time.monotonic(),
                           _sample_time=None, _sample_bytes=0)
            if probe["supports"] and probe["total"] and job["connections"] > 1 and probe["total"] >= 1024 * 1024:
                try:
                    self._download_multi(job, final_url, probes_total=probe["total"])
                except _RangeRejected:
                    # Server contradicted its probe: restart safely as one stream.
                    with self.lock:
                        job.update(bytes_downloaded=0, percent=0.0, speed_bps=0, threads_used=1,
                                   supports_range=False, _sample_time=None, _sample_bytes=0)
                    self._download_single(job, final_url)
            else:
                self._download_single(job, final_url)
            downloaded = job["bytes_downloaded"]
            if job["total_bytes"] is not None and downloaded != job["total_bytes"]:
                raise DownloadError(f"下载大小不一致：期望 {job['total_bytes']} 字节，实际 {downloaded} 字节。")
            if not part.is_file() or part.stat().st_size != downloaded:
                raise DownloadError("临时文件大小核对失败，下载未完成。")
            os.replace(part, final)
            self._save_preview(job, final)
            finished = time.monotonic()
            elapsed = max(finished - (job["_started_monotonic"] or finished), 0.001)
            with self.lock:
                job.update(status="completed", phase="下载完成", percent=100.0, finished_at=_iso_now(),
                           _finished_monotonic=finished, speed_bps=int(downloaded / elapsed),
                           elapsed_seconds=round(elapsed, 2), total_bytes=downloaded)
            self._release(final)
            self._log(job)
        except DownloadCancelled:
            self._cleanup(job)
            with self.lock:
                job.update(status="cancelled", phase="已取消", finished_at=_iso_now(), cancellable=False)
            self._release(job.get("_final"))
        except Exception as exc:
            self._cleanup(job)
            message = str(exc) if isinstance(exc, DownloadError) else f"{type(exc).__name__}: {exc}"
            with self.lock:
                job.update(status="error", phase="下载失败", error=message, finished_at=_iso_now(), cancellable=False)
            self._release(job.get("_final"))

    def _begin_preview(self, job: dict) -> None:
        """Fetch the Workshop preview in parallel with the VPK download."""
        url = job.get("preview_url")
        if not url:
            return
        ready = threading.Event()
        with self.lock:
            job["_preview_ready"] = ready

        def worker() -> None:
            data = None
            error = ""
            try:
                fetched = fetch_image(url, timeout=4)
                if fetched is None:
                    error = "工坊预览图暂时不可用，管理器会按需再次获取。"
                elif fetched[0][:3] != b"\xff\xd8\xff":
                    error = "工坊预览图不是 JPEG，未随 VPK 保存。"
                else:
                    data = fetched[0]
            except Exception:
                error = "获取工坊预览图失败，管理器会按需再次获取。"
            with self.lock:
                job["_preview_bytes"] = data
                job["_preview_fetch_error"] = error
            ready.set()

        threading.Thread(target=worker, name=f"preview-{job['id']}", daemon=True).start()

    def _save_preview(self, job: dict, final: Path) -> None:
        """Save the Workshop preview next to a completed VPK when available."""
        preview_url = job.get("preview_url")
        if not preview_url or final.suffix.lower() != ".vpk":
            return
        ready = job.get("_preview_ready")
        if ready is not None and not ready.wait(0.5):
            with self.lock:
                job.update(preview_error="缩略图仍在后台获取；管理器会按需补取。")
            return
        with self.lock:
            data = job.get("_preview_bytes")
            fetch_error = job.get("_preview_fetch_error") or ""
        if not data:
            if fetch_error:
                with self.lock:
                    job.update(preview_error=fetch_error)
            return
        target = final.with_suffix(".jpg")
        if target.is_file():
            try:
                with target.open("rb") as handle:
                    valid = handle.read(3) == b"\xff\xd8\xff"
            except OSError:
                valid = False
            with self.lock:
                if valid:
                    job.update(preview_filename=target.name, preview_path=str(target), preview_error=None)
                else:
                    job.update(preview_error="同名缩略图已存在但不是 JPEG，未覆盖。")
            return
        part = Path(str(target) + ".part")
        try:
            part.write_bytes(data)
            os.replace(part, target)
            with self.lock:
                job.update(preview_filename=target.name, preview_path=str(target), preview_error=None)
        except OSError as exc:
            with self.lock:
                job.update(preview_error=f"保存缩略图失败：{exc}")
        finally:
            try:
                if part.exists():
                    part.unlink()
            except OSError:
                pass

    def _launch(self, idents: list[str]) -> None:
        for ident in idents:
            thread = threading.Thread(target=self._worker, args=(ident,), name=f"download-{ident}", daemon=True)
            try:
                thread.start()
            except Exception as exc:
                with self.lock:
                    self._active.discard(ident)
                    job = self.jobs.get(ident)
                    if job:
                        job.update(status="error", phase="下载失败", error=f"无法启动下载线程：{exc}",
                                   finished_at=_iso_now(), cancellable=False)
                    starts = self._fill_slots_locked()
                self._launch(starts)

    def _worker(self, ident: str) -> None:
        try:
            self._run(ident)
        finally:
            with self.lock:
                self._active.discard(ident)
                starts = self._fill_slots_locked()
            self._launch(starts)

    def _fill_slots_locked(self) -> list[str]:
        starts: list[str] = []
        while len(self._active) < self._max_concurrent and self._pending:
            ident = self._pending.popleft()
            job = self.jobs.get(ident)
            if not job or job.get("status") != "queued":
                continue
            job.update(status="probing", phase="正在连接服务器…")
            self._active.add(ident)
            starts.append(ident)
        return starts

    def _cleanup(self, job: dict) -> None:
        part = job.get("_part")
        if part:
            try:
                Path(part).unlink(missing_ok=True)
            except OSError:
                pass

    def _log(self, job: dict) -> None:
        try:
            import json
            parts = urlsplit(job["url"])
            host = parts.hostname or ""
            if parts.port:
                host += f":{parts.port}"
            # Do not persist signed query strings or embedded credentials.
            safe_url = urlunsplit((parts.scheme, host, parts.path, "", ""))
            with self.history_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"time": _iso_now(), "action": "download", "url": safe_url, "path": job["path"], "bytes": job["total_bytes"]}, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _download_multi(self, job: dict, url: str, probes_total: int) -> None:
        ident = job["id"]
        part = Path(job["_part"])
        total = probes_total
        part.write_bytes(b"")
        with part.open("r+b") as f:
            f.truncate(total)
        with self.lock:
            job.update(threads_used=1, supports_range=True)

        # Adaptive segmented downloading, implemented independently from PCL's
        # VB.NET code but following the same high-level strategy:
        #   * start with one connection;
        #   * if aggregate speed is below the adaptive target, cut the last 40%
        #     of the largest unfinished remainder off and fetch it on a new link;
        #   * grow up to the caller's maximum (64 by default in the UI).
        # DONE is byte offsets in one preallocated part file; HTTP Range requests
        # are open-ended (bytes=pos-) and each worker only reads to its current
        # mutable segment end, so a split never races with an in-flight read.
        read_chunk = 16 * 1024
        min_piece = 256 * 1024
        initial_speed_target = 256 * 1024
        cond = threading.Condition()
        abort = threading.Event()
        segments: list[dict] = []
        workers: list[threading.Thread] = []
        shared_error: dict = {"exc": None}

        def stop_with(exc: BaseException) -> None:
            with cond:
                if shared_error["exc"] is None or isinstance(shared_error["exc"], DownloadCancelled):
                    shared_error["exc"] = exc
                abort.set()
                cond.notify_all()

        def worker(seg: dict) -> None:
            failures = 0
            try:
                while True:
                    if abort.is_set():
                        return
                    if job["_cancel"].is_set():
                        raise DownloadCancelled()
                    with cond:
                        seg["reading_to"] = None
                        if seg["pos"] > seg["end"]:
                            seg["state"] = "finished"
                            cond.notify_all()
                            return
                        seg["state"] = "connecting" if seg["done"] == 0 and failures == 0 else ("retrying" if failures else "downloading")
                        pos = seg["pos"]
                    try:
                        req = self._request(url, {"Range": f"bytes={pos}-"})
                        with urlopen(req, timeout=25) as resp:
                            if getattr(resp, "status", None) != 206:
                                raise _RangeRejected()
                            cr = resp.headers.get("Content-Range", "")
                            match = re.match(r"bytes\s+(\d+)-(\d+)/(\d+)", cr)
                            if not match or int(match.group(1)) != pos or int(match.group(3)) != total:
                                raise DownloadError("服务器返回了错误的分段范围。")
                            with part.open("r+b", buffering=0) as fh:
                                fh.seek(pos)
                                while True:
                                    with cond:
                                        if abort.is_set():
                                            return
                                        if job["_cancel"].is_set():
                                            raise DownloadCancelled()
                                        current = seg["pos"]
                                        end = seg["end"]
                                        if current > end:
                                            seg["reading_to"] = None
                                            seg["state"] = "finished"
                                            cond.notify_all()
                                            return
                                        limit = min(end, current + read_chunk - 1)
                                        seg["reading_to"] = limit
                                    chunk = resp.read(limit - current + 1)
                                    if not chunk:
                                        raise DownloadError("下载连接提前中断。")
                                    written = fh.write(chunk)
                                    with cond:
                                        seg["pos"] += written
                                        seg["done"] += written
                                        seg["reading_to"] = None
                                        seg["state"] = "downloading"
                                        seg["last_data"] = time.monotonic()
                                        cond.notify_all()
                                    self._progress_add(ident, written)
                                    failures = 0
                    except DownloadCancelled:
                        with cond:
                            seg["reading_to"] = None
                        stop_with(DownloadCancelled())
                        return
                    except _RangeRejected as exc:
                        with cond:
                            seg["reading_to"] = None
                        stop_with(exc)
                        return
                    except Exception as exc:
                        with cond:
                            seg["reading_to"] = None
                            if abort.is_set():
                                return
                            if job["_cancel"].is_set():
                                stop_with(DownloadCancelled())
                                return
                            seg["state"] = "retrying"
                            cond.notify_all()
                        failures += 1
                        if failures >= 4:
                            stop_with(DownloadError(f"分段下载失败（已重试3次）：{getattr(exc, 'reason', exc)}"))
                            return
                        time.sleep(min(0.5 * failures, 2.0))
            except BaseException as exc:  # keep worker failures visible to coordinator
                stop_with(exc)

        def spawn(start: int, end: int) -> None:
            seg = {"id": len(segments) + 1, "start": start, "end": end, "pos": start, "done": 0,
                   "state": "connecting", "reading_to": None, "last_data": None}
            segments.append(seg)
            thread = threading.Thread(target=worker, args=(seg,), name=f"download-{ident}-{seg['id']}", daemon=True)
            workers.append(thread)
            with self.lock:
                job["threads_used"] = max(job.get("threads_used", 0), len(workers))
            thread.start()

        spawn(0, total - 1)
        speed_samples: collections.deque = collections.deque(maxlen=10)
        speed_target = initial_speed_target
        last_sample_time = time.monotonic()
        last_sample_bytes = 0
        with cond:
            while True:
                if shared_error["exc"] is not None:
                    break
                if job["_cancel"].is_set():
                    shared_error["exc"] = DownloadCancelled()
                    abort.set()
                    cond.notify_all()
                    break
                unfinished = [s for s in segments if s["pos"] <= s["end"]]
                if not unfinished and not any(t.is_alive() for t in workers):
                    break
                now = time.monotonic()
                if now - last_sample_time >= 0.10:
                    with self.lock:
                        downloaded_now = job["bytes_downloaded"]
                    elapsed = max(now - last_sample_time, 0.001)
                    speed = max(0, int((downloaded_now - last_sample_bytes) / elapsed))
                    last_sample_time, last_sample_bytes = now, downloaded_now
                    speed_samples.append(speed)
                    # Once enough samples exist, lift the target to 85% of the
                    # recent average (same stabilizing idea as PCL's manager).
                    if len(speed_samples) >= 10:
                        speed_target = max(speed_target, int(sum(speed_samples) / len(speed_samples) * 0.85))
                    with self.lock:
                        job["speed_bps"] = speed
                    active_downloading = sum(1 for s in segments if s["state"] == "downloading" and s["pos"] <= s["end"])
                    preparing = sum(1 for s in segments if s["state"] in {"connecting", "retrying"} and s["pos"] <= s["end"])
                    live = sum(1 for t in workers if t.is_alive())
                    if live < job["connections"] and speed < speed_target and preparing <= active_downloading:
                        donor = None
                        donor_base = 0
                        donor_remaining = 0
                        for s in unfinished:
                            base = max(s["pos"], (s["reading_to"] + 1) if s["reading_to"] is not None else s["pos"])
                            remaining = s["end"] - base + 1
                            if remaining >= min_piece and remaining > donor_remaining:
                                donor, donor_base, donor_remaining = s, base, remaining
                        if donor is not None:
                            split = donor["end"] - int(donor_remaining * 0.40)
                            split = max(split, donor_base)
                            if split <= donor["end"]:
                                old_end = donor["end"]
                                donor["end"] = split - 1
                                spawn(split, old_end)
                                cond.notify_all()
                cond.wait(timeout=0.035)
        with cond:
            abort.set()
            cond.notify_all()
        for thread in workers:
            thread.join(timeout=3.0)
        if shared_error["exc"] is not None:
            raise shared_error["exc"]
        if self.jobs[ident]["bytes_downloaded"] != total:
            raise DownloadError("分段下载的字节总数与文件大小不一致。")

    def _download_single(self, job: dict, url: str) -> None:
        part = Path(job["_part"])
        with self.lock:
            job.update(threads_used=1)
        try:
            with urlopen(self._request(url), timeout=30) as resp:
                total = job["total_bytes"]
                if total is None:
                    cl = resp.headers.get("Content-Length")
                    total = int(cl) if cl and cl.isdigit() else None
                    with self.lock:
                        job["total_bytes"] = total
                with part.open("wb") as f:
                    while True:
                        if job["_cancel"].is_set():
                            raise DownloadCancelled()
                        chunk = resp.read(262144)
                        if not chunk:
                            break
                        f.write(chunk)
                        self._progress_add(job["id"], len(chunk))
        except (DownloadCancelled, _RangeRejected):
            raise
        except DownloadError:
            raise
        except Exception as exc:
            if job["_cancel"].is_set():
                raise DownloadCancelled()
            raise DownloadError(f"下载中断：{getattr(exc, 'reason', exc)}") from exc
