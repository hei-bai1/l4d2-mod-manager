#!/usr/bin/env python3
"""Steam Workshop metadata client for the local L4D2 manager.

Uses Steam's public GetPublishedFileDetails endpoint (appid 550) anonymously.
It does not use an account password, bypass private items, or scrape mirrors.
The current network in this workspace has intermittent access to Steam; the
client therefore serves local catalog cards immediately, refreshes metadata in
a background thread, caches successful responses, and reports failures plainly.
"""

from __future__ import annotations

import html
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

from search_aliases import expand_chinese_query, has_cjk

APP_ID = 550
API_URL = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
QUERY_URL = "https://api.steampowered.com/IPublishedFileService/QueryFiles/v1/"

MAP_EXCLUDED_TAGS = ["Survivors", "Special Infected", "Common Infected", "Weapons", "Models", "Sounds",
                     "Scripts", "Textures", "UI", "Items", "Mutations", "Miscellaneous", "Other"]
_MAP_NON_MAP_TITLE = re.compile(
    r"(?i)(color corrections?|colour corrections?|loading screens?|retexture|texture pack|reskin|skin pack|"
    r"sound ?pack|music pack|intros?\b|v?script\b|particle|reverb|remover|\bweapons?\b|\bpistol\b|\brifle\b|"
    r"\bshotgun\b|\bsmg\b|\bsniper\b|grenade|medkit|\bhud\b|\bprops?\b|foliage|\bsign\b|poster|muzzle|"
    r"animations?\b|game over|death music|\bnpc\b|soldiers?\b|reloadable|photo mode|tank .*mechanic|"
    r"roller coaster train|替换|贴图|材质|特效|音效|音乐|脚本|模型|武器|界面|图标|字体|植物|道具)"
)
_MAP_NON_MAP_DESC = re.compile(
    r"(?i)(replaced all textures|replaces? all textures|replaces? (?:the )?.{0,45}(?:shotgun|pistol|rifle|model|train|sign)|"
    r"this mod adds npc|adds npc soldiers|disables? slowdown|no infected slowdown|color correction pack|"
    r"colour correction pack|texture replacement|replaces? .{0,35}with .{0,35}materials)"
)


def _looks_non_map(item: dict) -> bool:
    """Conservative post-filter for the curated map category. Steam has no
    dedicated 'map' tag; some Campaigns-tagged items are retextures, HUDs,
    weapons, scripts or NPCs. Only clearly descriptive matches are removed."""
    return bool(_MAP_NON_MAP_TITLE.search(str(item.get("title") or "")) or
                _MAP_NON_MAP_DESC.search(str(item.get("short_description") or "")))


# Curated two-level taxonomy. Top-level tags and character/weapon tags are the
# official L4D2 Workshop tags returned by Steam. Finer melee types are searched
# inside the official Melee tag using title/description terms (Steam QueryFiles
# search_text; OR is supported by Steam's text query).
WORKSHOP_CATEGORIES: list[dict] = [
    {"id": "all", "label": "全部工坊", "hint": "不限制官方标签", "tags": [], "match_all": True,
     "subcategories": [{"id": "all", "label": "全部结果", "group": "", "tags": [], "match_all": True}]},
    {"id": "people", "label": "人物模型", "hint": "幸存者 / 特殊感染者 / 普通感染者", "tags": ["Survivors", "Special Infected", "Common Infected"], "match_all": False,
     "subcategories": [
         {"id": "all", "label": "查看全部角色", "group": "全部角色", "tags": ["Survivors", "Special Infected", "Common Infected"], "match_all": False},
         {"id": "survivors", "label": "全部幸存者", "group": "幸存者", "tags": ["Survivors"], "match_all": True},
         {"id": "nick", "label": "Nick", "group": "幸存者", "tags": ["Nick"]}, {"id": "ellis", "label": "Ellis", "group": "幸存者", "tags": ["Ellis"]},
         {"id": "coach", "label": "Coach", "group": "幸存者", "tags": ["Coach"]}, {"id": "rochelle", "label": "Rochelle", "group": "幸存者", "tags": ["Rochelle"]},
         {"id": "zoey", "label": "Zoey", "group": "幸存者", "tags": ["Zoey"]}, {"id": "louis", "label": "Louis", "group": "幸存者", "tags": ["Louis"]},
         {"id": "bill", "label": "Bill", "group": "幸存者", "tags": ["Bill"]}, {"id": "francis", "label": "Francis", "group": "幸存者", "tags": ["Francis"]},
         {"id": "infected", "label": "全部特殊感染者", "group": "特殊感染者", "tags": ["Special Infected"], "match_all": True},
         {"id": "witch", "label": "Witch", "group": "特殊感染者", "tags": ["Witch"]}, {"id": "tank", "label": "Tank", "group": "特殊感染者", "tags": ["Tank"]},
         {"id": "hunter", "label": "Hunter", "group": "特殊感染者", "tags": ["Hunter"]}, {"id": "smoker", "label": "Smoker", "group": "特殊感染者", "tags": ["Smoker"]},
         {"id": "boomer", "label": "Boomer", "group": "特殊感染者", "tags": ["Boomer"]}, {"id": "spitter", "label": "Spitter", "group": "特殊感染者", "tags": ["Spitter"]},
         {"id": "jockey", "label": "Jockey", "group": "特殊感染者", "tags": ["Jockey"]}, {"id": "charger", "label": "Charger", "group": "特殊感染者", "tags": ["Charger"]},
         {"id": "common", "label": "普通感染者", "group": "其他感染者", "tags": ["Common Infected"]},
     ]},
    {"id": "melee", "label": "近战武器", "hint": "官方 Melee 标签，再按斧、刀、棍棒等细分", "tags": ["Melee"], "match_all": True,
     "subcategories": [
         {"id": "all", "label": "全部近战", "group": "全部", "tags": ["Melee"], "match_all": True},
         {"id": "axe", "label": "斧头", "group": "斧类", "tags": ["Melee"], "keywords": "axe OR hatchet OR 斧 OR 斧头 OR 战斧"},
         {"id": "fireaxe", "label": "消防斧", "group": "斧类", "tags": ["Melee"], "keywords": "fire axe OR fireaxe OR 消防斧 OR fire_axe"},
         {"id": "katana", "label": "武士刀", "group": "刀剑", "tags": ["Melee"], "keywords": "katana OR 武士刀 OR 太刀"},
         {"id": "machete", "label": "砍刀", "group": "刀剑", "tags": ["Melee"], "keywords": "machete OR 砍刀 OR 开山刀"},
         {"id": "crowbar", "label": "撬棍", "group": "棍棒", "tags": ["Melee"], "keywords": "crowbar OR 撬棍 OR 撬棒"},
         {"id": "baseball", "label": "棒球棒", "group": "棍棒", "tags": ["Melee"], "keywords": "baseball bat OR 棒球棒 OR 球棒"},
         {"id": "cricket", "label": "板球棒", "group": "棍棒", "tags": ["Melee"], "keywords": "cricket bat OR 板球棒"},
         {"id": "golf", "label": "高尔夫球杆", "group": "棍棒", "tags": ["Melee"], "keywords": "golf club OR 高尔夫"},
         {"id": "tonfa", "label": "警棍", "group": "棍棒", "tags": ["Melee"], "keywords": "tonfa OR nightstick OR 警棍"},
         {"id": "pan", "label": "平底锅", "group": "其他近战", "tags": ["Melee"], "keywords": "frying pan OR 平底锅"},
         {"id": "guitar", "label": "电吉他", "group": "其他近战", "tags": ["Melee"], "keywords": "electric guitar OR guitar OR 吉他"},
         {"id": "shovel", "label": "铲子", "group": "其他近战", "tags": ["Melee"], "keywords": "shovel OR 铁铲 OR 铲子"},
         {"id": "pitchfork", "label": "草叉", "group": "其他近战", "tags": ["Melee"], "keywords": "pitchfork OR 草叉 OR 干草叉"},
     ]},
    {"id": "firearms", "label": "枪械与投掷物", "hint": "按 Steam 官方武器标签细分", "tags": ["Rifle", "Sniper", "Shotgun", "SMG", "Pistol", "M60", "Grenade Launcher", "Throwable"], "match_all": False,
     "subcategories": [
         {"id": "all", "label": "全部枪械与投掷物", "group": "全部", "tags": ["Rifle", "Sniper", "Shotgun", "SMG", "Pistol", "M60", "Grenade Launcher", "Throwable"], "match_all": False},
         {"id": "rifle", "label": "步枪", "group": "枪械", "tags": ["Rifle"]}, {"id": "sniper", "label": "狙击枪", "group": "枪械", "tags": ["Sniper"]},
         {"id": "shotgun", "label": "霰弹枪", "group": "枪械", "tags": ["Shotgun"]}, {"id": "smg", "label": "冲锋枪", "group": "枪械", "tags": ["SMG"]},
         {"id": "pistol", "label": "手枪", "group": "枪械", "tags": ["Pistol"]}, {"id": "m60", "label": "M60", "group": "枪械", "tags": ["M60"]},
         {"id": "grenade", "label": "榴弹发射器", "group": "投掷物", "tags": ["Grenade Launcher"]}, {"id": "throwable", "label": "投掷物", "group": "投掷物", "tags": ["Throwable"]},
     ]},
    {"id": "maps", "label": "地图（精选）", "hint": "Campaigns 标签剔除人物/武器/模型/音效/脚本/贴图等内容类型，再按标题简介排除明显非地图",
     "tags": ["Campaigns"], "match_all": True, "exclude_tags": MAP_EXCLUDED_TAGS, "post_filter": "mapish",
     "subcategories": [{"id": "all", "label": "全部精选地图", "group": "全部", "tags": ["Campaigns"], "match_all": True,
                        "exclude_tags": MAP_EXCLUDED_TAGS, "post_filter": "mapish"}]},
    {"id": "campaigns", "label": "Campaigns 综合", "hint": "Steam 官方 Campaigns 标签：包含适用于战役的地图、NPC、枪械、脚本、音效等，不全是地图", "tags": ["Campaigns"], "match_all": True,
     "subcategories": [{"id": "all", "label": "全部 Campaigns 标签内容", "group": "全部", "tags": ["Campaigns"], "match_all": True}]},
    {"id": "items", "label": "道具与物品", "hint": "Steam 官方 Items 标签", "tags": ["Items"], "match_all": True,
     "subcategories": [{"id": "all", "label": "全部道具与物品", "group": "全部", "tags": ["Items"], "match_all": True}]},
]


