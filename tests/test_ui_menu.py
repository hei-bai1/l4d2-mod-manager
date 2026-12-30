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
        for needle in ["function renderWorkshop()", "async function loadWorkshop(force = false)", "function openWorkshopDetail(item)", "async function queueWorkshopDownload(item)", 'api("/api/workshop/library")', '"/api/workshop/lookup"', 'api("/api/workshop/refresh", "POST", {})', "async function saveWorkshopKey()", "async function runWorkshopSearch(page = 1)", "function renderWorkshopSearch()", '"/api/workshop/settings", "POST", { api_key: key }', '"/api/workshop/search", "POST"']:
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

    def test_downloader_queue_concurrency_and_batch_selection_are_wired(self):
        for control in ["dlQueueList", "dlQueueSummary", "dlConcurrency", "dlClearFinished", "wsSearchBatch", "wsLibraryBatch", "downloadQueueBadge"]:
            self.assertIn(f'id="{control}"', self.html)
        for needle in [
            "let downloadJobs = []", "function renderDownloadQueue()", "function renderDownloader()",
            "function applyDownloadQueue(payload, announce = true)", "async function refreshDownloadQueue(announce = false)",
            "async function createDownloadJob({", "async function changeDownloadConcurrency()", "async function clearFinishedDownloads()",
            "async function enqueueDownload(config)", "function announceNewDownload(job)", 'origin: "workshop"', 'origin: "mod"',
            "async function queueSelectedWorkshopItems(scope)", "function workshopPickMarkup(item, scope)",
            "function renderWorkshopBatchBar(scope)", "function setAllWorkshopPicks(scope)",
            'api("/api/download/jobs")', '"/api/download/concurrency"', '"/api/download/clear"',
            "origin: \"batch\"", "data-dl-cancel", "data-dl-retry", "data-ws-pick", "data-ws-batch-action",
            "downloadJobs.some(downloadActive)", "queue_position",
        ]:
            self.assertIn(needle, self.js)
        self.assertNotIn("downloadBusy || downloadActive(downloadJob)", self.js)
        self.assertNotIn("modDownloadIntent", self.js)
        for needle in [
            ".dl-queue-item", ".dl-queue-bar", ".dl-queue-action", ".ws-pick", ".ws-batch",
            ".ws-card.is-picked", ".side-badge",
        ]:
            self.assertIn(needle, self.css)
        self.assertIn("同时下载", self.html)
        self.assertIn("批量下载", self.html)
        for needle in ['preview_url: previewUrl || null', 'previewUrl: item.preview_url || ""',
                       'previewUrl: previous.preview_url || ""']:
            self.assertIn(needle, self.js)
        app_py = (WEB.parent / "app.py").read_text(encoding="utf-8")
        self.assertIn('preview_url=body.get("preview_url")', app_py)

    def test_crash_diagnostics_shows_automatic_local_log_scan_and_keeps_manual_import(self):
        self.assertIn('id="crashAutoScan"', self.html)
        self.assertIn('id="crashFile"', self.html)
        self.assertIn('id="crashText"', self.html)
        for needle in ['function renderCrashAutoScan(auto, gameRoot = "")', "data-crash-log-action", "force: Boolean(force)", "report.auto_scan", "report.game_root", 'api("/api/diagnostics/analyze", "POST", { text: $("crashText").value, force: Boolean(force) })']:
            self.assertIn(needle, self.js)
        for needle in [".crash-auto-scan", ".crash-auto-item.is-used", ".crash-auto-use", ".crash-auto-foot", ".crash-evidence-source"]:
            self.assertIn(needle, self.css)
        for needle in ['quality === "path"', "材质路径命中", 'latest.source === "steam"', "exception_code", "exception_module", "oom_allocation", "heapsize_kb", "进程内存分配失败"]:
            self.assertIn(needle, self.js)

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
        # The list must ask the server even when catalog has no separate jpg:
        # embedded addonimage.jpg fallback is resolved server-side.
        self.assertIn('<img src="/api/mod/thumb?id=${encodeURIComponent(mod.id)}" alt="" loading="lazy">', self.js)
        self.assertNotIn("mod.jpg_filename ? `<img", self.js)
        app_py = (WEB.parent / "app.py").read_text(encoding="utf-8")
        for needle in ['thumb = MOD_INFO.thumbnail(CORE, ident, fetch_remote=False)',
                       'self.send_response(302)', 'self.send_header("Location", remote)',
                       '".gif": "image/gif", ".webp": "image/webp"',
                       'MOD_INFO.warm_thumbnail(CORE, ident)']:
            self.assertIn(needle, app_py)
        details_py = (WEB.parent / "mod_details.py").read_text(encoding="utf-8")
        for needle in ['def warm_thumbnail(self, core, ident: str) -> bool:',
                       'for ext in (".jpg", ".png", ".gif", ".webp")',
                       '"thumbnail_available": bool(thumb or remote_preview)']:
            self.assertIn(needle, details_py)
        for needle in [".mm-thumb", ".mm-thumb img", ".mm-info", ".mod-detail-dialog", ".mod-detail-hero", ".mod-detail-description", ".mod-resource-grid", ".mod-detail-conflicts"]:
            self.assertIn(needle, self.css)

    def test_game_root_validation_is_shared_and_rebind_shows_candidates_and_diagnostics(self):
        setup_html = (WEB / "setup.html").read_text(encoding="utf-8")
        setup_js = (WEB / "setup.js").read_text(encoding="utf-8")
        path_js = (WEB / "game-path-ui.js").read_text(encoding="utf-8")
        path_css = (WEB / "game-path.css").read_text(encoding="utf-8")
        app_py = (WEB.parent / "app.py").read_text(encoding="utf-8")
        for needle in ['id="setupPathCheck"', 'id="setupDiagnostics"', 'id="setupDiagnosticsBody"',
                       'game-path-ui.js', 'game-path.css', 'left4dead2.exe', 'appmanifest_550.acf']:
            self.assertIn(needle, setup_html)
        for needle in ['/api/game/validate', 'window.L4D2PathUI', 'renderDiagnostics(detected)',
                       'schedulePathCheck(', 'pathUI.renderCheck(data.check)',
                       'updateDerived(false, data.check.root)']:
            self.assertIn(needle, setup_js)
        for control in ["rebindDetectBtn", "rebindDetectedNote", "rebindCandidateList",
                        "rebindPathCheck", "rebindDiagnostics", "rebindDiagnosticsBody"]:
            self.assertIn(f'id="{control}"', self.html)
        for needle in ["game-path-ui.js", "game-path.css", 'api("/api/game/validate", "POST", { game_root: raw })',
                       "function renderRebindDetection(", "function scheduleRebindCheck(",
                       "loadRebindDetection(", 'id="rebindCandidateList"',
                       "Array.isArray(state.game_root_issues)", "game_root_issues"]:
            self.assertIn(needle, self.html + self.js)
        for needle in ["function renderCheck(check)", "function renderDiagnostics(detected)",
                       "function escapeHtml(value)", "window.L4D2PathUI = Object.freeze",
                       'kind === "manifest"', "manifest_checks"]:
            self.assertIn(needle, path_js)
        for needle in [".game-check.is-valid", ".game-check.is-invalid", ".game-diag-list",
                       ".game-diag-empty", ".rebind-candidate-list"]:
            self.assertIn(needle, path_css)
        self.assertIn('path not in ("/api/setup/initialize", "/api/game/validate")', app_py)
        self.assertIn('"/game-path-ui.js": ("game-path-ui.js", "application/javascript; charset=utf-8")', app_py)
        self.assertIn('"/game-path.css": ("game-path.css", "text/css; charset=utf-8")', app_py)

    def test_mod_manager_has_dynamic_count_and_manager_downloaded_filter(self):
        self.assertIn('id="modHeaderCount"', self.html)
        self.assertNotIn('>73<span>MODS</span>', self.html)
        self.assertIn('<option value="downloaded">管理器下载的</option>', self.html)
        self.assertIn('aria-label="按启用状态或下载来源筛选"', self.html)
        for needle in ['$("modHeaderCount").textContent = state.total_mod_count;',
                       'option.value === "downloaded"', "downloadOption.textContent",
                       'status === "downloaded" ? Boolean(mod.downloaded)',
                       'class="mm-origin"', "mod.downloaded ?"]:
            self.assertIn(needle, self.js)
        for needle in [".mm-origin {", ".view-head-mark b { font-weight: inherit; }"]:
            self.assertIn(needle, self.css)

    def test_scheme_view_auto_organize_toggle_is_on_by_default_and_wired(self):
        self.assertIn('id="autoOrganizeToggle" role="switch" checked', self.html)
        self.assertIn("下载完成后自动整理新模组", self.html)
        for needle in [
            "let autoOrganizeEnabled = true;",
            'api("/api/auto-organize", "POST", { enabled: requested })',
            'api("/api/storage/settings")',
            "async function changeAutoOrganizeSetting()",
            "async function loadAutoOrganizeSetting()",
            "function maybeAutoOrganizeAfterDownload()",
            "async function autoOrganizeAfterDownload()",
            "setBusy(true);",
            'api("/api/organize/apply", "POST", {})',
            'document.addEventListener("visibilitychange"',
            "maybeAutoOrganizeAfterDownload();",
        ]:
            self.assertIn(needle, self.js)
        for needle in [
            ".auto-organize-setting {",
            ".auto-organize-toggle",
            ".auto-organize-switch",
            ".auto-organize-state.is-busy",
        ]:
            self.assertIn(needle, self.css)
        app_py = (WEB.parent / "app.py").read_text(encoding="utf-8")
        for needle in ['path == "/api/auto-organize"', "STORAGE.set_auto_organize(enabled)"]:
            self.assertIn(needle, app_py)

    def test_launch_game_button_is_wired_with_busy_running_and_cooldown_guards(self):
        self.assertIn('id="launchBtn"', self.html)
        self.assertIn('<span id="launchBtnLabel">启动游戏</span>', self.html)
        for needle in [
            "function renderLaunchButton(state)",
            "async function launchGame()",
            'api("/api/game/launch", "POST", {})',
            '$("launchBtn").addEventListener("click", launchGame)',
            "state.game_running",
            "state.game_root_valid === false",
            "launchCooldownUntil = Date.now() + 12000",
            "renderLaunchButton(currentState);",
        ]:
            self.assertIn(needle, self.js)
        for needle in [".launch-btn {", ".launch-btn:hover", ".launch-btn.is-launching"]:
            self.assertIn(needle, self.css)
        app_py = (WEB.parent / "app.py").read_text(encoding="utf-8")
        for needle in ['path == "/api/game/launch"', "launch_game(Path(CORE.addons).parent.parent)", "except GameLaunchError as exc"]:
            self.assertIn(needle, app_py)

    def test_crash_reversible_disable_test_names_and_shows_exact_mod_counts(self):
        self.assertIn("<h4>可逆关闭测试</h4>", self.html)
        self.assertNotIn("一键优化 · 可逆的关闭测试", self.html)
        self.assertIn("按钮会直接显示将停用的模组数量", self.html)
        for needle in [
            "const removeCount = Array.isArray(plan.removes) ? plan.removes.length : 0;",
            "全部停用当前 ${removeCount} 个模组 →",
            "只保留通用底座 · 关闭主题 ${removeCount} 个模组 →",
            '<span class="crash-plan-cta">${esc(cta)}</span>',
        ]:
            self.assertIn(needle, self.js)

    def test_crash_targeted_error_mod_disable_is_wired_to_safe_backend(self):
        for needle in [
            'plan.action === "disable_selected"',
            "仅关闭这 ${removeCount} 个报错模组 →",
            "仅指定报错模组",
            "仅关闭 ${targetIds.length} 个报错模组",
            '"/api/diagnostics/disable-targets"',
            "plan.target_label",
        ]:
            self.assertIn(needle, self.js)
        app_py = (WEB.parent / "app.py").read_text(encoding="utf-8")
        for needle in ['path == "/api/diagnostics/disable-targets"', "MOD_CONTROL.disable_selected(CORE"]:
            self.assertIn(needle, app_py)
        crash_py = (WEB.parent / "crash_diag.py").read_text(encoding="utf-8")
        for needle in ['"id": "disable_suspects"', '"action": "disable_selected"', 's.get("confidence") in {"strong", "material"}']:
            self.assertIn(needle, crash_py)
        control_py = (WEB.parent / "mod_control.py").read_text(encoding="utf-8")
        for needle in ["def disable_selected(self, core, mod_ids", "core.apply_selection(selected, flag_on=set(), flag_off=flag_off)"]:
            self.assertIn(needle, control_py)

    def test_manual_downloader_accepts_workshop_page_links_and_reports_resolution(self):
        for needle in [
            "http / https 直链或 Steam 工坊链接",
            "工坊链接会先解析成官方 CDN 文件地址",
            "提供模组 VPK 直链或工坊链接",
        ]:
            self.assertIn(needle, self.html)
        for needle in [
            "data.resolved_from_workshop",
            "已解析 Steam 工坊链接",
            "job.resolved_from_workshop",
        ]:
            self.assertIn(needle, self.js)
        app_py = (WEB.parent / "app.py").read_text(encoding="utf-8")
        for needle in ["resolve_download_source(", 'source["url"]', "resolved_from_workshop"]:
            self.assertIn(needle, app_py)
        workshop_py = (WEB.parent / "workshop.py").read_text(encoding="utf-8")
        for needle in ["def resolve_download_source(", "client.lookup(ident)", "file_url"]:
            self.assertIn(needle, workshop_py)


if __name__ == "__main__":
    unittest.main(verbosity=2)
