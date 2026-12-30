#!/usr/bin/env python3
"""Local-only web GUI server for the L4D2 mod manager (standard library only)."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from auto_organize import LibraryOrganizer
from crash_diag import CrashDiagnostics
from downloader import DownloadError, DownloadManager
from game_launcher import GameLaunchError, launch_game
from game_paths import inspect_game_root
from local_mods import LocalModFinder, StorageError, StorageSettings
from mod_delete import ModDeleter
from mod_details import ModInspector
from first_run import SetupError, create_initial_catalog, detect_l4d2, rebind_catalog
from manager_core import ManagerError, ModManagerCore, default_game_running
from mod_control import ModControl
from workshop import WorkshopClient, WorkshopError, resolve_download_source

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
CATALOG_PATH = HERE / "catalog.json"
CATALOG = CORE = DOWNLOADER = CRASH_DIAG = MOD_CONTROL = WORKSHOP = None
STORAGE = StorageSettings(HERE, HERE / "catalog.json", HERE / "storage_settings.json")
LOCAL_MODS = LocalModFinder(STORAGE, HERE / "catalog.json", HERE)
MOD_DELETE = ModDeleter(HERE / "catalog.json", HERE, HERE / "history.jsonl")
MOD_INFO = ModInspector(HERE / "catalog.json", HERE / "workshop_cache.json")
TOKEN_FILE = HERE / "session.token"
RUNTIME_READY = False


def load_runtime() -> bool:
    """Load an initialized installation; a fresh release starts in setup mode."""
    global CATALOG, CORE, DOWNLOADER, CRASH_DIAG, MOD_CONTROL, WORKSHOP, RUNTIME_READY
    try:
        catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        if catalog.get("schema") != 2 or not isinstance(catalog.get("schemes"), list):
            raise ValueError("unsupported catalog")
        CATALOG = catalog
        CORE = ModManagerCore(CATALOG, history_path=HERE / "history.jsonl")
        DOWNLOADER = DownloadManager(CATALOG.get("inbox_path") or (HERE / "downloads"))
        try:
            DOWNLOADER.set_max_concurrent(STORAGE.get().get("download_concurrency", 2))
        except Exception:
            pass
        CRASH_DIAG = CrashDiagnostics(Path(CATALOG["addons_root"]).parent.parent, HERE, CATALOG_PATH, HERE / "analysis_cache.json")
        MOD_CONTROL = ModControl(CATALOG_PATH, HERE / "analysis_cache.json")
        WORKSHOP = WorkshopClient(CATALOG_PATH, HERE / "workshop_cache.json")
        RUNTIME_READY = True
        return True
    except (OSError, ValueError, KeyError, TypeError):
        RUNTIME_READY = False
        return False


def load_or_create_token() -> str:
    """Keep the local CSRF token stable so an already-open tab survives a restart."""
    try:
        existing = TOKEN_FILE.read_text(encoding="ascii").strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{32,128}", existing):
            return existing
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    try:
        TOKEN_FILE.write_text(token, encoding="ascii")
    except OSError:
        pass
    return token


TOKEN = load_or_create_token()
SERVER: ThreadingHTTPServer | None = None
APP_VERSION = "2.13.15"
RUNTIME_READY = load_runtime()


def reload_core() -> None:
    global CATALOG, CORE
    CATALOG = json.loads((HERE / "catalog.json").read_text(encoding="utf-8"))
    CORE = ModManagerCore(CATALOG, history_path=HERE / "history.jsonl")


class ManagerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        exc = sys.exc_info()[1]
        # Browsers routinely reset pooled keep-alive sockets when a page closes.
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


def say(text: str) -> None:
    if sys.stdout is not None:
        try:
            print(text, flush=True)
        except Exception:
            pass


class Handler(BaseHTTPRequestHandler):
    server_version = "L4D2ModManager/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        # Quiet polling traffic; only write actionable server messages.
        if self.path.startswith("/api/state") or self.path.startswith("/api/ping"):
            return
        say(f"[{self.log_date_time_string()}] {fmt % args}")

    def _headers(self, status: int, content_type: str, length: int) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: https://*.steamusercontent.com https://*.steamstatic.com https://*.akamaihd.net; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()

    def send_json(self, status: int, data: dict) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(raw))
        self.wfile.write(raw)

    def send_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self.send_json(404, {"ok": False, "error": "文件不存在"})
            return
        raw = path.read_bytes()
        if path.name in {"index.html", "setup.html"}:
            raw = raw.replace(b"__MANAGER_TOKEN__", TOKEN.encode("ascii"))
            raw = raw.replace(b"__APP_VERSION__", APP_VERSION.encode("ascii"))
        self._headers(200, content_type, len(raw))
        self.wfile.write(raw)

    def do_GET(self) -> None:
        try:
            path = unquote(urlsplit(self.path).path)
            if path == "/api/ping":
                self.send_json(200, {"ok": True, "app_id": "l4d2-mod-manager", "version": APP_VERSION})
                return
            if path == "/api/setup/status":
                exists = CATALOG_PATH.exists()
                self.send_json(200, {"ok": True, "initialized": RUNTIME_READY, "version": APP_VERSION,
                                     "catalog_exists": exists, "can_initialize": not exists,
                                     "catalog_error": "catalog.json 已存在但无法读取；为避免覆盖，请备份后联系提供者。" if exists and not RUNTIME_READY else "",
                                     "detected": detect_l4d2(), "default_downloads": str(Path.home() / "Downloads")})
                return
            if not RUNTIME_READY:
                if path in ("/", "/index.html"):
                    self.send_file(WEB / "setup.html", "text/html; charset=utf-8")
                    return
                setup_static = {"/setup.js": ("setup.js", "application/javascript; charset=utf-8"),
                                "/setup.css": ("setup.css", "text/css; charset=utf-8"),
                                "/game-path-ui.js": ("game-path-ui.js", "application/javascript; charset=utf-8"),
                                "/game-path.css": ("game-path.css", "text/css; charset=utf-8"),
                                "/favicon.svg": ("favicon.svg", "image/svg+xml")}
                if path in setup_static:
                    name, mime = setup_static[path]
                    self.send_file(WEB / name, mime)
                    return
                if path.startswith("/api/"):
                    self.send_json(409, {"ok": False, "error": "管理器还没有完成首次配置，请先打开首页完成设置。", "code": "SETUP_REQUIRED"})
                    return
                self.send_json(404, {"ok": False, "error": "页面不存在"})
                return
            if path == "/api/state":
                state = CORE.scan()
                CRASH_DIAG.observe(state)
                self.send_json(200, {"ok": True, "state": state})
                return
            if path == "/api/download/jobs":
                payload = {"ok": True}
                payload.update(DOWNLOADER.list_jobs())
                self.send_json(200, payload)
                return
            if path == "/api/download/status":
                query = parse_qs(urlsplit(self.path).query)
                ident = (query.get("id") or [""])[0]
                self.send_json(200, {"ok": True, "job": DOWNLOADER.snapshot(ident)})
                return
            if path == "/api/conflicts":
                self.send_json(200, MOD_CONTROL.report())
                return
            if path == "/api/mod/thumb":
                query = parse_qs(urlsplit(self.path).query)
                ident = (query.get("id") or [""])[0]
                try:
                    thumb = MOD_INFO.thumbnail(CORE, ident, fetch_remote=False)
                except ManagerError:
                    thumb = None
                if thumb:
                    media = {".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}.get(
                        thumb.suffix.lower(), "image/jpeg")
                    self.send_file(thumb, media)
                    return
                remote = ""
                try:
                    remote = MOD_INFO.preview_url(CORE, ident)
                    if remote:
                        MOD_INFO.warm_thumbnail(CORE, ident)
                except ManagerError:
                    remote = ""
                if remote:
                    # Let the browser stream large/animated previews directly from
                    # Steam while a background task fills the local cache.
                    self.send_response(302)
                    self.send_header("Location", remote)
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store, max-age=0")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.end_headers()
                    return
                self.send_json(404, {"ok": False, "error": "这个模组没有可用的缩略图"})
                return
            if path == "/api/workshop/library":
                self.send_json(200, WORKSHOP.snapshot())
                return
            if path == "/api/storage/settings":
                self.send_json(200, STORAGE.get())
                return
            if path == "/api/workshop/thumb":
                query = parse_qs(urlsplit(self.path).query)
                ident = (query.get("id") or [""])[0]
                thumb = WORKSHOP.local_thumbnail(ident)
                if not thumb:
                    self.send_json(404, {"ok": False, "error": "没有本地缩略图"})
                    return
                self.send_file(thumb, "image/jpeg")
                return
            if path in ("/", "/index.html"):
                self.send_file(WEB / "index.html", "text/html; charset=utf-8")
                return
            static = {
                "/styles.css": ("styles.css", "text/css; charset=utf-8"),
                "/app.js": ("app.js", "application/javascript; charset=utf-8"),
                "/game-path-ui.js": ("game-path-ui.js", "application/javascript; charset=utf-8"),
                "/game-path.css": ("game-path.css", "text/css; charset=utf-8"),
                "/favicon.svg": ("favicon.svg", "image/svg+xml"),
            }
            if path in static:
                name, mime = static[path]
                self.send_file(WEB / name, mime)
                return
            self.send_json(404, {"ok": False, "error": "页面不存在"})
        except ManagerError as exc:
            self.send_json(409, {"ok": False, "error": exc.message, "code": exc.code, "details": exc.details})
        except GameLaunchError as exc:
            self.send_json(409, {"ok": False, "error": exc.message, "code": exc.code})
        except DownloadError as exc:
            self.send_json(409, {"ok": False, "error": str(exc), "code": "DOWNLOAD_ERROR"})
        except WorkshopError as exc:
            self.send_json(502 if exc.code == "STEAM_UNREACHABLE" else 409, {"ok": False, "error": exc.message, "code": exc.code})
        except StorageError as exc:
            self.send_json(409, {"ok": False, "error": exc.message, "code": exc.code})
        except SetupError as exc:
            self.send_json(409, {"ok": False, "error": exc.message, "code": exc.code})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            say("GET error:\n" + traceback.format_exc())
            self.send_json(500, {"ok": False, "error": f"内部错误：{type(exc).__name__}: {exc}", "code": "INTERNAL"})

    def do_POST(self) -> None:
        shutdown_after = False
        try:
            path = unquote(urlsplit(self.path).path)
            if not path.startswith("/api/"):
                self.send_json(404, {"ok": False, "error": "接口不存在"})
                return
            if not hmac.compare_digest(self.headers.get("X-Manager-Token", ""), TOKEN):
                self.send_json(403, {"ok": False, "error": "管理器会话令牌无效，请刷新页面。", "code": "BAD_TOKEN"})
                return
            # All state changes must come from this local page, not a cross-site form.
            origin = self.headers.get("Origin")
            if origin and origin not in (f"http://127.0.0.1:{self.server.server_port}", f"http://localhost:{self.server.server_port}"):
                self.send_json(403, {"ok": False, "error": "拒绝跨站请求。", "code": "BAD_ORIGIN"})
                return
            ctype = self.headers.get("Content-Type", "")
            if not ctype.lower().startswith("application/json"):
                self.send_json(415, {"ok": False, "error": "请求必须为 application/json。", "code": "BAD_CONTENT_TYPE"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length < 0 or length > 262144:
                self.send_json(413, {"ok": False, "error": "请求过大。", "code": "TOO_LARGE"})
                return
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("object required")
            except Exception:
                self.send_json(400, {"ok": False, "error": "请求 JSON 无效。", "code": "BAD_JSON"})
                return
            if not RUNTIME_READY and path not in ("/api/setup/initialize", "/api/game/validate"):
                self.send_json(409, {"ok": False, "error": "管理器还没有完成首次配置。", "code": "SETUP_REQUIRED"})
                return
            if path == "/api/game/validate":
                raw_game_root = body.get("game_root")
                if not isinstance(raw_game_root, str) or not raw_game_root.strip():
                    raise SetupError("请填写 L4D2 游戏根目录。", "BAD_PATH")
                try:
                    inspection = inspect_game_root(raw_game_root)
                except ValueError as exc:
                    raise SetupError("请填写 L4D2 游戏根目录。", "BAD_PATH") from exc
                # Read-only: live path feedback must never initialize or rebind.
                result = {"ok": True, "check": inspection.as_dict()}
            elif path == "/api/game/launch":
                if CORE is None:
                    raise ManagerError("管理器还没有完成首次配置，不能启动游戏。", "SETUP_REQUIRED")
                result = launch_game(Path(CORE.addons).parent.parent)
            elif path == "/api/setup/initialize":
                if RUNTIME_READY or CATALOG_PATH.exists():
                    raise SetupError("管理器已经初始化过；不会覆盖现有目录与模组。", "ALREADY_INITIALIZED")
                create_initial_catalog(HERE, CATALOG_PATH, str(body.get("game_root", "")),
                                       str(body.get("library_root", "")), str(body.get("inbox_path", "")))
                initial_storage = STORAGE.get()
                STORAGE.save(inbox_path=initial_storage["inbox_path"], search_dirs=initial_storage["local_search_dirs"])
                if not load_runtime():
                    raise SetupError("初始化文件已写入，但载入失败；请重新启动管理器。", "INITIALIZE_LOAD_FAILED")
                result = {"ok": True, "initialized": True, "message": "首次配置完成。", "state": CORE.scan()}
            elif path == "/api/game/rebind":
                raw_game_root = body.get("game_root")
                if not isinstance(raw_game_root, str) or not raw_game_root.strip():
                    raise SetupError("请填写新的 L4D2 游戏根目录。", "BAD_PATH")
                # The old binding can point at a directory that no longer exists
                # (game moved/uninstalled). In that case scan() fails, so fall
                # back to the process check and let rebind create a fresh
                # library/inbox at the new game root.
                before = None
                try:
                    before = CORE.scan()
                except ManagerError:
                    before = None
                if before is None:
                    if default_game_running():
                        raise SetupError("检测到《求生之路2》正在运行，请先完全退出游戏再更改游戏目录。", "GAME_RUNNING")
                else:
                    if before["game_running"]:
                        raise SetupError("检测到《求生之路2》正在运行，请先完全退出游戏再更改游戏目录。", "GAME_RUNNING")
                    if before["blocking"]:
                        raise SetupError(CORE._blocking_message(before) + " 请先处理这些异常文件，再更改游戏目录。", "BLOCKED_STATE")
                if any(job.get("status") in {"probing", "queued", "downloading", "cancelling"}
                       for job in DOWNLOADER.jobs.values()):
                    raise SetupError("有下载任务正在进行，请等待完成或取消后再更改游戏目录。", "DOWNLOAD_ACTIVE")
                disabled_message = ""
                if before is not None and before["active_file_count"] > 0:
                    disabled_message = CORE.disable_all().get("message", "")
                old_catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
                result = rebind_catalog(CATALOG_PATH, raw_game_root)
                # Keep "恢复原待导入目录" pointing at the migrated inbox.
                try:
                    old_inbox = str(old_catalog.get("inbox_path") or "")
                    new_inbox = str(result["catalog"].get("inbox_path") or "")
                    original_inbox = str(STORAGE.stored.get("original_inbox_path") or "")
                    norm = lambda value: os.path.normcase(os.path.normpath(value))
                    if (old_inbox and new_inbox and original_inbox and old_inbox != new_inbox
                            and norm(original_inbox) == norm(old_inbox)):
                        STORAGE.stored["original_inbox_path"] = new_inbox
                        temp = STORAGE.settings_path.with_name(STORAGE.settings_path.name + ".tmp")
                        temp.write_text(json.dumps(STORAGE.stored, ensure_ascii=False, indent=2), encoding="utf-8")
                        os.replace(temp, STORAGE.settings_path)
                except OSError:
                    pass
                if not load_runtime():
                    raise SetupError("目录绑定已写入，但重新载入管理器失败；请重新启动管理器。", "REBIND_LOAD_FAILED")
                result["state"] = CORE.scan()
                result["changed"] = True
                result["message"] = (disabled_message + " " if disabled_message else "") + result["message"]
            elif path == "/api/activate":
                result = CORE.activate(str(body.get("key", "")))
            elif path == "/api/disable":
                result = CORE.disable_all()
            elif path == "/api/open":
                result = CORE.open_path(str(body.get("target", "")))
            elif path == "/api/organize/preview":
                organizer = LibraryOrganizer()
                plan = organizer.build_plan()
                organizer.save_cache()
                result = {"ok": True, "preview": plan["preview"]}
            elif path == "/api/organize/apply":
                organizer = LibraryOrganizer()
                before_state = CORE.scan()
                if before_state["game_running"]:
                    raise ManagerError("检测到《求生之路2》正在运行，请先完全退出游戏再自动整理。", "GAME_RUNNING")
                an = before_state["anomalies"]
                if an["foreign_vpks"] or an["modified"] or an["duplicates"] or an["missing"]:
                    raise ManagerError("自动整理前，请先处理页面提示的异常文件。", "BLOCKED_STATE")
                disabled_first = before_state["mode"] != "off" or before_state["active_file_count"] > 0
                disabled_note = ""
                if disabled_first:
                    disabled_note = CORE.disable_all()["message"]
                plan = organizer.build_plan()
                if plan["moves"]:
                    applied = organizer.apply_plan(plan)
                    reload_core()
                    result = {"ok": True, "message": (disabled_note + " " if disabled_note else "") + applied["message"], "state": CORE.scan(), "summary": applied["summary"], "disabled_first": disabled_first}
                else:
                    organizer.save_cache()
                    preview = plan["preview"]
                    if preview["invalid"]:
                        msg = "待导入目录中的文件无法作为 L4D2 VPK 读取，未执行整理。请查看预览中的错误信息。"
                    elif preview["duplicates"]:
                        msg = "待导入模组已经在方案库中，无需导入。"
                    else:
                        msg = "方案库已经是最新，不需要重新整理。"
                    result = {"ok": True, "message": (disabled_note + " " if disabled_note else "") + msg, "state": CORE.scan(), "summary": preview, "disabled_first": disabled_first}
            elif path == "/api/download/start":
                source = resolve_download_source(
                    str(body.get("url", "")),
                    WORKSHOP,
                    filename=body.get("filename"),
                    preview_url=body.get("preview_url"),
                )
                job = DOWNLOADER.start(
                    source["url"],
                    directory=body.get("directory"),
                    filename=source["filename"],
                    connections=body.get("connections", 64),
                    origin=body.get("origin", "manual"),
                    preview_url=source["preview_url"],
                )
                result = {"ok": True, "job": job}
                if source["resolved_from_workshop"]:
                    result["resolved_from_workshop"] = source["resolved_from_workshop"]
            elif path == "/api/download/concurrency":
                settings = STORAGE.set_download_concurrency(body.get("max_concurrent"))
                result = {"ok": True, "max_concurrent": DOWNLOADER.set_max_concurrent(settings["download_concurrency"]),
                          "settings": settings}
            elif path == "/api/download/clear":
                removed = DOWNLOADER.clear_finished()
                result = {"ok": True, "removed": removed}
            elif path == "/api/auto-organize":
                enabled = body.get("enabled")
                if not isinstance(enabled, bool):
                    raise StorageError("缺少 enabled 布尔值。", "BAD_REQUEST")
                result = {"ok": True, "settings": STORAGE.set_auto_organize(enabled)}
            elif path == "/api/storage/settings":
                settings = STORAGE.save(
                    inbox_path=body.get("inbox_path") if "inbox_path" in body else None,
                    search_dirs=body.get("local_search_dirs") if "local_search_dirs" in body else None,
                )
                DOWNLOADER.default_directory = Path(settings["inbox_path"])
                reload_core()
                result = {"ok": True, "message": "存储与检索设置已保存。", "settings": settings}
            elif path == "/api/localmods/scan":
                result = LOCAL_MODS.scan()
            elif path == "/api/localmods/import":
                paths = body.get("paths")
                if not isinstance(paths, list):
                    raise StorageError("请选择要导入的本地 VPK。", "BAD_REQUEST")
                result = LOCAL_MODS.import_files(paths)
            elif path == "/api/download/cancel":
                result = {"ok": True, "job": DOWNLOADER.cancel(str(body.get("id", "")))}
            elif path == "/api/diagnostics/analyze":
                result = {"ok": True, "report": CRASH_DIAG.diagnose(CORE.scan(), str(body.get("text", "")), body.get("dump") or None,
                                                                    force_scan=body.get("force") is True)}
            elif path == "/api/diagnostics/disable-targets":
                ids = body.get("ids")
                if not isinstance(ids, list) or not ids:
                    raise ManagerError("缺少要停用的报错模组列表。", "BAD_REQUEST")
                result = MOD_CONTROL.disable_selected(CORE, [str(value) for value in ids])
            elif path == "/api/mod/toggle":
                if not isinstance(body.get("enabled"), bool):
                    raise ManagerError("缺少 enabled 布尔值。", "BAD_REQUEST")
                result = MOD_CONTROL.set_enabled(CORE, str(body.get("id", "")), body["enabled"], body.get("replace_conflicts") is True,
                                                 force_conflicts=body.get("force_conflicts") is True)
            elif path == "/api/mod/delete/preview":
                result = MOD_DELETE.preview(CORE, str(body.get("id", "")))
            elif path == "/api/mod/delete/commit":
                result = MOD_DELETE.commit(CORE, str(body.get("id", "")), str(body.get("ticket", "")), str(body.get("confirmation", "")))
                reload_core()
            elif path == "/api/mod/details":
                result = MOD_INFO.details(CORE, str(body.get("id", "")))
                meta = MOD_CONTROL.report().get("mods", {}).get(str(body.get("id", "")))
                if meta:
                    result["conflicts"] = {"count": meta["conflict_count"], "items": meta["conflicts"]}
                else:
                    result["conflicts"] = {"count": 0, "items": []}
            elif path == "/api/workshop/lookup":
                result = WORKSHOP.lookup(str(body.get("query", "")))
            elif path == "/api/workshop/refresh":
                result = WORKSHOP.snapshot(trigger=True, force=True)
            elif path == "/api/workshop/settings":
                if body.get("clear") is True:
                    WORKSHOP.clear_api_key()
                    result = {"ok": True, "configured": False, "message": "已清除本机保存的 Steam Web API Key；全站搜索已停用。"}
                else:
                    WORKSHOP.set_api_key(str(body.get("api_key", "")))
                    result = {"ok": True, "configured": True, "message": "Steam Web API Key 已保存到本机；可用于全站热门与关键词搜索。"}
            elif path == "/api/workshop/search":
                result = WORKSHOP.search(str(body.get("query", "")), str(body.get("sort", "trend")),
                                         body.get("page", 1), body.get("page_size", 24),
                                         str(body.get("category", "all")), str(body.get("subcategory", "all")),
                                         str(body.get("time_range", "week")))
            elif path == "/api/workshop/details":
                result = {"ok": True, **WORKSHOP.details(str(body.get("id", "")), body.get("force") is True)}
            elif path == "/api/workshop/translate":
                result = WORKSHOP.translate_part(str(body.get("id", "")), str(body.get("part", "")),
                                                 str(body.get("comment_id", "")), body.get("force") is True)
            elif path == "/api/shutdown":
                result = {"ok": True, "message": "管理器服务即将关闭，可以关闭此页面。"}
                shutdown_after = True
            else:
                self.send_json(404, {"ok": False, "error": "接口不存在", "code": "NOT_FOUND"})
                return
            if isinstance(result, dict) and isinstance(result.get("state"), dict):
                CRASH_DIAG.observe(result["state"])
            self.send_json(200, result)
            if shutdown_after:
                threading.Thread(target=self.server.shutdown, name="manager-shutdown", daemon=True).start()
        except ManagerError as exc:
            self.send_json(409, {"ok": False, "error": exc.message, "code": exc.code, "details": exc.details})
        except DownloadError as exc:
            self.send_json(409, {"ok": False, "error": str(exc), "code": "DOWNLOAD_ERROR"})
        except WorkshopError as exc:
            self.send_json(502 if exc.code == "STEAM_UNREACHABLE" else 409, {"ok": False, "error": exc.message, "code": exc.code})
        except StorageError as exc:
            self.send_json(409, {"ok": False, "error": exc.message, "code": exc.code})
        except SetupError as exc:
            self.send_json(409, {"ok": False, "error": exc.message, "code": exc.code})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            say("POST error:\n" + traceback.format_exc())
            self.send_json(500, {"ok": False, "error": f"内部错误：{type(exc).__name__}: {exc}", "code": "INTERNAL"})


def existing_manager(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=0.35) as response:
            data = json.loads(response.read().decode("utf-8"))
            return data.get("app_id") == "l4d2-mod-manager"
    except Exception:
        return False


def main() -> int:
    global SERVER
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="L4D2 本地模组管理器")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    if not WEB.is_dir():
        say("缺少界面资源目录：" + str(WEB))
        return 2
    port = args.port
    for candidate in range(args.port, args.port + 20):
        if existing_manager(candidate):
            url = f"http://127.0.0.1:{candidate}/"
            say(f"模组管理器已经在运行：{url}")
            if not args.no_browser:
                webbrowser.open(url, new=2)
            return 0
        try:
            SERVER = ManagerHTTPServer(("127.0.0.1", candidate), Handler)
            port = candidate
            break
        except OSError:
            SERVER = None
    if SERVER is None:
        say("找不到可用端口（8765–8784）。请关闭占用这些端口的程序后重试。")
        return 3
    url = f"http://127.0.0.1:{port}/"
    say("=" * 56)
    say("  L4D2 模组管理器 " + APP_VERSION)
    say("  界面地址：" + url)
    if RUNTIME_READY:
        say("  方案库：" + CATALOG["library_root"])
        say("  游戏 Mod 目录：" + CATALOG["addons_root"])
    else:
        say("  首次使用：请在打开的页面配置 L4D2 游戏路径并初始化。")
    say("  保持本管理器运行；在网页中点击“关闭管理器”或按 Ctrl+C 可退出。")
    say("=" * 56)
    if not args.no_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url, new=2)).start()
    try:
        SERVER.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        say("\n收到退出信号，正在关闭管理器。")
    finally:
        DOWNLOADER.cancel_all(wait_seconds=3.0)
        SERVER.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