TRENDING_TIME_RANGES: list[tuple[str, int, str]] = [
    ("today", 1, "今天"), ("week", 7, "1周"), ("month", 30, "1个月"),
    ("three_months", 90, "3个月"), ("six_months", 180, "6个月"),
    ("year", 365, "1年"), ("all", 0, "发布至今"),
]


def public_categories() -> list[dict]:
    """Taxonomy sent to the local UI; contains no credentials."""
    return [{"id": c["id"], "label": c["label"], "hint": c["hint"],
             "subcategories": [{"id": s["id"], "label": s["label"], "group": s.get("group", ""),
                                "preset": bool(s.get("keywords"))} for s in c["subcategories"]]}
            for c in WORKSHOP_CATEGORIES]


def _resolve_category(category: str, subcategory: str) -> tuple[dict, dict]:
    cat = next((c for c in WORKSHOP_CATEGORIES if c["id"] == category), WORKSHOP_CATEGORIES[0])
    sub = next((s for s in cat["subcategories"] if s["id"] == subcategory), cat["subcategories"][0])
    return cat, sub
USER_AGENT = "L4D2ModDeck/1.8 (local workshop metadata reader)"
TTL_SECONDS = 6 * 60 * 60
TRUSTED_ASSET_HOSTS = ("steamusercontent.com", "steamstatic.com", "steampowered.com", "akamaihd.net")
STEAM_PAGE = "https://steamcommunity.com/sharedfiles/filedetails/?id={}"


class WorkshopError(Exception):
    def __init__(self, message: str, code: str = "WORKSHOP_ERROR"):
        super().__init__(message)
        self.message = message
        self.code = code


def parse_workshop_ref(value: str) -> str:
    """Return a numeric Workshop id from an id, Steam page URL, or steam:// link."""
    text = str(value or "").strip()
    if re.fullmatch(r"\d{3,20}", text):
        return text
    direct = re.fullmatch(r"steam://url/CommunityFilePage/(\d{3,20})/?", text, re.I)
    if direct:
        return direct.group(1)
    try:
        parsed = urlparse(text)
    except ValueError as exc:
        raise WorkshopError("无法识别这个工坊链接或 ID。", "BAD_WORKSHOP_REF") from exc
    host = (parsed.hostname or "").lower()
    path = parsed.path.rstrip("/").lower()
    if parsed.scheme in {"http", "https"} and (host == "steamcommunity.com" or host.endswith(".steamcommunity.com")) and path in {"/sharedfiles/filedetails", "/workshop/filedetails"}:
        ids = parse_qs(parsed.query).get("id", [])
        if ids and re.fullmatch(r"\d{3,20}", ids[0]):
            return ids[0]
    raise WorkshopError("请粘贴 L4D2 工坊页面链接（…/sharedfiles/filedetails/?id=数字）或数字 ID。", "BAD_WORKSHOP_REF")


