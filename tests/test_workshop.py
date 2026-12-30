from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workshop import (  # noqa: E402
    WorkshopClient, WorkshopError, normalize_detail, parse_workshop_page, parse_workshop_ref,
    resolve_download_source,
)


def detail(ident: str, **overrides):
    data = {
        "publishedfileid": ident, "result": 1, "consumer_app_id": 550, "creator_app_id": 550,
        "title": f"Workshop Mod {ident}", "filename": f"mod_{ident}.vpk", "file_size": "123456",
        "file_url": f"https://cdn.steamusercontent.com/ugc/123/{ident}/", "preview_url": "https://images.steamusercontent.com/ugc/123/preview.jpg",
        "creator": "76561198000000000", "time_created": 1700000000, "time_updated": 1700000100,
        "subscriptions": 77, "favorited": 8, "views": 999, "tags": [{"tag": "Weapons"}, {"tag": "Co-op"}],
        "short_description": "<b>Steam description</b> with safe text.",
    }
    data.update(overrides)
    return data


class FakeSteamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *args):
        pass
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = parse_qs(self.rfile.read(length).decode("ascii"))
        server = self.server
        server.calls.append(body)
        ids = [body[f"publishedfileids[{i}]"][0] for i in range(int(body["itemcount"][0]))]
        details = [server.items[i] for i in ids if i in server.items]
        raw = json.dumps({"response": {"result": 1, "resultcount": len(details), "publishedfiledetails": details}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        self.server.query_calls.append(query)
        if self.server.query_status != 200:
            self.send_response(self.server.query_status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        details = []
        for ident in self.server.query_ids:
            item = dict(self.server.items.get(ident, detail(ident)))
            item["consumer_appid"] = item.pop("consumer_app_id")
            details.append(item)
        raw = json.dumps({"response": {"total": 123, "publishedfiledetails": details}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class WorkshopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        library = self.root / "library"
        folder = library / "通用模组"
        folder.mkdir(parents=True)
        schemes = []
        for key, ident, folder_name, title in [("通用", "111111111", "通用模组", "Local Mod A"), ("A", "222222222", "方案A", "Local Mod B")]:
            if key == "A":
                (library / folder_name).mkdir()
            (library / folder_name / f"{ident}.vpk").write_bytes(b"fake")
            (library / folder_name / f"{ident}.jpg").write_bytes(b"fakejpg")
            schemes.append({"key": key, "folder": folder_name, "mods": [{
                "id": ident, "title": title, "vpk_filename": f"{ident}.vpk", "jpg_filename": f"{ident}.jpg",
                "files": [{"filename": f"{ident}.vpk", "kind": "vpk", "size": 12}, {"filename": f"{ident}.jpg", "kind": "thumbnail", "size": 10}],
            }]})
        schemes[0]["mods"].append({"id": "guangxinanning", "title": "Local non-workshop", "vpk_filename": "local.vpk", "files": []})
        self.catalog = self.root / "catalog.json"
        self.catalog.write_text(json.dumps({"schemes": schemes, "library_root": str(library), "addons_root": str(self.root / "addons")}), encoding="utf-8")
        self.cache = self.root / "workshop_cache.json"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSteamHandler)
        self.server.items = {"111111111": detail("111111111"), "222222222": detail("222222222"), "333333333": detail("333333333")}
        self.server.calls = []
        self.server.query_calls = []
        self.server.query_status = 200
        self.server.query_ids = ["333333333", "444444444"]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        port = self.server.server_address[1]
        self.config_path = self.root / "workshop_config.json"
        self.client = WorkshopClient(self.catalog, self.cache, api_url=f"http://127.0.0.1:{port}/details", timeout=2,
                                     config_path=self.config_path, query_url=f"http://127.0.0.1:{port}/query")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def test_reference_parser_accepts_only_workshop_ids_or_steam_page_urls(self):
        self.assertEqual(parse_workshop_ref("3035669635"), "3035669635")
        self.assertEqual(parse_workshop_ref("https://steamcommunity.com/sharedfiles/filedetails/?id=3035669635&searchtext=x"), "3035669635")
        self.assertEqual(parse_workshop_ref("https://steamcommunity.com/workshop/filedetails/?id=3453567406"), "3453567406")
        self.assertEqual(parse_workshop_ref("steam://url/CommunityFilePage/3733292660"), "3733292660")
        for bad in ("", "abc", "https://example.com/?id=123456", "https://steamcommunity.com/sharedfiles/filedetails/?id=abc", "javascript:alert(1)"):
            with self.assertRaises(WorkshopError):
                parse_workshop_ref(bad)

    def test_download_source_resolves_workshop_page_but_passes_direct_urls_through(self):
        class FakeClient:
            def __init__(self):
                self.calls = []
            def lookup(self, ident):
                self.calls.append(ident)
                return {"item": {
                    "id": ident, "title": "The Arrival", "filename": "arrival.vpk",
                    "file_url": "https://cdn.steamusercontent.com/ugc/123/file/",
                    "preview_url": "https://images.steamusercontent.com/ugc/123/preview.jpg",
                    "downloadable": True,
                }}
        client = FakeClient()
        resolved = resolve_download_source(
            "https://steamcommunity.com/sharedfiles/filedetails/?id=3152168449", client)
        self.assertEqual(client.calls, ["3152168449"])
        self.assertEqual(resolved["url"], "https://cdn.steamusercontent.com/ugc/123/file/")
        self.assertEqual(resolved["filename"], "arrival.vpk")
        self.assertEqual(resolved["preview_url"], "https://images.steamusercontent.com/ugc/123/preview.jpg")
        self.assertEqual(resolved["resolved_from_workshop"]["title"], "The Arrival")
        custom = resolve_download_source(
            "https://steamcommunity.com/sharedfiles/filedetails/?id=3152168449", client,
            filename="my.vpk", preview_url="https://images.steamusercontent.com/ugc/custom/")
        self.assertEqual(custom["filename"], "my.vpk")
        self.assertEqual(custom["preview_url"], "https://images.steamusercontent.com/ugc/custom/")
        direct_client = FakeClient()
        direct = resolve_download_source("https://example.com/mod.vpk", direct_client, filename="mod.vpk")
        self.assertEqual(direct["url"], "https://example.com/mod.vpk")
        self.assertEqual(direct["filename"], "mod.vpk")
        self.assertIsNone(direct["resolved_from_workshop"])
        self.assertEqual(direct_client.calls, [])
        class NoFileClient:
            def lookup(self, ident):
                return {"item": {"id": ident, "downloadable": False, "file_url": ""}}
        with self.assertRaises(WorkshopError) as missing:
            resolve_download_source("https://steamcommunity.com/sharedfiles/filedetails/?id=3152168449", NoFileClient())
        self.assertEqual(missing.exception.code, "WORKSHOP_UNAVAILABLE")

    def test_normalizer_requires_l4d2_and_trusted_https_file_url(self):
        item = normalize_detail(detail("333333333", title=" <b>Steam title</b> ", short_description="<p>Hello&amp;world</p>"))
        self.assertEqual(item["title"], "Steam title")
        self.assertEqual(item["short_description"], "Hello&world")
        self.assertTrue(item["downloadable"])
        self.assertEqual(item["tags"], ["Weapons", "Co-op"])
        full_only = detail("333333333", description="<p>Full API description &amp; details</p>")
        full_only.pop("short_description")
        self.assertEqual(normalize_detail(full_only)["short_description"], "Full API description & details")
        with self.assertRaises(WorkshopError) as caught:
            normalize_detail(detail("333333333", consumer_app_id=730))
        self.assertEqual(caught.exception.code, "NOT_L4D2_WORKSHOP")
        with self.assertRaises(WorkshopError):
            normalize_detail(detail("333333333", result=9))
        plain = normalize_detail(detail("333333333", file_url="http://evil.example/file.vpk", preview_url="javascript:alert(1)"))
        self.assertEqual(plain["file_url"], "")
        self.assertFalse(plain["downloadable"])
        self.assertEqual(plain["preview_url"], "")

    def test_snapshot_serves_local_cards_immediately_then_cached_official_metadata(self):
        before = self.client.snapshot(trigger=False)
        self.assertEqual(before["local_count"], 2)
        self.assertEqual(before["cached_count"], 0)
        self.assertEqual(len(before["items"]), 2)
        self.assertTrue(all(not item["downloadable"] for item in before["items"]))
        self.assertEqual(before["items"][0]["metadata_status"], "local_only")
        self.assertEqual(before["items"][0]["local_title"], "Local Mod A")
        self.assertIn("/api/workshop/thumb?id=111111111", before["items"][0]["thumbnail"])
        self.assertTrue(self.client.local_thumbnail("111111111").is_file())
        self.assertIsNone(self.client.local_thumbnail("../secret"))
        self.assertTrue(self.client.start_refresh(True))
        deadline = time.time() + 5
        while self.client.refreshing and time.time() < deadline:
            time.sleep(0.02)
        self.assertFalse(self.client.refreshing)
        after = self.client.snapshot(trigger=False)
        self.assertEqual(after["status"], "ready")
        self.assertEqual(after["cached_count"], 2)
        self.assertTrue(self.cache.exists())
        first = after["items"][0]
        self.assertEqual(first["title"], "Workshop Mod 111111111")
        self.assertEqual(first["metadata_status"], "cached")
        self.assertTrue(first["downloadable"])
        self.assertTrue(first["file_url"].startswith("https://cdn.steamusercontent.com/"))
        self.assertEqual(first["thumbnail"], "https://images.steamusercontent.com/ugc/123/preview.jpg")
        self.assertEqual(after["updated_at"] > 0, True)
        # Reload from disk: official metadata survives process restart.
        reloaded = WorkshopClient(self.catalog, self.cache, api_url=self.client.api_url)
        self.assertEqual(reloaded.snapshot(trigger=False)["cached_count"], 2)

    def test_lookup_by_url_fetches_once_then_uses_cache(self):
        result = self.client.lookup("https://steamcommunity.com/sharedfiles/filedetails/?id=333333333")
        self.assertTrue(result["ok"])
        self.assertFalse(result["from_cache"])
        self.assertFalse(result["item"]["in_catalog"])
        self.assertEqual(result["item"]["title"], "Workshop Mod 333333333")
        calls = len(self.server.calls)
        again = self.client.lookup("333333333")
        self.assertTrue(again["from_cache"])
        self.assertEqual(len(self.server.calls), calls)
        with self.assertRaises(WorkshopError) as caught:
            self.client.lookup("999999999")
        self.assertEqual(caught.exception.code, "WORKSHOP_UNAVAILABLE")

    def test_network_failure_is_reported_without_dropping_stale_cache(self):
        self.client.lookup("111111111")
        cached = self.client.snapshot(trigger=False)
        self.assertEqual(cached["cached_count"], 1)
        with mock.patch.object(self.client, "_fetch_batch", side_effect=WorkshopError("Steam 接口连接超时。", "STEAM_UNREACHABLE")):
            with self.assertRaises(WorkshopError) as caught:
                self.client.lookup("222222222")
            self.assertEqual(caught.exception.code, "STEAM_UNREACHABLE")
            self.client._refresh_ids(["222222222"])
        self.assertIn("连接超时", self.client.last_error)
        # Ordinary snapshot polling must not immediately launch another long
        # network retry; the explicit Refresh button (force) still can.
        stale = self.client.snapshot(trigger=True)
        self.assertFalse(self.client.refreshing)
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["cached_count"], 1)
        self.assertEqual(stale["items"][0]["title"], "Workshop Mod 111111111")
        self.assertTrue(stale["items"][0]["downloadable"])

    def test_api_key_local_config_never_returned_and_full_site_search(self):
        self.assertFalse(self.client.has_api_key())
        self.assertFalse(self.client.snapshot(trigger=False)["key_configured"])
        with self.assertRaises(WorkshopError) as caught:
            self.client.search("")
        self.assertEqual(caught.exception.code, "NO_STEAM_KEY")
        with self.assertRaises(WorkshopError) as caught:
            self.client.set_api_key("too-short")
        self.assertEqual(caught.exception.code, "BAD_STEAM_KEY")
        fake_key = "a" * 32
        self.client.set_api_key(fake_key)
        self.assertTrue(self.client.has_api_key())
        self.assertEqual(json.loads(self.config_path.read_text())["steam_web_api_key"], fake_key)
        snapshot = self.client.snapshot(trigger=False)
        self.assertTrue(snapshot["key_configured"])
        self.assertNotIn(fake_key, json.dumps(snapshot))
        trending = self.client.search("", "trend", page=2, page_size=24)
        self.assertEqual(trending["total"], 123)
        self.assertEqual(trending["page"], 2)
        self.assertEqual(trending["pages"], 6)
        self.assertEqual(trending["sort"], "trend")
        self.assertEqual(len(trending["items"]), 2)
        self.assertTrue(trending["items"][0]["downloadable"])
        self.assertFalse(trending["items"][0]["in_catalog"])
        self.assertEqual(trending["items"][0]["metadata_status"], "official")
        last = self.server.query_calls[-1]
        self.assertEqual(last["query_type"], ["3"])
        self.assertEqual(last["page"], ["2"])
        self.assertEqual(last["numperpage"], ["24"])
        self.assertEqual(last["appid"], ["550"])
        text = self.client.search("witch", "updated", page=1, page_size=10)
        self.assertEqual(text["sort"], "keyword")
        last = self.server.query_calls[-1]
        self.assertEqual(last["query_type"], ["12"])
        self.assertEqual(last["search_text"], ["witch"])
        self.assertNotIn(fake_key, json.dumps({k: v for k, v in text.items() if k != "items"}))
        # A key survives a new client reading the same local config.
        reloaded = WorkshopClient(self.catalog, self.cache, api_url=self.client.api_url, timeout=2,
                                  config_path=self.config_path, query_url=self.client.query_url)
        self.assertTrue(reloaded.has_api_key())
        self.client.clear_api_key()
        self.assertFalse(self.client.has_api_key())
        self.assertFalse(self.config_path.exists())
        self.assertFalse(self.client.snapshot(trigger=False)["key_configured"])

    def test_query_rejected_error_does_not_contain_key(self):
        self.client.set_api_key("b" * 32)
        self.server.query_status = 403
        with self.assertRaises(WorkshopError) as caught:
            self.client.search("anything")
        self.assertEqual(caught.exception.code, "STEAM_KEY_REJECTED")
        self.assertNotIn("b" * 32, caught.exception.message)

    def test_full_site_search_marks_mods_already_in_local_library(self):
        self.client.set_api_key("c" * 32)
        self.server.query_ids = ["111111111", "333333333"]
        result = self.client.search("mod", "trend", 1, 24)
        self.assertEqual(result["local_owned_count"], 1)
        own, fresh = result["items"]
        self.assertTrue(own["in_catalog"])
        self.assertEqual(own["local_match"], "id")
        self.assertEqual(own["local_scheme"], "通用")
        self.assertEqual(own["local_title"], "Local Mod A")
        self.assertFalse(fresh["in_catalog"])
        self.assertEqual(fresh["local_match"], "")
        # These flags survive JSON transport used by the local API.
        wire = json.loads(json.dumps(result))
        self.assertTrue(wire["items"][0]["in_catalog"])
        self.assertEqual(wire["items"][0]["local_match"], "id")

    def test_two_level_categories_send_official_tag_and_melee_subtype_filters(self):
        self.client.set_api_key("d" * 32)
        snapshot = self.client.snapshot(trigger=False)
        cats = {c["id"]: c for c in snapshot["categories"]}
        self.assertEqual([c["id"] for c in snapshot["categories"]], ["all", "people", "melee", "firearms", "maps", "campaigns", "items"])
        self.assertEqual((cats["maps"]["label"], cats["campaigns"]["label"]), ("地图（精选）", "Campaigns 综合"))
        self.assertIn("不全是地图", cats["campaigns"]["hint"])
        nick = next(s for s in cats["people"]["subcategories"] if s["id"] == "nick")
        self.assertEqual((nick["label"], nick["group"]), ("Nick", "幸存者"))
        axe = next(s for s in cats["melee"]["subcategories"] if s["id"] == "axe")
        self.assertEqual((axe["label"], axe["group"], axe["preset"]), ("斧头", "斧类", True))
        self.assertIn("消防斧", [s["label"] for s in cats["melee"]["subcategories"]])
        self.assertNotIn("keywords", json.dumps(snapshot["categories"]))
        people = self.client.search("", "trend", 1, 24, "people", "nick")
        self.assertEqual(people["category_label"], "人物模型")
        self.assertEqual(people["subcategory_label"], "Nick")
        last = self.server.query_calls[-1]
        self.assertEqual(last["requiredtags[0]"], ["Nick"])
        self.assertEqual(last["match_all_tags"], ["true"])
        self.assertEqual(last["query_type"], ["3"])
        self.assertNotIn("search_text", last)
        everyone = self.client.search("", "trend", 1, 24, "people", "all")
        last = self.server.query_calls[-1]
        self.assertEqual(last["requiredtags[0]"], ["Survivors"])
        self.assertEqual(last["requiredtags[1]"], ["Special Infected"])
        self.assertEqual(last["requiredtags[2]"], ["Common Infected"])
        self.assertEqual(last["match_all_tags"], ["false"])
        self.assertFalse(everyone["match_all_tags"])
        axes = self.client.search("", "subscribers", 1, 24, "melee", "axe")
        self.assertEqual(axes["subcategory_label"], "斧头")
        self.assertTrue(axes["preset_used"])
        self.assertEqual(axes["query"], "")
        last = self.server.query_calls[-1]
        self.assertEqual(last["requiredtags[0]"], ["Melee"])
        self.assertEqual(last["query_type"], ["12"])
        self.assertIn("axe OR", last["search_text"][0])
        fireaxe = self.client.search("", "trend", 1, 24, "melee", "fireaxe")
        last = self.server.query_calls[-1]
        self.assertIn("消防斧", last["search_text"][0])
        self.assertIn("fireaxe", last["search_text"][0])
        self.assertEqual(fireaxe["subcategory_label"], "消防斧")
        narrowed = self.client.search("flaming", "trend", 1, 24, "melee", "axe")
        self.assertEqual(narrowed["query"], "flaming")
        self.assertFalse(narrowed["preset_used"])
        self.assertEqual(self.server.query_calls[-1]["search_text"], ["flaming"])
        self.assertEqual(self.server.query_calls[-1]["requiredtags[0]"], ["Melee"])
        all_melee = self.client.search("", "trend", 1, 24, "melee", "all")
        last = self.server.query_calls[-1]
        self.assertEqual(last["requiredtags[0]"], ["Melee"])
        self.assertEqual(last["query_type"], ["3"])
        self.assertNotIn("search_text", last)
        fallback = self.client.search("", "trend", 1, 24, "not-known", "not-known")
        self.assertEqual((fallback["category"], fallback["subcategory"]), ("all", "all"))

    def test_chinese_workshop_search_expands_local_aliases_and_unmatched_translation(self):
        self.client.set_api_key("abcdef0123456789" * 2)
        flashlight = self.client.search("手电筒", "trend", 1, 24)
        last = self.server.query_calls[-1]
        self.assertEqual(flashlight["query"], "手电筒")
        self.assertTrue(flashlight["query_expanded"])
        self.assertEqual(last["query_type"], ["12"])
        self.assertNotIn("days", last)
        self.assertEqual(last["search_text"], ["手电筒 OR flashlight OR torch"])
        self.assertEqual(flashlight["alias_hits"], ["手电筒"])
        self.assertEqual(flashlight["translated_query"], "")
        # An unmatched Chinese phrase gets an optional translated English phrase too.
        self.client.search_translator = lambda text: "flying witch"
        unknown = self.client.search("会飞的女巫", "trend", 1, 24)
        last = self.server.query_calls[-1]
        self.assertTrue(unknown["query_expanded"])
        self.assertEqual(unknown["translated_query"], "flying witch")
        for part in ("会飞的女巫", "witch", "flying witch"):
            self.assertIn(part, last["search_text"][0])
        self.assertEqual(unknown["sort_label"], "关键词匹配")
        pure = self.client.search("witch", "trend", 1, 24)
        self.assertFalse(pure["query_expanded"])
        self.assertEqual(self.server.query_calls[-1]["search_text"], ["witch"])
        # Known Chinese term expansion never invokes the external translator.
        calls = []
        self.client.search_translator = lambda text: calls.append(text) or "should not be used"
        self.client.search("消防斧", "trend", 1, 24)
        self.assertEqual(calls, [])
        self.assertIn("fireaxe", self.server.query_calls[-1]["search_text"][0])

    def test_public_page_parser_extracts_stars_full_description_and_comments(self):
        page = """<html><body>
          <div class="workshopItemTitle">Test &amp; Mod</div>
          <div class="ratingSection"><div class="fileRatingDetails"><img src="https://community.steamstatic.com/public/images/sharedfiles/4-star_large.png?v=2"></div><div class="numRatings">88 个评价</div></div>
          <div class="workshopItemDescription" id="highlightContent">Line one<br>Line <b>two</b><br><br>Last line</div>
          <div class="commentthread_comment responsive_body_text" id="comment_111"><a class="commentthread_author_link"><bdi>Alice</bdi></a><span class="commentthread_workshop_authorbadge">[作者]</span><div class="commentthread_comment_timestamp" data-timestamp="1700000000">date</div><div class="commentthread_comment_text">Hello &amp; welcome</div></div>
          <div class="commentthread_comment" id="comment_222"><a class="commentthread_author_link"><bdi>Bob</bdi></a><div class="commentthread_comment_timestamp" data-timestamp="1700000100">date</div><div class="commentthread_comment_text">Nice mod</div></div>
        </body></html>"""
        parsed = parse_workshop_page(page, "123456789")
        self.assertEqual(parsed["title"], "Test & Mod")
        self.assertEqual((parsed["rating_stars"], parsed["rating_count"]), (4, 88))
        self.assertEqual(parsed["description"], "Line one\nLine two\n\nLast line")
        self.assertEqual(parsed["comments_shown"], 2)
        first, second = parsed["comments"]
        self.assertEqual((first["id"], first["author"], first["is_author"], first["timestamp"], first["text"]), ("111", "Alice", True, 1700000000, "Hello & welcome"))
        self.assertEqual((second["id"], second["author"], second["is_author"], second["text"]), ("222", "Bob", False, "Nice mod"))
        with self.assertRaises(ValueError):
            parse_workshop_page("<html>Steam 暂时不可达</html>", "123")

    def test_curated_maps_exclude_nonmap_content_types_and_obvious_false_positives(self):
        self.client.set_api_key("abcdef0123456789" * 2)
        self.server.items["111111111"] = detail("111111111", title="Friendly soldiers for the Parish", short_description="this mod adds NPC soldiers at the end of the campaign")
        self.server.items["333333333"] = detail("333333333", title="Amid The Ruins", short_description="A new custom campaign map with several chapters.")
        self.server.query_ids = ["111111111", "333333333"]
        curated = self.client.search("", "trend", 1, 24, "maps", "all")
        last = self.server.query_calls[-1]
        self.assertEqual(last["requiredtags[0]"], ["Campaigns"])
        self.assertEqual(set(last[f"excludedtags[{i}]"][0] for i in range(len(curated["excluded_tags"]))),
                         {"Survivors", "Special Infected", "Common Infected", "Weapons", "Models", "Sounds", "Scripts", "Textures", "UI", "Items", "Mutations", "Miscellaneous", "Other"})
        self.assertEqual(len(curated["excluded_tags"]), 13)
        self.assertEqual(last["days"], ["7"])
        self.assertEqual(last["return_vote_data"], ["true"])
        self.assertEqual(curated["post_filter"], "mapish")
        self.assertEqual(curated["filtered_out_count"], 1)
        self.assertEqual([item["id"] for item in curated["items"]], ["333333333"])
        broad = self.client.search("", "trend", 1, 24, "campaigns", "all")
        last = self.server.query_calls[-1]
        self.assertNotIn("excludedtags[0]", last)
        self.assertEqual(broad["category_label"], "Campaigns 综合")
        self.assertEqual(broad["filtered_out_count"], 0)
        self.assertEqual([item["id"] for item in broad["items"]], ["111111111", "333333333"])

    def test_search_cards_get_vote_stars_and_trending_time_ranges(self):
        self.client.set_api_key("e" * 32)
        self.server.items["333333333"] = detail("333333333", vote_data={"score": 0.707446813583374, "votes_up": 83, "votes_down": 5})
        self.server.query_ids = ["333333333", "444444444"]
        week = self.client.search("", "trend", 1, 24)
        rated, unrated = week["items"]
        self.assertEqual((rated["rating_stars"], rated["rating_votes"], rated["votes_up"], rated["votes_down"]), (4, 88, 83, 5))
        self.assertAlmostEqual(rated["vote_score"], 0.707446813583374)
        self.assertIsNone(unrated["rating_stars"])
        self.assertEqual(unrated["rating_votes"], 0)
        self.assertEqual((week["time_range"], week["time_range_label"], week["sort_label"]), ("week", "1周", "最热门 · 1周"))
        last = self.server.query_calls[-1]
        self.assertEqual(last["days"], ["7"])
        self.assertEqual(last["return_vote_data"], ["true"])
        self.assertEqual(last["query_type"], ["3"])
        range_checks = [("today", "1"), ("month", "30"), ("three_months", "90"), ("six_months", "180"), ("year", "365")]
        for time_range, expected_days in range_checks:
            result = self.client.search("", "trend", 1, 24, time_range=time_range)
            self.assertEqual(result["time_range"], time_range)
            self.assertEqual(self.server.query_calls[-1]["days"], [expected_days])
            self.assertIn(result["time_range_label"], result["sort_label"])
        all_time = self.client.search("", "trend", 1, 24, time_range="all")
        self.assertEqual((all_time["time_range"], all_time["sort_label"]), ("all", "最热门 · 发布至今"))
        self.assertNotIn("days", self.server.query_calls[-1])
        unknown = self.client.search("", "trend", 1, 24, time_range="not-a-range")
        self.assertEqual(unknown["time_range"], "week")
        self.assertEqual(self.server.query_calls[-1]["days"], ["7"])
        for sort, expected_type, expected_label in [("rated", "0", "最受好评（发布至今）"), ("published", "1", "最近发行"), ("updated", "21", "最新更新"), ("subscribers", "9", "不重复订阅者总计")]:
            result = self.client.search("", sort, 1, 24)
            last = self.server.query_calls[-1]
            self.assertEqual(last["query_type"], [expected_type])
            self.assertEqual(result["sort_label"], expected_label)
            self.assertEqual(result["time_range"], "")
            self.assertNotIn("days", last)
            self.assertEqual(last["return_vote_data"], ["true"])
        keyword = self.client.search("witch", "trend", 1, 24)
        self.assertEqual(keyword["sort_label"], "关键词匹配")
        self.assertEqual(keyword["time_range"], "")
        self.assertNotIn("days", self.server.query_calls[-1])

    def test_details_comments_cache_translation_chunks_and_stale_fallback(self):
        page = """<div class="workshopItemTitle">Translatable Mod</div>
          <div class="fileRatingDetails"><img src="/public/images/sharedfiles/5-star_large.png"></div><div class="numRatings">7 个评价</div>
          <div class="workshopItemDescription">Hello world. This flashlight is brighter.<br>Second paragraph.</div>
          <div class="commentthread_comment" id="comment_abc"><a class="commentthread_author_link"><bdi>Alice</bdi></a><div class="commentthread_comment_timestamp" data-timestamp="1700000000"></div><div class="commentthread_comment_text">Great mod, thank you.</div></div>"""
        calls = {"page": 0, "translate": []}
        def provider(ident):
            calls["page"] += 1
            return page
        def translate(text):
            calls["translate"].append(text)
            return "中文：" + text
        path = self.root / "workshop_translation_cache.json"
        client = WorkshopClient(self.catalog, self.root / "rich_cache.json", timeout=2, page_fetcher=provider, translation_transport=translate,
                                details_cache_path=self.root / "workshop_details_cache.json", translation_cache_path=path)
        first = client.details("123456789")
        self.assertFalse(first["from_cache"])
        self.assertEqual((first["rating_stars"], first["rating_count"], first["comments_shown"]), (5, 7, 1))
        self.assertIn("This flashlight is brighter", first["description"])
        again = client.details("123456789")
        self.assertTrue(again["from_cache"])
        self.assertEqual(calls["page"], 1)
        translated = client.translate_part("123456789", "description")
        self.assertFalse(translated["from_cache"])
        self.assertEqual(translated["provider"], "MyMemory")
        self.assertIn("中文：", translated["translated"])
        self.assertTrue(calls["translate"])
        cached = client.translate_part("123456789", "description")
        self.assertTrue(cached["from_cache"])
        self.assertEqual(cached["translated"], translated["translated"])
        self.assertEqual(len(calls["translate"]), translated["chunks"])
        comment = client.translate_part("123456789", "comment", "abc")
        self.assertEqual(comment["part"], "comment:abc")
        self.assertIn("Great mod, thank you.", calls["translate"][-1])
        with self.assertRaises(WorkshopError) as missed:
            client.translate_part("123456789", "comment", "missing")
        self.assertEqual(missed.exception.code, "COMMENT_NOT_FOUND")
        chunks = WorkshopClient._translation_chunks("A" * 1000)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c.encode("utf-8")) <= 420 for c in chunks))
        self.assertEqual("".join(chunks), "A" * 1000)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(saved["items"]), 2)
        # A failed refresh still serves the last genuine public-page snapshot.
        def broken(ident):
            raise OSError("temporary")
        offline = WorkshopClient(self.catalog, self.root / "rich_cache.json", timeout=2, page_fetcher=broken, translation_transport=translate,
                                 details_cache_path=self.root / "workshop_details_cache.json", translation_cache_path=path)
        stale = offline.details("123456789", force=True)
        self.assertTrue(stale["stale"])
        self.assertEqual(stale["rating_stars"], 5)
        self.assertIn("上次成功缓存", stale["warning"])

    def test_search_timeout_falls_back_to_exact_filter_cache_even_after_reload(self):
        self.client.set_api_key("f" * 32)
        self.client.search_attempts = 1
        self.server.query_ids = ["111111111", "333333333"]
        first = self.client.search("", "trend", 2, 24, "melee", "all", "month")
        self.assertFalse(first["stale"])
        self.assertEqual((first["category"], first["time_range"], first["page"]), ("melee", "month", 2))
        cache_path = self.client.search_cache_path
        self.assertTrue(cache_path.exists())
        self.assertNotIn("f" * 32, cache_path.read_text(encoding="utf-8"))
        self.server.query_status = 503
        cached = self.client.search("", "trend", 2, 24, "melee", "all", "month")
        self.assertTrue(cached["from_cache"])
        self.assertTrue(cached["stale"])
        self.assertIn("相同筛选条件", cached["warning"])
        self.assertEqual(cached["items"][0]["id"], first["items"][0]["id"])
        self.assertEqual((cached["total"], cached["sort_label"], cached["time_range"]), (first["total"], "最热门 · 1个月", "month"))
        self.assertGreater(cached["cached_at"], 0)
        # Only the exact category/sort/page/time-range combination may use it.
        with self.assertRaises(WorkshopError) as missed:
            self.client.search("", "trend", 2, 24, "melee", "all", "week")
        self.assertEqual(missed.exception.code, "STEAM_UNREACHABLE")
        # A restart reloads the disk cache and can still serve the known filter.
        reloaded = WorkshopClient(self.catalog, self.cache, api_url=self.client.api_url, timeout=2, config_path=self.config_path,
                                  query_url=self.client.query_url, search_attempts=1, search_cache_path=cache_path)
        self.assertTrue(reloaded.has_api_key())
        restored = reloaded.search("", "trend", 2, 24, "melee", "all", "month")
        self.assertTrue(restored["stale"])
        self.assertEqual(restored["items"][0]["id"], "111111111")


if __name__ == "__main__":
    unittest.main(verbosity=2)
