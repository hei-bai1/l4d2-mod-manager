from __future__ import annotations

import re
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"


class UIMenuTests(unittest.TestCase):
    def setUp(self):
        self.html = (WEB / "index.html").read_text(encoding="utf-8")
        self.js = (WEB / "app.js").read_text(encoding="utf-8")
        self.css = (WEB / "styles.css").read_text(encoding="utf-8")

    def test_menu_has_exactly_the_five_requested_views(self):
        self.assertEqual(re.findall(r'data-nav="([^"]+)"', self.html), ["schemes", "mods", "downloader", "downloadmods", "crash"])
        for view in ["view-schemes", "view-mods", "view-downloader", "view-downloadmods", "view-crash"]:
            self.assertEqual(self.html.count(f'id="{view}"'), 1, view)
        self.assertNotIn('<dialog id="downloadDialog"', self.html)
        self.assertNotIn('<dialog id="crashDialog"', self.html)
        self.assertIn('id="dlTemplate" hidden', self.html)
        self.assertIn('id="crashTemplate" hidden', self.html)

    def test_menu_switches_views_and_mods_view_has_real_filters(self):
        for needle in ["function switchView(view)", "function renderModManager(state)", "function applyModFilters()", "async function startModDownload()", "async function toggleMod(id)", "async function loadConflicts(force = false)", 'data-mm-goto', 'data-mod-toggle', "mm-conflict-panel", "replace_conflicts: true", "view-downloadmods"]:
            self.assertIn(needle, self.js)
        for control in ["modSearch", "modSchemeFilter", "modStatusFilter", "modSort", "modManagerList", "modDlUrl", "modDlStart", "modOpenInbox", "modOpenOrganizer"]:
            self.assertIn(f'id="{control}"', self.html)
        self.assertGreaterEqual(self.js.count("switchView("), 3)

    def test_menu_layout_has_desktop_sidebar_and_mobile_wrap(self):
        for needle in [".app-body", ".sidebar", ".side-link.is-active", ".mod-manager-list", ".mod-dl-grid", "@media (max-width: 920px)", "flex-wrap: wrap"]:
            self.assertIn(needle, self.css)

    def test_shutdown_button_is_in_top_menu_without_a_duplicate_footer_entry(self):
        header = re.search(r'<header class="topbar">.*?</header>', self.html, re.S).group(0)
        footer = re.search(r'<footer class="footer">.*?</footer>', self.html, re.S).group(0)
        top_actions = re.search(r'<div class="top-actions">.*?</div>', header, re.S).group(0)
        self.assertEqual(self.html.count('id="shutdownBtn"'), 1)
        self.assertNotIn('id="shutdownBtn"', footer)
        self.assertNotIn("关闭管理器", footer)
        self.assertIn('id="shutdownBtn"', top_actions)
        self.assertEqual(re.findall(r'id="(gameBadge|organizeBtn|downloadBtn|crashBtn|shutdownBtn|refreshBtn)"', top_actions), ["gameBadge", "organizeBtn", "downloadBtn", "crashBtn", "shutdownBtn", "refreshBtn"])
        self.assertGreater(top_actions.index('id="refreshBtn"'), top_actions.index('id="shutdownBtn"'))
        self.assertRegex(top_actions, r'id="shutdownBtn"[^>]*class="[^"]*shutdown-btn[^"]*"[^>]*aria-label="关闭管理器"')
        self.assertIn("停止管理器后台服务（不会改动模组）", top_actions)
        self.assertIn('id="shutdownDialog"', self.html)
        self.assertIn('id="shutdownConfirm"', self.html)
        self.assertIn('$("shutdownBtn").addEventListener("click", () => { shutdownDialog.showModal(); })', self.js)
        for needle in [".top-actions {", ".shutdown-btn {", ".shutdown-btn:hover", "@media (max-width: 1060px) {\n  .organize-btn span { display: none; }", "@media (max-width: 420px) {\n  #gameBadge { display: none; }"]:
            self.assertIn(needle, self.css)

    def test_conflict_locator_banner_red_bold_and_direct_locate_controls(self):
        for needle in ["function renderModConflictBanner()", "function locateModRow(id", "function focusConflictMods(sourceId", "function clearConflictFocus(", "function resolveConflictFocus()", "async function forceEnableConflictFocus()", 'data-conflict-action="replace"', 'data-conflict-action="force"', "仍要同时启用", "强行同时启用", "force_conflicts: true", 'data-mm-locate=', "is-conflict-source", "is-conflict-live", "scrollIntoView"]:
            self.assertIn(needle, self.js)
        self.assertIn('id="modConflictBanner"', self.html)
        for needle in [".mm-conflict-banner {", "position: sticky", ".mm-item.is-conflict-live .mm-title-line h3", "color: #ff7165", "font-weight: 900", ".mm-conflict-pill.is-danger", ".mm-conflict-locate", "@keyframes mmLocatedPulse"]:
            self.assertIn(needle, self.css)
        self.assertIn(".btn-force", self.css)
        self.assertIn(".conflict-force-warning", self.css)

    def test_workshop_browser_cards_lookup_and_existing_downloader_bridge(self):
        for control in ["wsGrid", "wsLookupForm", "wsLookupInput", "wsRefreshBtn", "wsStatus", "wsSummary", "workshopDialog", "wsDetail", "wsKeyInput", "wsKeyState", "wsKeySave", "wsKeyClear", "wsSearchForm", "wsSearchInput", "wsSearchSort", "wsSearchTimeRange", "wsSearchBtn", "wsSearchStatus", "wsSearchResults", "wsPager"]:
            self.assertIn(f'id="{control}"', self.html)
        for option in ["今天", "1周", "1个月", "3个月", "6个月", "1年", "发布至今", "最受好评（发布至今）", "最近发行", "最新更新"]:
            self.assertIn(option, self.html)
        for needle in ["function renderWorkshop()", "async function loadWorkshop(force = false)", "function openWorkshopDetail(item)", "async function queueWorkshopDownload(item)", 'api("/api/workshop/library")', '"/api/workshop/lookup"', 'api("/api/workshop/refresh", "POST", {})', "$(\"dlUrl\").value = item.file_url", "modDownloadIntent = true", "async function saveWorkshopKey()", "async function runWorkshopSearch(page = 1)", "function renderWorkshopSearch()", '"/api/workshop/settings", "POST", { api_key: key }', '"/api/workshop/search", "POST"']:
            self.assertIn(needle, self.js)
        self.assertIn('id="wsKeyInput" type="password"', self.html)
        self.assertIn("input.value = \"\"", self.js)
        for needle in ["✓ 本地已有", "ws-owned-banner", "仍要重新下载", "local_owned_count", "本地已经有这个模组了", "ws-owned-count"]:
            self.assertIn(needle, self.js)
        for needle in [".ws-in-local.is-owned", ".ws-owned-banner", ".ws-owned-count"]:
            self.assertIn(needle, self.css)
        self.assertIn('id="wsCategories"', self.html)
        for needle in ["function renderWorkshopCategories()", "function selectWorkshopCategory(categoryId, subcategoryId)", "data-ws-category", "data-ws-subcategory", "category: workshopSearchCategory, subcategory: workshopSearchSubcategory", "data.preset_used", "ws-filter-label"]:
            self.assertIn(needle, self.js)
        for needle in [".ws-categories", ".ws-cat-chip.is-active", ".ws-sub-chip.is-active", ".ws-subgroup-name", ".ws-sub-chip.is-preset"]:
            self.assertIn(needle, self.css)
        for needle in ["function renderWorkshopExtras()", "async function loadWorkshopExtras(item, force = false)", "async function handleWorkshopTranslation(part, commentId = \"\")", 'api("/api/workshop/details", "POST"', 'api("/api/workshop/translate", "POST"', "机器翻译", "ws-star", "ws-comment", "data-ws-translate", "查看原文"]:
            self.assertIn(needle, self.js)
        for needle in [".ws-extras", ".ws-rating-panel", ".ws-stars", ".ws-star.is-on", ".ws-translated", ".ws-comment", ".ws-rich-section", ".ws-translate-error"]:
            self.assertIn(needle, self.css)
        for needle in ["function workshopSearchCardMarkup(item)", "ws-card-rating", "ws-card-stars", "item.rating_stars", "item.rating_votes", "wsSearchTimeRange", "time_range: $(\"wsSearchTimeRange\").value"]:
            self.assertIn(needle, self.js)
        for needle in [".ws-card-rating", ".ws-card-stars span.is-on", ".ws-search-form select#wsSearchTimeRange"]:
            self.assertIn(needle, self.css)
        for needle in ["中文智能匹配", "data.query_expanded", "data.search_text", "data.translated_query", "MyMemory", "内置的 L4D2 中英术语表", "中文可直接搜"]:
            self.assertIn(needle, self.js)
        self.assertIn(".ws-query-expanded", self.css)
        for needle in ["data-ws-search-retry", "ws-search-stale", "workshopSearch.retryPage", "重新查询 Steam", "Steam 暂时连接超时"]:
            self.assertIn(needle, self.js)
        for needle in [".ws-search-stale", ".ws-search-failure"]:
            self.assertIn(needle, self.css)
        for needle in ["ws-map-note", 'data.post_filter === "mapish"', "data.filtered_out_count", "地图（精选）不是 Steam 的独立官方标签", "Campaigns 综合"]:
            self.assertIn(needle, self.js)
        self.assertIn(".ws-map-note", self.css)
        for needle in [".ws-panel", ".ws-grid", ".ws-card", ".ws-detail-head", ".ws-detail-actions", ".mod-direct-details"]:
            self.assertIn(needle, self.css)

    def test_crash_diagnostics_shows_automatic_local_log_scan_and_keeps_manual_import(self):
        self.assertIn('id="crashAutoScan"', self.html)
        self.assertIn('id="crashFile"', self.html)
        self.assertIn('id="crashText"', self.html)
        for needle in ['function renderCrashAutoScan(auto, gameRoot = "")', "data-crash-log-action", "force: Boolean(force)", "report.auto_scan", "report.game_root", 'api("/api/diagnostics/analyze", "POST", { text: $("crashText").value, force: Boolean(force) })']:
            self.assertIn(needle, self.js)
        for needle in [".crash-auto-scan", ".crash-auto-item.is-used", ".crash-auto-use", ".crash-auto-foot", ".crash-evidence-source"]:
            self.assertIn(needle, self.css)

    def test_storage_settings_and_local_mod_finder_ui_are_wired_to_backend(self):
        for control in ["storageDialog", "storageSettingsOpen", "dlStorageSettings", "storageInboxInput", "storageSearchDirs", "storageSaveBtn", "storageSaveAll", "storageResetBtn", "storageOpenInbox", "localScanBtn", "localScanResults", "localImportBar", "localSelectAll", "localImportBtn", "storageLibraryPath", "storageInboxSummary"]:
            self.assertIn(f'id="{control}"', self.html)
        for needle in ["async function openStorageSettings()", "async function saveStorageSettings(silent = false)", "async function scanLocalMods()", "function renderLocalScan()", "async function importSelectedLocalMods()", 'api("/api/storage/settings", "POST"', 'api("/api/localmods/scan", "POST", {})', 'api("/api/localmods/import", "POST"', "复制并预览分类", "来源文件保留不动", "openOrganizer"]:
            self.assertIn(needle, self.js)
        for needle in [".storage-entry", ".storage-dialog", ".local-scan-results", ".local-mod-row", ".local-import-bar", ".local-scan-note"]:
            self.assertIn(needle, self.css)

    def test_mod_manager_has_verified_delete_dialog_and_backend_wiring(self):
        for control in ["deleteModDialog", "deleteModBody", "deleteModConfirmInput", "deleteModError", "deleteModConfirmBtn", "deleteModCancel", "deleteModClose"]:
            self.assertIn(f'id="{control}"', self.html)
        for needle in ('data-mod-delete="${esc(mod.id)}"', "async function openDeleteModDialog(id)", "async function confirmDeleteMod()", 'api("/api/mod/delete/preview", "POST", { id })', 'api("/api/mod/delete/commit", "POST", { id: p.id, ticket: p.ticket, confirmation: "删除" })', "正在重新读取文件、计算 SHA-256", "永久删除", "deleteModConfirmBtn"):
            self.assertIn(needle, self.js)
        for needle in [".mm-delete", ".delete-mod-dialog", ".delete-warning", ".delete-verified-badge", ".delete-file-list", ".delete-mod-error", ".delete-mod-actions"]:
            self.assertIn(needle, self.css)

    def test_mod_manager_thumbnails_and_readonly_detail_dialog_are_wired(self):
        for control in ["modDetailDialog", "modDetailBody", "modDetailCloseBtn"]:
            self.assertIn(f'id="{control}"', self.html)
        for needle in ['data-mod-details="${esc(mod.id)}"', 'class="mm-thumb', "/api/mod/thumb?id=${encodeURIComponent(mod.id)}", 'api("/api/mod/details", "POST", { id })', "function renderModDetail(data)", "async function openModDetail(id)", "功能 / 内容组成", "addoninfo", "内部文件", "识别到的替换槽位", "这个 VPK 没有包含可读的 addoninfo 简介"]:
            self.assertIn(needle, self.js)
        for needle in [".mm-thumb", ".mm-thumb img", ".mm-info", ".mod-detail-dialog", ".mod-detail-hero", ".mod-detail-description", ".mod-resource-grid", ".mod-detail-conflicts"]:
            self.assertIn(needle, self.css)


if __name__ == "__main__":
    unittest.main(verbosity=2)