def resolve_download_source(value: str, client, filename: str | None = None,
                            preview_url: str | None = None) -> dict:
    """Resolve a Workshop page URL to its official CDN file URL, or pass a direct URL through."""
    raw = str(value or "").strip()
    try:
        ident = parse_workshop_ref(raw)
    except WorkshopError:
        return {"url": raw, "filename": filename, "preview_url": preview_url, "resolved_from_workshop": None}
    item = client.lookup(ident)["item"]
    file_url = str(item.get("file_url") or "")
    if not item.get("downloadable") or not file_url:
        raise WorkshopError("这个工坊条目没有可用的公开 file_url，不能直接下载。", "WORKSHOP_UNAVAILABLE")
    return {
        "url": file_url,
        "filename": (str(filename).strip() if filename else "") or item.get("filename") or None,
        "preview_url": (str(preview_url).strip() if preview_url else "") or item.get("preview_url") or None,
        "resolved_from_workshop": {
            "id": str(item.get("id") or ident),
            "title": str(item.get("title") or ""),
            "filename": str(item.get("filename") or ""),
        },
    }


def _int(value, default: int = 0) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def _clean_text(value, limit: int) -> str:
    text = re.sub(r"<[^>]*>", " ", str(value or ""))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _trusted_asset(url: str) -> bool:
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and any(host == suffix or host.endswith("." + suffix) for suffix in TRUSTED_ASSET_HOSTS)


def normalize_detail(detail: dict) -> dict:
    if _int(detail.get("result")) != 1:
        raise WorkshopError("Steam 没有返回这个工坊条目，可能已删除、隐藏或 ID 不存在。", "WORKSHOP_UNAVAILABLE")
    if _int(detail.get("consumer_app_id", detail.get("consumer_appid"))) != APP_ID:
        raise WorkshopError("这不是 Left 4 Dead 2 的创意工坊模组。", "NOT_L4D2_WORKSHOP")
    ident = str(detail.get("publishedfileid") or detail.get("id") or "")
    if not re.fullmatch(r"\d{3,20}", ident):
        raise WorkshopError("Steam 返回的工坊编号无效。", "WORKSHOP_BAD_RESPONSE")
    file_url = str(detail.get("file_url") or "")
    if not _trusted_asset(file_url):
        file_url = ""
        if str(detail.get("filename") or "").lower().endswith(".vpk"):
            file_url = ""
    preview = str(detail.get("preview_url") or "")
    if not _trusted_asset(preview):
        preview = ""
    tags = []
    for tag in detail.get("tags") or []:
        value = tag.get("tag", "") if isinstance(tag, dict) else str(tag)
        value = _clean_text(value, 32)
        if value and value not in tags:
            tags.append(value)
        if len(tags) >= 10:
            break
    vote = detail.get("vote_data") if isinstance(detail.get("vote_data"), dict) else {}
    try:
        vote_score = max(0.0, min(1.0, float(vote.get("score") or 0)))
    except (TypeError, ValueError):
        vote_score = 0.0
    votes_up = _int(vote.get("votes_up"))
    votes_down = _int(vote.get("votes_down"))
    rating_votes = votes_up + votes_down
    # Steam's Workshop page displays the official Bayesian score on a 5-star
    # scale (every non-zero tenth maps upward): ceil(score * 5). Verified
    # against public pages for scores 0.707->4, 0.653->4 and 0.831->5 stars.
    rating_stars = max(1, min(5, math.ceil(vote_score * 5))) if rating_votes > 0 and vote_score > 0 else None
    return {
        "id": ident,
        "title": _clean_text(detail.get("title"), 220) or f"Steam 工坊模组 #{ident}",
        "filename": Path(str(detail.get("filename") or "").replace("\\", "/")).name[:180],
        "file_size": _int(detail.get("file_size")),
        "file_url": file_url,
        "downloadable": bool(file_url),
        "preview_url": preview,
        "creator": str(detail.get("creator") or ""),
        "time_created": _int(detail.get("time_created")),
        "time_updated": _int(detail.get("time_updated")),
        "subscriptions": _int(detail.get("subscriptions")),
        "favorited": _int(detail.get("favorited")),
        "views": _int(detail.get("views")),
        "vote_score": vote_score,
        "votes_up": votes_up,
        "votes_down": votes_down,
        "rating_votes": rating_votes,
        "rating_stars": rating_stars,
        "tags": tags[:10],
        # GetPublishedFileDetails returns the full plain/HTML description in
        # "description"; some newer responses may only include a short variant.
        "short_description": _clean_text(detail.get("short_description") or detail.get("description"), 700),
        "steam_url": STEAM_PAGE.format(ident),
    }


class _PageNode:
    def __init__(self, tag: str = "#root", attrs=None):
        self.tag = tag
        self.attrs = dict(attrs or [])
        self.children = []

    @property
    def classes(self) -> set[str]:
        return set(str(self.attrs.get("class") or "").split())

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, _PageNode):
                yield from child.walk()


class _PageParser(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _PageNode()
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _PageNode(tag.lower(), attrs)
        self.stack[-1].children.append(node)
        if node.tag not in self.VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(_PageNode(tag.lower(), attrs))

    def handle_endtag(self, tag):
        tag = tag.lower()
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(data)


def _node_text(node: _PageNode, keep_lines: bool = False) -> str:
    parts: list[str] = []

    def walk(current):
        if isinstance(current, str):
            parts.append(current)
            return
        if current.tag == "br":
            parts.append("\n")
            return
        for child in current.children:
            walk(child)
        if keep_lines and current.tag in {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "blockquote"}:
            parts.append("\n")

    walk(node)
    text = "".join(parts).replace("\xa0", " ")
    if keep_lines:
        text = re.sub(r"[ \t\r\f\v]+", " ", text)
        text = re.sub(r" *\n *", "\n", text)
        return re.sub(r"\n{3,}", "\n\n", text).strip()
    return re.sub(r"\s+", " ", text).strip()


def parse_workshop_page(page_html: str, ident: str) -> dict:
    """Parse only public Workshop page fields: star display, votes count,
    description and the comments that the public page actually rendered."""
    parser = _PageParser()
    parser.feed(str(page_html or ""))
    nodes = list(parser.root.walk())
    title_node = next((n for n in nodes if "workshopItemTitle" in n.classes), None)
    title = _node_text(title_node) if title_node else ""
    if not title:
        raise ValueError("公开工坊页面没有可识别的模组标题（可能是网络错误、年龄门槛或已下架）")
    desc_node = next((n for n in nodes if "workshopItemDescription" in n.classes), None)
    description = _node_text(desc_node, keep_lines=True)[:30000] if desc_node else ""
    rating_stars = None
    rating_count = 0
    detail_node = next((n for n in nodes if "fileRatingDetails" in n.classes), None)
    if detail_node:
        for n in detail_node.walk():
            if n.tag == "img":
                match = re.search(r"/(\d)-star(?:_large)?\.png", n.attrs.get("src", ""))
                if match:
                    rating_stars = max(1, min(5, int(match.group(1))))
                    break
    count_node = next((n for n in nodes if "numRatings" in n.classes), None)
    if count_node:
        match = re.search(r"([\d,\.]+)", _node_text(count_node))
        if match:
            try:
                rating_count = int(match.group(1).replace(",", "").replace(".", ""))
            except ValueError:
                rating_count = 0
    comments = []
    for node in nodes:
        if "commentthread_comment" not in node.classes:
            continue
        text_node = next((n for n in node.walk() if "commentthread_comment_text" in n.classes), None)
        text = _node_text(text_node) if text_node else ""
        if not text:
            continue
        author_node = next((n for n in node.walk() if "commentthread_author_link" in n.classes), None)
        author = _node_text(author_node) if author_node else "Steam 用户"
        is_author = any("commentthread_workshop_authorbadge" in n.classes for n in node.walk())
        stamp = 0
        for n in node.walk():
            if "commentthread_comment_timestamp" in n.classes and n.attrs.get("data-timestamp"):
                try:
                    stamp = int(n.attrs["data-timestamp"])
                    break
                except ValueError:
                    pass
        cid = str(node.attrs.get("id") or f"{stamp}-{len(comments)}")
        if cid.startswith("comment_"):
            cid = cid[len("comment_"):]
        comments.append({"id": cid, "author": author[:80], "is_author": bool(is_author), "timestamp": stamp,
                         "text": text[:3000]})
        if len(comments) >= 30:
            break
    return {"id": str(ident), "title": title, "description": description,
            "rating_stars": rating_stars, "rating_count": rating_count,
            "comments": comments, "comments_shown": len(comments)}


class WorkshopClient:
    def __init__(self, catalog_path: Path | str, cache_path: Path | str, api_url: str = API_URL, timeout: float = 10.0,
                 config_path: Path | str | None = None, query_url: str | None = None,
                 details_cache_path: Path | str | None = None, translation_cache_path: Path | str | None = None,
                 page_fetcher=None, translation_transport=None, search_cache_path: Path | str | None = None,
                 search_timeout: float | None = None, search_attempts: int = 3, search_translator=None):
        self.catalog_path = Path(catalog_path)
        self.cache_path = Path(cache_path)
        self.api_url = api_url
        self.query_url = query_url or QUERY_URL
        self.timeout = timeout
        self.config_path = Path(config_path) if config_path else self.cache_path.with_name("workshop_config.json")
        self._api_key = ""
        try:
            config = json.loads(self.config_path.read_text(encoding="utf-8"))
            candidate = str(config.get("steam_web_api_key") or "")
            if re.fullmatch(r"[0-9A-Fa-f]{32}", candidate):
                self._api_key = candidate
        except (OSError, ValueError, AttributeError):
            pass
        self.lock = threading.RLock()
        self.refreshing = False
        self.last_error: str | None = None
        self.last_failure = 0.0
        self.cache = {"schema": 1, "updated_at": 0, "items": {}}
        try:
            loaded = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("schema") == 1 and isinstance(loaded.get("items"), dict):
                self.cache = loaded
        except (OSError, ValueError):
            pass
        self.details_cache_path = Path(details_cache_path) if details_cache_path else self.cache_path.with_name("workshop_details_cache.json")
        self.translation_cache_path = Path(translation_cache_path) if translation_cache_path else self.cache_path.with_name("workshop_translation_cache.json")
        self.search_cache_path = Path(search_cache_path) if search_cache_path else self.cache_path.with_name("workshop_search_cache.json")
        self.details_cache = {"schema": 1, "items": {}}
        self.translation_cache = {"schema": 1, "items": {}}
        self.search_cache = {"schema": 2, "items": {}}
        self.search_timeout = max(float(search_timeout), 4.0) if search_timeout is not None else max(float(timeout), 12.0)
        self.search_attempts = max(1, min(5, int(search_attempts)))
        for attr, path in (("details_cache", self.details_cache_path), ("translation_cache", self.translation_cache_path), ("search_cache", self.search_cache_path)):
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                expected_schema = 2 if attr == "search_cache" else 1
                if isinstance(loaded, dict) and loaded.get("schema") == expected_schema and isinstance(loaded.get("items"), dict):
                    setattr(self, attr, loaded)
            except (OSError, ValueError):
                pass
        self.page_fetcher = page_fetcher
        self.translation_transport = translation_transport
        self.search_translator = search_translator
        self._search_translation_cache: dict[str, str] = {}

    # ----------------------------------------------------------- local secret
    def has_api_key(self) -> bool:
        return bool(self._api_key)

    def set_api_key(self, value: str) -> None:
        key = str(value or "").strip()
        if not re.fullmatch(r"[0-9A-Fa-f]{32}", key):
            raise WorkshopError("Steam Web API Key 格式应为32位字母数字。请从官方申请页复制完整 Key。", "BAD_STEAM_KEY")
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.config_path.with_suffix(".tmp")
            temp.write_text(json.dumps({"schema": 1, "steam_web_api_key": key}, indent=2), encoding="utf-8")
            try:
                os.chmod(temp, 0o600)
            except OSError:
                pass
            os.replace(temp, self.config_path)
            self._api_key = key
        except OSError as exc:
            raise WorkshopError("无法把 Steam Key 保存到本机配置文件。", "KEY_SAVE_FAILED") from exc

    def clear_api_key(self) -> None:
        self._api_key = ""
        try:
            self.config_path.unlink(missing_ok=True)
        except OSError as exc:
            raise WorkshopError("无法清除本机配置文件中的 Steam Key。", "KEY_DELETE_FAILED") from exc

    # -------------------------------------------------------------- local map
    def local_mods(self) -> list[dict]:
        try:
            catalog = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        addons = Path(catalog["addons_root"])
        library = Path(catalog["library_root"])
        mods = []
        for scheme in catalog.get("schemes", []):
            for mod in scheme.get("mods", []):
                ident = str(mod.get("id") or "")
                if not ident.isdigit():
                    continue
                files = mod.get("files", [])
                vpk = next((f for f in files if f.get("kind") == "vpk"), None)
                jpg = next((f for f in files if f.get("kind") == "thumbnail"), None)
                thumb = None
                if jpg:
                    for candidate in (library / scheme["folder"] / jpg["filename"], addons / jpg["filename"]):
                        if candidate.is_file():
                            thumb = candidate
                            break
                mods.append({"id": ident, "title": mod.get("title", ""), "vpk_filename": mod.get("vpk_filename", ""),
                             "file_size": (vpk or {}).get("size", 0), "scheme": scheme["key"],
                             "thumb_path": thumb})
        return mods

    def local_thumbnail(self, ident: str) -> Path | None:
        if not re.fullmatch(r"\d{3,20}", str(ident)):
            return None
        return next((m["thumb_path"] for m in self.local_mods() if m["id"] == ident and m.get("thumb_path")), None)

    # -------------------------------------------------------------------- cache
    def _save_cache(self) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.cache_path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, self.cache_path)
        except OSError:
            pass

    # --------------------------------------------------------------- public API
    def _fetch_batch(self, ids: list[str]) -> dict:
        clean_ids = [str(i) for i in ids if re.fullmatch(r"\d{3,20}", str(i))][:50]
        if not clean_ids:
            raise WorkshopError("没有可查询的工坊编号。", "BAD_WORKSHOP_REF")
        payload = {"itemcount": str(len(clean_ids)), **{f"publishedfileids[{i}]": ident for i, ident in enumerate(clean_ids)}}
        body = urlencode(payload).encode("ascii")
        last = "Steam 接口没有响应"
        for attempt in range(2):
            try:
                request = Request(self.api_url, data=body, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
                deadline = time.monotonic() + self.timeout * 1.22
                with urlopen(request, timeout=self.timeout) as response:
                    parts = []
                    while True:
                        # urllib's timeout is per socket operation. A server
                        # trickling a few bytes can otherwise keep a background
                        # refresh alive indefinitely; enforce an overall cap.
                        if time.monotonic() > deadline:
                            raise TimeoutError("Steam metadata response exceeded overall deadline")
                        part = response.read(65536)
                        if not part:
                            break
                        parts.append(part)
                        if sum(map(len, parts)) > 30 * 1024 * 1024:
                            raise WorkshopError("Steam 返回的资料过大，已停止解析。", "WORKSHOP_BAD_RESPONSE")
                    raw = b"".join(parts)
                if len(raw) > 30 * 1024 * 1024:
                    raise WorkshopError("Steam 返回的资料过大，已停止解析。", "WORKSHOP_BAD_RESPONSE")
                result = json.loads(raw.decode("utf-8"))
                details = (result.get("response") or {}).get("publishedfiledetails")
                if not isinstance(details, list):
                    raise WorkshopError("Steam 返回的工坊资料格式无法识别。", "WORKSHOP_BAD_RESPONSE")
                items, failed = [], {}
                for detail in details:
                    ident = str(detail.get("publishedfileid") or "")
                    try:
                        items.append(normalize_detail(detail))
                    except WorkshopError as exc:
                        failed[ident] = {"code": exc.code, "error": exc.message}
                for ident in clean_ids:
                    if ident not in {x["id"] for x in items} and ident not in failed:
                        failed[ident] = {"code": "WORKSHOP_UNAVAILABLE", "error": "Steam 没有返回这个条目。"}
                return {"items": items, "failed": failed}
            except HTTPError as exc:
                last = f"Steam 接口返回 HTTP {exc.code}"
                if exc.code not in (429, 500, 502, 503, 504):
                    break
            except WorkshopError:
                raise
            except (URLError, TimeoutError, OSError, ValueError) as exc:
                last = "Steam 接口连接超时" if isinstance(exc, (URLError, TimeoutError, OSError)) else "Steam 返回内容无法解析"
            if attempt == 0:
                time.sleep(1.2)
        raise WorkshopError(f"{last}。当前网络可能无法直连 Steam，稍后重试；已缓存的成功资料仍可使用。", "STEAM_UNREACHABLE")

    def _store_items(self, items: list[dict]) -> None:
        now = int(time.time())
        with self.lock:
            for item in items:
                saved = dict(item)
                saved["fetched_at"] = now
                self.cache["items"][item["id"]] = saved
            self.cache["updated_at"] = now
            self._save_cache()

    def _refresh_ids(self, ids: list[str]) -> dict:
        merged = {"items": [], "failed": {}, "errors": []}
        errors = []
        for index in range(0, len(ids), 50):
            batch = ids[index:index + 50]
            try:
                result = self._fetch_batch(batch)
            except WorkshopError as exc:
                errors.append(exc.message)
                merged["errors"].append(exc)
                continue
            self._store_items(result["items"])
            merged["items"].extend(result["items"])
            merged["failed"].update(result["failed"])
        with self.lock:
            if errors:
                self.last_error = " ".join(errors)
                self.last_failure = time.time()
            else:
                self.last_error = None
                self.last_failure = 0.0
        return merged

    def start_refresh(self, force: bool = False) -> bool:
        local_ids = [m["id"] for m in self.local_mods()]
        now = int(time.time())
        with self.lock:
            if self.refreshing:
                return False
            # After a failed network attempt, do not let every unrelated
            # snapshot GET start a new long refresh. The explicit Refresh button
            # (force=True) bypasses this cooldown; normal reads retry after 30s.
            if not force and self.last_error and time.time() - self.last_failure < 30:
                return False
            missing = [ident for ident in local_ids if force or ident not in self.cache["items"]
                       or now - _int(self.cache["items"][ident].get("fetched_at")) > TTL_SECONDS]
            if not missing:
                return False
            self.refreshing = True
            self.last_error = None
            self.last_failure = 0.0

        def work():
            try:
                self._refresh_ids(missing)
            except Exception as exc:  # never leave polling stuck
                with self.lock:
                    self.last_error = f"刷新 Steam 工坊资料失败：{type(exc).__name__}"
                    self.last_failure = time.time()
            finally:
                with self.lock:
                    self.refreshing = False

        threading.Thread(target=work, name="workshop-refresh", daemon=True).start()
        return True

    def _enrich(self, item: dict, local_map: dict[str, dict], cached: bool = True) -> dict:
        ident = item["id"]
        local = local_map.get(ident)
        copy = dict(item)
        copy["in_catalog"] = bool(local)
        copy["local_match"] = "id" if local else ""
        copy["local_title"] = local["title"] if local else ""
        copy["local_scheme"] = local["scheme"] if local else ""
        copy["metadata_status"] = "cached" if cached else "official"
        if cached:
            fallback_thumb = f"/api/workshop/thumb?id={ident}" if local and local.get("thumb_path") else ""
            copy["thumbnail"] = copy.get("preview_url") or fallback_thumb
            copy["fetched_at"] = item.get("fetched_at", 0)
        else:
            fallback_thumb = f"/api/workshop/thumb?id={ident}" if local and local.get("thumb_path") else ""
            copy["thumbnail"] = copy.get("preview_url") or fallback_thumb
        return copy

    def snapshot(self, trigger: bool = True, force: bool = False) -> dict:
        local_mods = self.local_mods()
        local_map = {m["id"]: m for m in local_mods}
        if trigger:
            self.start_refresh(force)
        with self.lock:
            cached_items = dict(self.cache.get("items", {}))
            refreshing = self.refreshing
            error = self.last_error
            updated = _int(self.cache.get("updated_at"))
        items = []
        cached_local = 0
        for local in local_mods:
            ident = local["id"]
            if ident in cached_items:
                items.append(self._enrich(cached_items[ident], local_map, True))
                cached_local += 1
            else:
                thumb = f"/api/workshop/thumb?id={ident}" if local.get("thumb_path") else ""
                items.append({"id": ident, "title": local["title"], "filename": local["vpk_filename"],
                              "file_size": local["file_size"], "file_url": "", "downloadable": False,
                              "preview_url": "", "thumbnail": thumb, "creator": "", "time_created": 0,
                              "time_updated": 0, "subscriptions": 0, "favorited": 0, "views": 0, "tags": [],
                              "short_description": "", "steam_url": STEAM_PAGE.format(ident),
                              "in_catalog": True, "local_title": local["title"], "local_scheme": local["scheme"],
                              "metadata_status": "pending" if refreshing else "local_only",
                              "fetched_at": 0,
                              "stale": False})
        if refreshing:
            status = "loading" if cached_local == 0 else "refreshing"
        elif error:
            status = "stale" if cached_local else "error"
        elif not local_mods:
            status = "empty"
        elif cached_local == len(local_mods):
            status = "ready"
        else:
            status = "partial"
        return {"ok": True, "appid": APP_ID, "items": items, "local_count": len(local_mods),
                "cached_count": cached_local, "status": status, "refreshing": refreshing,
                "last_error": error or "", "updated_at": updated,
                "key_configured": self.has_api_key(),
                "categories": public_categories(),
                "network_note": "只列出方案库中已有 Steam 工坊 ID 的模组；不是 Steam 全站热门/搜索列表。可粘贴其他公开 L4D2 工坊链接查询。"}

    def lookup(self, query: str) -> dict:
        ident = parse_workshop_ref(query)
        local_mods = self.local_mods()
        local_map = {m["id"]: m for m in local_mods}
        with self.lock:
            cached = self.cache.get("items", {}).get(ident)
        if cached:
            return {"ok": True, "item": self._enrich(cached, local_map, True), "from_cache": True}
        result = self._refresh_ids([ident])
        if result["items"]:
            with self.lock:
                saved = self.cache["items"][ident]
            return {"ok": True, "item": self._enrich(saved, local_map, True), "from_cache": False}
        if result["errors"]:
            raise result["errors"][0]
        failure = result["failed"].get(ident) or {}
        raise WorkshopError(failure.get("error") or "Steam 没有返回这个工坊条目。", failure.get("code") or "WORKSHOP_UNAVAILABLE")

    # ------------------------------------------ public page details / comments
    def _save_named_cache(self, attr: str, path: Path) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(getattr(self, attr), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            os.replace(temp, path)
        except OSError:
            pass

    def _download_public_page(self, ident: str) -> str:
        candidates = []
        for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(variable)
            if base:
                candidates.extend([Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                                   Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"])
        executable = next((str(p) for p in candidates if p.is_file()), None)
        if not executable:
            raise WorkshopError("没有找到可用于读取公开工坊页面的 Edge/Chrome 浏览器。", "WORKSHOP_PAGE_UNAVAILABLE")
        profile = tempfile.mkdtemp(prefix="l4d2-ws-page-")
        try:
            args = [executable, "--headless=new", "--disable-gpu", "--no-first-run", "--disable-background-networking",
                    "--disable-component-update", "--hide-scrollbars", "--user-data-dir=" + profile,
                    "--virtual-time-budget=9000", "--dump-dom",
                    f"https://steamcommunity.com/sharedfiles/filedetails/?id={ident}&l=schinese"]
            proc = subprocess.run(args, capture_output=True, timeout=28,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if proc.returncode != 0:
                raise WorkshopError("读取 Steam 公开工坊页面失败。", "WORKSHOP_PAGE_UNAVAILABLE")
            return proc.stdout.decode("utf-8-sig", "replace")
        except subprocess.TimeoutExpired:
            raise WorkshopError("Steam 公开工坊页面读取超时，请稍后重试。", "WORKSHOP_PAGE_UNAVAILABLE") from None
        except OSError as exc:
            raise WorkshopError("无法启动浏览器读取公开工坊页面。", "WORKSHOP_PAGE_UNAVAILABLE") from exc
        finally:
            shutil.rmtree(profile, ignore_errors=True)

    def details(self, ident: str, force: bool = False) -> dict:
        """Star display, rating count, full description and public comments.

        Steam has no public Web API for Workshop comments; these fields come
        from the read-only public item page rendered by an isolated headless
        browser. Results are cached for six hours and never include cookies.
        """
        ident = str(ident or "").strip()
        if not re.fullmatch(r"\d{3,20}", ident):
            raise WorkshopError("工坊编号格式不正确。", "BAD_WORKSHOP_REF")
        with self.lock:
            cached = self.details_cache["items"].get(ident)
        if cached and not force and time.time() - float(cached.get("fetched_at", 0)) < 6 * 3600:
            return {**cached, "from_cache": True}
        try:
            page_html = self.page_fetcher(ident) if self.page_fetcher else self._download_public_page(ident)
            parsed = parse_workshop_page(page_html, ident)
            record = {**parsed, "fetched_at": time.time(), "source": "Steam 公开工坊页面（只读）"}
            with self.lock:
                self.details_cache["items"][ident] = record
                self._save_named_cache("details_cache", self.details_cache_path)
            return {**record, "from_cache": False}
        except Exception as exc:
            if cached:
                return {**cached, "from_cache": True, "stale": True,
                        "warning": "暂时无法刷新公开工坊页面，下面显示上次成功缓存的评分、描述和评论。"}
            message = exc.message if isinstance(exc, WorkshopError) else "Steam 公开工坊页面暂时不可达，或页面结构无法识别。"
            raise WorkshopError(message, "WORKSHOP_PAGE_UNAVAILABLE") from exc

    @staticmethod
    def _translation_chunks(text: str, max_bytes: int = 420) -> list[str]:
        chunks, buffer = [], ""
        for token in re.split(r"(?<=[。！？.!?;；\n])", str(text)):
            if not token:
                continue
            if len((buffer + token).encode("utf-8")) <= max_bytes:
                buffer += token
                continue
            if buffer.strip():
                chunks.append(buffer.strip())
                buffer = ""
            if len(token.encode("utf-8")) <= max_bytes:
                buffer = token.strip()
            else:
                for char in token:
                    if len((buffer + char).encode("utf-8")) > max_bytes and buffer:
                        chunks.append(buffer.strip())
                        buffer = ""
                    buffer += char
        if buffer.strip():
            chunks.append(buffer.strip())
        return chunks

    def _translate_chunk_request(self, text: str) -> str:
        if self.translation_transport:
            return str(self.translation_transport(text))
        query = urlencode({"q": text, "langpair": "Autodetect|zh-CN"})
        url = "https://api.mymemory.translated.net/get?" + query
        last = "翻译服务没有响应"
        for attempt in range(2):
            try:
                with urlopen(Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}), timeout=14) as response:
                    data = json.loads(response.read(2 * 1024 * 1024).decode("utf-8"))
                status = _int(data.get("responseStatus"))
                detail = str(data.get("responseDetails") or "")
                if data.get("quotaFinished") or status == 429 or "QUOTA" in detail.upper():
                    raise WorkshopError("翻译服务的免费额度暂时用完，请稍后再试，或先查看原文。", "TRANSLATION_QUOTA")
                if status == 403 and "DISTINCT LANGUAGES" in detail.upper():
                    # MyMemory auto-detected this chunk as already Chinese (or
                    # mostly console commands). Keep it verbatim instead of
                    # failing the whole description translation.
                    return text
                translated = (data.get("responseData") or {}).get("translatedText")
                if status != 200 or not isinstance(translated, str) or not translated.strip() or "MYMEMORY WARNING" in translated.upper():
                    last = "翻译服务返回无法识别"
                else:
                    return html.unescape(translated).strip()
            except HTTPError as exc:
                if exc.code == 429:
                    raise WorkshopError("翻译服务请求太频繁或额度用完，请稍后再试。", "TRANSLATION_QUOTA") from None
                last = f"翻译服务返回 HTTP {exc.code}"
            except WorkshopError:
                raise
            except (URLError, TimeoutError, OSError, ValueError, AttributeError) as exc:
                last = "翻译服务连接超时" if isinstance(exc, (URLError, TimeoutError, OSError)) else "翻译服务返回无法解析"
            if attempt == 0:
                time.sleep(1.0)
        raise WorkshopError(f"{last}。请稍后重试；原文仍然保留。", "TRANSLATION_UNAVAILABLE")

    def translate_part(self, ident: str, part: str, comment_id: str = "", force: bool = False) -> dict:
        data = self.details(ident)
        if part == "description":
            source = str(data.get("description") or "")
            cache_part = "description"
        elif part == "comment":
            comment = next((c for c in data.get("comments", []) if str(c.get("id")) == str(comment_id)), None)
            if not comment:
                raise WorkshopError("没有找到要翻译的那条评论；请刷新详情后重试。", "COMMENT_NOT_FOUND")
            source = str(comment.get("text") or "")
            cache_part = "comment:" + str(comment_id)
        else:
            raise WorkshopError("只支持翻译模组描述或工坊评论。", "BAD_TRANSLATE_PART")
        if not source.strip():
            raise WorkshopError("这段内容没有可翻译的文字。", "NOTHING_TO_TRANSLATE")
        cache_key = hashlib.sha256(("zh-CN\0" + source).encode("utf-8")).hexdigest()
        with self.lock:
            cached = self.translation_cache["items"].get(cache_key)
        if cached and not force:
            return {"ok": True, "translated": cached["translated"], "provider": cached.get("provider", "MyMemory"),
                    "part": cache_part, "from_cache": True, "chunks": cached.get("chunks", 1)}
        pieces = self._translation_chunks(source)
        translated_parts = [self._translate_chunk_request(piece) for piece in pieces]
        translated = "\n".join(p for p in translated_parts if p).strip()
        if not translated:
            raise WorkshopError("翻译服务没有返回文字。", "TRANSLATION_UNAVAILABLE")
        record = {"translated": translated, "provider": "MyMemory", "target": "zh-CN",
                  "created_at": time.time(), "chunks": len(pieces)}
        with self.lock:
            self.translation_cache["items"][cache_key] = record
            self._save_named_cache("translation_cache", self.translation_cache_path)
        return {"ok": True, "translated": translated, "provider": "MyMemory", "part": cache_part,
                "from_cache": False, "chunks": len(pieces)}

    def _translate_search_keyword(self, text: str) -> str:
        """Optional zh-CN -> en translation for Chinese search phrases not fully
        covered by the local glossary. Failure just leaves the local expansion."""
        value = re.sub(r"\s+", " ", str(text or "")).strip()[:180]
        if not value:
            return ""
        if self.search_translator:
            return str(self.search_translator(value) or "")
        if value in self._search_translation_cache:
            return self._search_translation_cache[value]
        params = urlencode({"q": value, "langpair": "zh-CN|en-US"})
        url = "https://api.mymemory.translated.net/get?" + params
        translated = ""
        try:
            with urlopen(Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}), timeout=min(float(self.timeout), 6.0)) as response:
                data = json.loads(response.read(1024 * 1024).decode("utf-8"))
            raw = (data.get("responseData") or {}).get("translatedText")
            if _int(data.get("responseStatus")) == 200 and not data.get("quotaFinished") and isinstance(raw, str) and "MYMEMORY WARNING" not in raw.upper():
                translated = html.unescape(raw).strip()
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, AttributeError):
            translated = ""
        self._search_translation_cache[value] = translated
        return translated

    def search(self, query: str = "", sort: str = "trend", page: int = 1, page_size: int = 24,
               category: str = "all", subcategory: str = "all", time_range: str = "week") -> dict:
        """Search the whole L4D2 Workshop through the official QueryFiles API.

        The API key travels only to api.steampowered.com and is never included
        in returned data or exception text. Trending browsing uses query_type=3,
        with an optional text search switching to query_type=12.
        """
        if not self.has_api_key():
            raise WorkshopError("尚未配置 Steam Web API Key，不能使用全站热榜/关键词搜索。当前仍可使用已关联的工坊卡片和按链接/ID 查询。", "NO_STEAM_KEY")
        sort_map = {"trend": (3, "最热门"), "rated": (0, "最受好评（发布至今）"), "published": (1, "最近发行"),
                    "updated": (21, "最新更新"), "subscribers": (9, "不重复订阅者总计")}
        if sort not in sort_map:
            sort = "trend"
        try:
            page = max(1, min(1000, int(page)))
            page_size = max(1, min(30, int(page_size)))
        except (TypeError, ValueError):
            page, page_size = 1, 24
        keyword = re.sub(r"\s+", " ", str(query or "")).strip()[:180]
        cat, sub = _resolve_category(str(category or "all"), str(subcategory or "all"))
        tags = list(sub.get("tags", cat["tags"]))
        match_all = bool(sub.get("match_all", True))
        excluded_tags = list(sub.get("exclude_tags", cat.get("exclude_tags", [])))
        post_filter = str(sub.get("post_filter", cat.get("post_filter", "")) or "")
        preset = str(sub.get("keywords") or "")
        # A typed query narrows inside the selected official tag. With an empty
        # box, finer melee presets supply Steam's title/description search_text.
        expansion = {"search_text": keyword or preset, "query_expanded": False, "alias_hits": [], "translated_query": "", "expanded_terms": [keyword] if keyword else []}
        if keyword and has_cjk(keyword):
            expansion = expand_chinese_query(keyword, self._translate_search_keyword)
        search_text = expansion["search_text"]
        preset_used = bool(preset and not keyword)
        query_type, sort_label = (12, "关键词匹配") if search_text else sort_map[sort]
        ranges = {item[0]: item for item in TRENDING_TIME_RANGES}
        selected_range = ranges.get(str(time_range or "week"), ranges["week"])
        use_time_range = sort == "trend" and not search_text
        if use_time_range:
            sort_label = f"{sort_label} · {selected_range[2]}"
        params: list[tuple[str, str]] = [
            ("key", self._api_key), ("query_type", str(query_type)), ("page", str(page)), ("numperpage", str(page_size)),
            ("appid", str(APP_ID)), ("return_short_description", "true"), ("strip_description_bbcode", "true"), ("language", "schinese"),
        ]
        for index, tag in enumerate(tags):
            params.append((f"requiredtags[{index}]", tag))
        for index, tag in enumerate(excluded_tags):
            params.append((f"excludedtags[{index}]", tag))
        if tags:
            params.append(("match_all_tags", "true" if match_all else "false"))
        if search_text:
            params.append(("search_text", search_text))
        if use_time_range and selected_range[1] > 0:
            params.append(("days", str(selected_range[1])))
        params.append(("return_vote_data", "true"))
        url = self.query_url + "?" + urlencode(params)
        cache_key = hashlib.sha256(json.dumps([search_text, sort, page, page_size, cat["id"], sub["id"], selected_range[0] if use_time_range else ""], ensure_ascii=False).encode("utf-8")).hexdigest()
        last = "Steam 查询接口没有响应"
        result = None
        for attempt in range(self.search_attempts):
            try:
                deadline = time.monotonic() + self.search_timeout * 1.22
                with urlopen(Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}), timeout=self.search_timeout) as response:
                    parts = []
                    while True:
                        if time.monotonic() > deadline:
                            raise TimeoutError("Steam search response exceeded overall deadline")
                        part = response.read(65536)
                        if not part:
                            break
                        parts.append(part)
                        if sum(map(len, parts)) > 20 * 1024 * 1024:
                            raise WorkshopError("Steam 搜索返回的资料过大。", "WORKSHOP_BAD_RESPONSE")
                    result = json.loads(b"".join(parts).decode("utf-8"))
                break
            except HTTPError as exc:
                if exc.code in (401, 403):
                    raise WorkshopError("Steam 拒绝了全站查询。请检查填写的 API Key 是否完整有效，或在 Steam 开发者页面重新生成后再试。", "STEAM_KEY_REJECTED") from None
                if exc.code == 429:
                    raise WorkshopError("Steam 查询太频繁（HTTP 429），请稍等一会再搜索。", "STEAM_RATE_LIMITED") from None
                last = f"Steam 查询接口返回 HTTP {exc.code}"
            except (URLError, TimeoutError, OSError, ValueError) as exc:
                last = "Steam 查询接口连接超时" if isinstance(exc, (URLError, TimeoutError, OSError)) else "Steam 查询返回无法解析"
            if attempt + 1 < self.search_attempts:
                time.sleep(1.0 if attempt == 0 else 2.0)
        if result is None:
            with self.lock:
                cached = self.search_cache["items"].get(cache_key)
            saved_at = float((cached or {}).get("saved_at", 0))
            if cached and time.time() - saved_at < 24 * 3600 and isinstance(cached.get("response"), dict):
                fallback = dict(cached["response"])
                fallback.update({"from_cache": True, "stale": True, "cached_at": saved_at,
                                 "warning": f"Steam 查询接口暂时连接超时。下面显示相同筛选条件 {datetime.fromtimestamp(saved_at).strftime('%m-%d %H:%M')} 成功取得的缓存结果，不是重新联网的数据。"})
                return fallback
            raise WorkshopError(f"{last}。请稍后重试。", "STEAM_UNREACHABLE")
        response = result.get("response") if isinstance(result, dict) else None
        if not isinstance(response, dict):
            raise WorkshopError("Steam 查询返回格式无法识别。", "WORKSHOP_BAD_RESPONSE")
        details = response.get("publishedfiledetails") or []
        local_map = {m["id"]: m for m in self.local_mods()}
        raw_items = []
        for detail in details:
            try:
                raw_items.append(normalize_detail(detail))
            except WorkshopError:
                continue
        if raw_items:
            self._store_items(raw_items)
        items = [self._enrich(item, local_map, False) for item in raw_items]
        total = _int(response.get("total"), len(items))
        page_count = min(1000, max(1, (total + page_size - 1) // page_size)) if total else 1
        filtered_out = 0
        if post_filter == "mapish":
            kept = [item for item in items if not _looks_non_map(item)]
            filtered_out = len(items) - len(kept)
            items = kept
        payload = {"ok": True, "items": items, "total": total, "page": page, "page_size": page_size,
                "pages": page_count, "sort": sort if not search_text else "keyword", "sort_label": sort_label, "query": keyword,
                "category": cat["id"], "category_label": cat["label"], "subcategory": sub["id"], "subcategory_label": sub["label"],
                "tags": tags, "match_all_tags": match_all, "preset_used": preset_used,
                "query_expanded": expansion["query_expanded"], "search_text": search_text,
                "translated_query": expansion["translated_query"], "alias_hits": expansion["alias_hits"],
                "excluded_tags": excluded_tags, "post_filter": post_filter, "filtered_out_count": filtered_out,
                "time_range": selected_range[0] if use_time_range else "", "time_range_label": selected_range[2] if use_time_range else "",
                "local_owned_count": sum(1 for item in items if item["in_catalog"])}
        with self.lock:
            now = time.time()
            self.search_cache["items"][cache_key] = {"saved_at": now, "response": payload}
            if len(self.search_cache["items"]) > 30:
                oldest = sorted(self.search_cache["items"], key=lambda k: self.search_cache["items"][k].get("saved_at", 0))[:-30]
                for key in oldest:
                    self.search_cache["items"].pop(key, None)
            self._save_named_cache("search_cache", self.search_cache_path)
        return {**payload, "from_cache": False, "stale": False}

    def lookup_with_source(self, query: str) -> tuple[dict, bool]:
        """Internal helper for tests/callers that want the direct-from-network flag."""
        response = self.lookup(query)
        return response["item"], not bool(response["from_cache"])
