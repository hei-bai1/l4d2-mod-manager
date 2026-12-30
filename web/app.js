(() => {
  "use strict";

  const TOKEN = document.querySelector('meta[name="manager-token"]').content;
  const $ = (id) => document.getElementById(id);
  const grid = $("schemeGrid");
  const searchInput = $("searchInput");
  const confirmDialog = $("confirmDialog");
  const shutdownDialog = $("shutdownDialog");
  const organizeDialog = $("organizeDialog");
  const downloaderView = $("view-downloader");
  const crashView = $("view-crash");
  const workshopDialog = $("workshopDialog");
  const storageDialog = $("storageDialog");
  const rebindDialog = $("rebindDialog");
  const deleteModDialog = $("deleteModDialog");
  const modDetailDialog = $("modDetailDialog");

  let currentState = null;
  let lastStateSignature = "";
  let busy = false;
  let launchBusy = false;
  let launchCooldownUntil = 0;
  let shutDown = false;
  let toastTimer = null;
  let orgPreview = null;
  let orgScanning = false;
  let downloadJobs = [];
  let downloadJob = null;
  let downloadJobId = null;
  let downloadTimer = null;
  let downloadBusy = false;
  let downloadQueueBusy = false;
  let downloadPolling = false;
  let downloadConcurrency = 2;
  let downloadKnownStatus = new Map();
  let downloadAutoOrganizePending = false;
  let autoOrganizeEnabled = true;
  let autoOrganizeSettingBusy = false;
  let autoOrganizeRunning = false;
  let autoOrganizeDialogTimer = null;
  let downloadAutoOrganizeWaitingNotice = false;
  let crashReport = null;
  let crashBusy = false;
  let crashAutoLogs = [];
  let conflictReport = null;
  let conflictPromise = null;
  let conflictFocus = null;
  let modBusyId = null;
  let workshopData = null;
  let workshopExtras = new Map();
  let workshopPoll = null;
  let workshopLoading = false;
  let workshopLookupBusy = false;
  let activeWorkshopItem = null;
  let workshopSearch = null;
  let workshopSearchBusy = false;
  let workshopSearchCategory = "all";
  let workshopSearchSubcategory = "all";
  let workshopSearchPicks = new Map();
  let workshopLibraryPicks = new Map();
  let workshopBatchBusy = false;
  let workshopRich = null;
  let workshopRichRequest = 0;
  let workshopTranslations = new Map();
  let activeView = "schemes";
  let storageInfo = null;
  let rebindCheckSeq = 0;
  let rebindCheckTimer = null;
  let storageWorking = false;
  let localScanBusy = false;
  let localScanData = null;
  let localScanSelected = new Set();
  let deleteModPreview = null;
  let deleteModBusy = false;
  let modDetailRequest = 0;
  const VIEW_IDS = {
    schemes: "view-schemes", mods: "view-mods", downloader: "view-downloader",
    downloadmods: "view-downloadmods", crash: "view-crash",
  };
  const VIEW_TITLES = {
    schemes: "方案管理", mods: "模组管理", downloader: "下载器", downloadmods: "下载模组", crash: "联机闪退排查",
  };

  const CARD_STYLE = {
    "通用": { kicker: "GENERAL LOADOUT", glyph: "ALL" },
    A: { kicker: "LOADOUT A · TACTICAL", glyph: "A" },
    B: { kicker: "LOADOUT B · FANTASY", glyph: "B" },
    C: { kicker: "LOADOUT C · ANIME", glyph: "C" },
    D: { kicker: "LOADOUT D · CROSSOVER", glyph: "D" },
    E: { kicker: "LOADOUT E · AFTER DARK", glyph: "E" },
  };

  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ESC[ch]);

  function formatBytes(bytes, precise = false) {
    const gb = bytes / 1073741824;
    if (gb >= 1 || precise) return `${gb.toFixed(precise ? 2 : 2)} GB`;
    return `${Math.round(bytes / 1048576)} MB`;
  }

  async function api(path, method = "GET", body = null) {
    const headers = { "X-Manager-Token": TOKEN };
    const options = { method, headers, cache: "no-store" };
    if (body !== null) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, options);
    } catch (_) {
      const e = new Error("无法连接本地管理器服务，它可能已经关闭。请重新双击启动器。");
      e.code = "OFFLINE";
      throw e;
    }
    let data = null;
    try { data = await response.json(); } catch (_) { /* handled below */ }
    if (!response.ok || !data || data.ok === false) {
      const e = new Error((data && data.error) || `服务返回错误（HTTP ${response.status}）`);
      e.code = data && data.code;
      e.details = data && data.details;
      throw e;
    }
    return data;
  }

  function showToast(title, text, type = "ok") {
    const toast = $("toast");
    $("toastIcon").textContent = type === "error" ? "!" : "✓";
    $("toastTitle").textContent = title;
    $("toastText").textContent = text;
    toast.classList.toggle("is-error", type === "error");
    toast.classList.add("is-visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toast.classList.remove("is-visible"), type === "error" ? 7200 : 4800);
  }

  function getScheme(key) {
    return currentState ? currentState.schemes.find((s) => s.key === key) : null;
  }

  function renderLaunchButton(state) {
    const button = $("launchBtn");
    if (!button) return;
    const running = Boolean(state && state.game_running);
    const invalidRoot = !state || state.game_root_valid === false;
    const cooling = Date.now() < launchCooldownUntil;
    button.disabled = busy || launchBusy || shutDown || cooling || running || invalidRoot;
    button.classList.toggle("is-launching", launchBusy || cooling);
    const label = $("launchBtnLabel");
    if (label) label.textContent = launchBusy ? "正在启动…" : (cooling ? "启动中…" : "启动游戏");
    button.title = running
      ? "游戏正在运行，无需重复启动"
      : invalidRoot
        ? "当前绑定的游戏目录无效，不能启动"
        : "通过 Steam 启动《求生之路2》；非 Steam 版本直接启动绑定的 left4dead2.exe";
  }

  function setGameBadge(state) {
    const badge = $("gameBadge");
    badge.classList.remove("pill-muted", "pill-ok", "pill-running", "pill-warn");
    if (!state) {
      badge.classList.add("pill-muted");
      $("gameBadgeText").textContent = "无法读取状态";
    } else if (state.game_running) {
      badge.classList.add("pill-running");
      $("gameBadgeText").textContent = "游戏运行中 · 切换已锁定";
    } else if (state.blocking) {
      badge.classList.add("pill-warn");
      $("gameBadgeText").textContent = "发现异常文件 · 请查看提示";
    } else {
      badge.classList.add("pill-ok");
      $("gameBadgeText").textContent = "环境正常 · 可以切换";
    }
    renderLaunchButton(state);
  }

  function renderStatus(state) {
    const main = document.querySelector(".status-main");
    main.classList.remove("is-live", "is-off", "is-warn");
    const active = state && state.active_key ? getScheme(state.active_key) : null;
    if (!state) {
      $("activeTitle").textContent = "无法读取状态";
      $("activeDetail").textContent = "请查看下方错误提示";
      main.classList.add("is-warn");
    } else if (active) {
      main.classList.add("is-live");
      const base = getScheme(state.base_key);
      if (state.active_key === state.base_key) {
        $("activeTitle").textContent = "仅通用底座";
        $("activeDetail").textContent = `${active.mod_count} 个无冲突模组 · ${state.active_vpk_count} 个 VPK 已装入`;
      } else {
        $("activeTitle").textContent = `通用底座 + ${active.folder}`;
        $("activeDetail").textContent = `${base.mod_count} 个通用模组＋${active.mod_count} 个主题模组 · 共 ${state.active_vpk_count} 个 VPK`;
      }
    } else if (state.mode === "custom") {
      main.classList.add("is-live");
      $("activeTitle").textContent = `自定义启用 · ${state.active_vpk_count} 个模组`;
      $("activeDetail").textContent = `游戏实际启用 ${state.effective_vpk_count} 个 · 可在“模组管理”继续调整，或选择整套方案`;
    } else if (state.mode === "off") {
      main.classList.add("is-off");
      $("activeTitle").textContent = "尚未启用方案";
      $("activeDetail").textContent = "在下方选择一套开始";
    } else {
      main.classList.add("is-warn");
      $("activeTitle").textContent = "检测到非标准文件状态";
      $("activeDetail").textContent = state.active_file_count ? `${state.active_file_count} 个受管理文件位于顶层` : "请查看提示";
    }
    $("disableBtn").disabled = busy || shutDown || !state || (!state.active_file_count && !state.active_vpk_count);
  }

  function renderSummary(state) {
    $("totalMods").textContent = state.total_mod_count;
    $("totalSchemes").textContent = state.schemes.length;
    const totalBytes = state.schemes.reduce((sum, s) => sum + s.vpk_bytes, 0);
    $("totalSize").textContent = formatBytes(totalBytes, true);
    $("addonsPath").textContent = state.addons_root;
    $("libraryPath").textContent = state.library_root;
    $("modInboxPath").textContent = state.inbox_path;
    $("storageInboxSummary").textContent = state.inbox_path;
    $("modeHint").textContent = state.game_running
      ? "游戏正在运行，完全退出后才能切换"
      : state.blocking
        ? "发现未管理或异常文件，请先查看提示"
        : "只操作文件名与位置，不改模组内容";
  }

  function renderAlert(state) {
    const box = $("alertBox");
    if (!state) {
      box.hidden = false;
      box.classList.add("is-danger");
      $("alertTitle").textContent = "无法读取方案库";
      $("alertText").textContent = "请确认方案库和游戏 Mod 目录仍然存在，然后点击右上角刷新。";
      return;
    }
    const messages = [];
    const a = state.anomalies;
    const invalidRoot = state.game_root_valid === false;
    if (invalidRoot) {
      const reasons = Array.isArray(state.game_root_issues) ? state.game_root_issues.map((issue) => issue.message).filter(Boolean) : [];
      messages.push(`当前绑定的游戏目录无效（绑定目录：${state.game_root}）。${reasons.length ? `原因：${reasons.join(" ")}` : "找不到 left4dead2.exe 或 left4dead2 文件夹。"} 如果你启动的是另一份游戏，模组不会出现在游戏的“附加内容”里，请点“更改游戏目录”重新绑定。`);
    }
    if (state.game_running) messages.push("检测到《求生之路2》正在运行。请先完全退出游戏（只退回主菜单不够），再启用、切换或停用模组。");
    if (a.foreign_vpks.length) messages.push(`addons 顶层有非本管理器管理的 VPK：${a.foreign_vpks.join("、")}。为避免冲突，切换已暂停；这些文件不会被删除。`);
    if (a.modified.length) messages.push(`这些文件的大小与清单不符：${a.modified.join("、")}。它们不会自动移动，请检查是否被替换或损坏。`);
    if (a.duplicates.length) messages.push(`同一文件同时出现在方案库和 addons：${a.duplicates.join("、")}。请只保留一份，管理器不会覆盖或删除重复项。`);
    if (a.missing.length) messages.push(`清单中的文件在方案库和 addons 都找不到：${a.missing.slice(0, 12).join("、")}${a.missing.length > 12 ? "…" : ""}。请先恢复缺失文件或在方案库中核对。`);
    if (state.mode === "mixed" && !state.blocking) messages.push("检测到部分启用的文件。点击任意方案会先归位已有文件再完整切换，也可以点“全部停用”。");
    if (state.mode === "custom" && !state.blocking) messages.push("当前是自定义启用：你手动选择的模组不属于任何完整方案。可继续在“模组管理”调整，或点击整套方案重新归位；管理器不会删除模组。");
    if (!messages.length) { box.hidden = true; return; }
    box.hidden = false;
    box.classList.toggle("is-danger", Boolean(a.foreign_vpks.length || a.modified.length || a.duplicates.length || invalidRoot));
    $("alertTitle").textContent = a.foreign_vpks.length || a.modified.length || a.duplicates.length
      ? "需要先处理这些文件"
      : invalidRoot ? "绑定的游戏目录可能不对" : state.game_running ? "游戏正在运行" : "方案库状态提示";
    $("alertText").textContent = messages.join(" ");
  }

  function showRebindPathCheck(html, valid = null) {
    const box = $("rebindPathCheck");
    if (!html) {
      box.hidden = true;
      box.innerHTML = "";
      box.dataset.valid = "";
      return;
    }
    box.innerHTML = html;
    box.hidden = false;
    box.dataset.valid = valid === null ? "" : (valid ? "1" : "0");
  }

  async function validateRebindPath() {
    const raw = $("rebindPathInput").value;
    const seq = ++rebindCheckSeq;
    if (!raw.trim()) { showRebindPathCheck(""); return; }
    try {
      const data = await api("/api/game/validate", "POST", { game_root: raw });
      if (seq !== rebindCheckSeq) return;
      showRebindPathCheck(window.L4D2PathUI.renderCheck(data.check), data.check.valid);
    } catch (error) {
      if (seq !== rebindCheckSeq) return;
      showRebindPathCheck(`<div class="game-check is-invalid"><div class="game-check-head is-bad"><span class="game-check-badge">!</span><strong>无法校验这个路径</strong></div><p class="game-check-hint">${window.L4D2PathUI.escapeHtml(error.message || String(error))}</p></div>`, false);
    }
  }

  function scheduleRebindCheck(delay = 220) {
    window.clearTimeout(rebindCheckTimer);
    rebindCheckTimer = window.setTimeout(validateRebindPath, delay);
  }

  function renderRebindDetection(detected, prefill = false) {
    const candidates = detected && Array.isArray(detected.candidates) ? detected.candidates : [];
    const select = $("rebindCandidateList");
    select.innerHTML = "";
    candidates.forEach((item) => {
      const option = document.createElement("option");
      option.value = item.game_root;
      option.textContent = `${item.game_root} — ${item.source || "检测结果"}`;
      select.appendChild(option);
    });
    select.hidden = !candidates.length;
    const diagnosticsHtml = window.L4D2PathUI.renderDiagnostics(detected || {});
    $("rebindDiagnosticsBody").innerHTML = diagnosticsHtml;
    $("rebindDiagnostics").hidden = !diagnosticsHtml;
    if (!detected || !detected.found) {
      $("rebindDetectedNote").textContent = "没有自动找到完整安装；可在下方手动粘贴路径。";
    } else if (candidates.length > 1) {
      $("rebindDetectedNote").textContent = `找到 ${candidates.length} 个完整安装，请选择你实际启动的那一个。`;
    } else {
      $("rebindDetectedNote").textContent = `找到 1 个完整安装（${detected.source || "自动检测"}）。`;
    }
    if (prefill && candidates.length === 1 && !$("rebindPathInput").value.trim()) {
      $("rebindPathInput").value = candidates[0].game_root;
      scheduleRebindCheck(0);
    }
  }

  async function loadRebindDetection(prefill = false) {
    $("rebindDetectedNote").textContent = "正在自动检测…";
    try {
      const data = await api("/api/setup/status");
      if (!rebindDialog.open) return;
      renderRebindDetection(data.detected || {}, prefill);
    } catch (error) {
      if (!rebindDialog.open) return;
      $("rebindDetectedNote").textContent = "读取自动检测结果失败，可在下方手动填写路径。";
      $("rebindCandidateList").hidden = true;
      $("rebindDiagnostics").hidden = true;
      $("rebindDiagnosticsBody").innerHTML = "";
    }
  }

  function openRebindDialog() {
    if (rebindDialog.open) return;
    $("rebindCurrentPath").textContent = currentState && currentState.game_root
      ? currentState.game_root
      : "（当前绑定目录无法读取，请直接填写新的游戏根目录）";
    $("rebindPathInput").value = "";
    rebindCheckSeq += 1;
    window.clearTimeout(rebindCheckTimer);
    showRebindPathCheck("");
    $("rebindCandidateList").innerHTML = "";
    $("rebindCandidateList").hidden = true;
    $("rebindDetectedNote").textContent = "正在查找 Steam 安装…";
    $("rebindDiagnosticsBody").innerHTML = "";
    $("rebindDiagnostics").hidden = true;
    $("rebindError").hidden = true;
    $("rebindError").textContent = "";
    $("rebindConfirmBtn").disabled = false;
    $("rebindClose").disabled = false;
    $("rebindCancel").disabled = false;
    $("rebindConfirmBtn").textContent = "保存并重新绑定";
    rebindDialog.showModal();
    loadRebindDetection(Boolean(currentState && currentState.game_root_valid === false));
    window.setTimeout(() => $("rebindPathInput").focus(), 40);
  }

  function showRebindError(message) {
    $("rebindError").textContent = message || "更改游戏目录失败。";
    $("rebindError").hidden = false;
  }

  async function confirmRebind() {
    if (rebindDialog.dataset.busy === "1") return;
    const raw = $("rebindPathInput").value.trim();
    if (!raw) {
      showRebindError("请填写新的 L4D2 游戏根目录（包含 left4dead2 文件夹的那一层）。");
      $("rebindPathInput").focus();
      return;
    }
    if (currentState && currentState.game_running) {
      showRebindError("检测到《求生之路2》正在运行，请先完全退出游戏再更改游戏目录。");
      return;
    }
    rebindDialog.dataset.busy = "1";
    $("rebindError").hidden = true;
    $("rebindConfirmBtn").disabled = true;
    $("rebindClose").disabled = true;
    $("rebindCancel").disabled = true;
    $("rebindConfirmBtn").textContent = "正在重新绑定…";
    try {
      const data = await api("/api/game/rebind", "POST", { game_root: raw });
      if (data.state) {
        renderState(data.state, true);
        lastStateSignature = JSON.stringify(data.state);
      }
      rebindDialog.dataset.busy = "";
      rebindDialog.close();
      showToast("游戏目录已重新绑定", data.message || "已更新绑定，请重新启动游戏后查看“附加内容”。");
      refresh(false);
      loadConflicts();
    } catch (error) {
      rebindDialog.dataset.busy = "";
      showRebindError(error.message || "更改游戏目录失败。");
      $("rebindConfirmBtn").disabled = false;
      $("rebindClose").disabled = false;
      $("rebindCancel").disabled = false;
      $("rebindConfirmBtn").textContent = "保存并重新绑定";
    }
  }

  function renderCards(state) {
    const cards = state.schemes.map((scheme) => {
      const style = CARD_STYLE[scheme.key] || { kicker: `LOADOUT ${scheme.key}`, glyph: scheme.key };
      const isBase = scheme.key === state.base_key;
      const baseActive = Boolean(state.base_active);
      const isEnabled = scheme.status === "active";
      const isCurrent = isBase ? state.active_key === scheme.key : state.active_key === scheme.key && baseActive;
      const isBaseWithTheme = isBase && baseActive && state.active_key !== state.base_key;
      const visuallyActive = isEnabled;
      const disabled = busy || shutDown || state.game_running || (state.blocking && !visuallyActive);
      let buttonLabel;
      if (isBase) {
        buttonLabel = isCurrent ? "通用底座已启用" : isBaseWithTheme ? "仅保留通用底座" : scheme.status === "partial" ? "补全通用底座" : "仅启用通用底座";
      } else {
        buttonLabel = isCurrent ? "当前正在使用" : scheme.status === "partial" ? "补全这套主题" : "启用这套主题";
      }
      const stateText = isBase
        ? (baseActive ? "✓ 基础已启用" : scheme.status === "partial" ? `${scheme.active_vpks}/${scheme.mod_count} 部分` : "待命")
        : (isCurrent ? "✓ 已启用" : scheme.status === "partial" ? `${scheme.active_vpks}/${scheme.mod_count} 部分` : "待命");
      const rows = scheme.mods.map((m) => (
        `<li class="mod-row${m.active ? " is-enabled" : ""}"><span class="mod-id">#${esc(m.id)}</span><span class="mod-title">${esc(m.title)}</span></li>`
      )).join("");
      return `
        <article class="scheme-card${visuallyActive ? " is-active" : ""}${scheme.status === "partial" ? " is-partial" : ""}${isBase ? " is-base-card" : ""}" data-key="${esc(scheme.key)}">
          <div class="card-top">
            <div><p class="card-kicker">${esc(style.kicker)}</p><h3>${esc(scheme.folder)}</h3></div>
            <div class="card-glyph" aria-hidden="true">${esc(style.glyph)}</div>
          </div>
          <p class="card-desc">${esc(scheme.description)}</p>
          <div class="card-meta">
            <div><span>模组</span><b>${scheme.mod_count}</b></div>
            <div><span>VPK 体积</span><b>${esc(formatBytes(scheme.vpk_bytes))}</b></div>
            <div><span>当前状态</span><b class="${stateText.startsWith("✓") ? "state-ok" : ""}">${stateText}</b></div>
          </div>
          <button type="button" class="btn btn-card${isCurrent ? " is-current" : ""}" data-action="activate" data-key="${esc(scheme.key)}" ${disabled || isCurrent ? "disabled" : ""} title="${state.game_running ? "请先退出游戏" : state.blocking ? "请先处理提示中的文件" : ""}">
            <span>${buttonLabel}</span><span class="arrow">${isCurrent ? "✓" : "→"}</span>
          </button>
          <details class="mod-details">
            <summary><span>查看 ${scheme.mod_count} 个模组</span><span class="chev">⌄</span></summary>
            <ul class="mod-list">${rows}</ul>
          </details>
        </article>`;
    }).join("");
    grid.innerHTML = cards;
    grid.setAttribute("aria-busy", "false");

    state.schemes.forEach((scheme) => {
      const card = Array.from(grid.querySelectorAll(".scheme-card")).find((el) => el.dataset.key === scheme.key);
      if (!card) return;
      card.dataset.meta = [scheme.key, scheme.folder, scheme.description].join(" ").toLowerCase();
      Array.from(card.querySelectorAll(".mod-row")).forEach((row, index) => {
        const m = scheme.mods[index];
        row.dataset.search = `${m.id} ${m.title} ${m.vpk_filename}`.toLowerCase();
      });
    });
    applySearch();
  }

  function renderState(state, rebuildCards = true) {
    const old = currentState;
    currentState = state;
    setGameBadge(state);
    renderStatus(state);
    renderAlert(state);
    if (!state) return;
    renderSummary(state);
    renderModManager(state);
    if (!old || rebuildCards) renderCards(state);
    lastStateSignature = JSON.stringify(state);
  }

  function applySearch() {
    const q = searchInput.value.trim().toLowerCase();
    let visible = 0;
    grid.querySelectorAll(".scheme-card").forEach((card) => {
      const metaHit = !q || (card.dataset.meta || "").includes(q);
      const rows = Array.from(card.querySelectorAll(".mod-row"));
      const rowHit = Boolean(q) && rows.some((row) => (row.dataset.search || "").includes(q));
      card.hidden = Boolean(q) && !metaHit && !rowHit;
      rows.forEach((row) => { row.hidden = Boolean(q) && !metaHit && !(row.dataset.search || "").includes(q); });
      if (q && !card.hidden) {
        const details = card.querySelector(".mod-details");
        if (details) details.open = true;
      }
      if (!card.hidden) visible += 1;
    });
    $("emptySearch").hidden = !(q && visible === 0);
  }

  async function refresh(showMessage = false) {
    if (busy && currentState) return;
    $("refreshBtn").classList.add("is-spinning");
    try {
      const data = await api("/api/state");
      const changed = JSON.stringify(data.state) !== lastStateSignature;
      renderState(data.state, changed || !currentState);
      if (showMessage) showToast("已刷新", "已重新检查方案库与 addons 顶层。");
    } catch (error) {
      if (!currentState) { currentState = null; renderState(null, false); }
      showToast("刷新失败", error.message, "error");
    } finally {
      window.setTimeout(() => $("refreshBtn").classList.remove("is-spinning"), 300);
    }
  }

  function askConfirm({ title, text, routeHtml = "", confirmText = "确认切换" }) {
    $("dialogTitle").textContent = title;
    $("dialogText").textContent = text;
    $("dialogRoute").innerHTML = routeHtml;
    $("dialogRoute").hidden = !routeHtml;
    $("dialogConfirm").textContent = confirmText;
    confirmDialog.returnValue = "cancel";
    return new Promise((resolve) => {
      const onClose = () => {
        confirmDialog.removeEventListener("close", onClose);
        resolve(confirmDialog.returnValue === "confirm");
      };
      confirmDialog.addEventListener("close", onClose);
      confirmDialog.showModal();
    });
  }

  function routeHtml(from, to) {
    return `<span><b>${esc(from)}</b></span><span class="route-arrow">→</span><span>${esc(to)}</span>`;
  }

  async function requestActivate(key) {
    if (!currentState || busy || shutDown) return;
    const target = getScheme(key);
    if (!target) return;
    if (currentState.active_key === key) return;
    if (currentState.game_running) { showToast("游戏正在运行", "请先完全退出游戏再切换方案。", "error"); return; }
    if (currentState.blocking) { showToast("请先处理异常文件", "页面顶部列出了需要处理的文件，管理器不会擅自覆盖它们。", "error"); return; }
    let title, text, route, confirmText;
    const base = getScheme(currentState.base_key);
    const targetIsBase = target.key === currentState.base_key;
    if (targetIsBase && currentState.active_key) {
      const old = getScheme(currentState.active_key);
      title = "只保留通用底座？";
      text = `管理器会把「${old.folder}」的 ${old.mod_count} 个专属主题模组移回它的文件夹；${base.mod_count} 个通用模组原地保留，不会被移出 addons。`;
      route = routeHtml(`通用 + ${old.folder}`, "仅通用底座");
      confirmText = "只保留通用";
    } else if (currentState.active_key === currentState.base_key) {
      title = "给通用底座加入主题？";
      text = `通用底座的 ${base.mod_count} 个模组会留在 addons，不会被重复移动；管理器只把「${target.folder}」的 ${target.mod_count} 个主题模组加入。请确认游戏已完全退出。`;
      route = routeHtml(`通用底座 ＋ ${target.folder}`, "addons 顶层");
      confirmText = "加入这套主题";
    } else if (currentState.active_key) {
      const old = getScheme(currentState.active_key);
      title = "切换主题方案？";
      text = `通用底座的 ${base.mod_count} 个模组原地保留；管理器只把「${old.folder}」的 ${old.mod_count} 个专属模组移回，再装入「${target.folder}」的 ${target.mod_count} 个专属模组。请确认游戏已完全退出。`;
      route = routeHtml(old.folder, target.folder);
      confirmText = "切换主题";
    } else if (targetIsBase) {
      title = currentState.mode === "mixed" ? "整理并仅启用通用底座？" : "仅启用通用底座？";
      text = `管理器会把 ${base.mod_count} 个与任何模组都不冲突的通用模组移动到 addons 顶层，不启用任何主题方案。请确认游戏已完全退出。`;
      route = routeHtml("通用模组", "addons 顶层");
      confirmText = "启用通用底座";
    } else {
      title = currentState.mode === "mixed" ? "整理并启用这套主题？" : "启用这套主题？";
      text = `管理器会把通用底座的 ${base.mod_count} 个模组，加上「${target.folder}」的 ${target.mod_count} 个主题模组一起移动到 addons 顶层。请确认游戏已完全退出。`;
      route = routeHtml(`通用底座 ＋ ${target.folder}`, "addons 顶层");
      confirmText = "启用通用＋主题";
    }
    const ok = await askConfirm({ title, text, routeHtml: route, confirmText });
    if (!ok) return;
    await runAction("/api/activate", { key });
  }

  async function requestDisable() {
    if (!currentState || busy || shutDown) return;
    if (currentState.game_running) { showToast("游戏正在运行", "请先完全退出游戏再停用方案。", "error"); return; }
    const active = currentState.active_key ? getScheme(currentState.active_key) : null;
    const from = active ? active.folder : "addons 顶层已管理的文件";
    const ok = await askConfirm({
      title: "停用全部模组？",
      text: "管理器会把 addons 顶层属于方案库的文件全部移回各自文件夹，原模组不会被删除或修改。",
      routeHtml: routeHtml(from, "方案库原文件夹"),
      confirmText: "全部停用",
    });
    if (!ok) return;
    await runAction("/api/disable", {});
  }

  function setBusy(value) {
    busy = value;
    document.body.classList.toggle("is-busy", value);
    $("refreshBtn").disabled = value;
    $("downloadBtn").disabled = value || shutDown;
    $("crashBtn").disabled = value || shutDown;
    if (currentState) {
      renderStatus(currentState);
      grid.querySelectorAll("[data-action='activate']").forEach((btn) => {
        btn.disabled = value || currentState.game_running || currentState.blocking || btn.classList.contains("is-current");
      });
      const disableBtn = $("disableBtn");
      disableBtn.disabled = value || shutDown || (!currentState.active_file_count && !currentState.active_vpk_count);
      renderModManager(currentState);
    }
    renderLaunchButton(currentState);
  }

  async function launchGame() {
    if (launchBusy || busy || shutDown) return;
    if (!currentState) {
      showToast("无法启动游戏", "当前还没有读取到游戏目录，请稍后刷新重试。", "error");
      return;
    }
    if (currentState.game_running) {
      showToast("游戏正在运行", "检测到《求生之路2》已经在运行，不需要重复启动。");
      renderLaunchButton(currentState);
      return;
    }
    if (currentState.game_root_valid === false) {
      showToast("无法启动游戏", "当前绑定的游戏目录无效，请先修复或更改游戏目录。", "error");
      return;
    }
    launchBusy = true;
    renderLaunchButton(currentState);
    try {
      const data = await api("/api/game/launch", "POST", {});
      launchCooldownUntil = Date.now() + 12000;
      showToast("正在启动游戏", data.message || "已请求启动《求生之路2》，请稍等游戏窗口出现。");
      window.setTimeout(() => { refresh(false); }, 1800);
      window.setTimeout(() => { refresh(false); }, 5000);
      window.setTimeout(() => {
        launchCooldownUntil = 0;
        renderLaunchButton(currentState);
      }, 12000);
    } catch (error) {
      showToast("启动失败", error.message || "无法启动《求生之路2》，请检查游戏目录和 Steam。", "error");
    } finally {
      launchBusy = false;
      renderLaunchButton(currentState);
    }
  }

  async function runAction(path, body) {
    setBusy(true);
    try {
      const data = await api(path, "POST", body);
      if (data.state) {
        renderState(data.state, true);
        lastStateSignature = JSON.stringify(data.state);
      } else {
        await refresh(false);
      }
      const doneTitle = path === "/api/activate"
        ? "方案已切换"
        : path === "/api/diagnostics/disable-targets" ? "已关闭报错模组" : "已全部停用";
      showToast(doneTitle, data.message || "操作完成。");
    } catch (error) {
      showToast("没有执行", error.message || "操作失败。", "error");
      // Re-read actual disk state; if a move was rolled back this shows the true state.
      try {
        const fresh = await api("/api/state");
        renderState(fresh.state, true);
      } catch (_) { /* keep previous state visible */ }
    } finally {
      setBusy(false);
      renderStatus(currentState);
    }
  }

  async function openFolder(target) {
    try {
      const data = await api("/api/open", "POST", { target });
      showToast("已打开文件夹", data.message || "");
    } catch (error) {
      showToast("无法打开", error.message, "error");
    }
  }

  function renderCountChips(element, counts) {
    element.innerHTML = Object.entries(counts).map(([key, count]) => (
      `<span class="count-chip${key === "通用" ? " is-on" : ""}">${esc(key === "通用" ? "通用" : key)} ${esc(count)}</span>`
    )).join("");
  }

  function renderOrgPreview(p) {
    $("orgLoading").hidden = true;
    $("orgResults").hidden = false;
    $("inboxPath").textContent = p.inbox_path;
    const newCount = p.new_mods.length;
    const movedCount = p.moved_existing_mods.length;
    if (!p.move_file_count && !newCount) {
      $("orgSummary").classList.add("is-empty");
      $("orgSummary").innerHTML = "没有待导入的有效新模组，方案库也已符合当前自动分组规则，<b>不需要整理</b>。";
    } else {
      $("orgSummary").classList.remove("is-empty");
      const parts = [];
      if (newCount) parts.push(`发现 <b>${newCount} 个新模组</b>`);
      if (movedCount) parts.push(`<b>${movedCount} 个现有模组</b>需要归位`);
      parts.push(`应用将移动 <b>${p.move_file_count} 个文件</b>`);
      $("orgSummary").innerHTML = parts.join("，") + "。";
    }
    $("orgNewBlock").hidden = newCount === 0;
    $("orgNewList").innerHTML = p.new_mods.map((m) => (
      `<li><b>${esc(m.title)} <small>#${esc(m.id)}</small></b><span class="${m.assigned_key === "通用" ? "good" : ""}">${esc(m.reason)}</span></li>`
    )).join("");
    $("orgMovedBlock").hidden = movedCount === 0;
    if (movedCount) {
      const toBase = p.moved_existing_mods.filter((m) => m.to === "通用").length;
      $("orgMovedIntro").textContent = `共 ${movedCount} 个旧模组会移动到新文件夹，其中 ${toBase} 个因无任何冲突进入通用底座，其余会重新分配到兼容方案。`;
      $("orgMovedList").innerHTML = p.moved_existing_mods.map((m) => (
        `<li><b>${esc(m.title)}</b><span>${esc(m.from)} → ${esc(m.to_folder)}</span></li>`
      )).join("");
    }
    const issues = [];
    p.invalid.forEach((x) => issues.push(`<li><b>${esc(x.filename)}</b><span>${esc(x.error)}</span></li>`));
    p.duplicates.forEach((x) => issues.push(`<li><b>${esc(x.filename)}</b><span>${esc(x.reason)}，已跳过并留在待导入目录</span></li>`));
    p.unsupported.forEach((x) => issues.push(`<li><b>${esc(x)}</b><span>不是受支持的 .vpk/.jpg；压缩包请先解压，文件保持不动</span></li>`));
    p.orphan_jpgs.forEach((x) => issues.push(`<li><b>${esc(x)}</b><span>没有同名 .vpk，已留在待导入目录</span></li>`));
    $("orgIssuesBlock").hidden = issues.length === 0;
    $("orgIssuesList").innerHTML = issues.join("");
    renderCountChips($("orgBefore"), p.before_counts);
    renderCountChips($("orgAfter"), p.after_counts);
    const gameRunning = Boolean(currentState && currentState.game_running);
    const note = $("orgApplyNote");
    note.classList.toggle("is-danger", gameRunning);
    if (gameRunning) {
      note.textContent = "游戏正在运行。请先完全退出《求生之路2》，再点击应用。";
    } else if (currentState && currentState.active_file_count > 0) {
      note.textContent = "应用时会先停用当前已启用的方案并移回通用底座/主题文件，再执行自动整理；不会删除任何模组。";
    } else {
      note.textContent = "应用时会按上方预览移动文件并更新管理器目录；不会删除任何模组，移动前会逐个校验 SHA-256。";
    }
    const canApply = Boolean(p.has_changes) && !gameRunning && !busy && !shutDown;
    $("orgApply").disabled = !canApply;
    $("orgApply").textContent = p.has_changes ? "一键整理并应用" : "无需整理";
  }

  async function scanOrganizer() {
    if (orgScanning || autoOrganizeRunning || busy || shutDown) return;
    orgScanning = true;
    orgPreview = null;
    $("orgLoading").hidden = false;
    $("orgResults").hidden = true;
    $("orgApply").disabled = true;
    $("orgApply").textContent = "等待扫描…";
    $("orgRescan").disabled = true;
    if (currentState) $("inboxPath").textContent = currentState.inbox_path || "读取中…";
    try {
      const data = await api("/api/organize/preview", "POST", {});
      orgPreview = data.preview;
      renderOrgPreview(orgPreview);
    } catch (error) {
      $("orgLoading").hidden = true;
      $("orgResults").hidden = false;
      $("orgSummary").classList.remove("is-empty");
      $("orgSummary").textContent = "扫描失败：" + error.message;
      $("orgNewBlock").hidden = true;
      $("orgMovedBlock").hidden = true;
      $("orgIssuesBlock").hidden = true;
      $("orgApply").disabled = true;
      $("orgApply").textContent = "无法整理";
      $("orgApplyNote").classList.add("is-danger");
      $("orgApplyNote").textContent = "请检查待导入目录是否可访问，修复后点击“重新扫描”。";
    } finally {
      orgScanning = false;
      $("orgRescan").disabled = false;
    }
  }

  async function openOrganizer() {
    if (orgScanning || autoOrganizeRunning || busy || shutDown) return;
    if (downloadAutoOrganizePending) {
      downloadAutoOrganizePending = false;
      downloadAutoOrganizeWaitingNotice = false;
      window.clearTimeout(autoOrganizeDialogTimer);
    }
    orgPreview = null;
    $("orgResults").hidden = true;
    $("orgLoading").hidden = false;
    $("orgApply").disabled = true;
    $("orgApply").textContent = "等待扫描…";
    if (currentState) $("inboxPath").textContent = currentState.inbox_path || "读取中…";
    organizeDialog.showModal();
    await scanOrganizer();
  }

  function closeOrganizer() {
    if (organizeDialog.open) organizeDialog.close();
  }

  async function applyOrganizer() {
    if (!orgPreview || !orgPreview.has_changes || orgScanning || autoOrganizeRunning || busy || shutDown) return;
    if (currentState && currentState.game_running) {
      showToast("游戏正在运行", "请先完全退出游戏再自动整理。", "error");
      return;
    }
    orgScanning = true;
    $("orgApply").disabled = true;
    $("orgRescan").disabled = true;
    $("orgClose").disabled = true;
    $("orgApply").textContent = "正在整理…";
    try {
      const data = await api("/api/organize/apply", "POST", {});
      if (data.state) {
        renderState(data.state, true);
        lastStateSignature = JSON.stringify(data.state);
      }
      await loadConflicts(true);
      showToast("自动整理完成", data.message || "方案库已更新。");
      closeOrganizer();
    } catch (error) {
      showToast("自动整理未完成", error.message || "操作失败。", "error");
      orgScanning = false;
      $("orgRescan").disabled = false;
      $("orgClose").disabled = false;
      await scanOrganizer();
      return;
    }
    orgScanning = false;
    $("orgRescan").disabled = false;
    $("orgClose").disabled = false;
    orgPreview = null;
  }

  function formatData(bytes) {
    if (bytes === null || bytes === undefined || !Number.isFinite(Number(bytes))) return "--";
    bytes = Number(bytes);
    if (bytes >= 1073741824) return `${(bytes / 1073741824).toFixed(2)} GB`;
    if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(1)} MB`;
    if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${Math.round(bytes)} B`;
  }

  function formatSpeed(bytesPerSec) {
    if (!bytesPerSec || !Number.isFinite(Number(bytesPerSec))) return "";
    return `${formatData(bytesPerSec)}/s`;
  }

  function downloadActive(job) {
    return Boolean(job && ["probing", "queued", "downloading", "cancelling"].includes(job.status));
  }

  function downloadInInbox(job) {
    if (!job || !job.directory || !currentState || !currentState.inbox_path) return false;
    const norm = (s) => String(s).replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
    return norm(job.directory) === norm(currentState.inbox_path);
  }

  function downloadFinished(job) {
    return Boolean(job && ["completed", "error", "cancelled"].includes(job.status));
  }

  function downloadDisplayName(job) {
    if (!job) return "下载任务";
    if (job.filename) return job.filename;
    if (job.requested_filename) return job.requested_filename;
    try {
      const tail = new URL(job.url).pathname.split("/").filter(Boolean).pop();
      return tail ? decodeURIComponent(tail) : (job.url || "下载任务");
    } catch (_) {
      return job.url || "下载任务";
    }
  }

  function downloadStatusText(job) {
    if (!job) return "";
    if (job.status === "queued") return `排队第 ${job.queue_position || "…"} 位 · 轮到后自动开始`;
    if (job.status === "probing") return "正在连接服务器并探测分段支持…";
    if (job.status === "downloading") {
      const bits = [];
      if (job.percent !== null && job.percent !== undefined) bits.push(`${Number(job.percent).toFixed(1)}%`);
      if (job.total_bytes) bits.push(`${formatData(job.bytes_downloaded)} / ${formatData(job.total_bytes)}`);
      else if (job.bytes_downloaded) bits.push(`已下载 ${formatData(job.bytes_downloaded)}`);
      if (job.speed_bps) bits.push(formatSpeed(job.speed_bps));
      return bits.join(" · ") || "正在下载…";
    }
    if (job.status === "cancelling") return "正在取消并清理临时文件…";
    if (job.status === "completed") return `已完成${job.total_bytes ? ` · ${formatData(job.total_bytes)}` : ""}`;
    if (job.status === "error") return `失败${job.error ? ` · ${job.error}` : ""}`;
    if (job.status === "cancelled") return "已取消 · 临时文件已清理";
    return job.phase || "";
  }

  function rememberDownloadJob(job) {
    if (!job || !job.id) return;
    const index = downloadJobs.findIndex((item) => item.id === job.id);
    if (index >= 0) downloadJobs[index] = job;
    else downloadJobs.push(job);
    downloadKnownStatus.set(job.id, job.status);
  }

  function renderDownloadQueue() {
    const list = $("dlQueueList");
    const select = $("dlConcurrency");
    if (!list || !select) return;
    const running = downloadJobs.filter((job) => ["probing", "downloading", "cancelling"].includes(job.status)).length;
    const queued = downloadJobs.filter((job) => job.status === "queued").length;
    const completed = downloadJobs.filter((job) => job.status === "completed").length;
    const failed = downloadJobs.filter((job) => job.status === "error").length;
    const finished = downloadJobs.filter(downloadFinished).length;
    const summary = [];
    if (running) summary.push(`正在下载 ${running} 个`);
    if (queued) summary.push(`排队 ${queued} 个`);
    if (completed) summary.push(`已完成 ${completed} 个`);
    if (failed) summary.push(`失败 ${failed} 个`);
    $("dlQueueSummary").textContent = downloadJobs.length
      ? `${summary.join(" · ")}${queued ? `。当前最多同时下载 ${downloadConcurrency} 个，提高并发数可让等待任务提前开始。` : "。"}`
      : "暂无下载任务。输入下载地址后会自动开始；超过并发数的任务会排队。";
    if (document.activeElement !== select) select.value = String(downloadConcurrency);
    select.disabled = downloadQueueBusy;
    const clear = $("dlClearFinished");
    clear.disabled = !finished || downloadQueueBusy;
    clear.textContent = downloadQueueBusy ? "处理中…" : (finished ? `清除已完成 (${finished})` : "清除已完成");
    const ordered = [
      ...downloadJobs.filter((job) => ["probing", "downloading", "cancelling"].includes(job.status)),
      ...downloadJobs.filter((job) => job.status === "queued").sort((a, b) => (a.queue_position || 999) - (b.queue_position || 999)),
      ...downloadJobs.filter(downloadFinished).reverse(),
    ];
    list.innerHTML = ordered.map((job) => {
      const active = downloadActive(job);
      const hasPercent = job.percent !== null && job.percent !== undefined;
      const percent = hasPercent ? Math.max(0, Math.min(100, Number(job.percent))) : null;
      const showBar = percent !== null && !["queued", "completed", "cancelled"].includes(job.status);
      const bar = showBar ? `<progress class="dl-queue-bar" max="100" value="${percent.toFixed(1)}"></progress>` : "";
      const action = active
        ? `<button type="button" class="dl-queue-action is-danger" data-dl-cancel="${esc(job.id)}"${job.status === "cancelling" ? " disabled" : ""}>${job.status === "cancelling" ? "取消中…" : "取消"}</button>`
        : `<button type="button" class="dl-queue-action" data-dl-retry="${esc(job.id)}"${downloadBusy ? " disabled" : ""}>再次下载</button>`;
      return `<div class="dl-queue-item is-${esc(job.status)}${job.id === downloadJobId ? " is-selected" : ""}">
        <button type="button" class="dl-queue-main" data-dl-focus="${esc(job.id)}" aria-pressed="${job.id === downloadJobId}" title="${esc(downloadDisplayName(job))}">
          <span class="dl-queue-dot" aria-hidden="true"></span>
          <span class="dl-queue-info"><strong class="dl-queue-name">${esc(downloadDisplayName(job))}</strong><span class="dl-queue-status">${esc(downloadStatusText(job))}</span>${bar}</span>
          <span class="dl-queue-percent">${percent !== null && job.status !== "queued" ? `${Math.round(percent)}%` : ""}</span>
        </button>
        ${action}
      </div>`;
    }).join("");
  }

  function renderDownloader() {
    if (!downloadJobId || !downloadJobs.some((job) => job.id === downloadJobId)) {
      const active = downloadJobs.find(downloadActive);
      downloadJobId = active ? active.id : (downloadJobs.length ? downloadJobs[downloadJobs.length - 1].id : null);
    }
    downloadJob = downloadJobId ? downloadJobs.find((job) => job.id === downloadJobId) || null : null;
    renderDownload(downloadJob);
    renderDownloadQueue();
    const pending = downloadJobs.filter(downloadActive).length;
    const badge = $("downloadQueueBadge");
    if (badge) {
      badge.hidden = pending === 0;
      badge.textContent = pending > 99 ? "99+" : String(pending);
    }
  }

  function applyDownloadQueue(payload, announce = true) {
    const incoming = Array.isArray(payload && payload.jobs) ? payload.jobs : [];
    const completed = [];
    const failed = [];
    if (announce) {
      for (const job of incoming) {
        const previous = downloadKnownStatus.get(job.id);
        if (previous && previous !== job.status) {
          if (job.status === "completed") completed.push(job);
          else if (job.status === "error") failed.push(job);
        }
      }
    }
    downloadKnownStatus = new Map(incoming.map((job) => [job.id, job.status]));
    downloadJobs = incoming;
    const concurrency = Number(payload && payload.max_concurrent);
    if (Number.isFinite(concurrency) && concurrency >= 1 && concurrency <= 4) downloadConcurrency = concurrency;
    if (downloadJobId && !downloadJobs.some((job) => job.id === downloadJobId)) downloadJobId = null;
    renderDownloader();
    if (announce) {
      if (completed.length === 1) showToast("下载完成", `${downloadDisplayName(completed[0])} 已保存到 ${completed[0].directory}`);
      else if (completed.length > 1) showToast("批量下载完成", `${completed.length} 个任务已完成；可在下载队列逐个查看结果。`);
      if (failed.length) showToast("下载失败", failed.length === 1 ? (failed[0].error || "请检查下载地址后重试。") : `${failed.length} 个任务失败，可在下载队列查看原因。`, "error");
      for (const job of completed) {
        if (["manual", "mod", "workshop", "batch"].includes(job.origin) && String(job.filename || "").toLowerCase().endsWith(".vpk") && downloadInInbox(job)) {
          downloadAutoOrganizePending = true;
          downloadAutoOrganizeWaitingNotice = false;
        }
      }
      if (downloadAutoOrganizePending && !downloadJobs.some(downloadActive)) maybeAutoOrganizeAfterDownload();
    }
    scheduleDownloadPoll(320);
  }

  async function refreshDownloadQueue(announce = false) {
    if (downloadPolling) return null;
    downloadPolling = true;
    try {
      const data = await api("/api/download/jobs");
      applyDownloadQueue(data, announce);
      return data;
    } catch (_) {
      scheduleDownloadPoll(1200);
      return null;
    } finally {
      downloadPolling = false;
    }
  }

  function renderStorageInfo() {
    if (!storageInfo) return;
    $("storageInboxInput").value = storageInfo.inbox_path || "";
    $("storageSearchDirs").value = (storageInfo.local_search_dirs || []).join("\n");
    $("storageLibraryPath").textContent = storageInfo.library_root || "";
    $("storageInboxSummary").textContent = storageInfo.inbox_path || "";
    const norm = (s) => String(s || "").replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
    $("storageResetBtn").disabled = storageWorking || norm(storageInfo.inbox_path) === norm(storageInfo.original_inbox_path);
  }

  function renderAutoOrganizeSetting() {
    const toggle = $("autoOrganizeToggle");
    if (!toggle) return;
    toggle.checked = autoOrganizeEnabled;
    toggle.disabled = autoOrganizeSettingBusy || autoOrganizeRunning;
    const state = $("autoOrganizeState");
    state.textContent = autoOrganizeRunning ? "正在整理…" : (autoOrganizeEnabled ? "已开启" : "已关闭");
    state.classList.toggle("is-off", !autoOrganizeEnabled && !autoOrganizeRunning);
    state.classList.toggle("is-busy", autoOrganizeRunning);
    $("autoOrganizeHint").textContent = autoOrganizeEnabled
      ? "已开启：全部下载任务结束后自动整理收件目录里的新 VPK 到方案库，不再弹出预览。整理前会先停用当前方案，完成后请按需重新启用。"
      : "已关闭：下载完成后只打开整理预览，由你确认后再应用；文件会先留在收件目录。";
  }

  async function loadAutoOrganizeSetting() {
    try {
      const data = await api("/api/storage/settings");
      storageInfo = data;
      autoOrganizeEnabled = data.auto_organize !== false;
    } catch (_) {
      autoOrganizeEnabled = true;
    }
    renderAutoOrganizeSetting();
  }

  async function changeAutoOrganizeSetting() {
    const toggle = $("autoOrganizeToggle");
    if (!toggle || autoOrganizeSettingBusy || autoOrganizeRunning) return;
    const requested = Boolean(toggle.checked);
    autoOrganizeSettingBusy = true;
    toggle.disabled = true;
    try {
      const data = await api("/api/auto-organize", "POST", { enabled: requested });
      autoOrganizeEnabled = data.settings.auto_organize === true;
      if (storageInfo) storageInfo.auto_organize = autoOrganizeEnabled;
      showToast(autoOrganizeEnabled ? "自动整理已开启" : "自动整理已关闭",
        autoOrganizeEnabled ? "全部下载任务结束后会自动整理新模组；整理前会先停用当前方案。" : "下载完成后只打开整理预览，由你确认后再应用。");
      maybeAutoOrganizeAfterDownload();
    } catch (error) {
      showToast("设置失败", error.message || "无法保存自动整理设置。", "error");
    } finally {
      autoOrganizeSettingBusy = false;
      renderAutoOrganizeSetting();
    }
  }

  function maybeAutoOrganizeAfterDownload() {
    if (!downloadAutoOrganizePending || autoOrganizeRunning || autoOrganizeSettingBusy || orgScanning || busy || shutDown) return;
    if (!currentState || downloadJobs.some(downloadActive)) return;
    if (document.querySelector("dialog[open]")) return;
    if (currentState.game_running) {
      if (!downloadAutoOrganizeWaitingNotice) {
        downloadAutoOrganizeWaitingNotice = true;
        showToast("下载完成，等待整理", "游戏正在运行。完全退出游戏后会自动整理待导入的模组。");
      }
      return;
    }
    if (currentState.blocking) {
      if (!downloadAutoOrganizeWaitingNotice) {
        downloadAutoOrganizeWaitingNotice = true;
        showToast("自动整理等待处理", "当前目录有异常文件，文件已留在待导入目录；处理后会自动整理，也可以手动打开自动整理。");
      }
      return;
    }
    if (!autoOrganizeEnabled) {
      downloadAutoOrganizePending = false;
      downloadAutoOrganizeWaitingNotice = false;
      showToast("模组 VPK 下载完成", "正在打开自动整理预览，请检查冲突结果后再应用。");
      window.clearTimeout(autoOrganizeDialogTimer);
      autoOrganizeDialogTimer = window.setTimeout(() => { if (!organizeDialog.open) openOrganizer(); }, 450);
      return;
    }
    downloadAutoOrganizePending = false;
    downloadAutoOrganizeWaitingNotice = false;
    autoOrganizeAfterDownload();
  }

  async function autoOrganizeAfterDownload() {
    if (autoOrganizeRunning || orgScanning || busy || shutDown) return;
    autoOrganizeRunning = true;
    let locked = false;
    renderAutoOrganizeSetting();
    try {
      const previewData = await api("/api/organize/preview", "POST", {});
      const preview = previewData.preview || {};
      if (!preview.has_changes) {
        showToast("自动整理完成", "方案库已是最新，收件目录中没有需要移动的有效新模组。");
        return;
      }
      if (downloadJobs.some(downloadActive) || busy || !autoOrganizeEnabled || !currentState ||
          currentState.game_running || currentState.blocking) {
        downloadAutoOrganizePending = true;
        return;
      }
      setBusy(true);
      locked = true;
      const data = await api("/api/organize/apply", "POST", {});
      if (data.state) {
        renderState(data.state, true);
        lastStateSignature = JSON.stringify(data.state);
      } else {
        await refresh(false);
      }
      await loadConflicts(true);
      showToast("自动整理完成", data.message || "新模组已自动分类到方案库。");
    } catch (error) {
      if (error.code === "GAME_RUNNING") {
        downloadAutoOrganizePending = true;
        if (!downloadAutoOrganizeWaitingNotice) {
          downloadAutoOrganizeWaitingNotice = true;
          showToast("下载完成，等待整理", "游戏正在运行；完全退出游戏后会自动整理待导入的模组。");
        }
      } else if (error.code === "BLOCKED_STATE") {
        downloadAutoOrganizePending = false;
        showToast("自动整理未执行", error.message || "请先处理目录异常，再手动打开自动整理。", "error");
      } else {
        showToast("自动整理未完成", (error.message || "文件仍留在待导入目录。") + " 可到“自动整理 / 导入”手动处理。", "error");
      }
    } finally {
      if (locked) setBusy(false);
      autoOrganizeRunning = false;
      renderAutoOrganizeSetting();
      if (downloadAutoOrganizePending && !downloadJobs.some(downloadActive)) {
        window.setTimeout(maybeAutoOrganizeAfterDownload, 800);
      }
    }
  }

  async function openStorageSettings() {
    if (storageDialog.open) return;
    $("storageStatus").textContent = "";
    $("storageStatus").classList.remove("is-error");
    localScanData = null;
    localScanSelected = new Set();
    $("localScanPanel").hidden = true;
    $("localScanResults").innerHTML = "";
    $("localImportBar").hidden = true;
    $("storageInboxInput").value = "";
    $("storageSearchDirs").value = "";
    storageDialog.showModal();
    try {
      storageInfo = await api("/api/storage/settings");
      renderStorageInfo();
    } catch (error) {
      $("storageStatus").textContent = error.message || "无法读取存储设置。";
      $("storageStatus").classList.add("is-error");
    }
  }

  async function saveStorageSettings(silent = false) {
    if (storageWorking) return false;
    if (!storageInfo) return false;
    if (downloadJobs.some(downloadActive)) {
      showToast("下载正在进行", "请等待全部下载完成或取消后再修改默认存放目录。", "error");
      return false;
    }
    const inbox = $("storageInboxInput").value.trim();
    const dirs = $("storageSearchDirs").value.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
    if (!inbox) { $("storageStatus").textContent = "请填写下载/收件目录。"; $("storageStatus").classList.add("is-error"); return false; }
    storageWorking = true;
    for (const id of ["storageSaveBtn", "storageSaveAll", "storageResetBtn", "localScanBtn", "localImportBtn"]) $(id).disabled = true;
    $("storageStatus").classList.remove("is-error");
    $("storageStatus").textContent = "正在保存设置…";
    try {
      const data = await api("/api/storage/settings", "POST", { inbox_path: inbox, local_search_dirs: dirs });
      storageInfo = data.settings;
      renderStorageInfo();
      if (currentState) {
        currentState.inbox_path = storageInfo.inbox_path;
        $("modInboxPath").textContent = storageInfo.inbox_path;
        $("storageInboxSummary").textContent = storageInfo.inbox_path;
        $("dlDir").value = storageInfo.inbox_path;
      }
      $("storageStatus").textContent = silent ? "" : "设置已保存；下载器与工坊下载将使用这个收件目录。";
      if (!silent) showToast("存储设置已保存", `收件目录：${storageInfo.inbox_path}`);
      return true;
    } catch (error) {
      $("storageStatus").textContent = error.message || "保存设置失败。";
      $("storageStatus").classList.add("is-error");
      showToast("设置没有保存", error.message || "请检查目录与权限。", "error");
      return false;
    } finally {
      storageWorking = false;
      for (const id of ["storageSaveBtn", "storageSaveAll", "storageResetBtn", "localScanBtn", "localImportBtn"]) $(id).disabled = false;
      renderStorageInfo();
      updateLocalImportState();
    }
  }

  function updateLocalImportState() {
    const items = localScanData && Array.isArray(localScanData.items) ? localScanData.items : [];
    const selected = [...localScanSelected].filter((i) => Number.isInteger(i) && i >= 0 && i < items.length);
    $("localSelectedCount").textContent = `已选 ${selected.length} / ${items.length} 个`;
    $("localImportBtn").disabled = !selected.length || localScanBusy || storageWorking;
    $("localSelectAll").checked = items.length > 0 && selected.length === items.length;
    $("localSelectAll").indeterminate = selected.length > 0 && selected.length < items.length;
  }

  function renderLocalScan() {
    const panel = $("localScanPanel");
    if (!localScanData) { panel.hidden = true; return; }
    const data = localScanData;
    panel.hidden = false;
    const notes = [];
    if (data.truncated) notes.push(`只显示前 ${esc(data.max_items)} 个 VPK，请缩小检索目录。`);
    (data.errors || []).forEach((x) => notes.push(esc(x)));
    (data.excluded_dirs || []).forEach((x) => notes.push(`${esc(x.path)}：${esc(x.reason)}`));
    $("localScanSummary").innerHTML = `在 ${esc((data.roots || []).length)} 个目录找到 <b>${esc(data.count)}</b> 个本地 VPK（读取了 ${esc(data.scanned_vpk)} 个候选文件）。${notes.length ? `<br><span class="is-warn">${notes.join("<br>")}</span>` : ""}`;
    if (!data.items.length) {
      $("localScanResults").innerHTML = `<div class="local-scan-empty">这些目录里没有发现可导入的 .vpk。请填写你自己的模组收藏/下载文件夹并重新扫描；方案库、收件目录和游戏 addons 会被跳过。</div>`;
    } else {
      $("localScanResults").innerHTML = data.items.map((item, index) => {
        const bytes = Number(item.size) || 0;
        const sizeText = bytes >= 1073741824 ? `${(bytes / 1073741824).toFixed(2)} GB` : bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : bytes >= 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${bytes} B`;
        return `<label class="local-mod-row"><input type="checkbox" data-local-mod-index="${index}"${localScanSelected.has(index) ? " checked" : ""}><span><strong>${esc(item.name)}</strong><small>${esc(item.directory)} · ${esc(sizeText)} · ${esc(item.modified || "")}</small></span></label>`;
      }).join("");
    }
    $("localImportBar").hidden = !data.items.length;
    updateLocalImportState();
  }

  async function scanLocalMods() {
    if (localScanBusy || storageWorking) return;
    if (!storageInfo || !(await saveStorageSettings(true))) return;
    localScanBusy = true;
    $("localScanBtn").disabled = true;
    $("localScanBtn").textContent = "正在扫描…";
    $("storageStatus").textContent = "正在只读扫描本地 VPK…";
    $("storageStatus").classList.remove("is-error");
    try {
      localScanData = await api("/api/localmods/scan", "POST", {});
      localScanSelected = new Set(localScanData.items.map((_, index) => index));
      $("storageStatus").textContent = "";
      renderLocalScan();
    } catch (error) {
      localScanData = null;
      $("storageStatus").textContent = error.message || "扫描失败。";
      $("storageStatus").classList.add("is-error");
      $("localScanPanel").hidden = true;
    } finally {
      localScanBusy = false;
      $("localScanBtn").disabled = false;
      $("localScanBtn").textContent = "扫描本地 VPK";
      updateLocalImportState();
    }
  }

  async function importSelectedLocalMods() {
    if (localScanBusy || storageWorking || !localScanData || !storageInfo) return;
    if (downloadJobs.some(downloadActive)) { showToast("下载正在进行", "请等全部下载完成或取消后再导入本地模组。", "error"); return; }
    const selected = [...localScanSelected].filter((i) => i >= 0 && i < localScanData.items.length).map((i) => localScanData.items[i].path);
    if (!selected.length) { showToast("还没有选择", "请勾选要复制到收件目录的本地 VPK。", "error"); return; }
    storageDialog.close();
    const ok = await askConfirm({
      title: `复制 ${selected.length} 个本地 VPK 到收件目录？`,
      text: `只会复制到你设置的 ${storageInfo.inbox_path}，来源文件保留不动。相同内容已在方案库或收件目录中的会跳过；同名不同内容会用新文件名，不覆盖。复制后打开自动整理预览，确认应用才分类到方案库。`,
      routeHtml: `<span><b>本地 VPK（只读）</b></span><span class="route-arrow">→</span><span>${esc(storageInfo.inbox_path)}</span>`,
      confirmText: "复制并预览分类",
    });
    if (!ok) { storageDialog.showModal(); return; }
    localScanBusy = true;
    try {
      const data = await api("/api/localmods/import", "POST", { paths: selected });
      if (data.imported_count > 0) {
        storageDialog.close();
        const skippedNote = (data.skipped || []).length ? `，跳过 ${data.skipped.length} 个` : "";
        showToast("已复制到收件目录", `已复制 ${data.imported_count} 个 VPK${skippedNote}；正在打开自动整理预览，确认后才分类。`);
        localScanData = null;
        window.setTimeout(() => { if (!organizeDialog.open) openOrganizer(); }, 320);
      } else {
        const first = (data.skipped || [])[0];
        showToast("没有复制任何 VPK", first ? `${first.reason}（${first.path}）` : "所选文件无法读取或不在检索目录中。", "error");
      }
    } catch (error) {
      showToast("没有复制", error.message || "本地导入失败。", "error");
      if (!storageDialog.open) storageDialog.showModal();
    } finally {
      localScanBusy = false;
      updateLocalImportState();
    }
  }

  function showDownloadError(message) {
    showToast("无法加入下载队列", message || "请检查下载设置。", "error");
  }

  function renderDownload(job) {
    downloadJob = job || null;
    const progress = $("dlProgress");
    if (!job) {
      progress.hidden = true;
      progress.classList.remove("is-done", "is-error");
      $("dlCancel").hidden = true;
      $("dlOrganize").hidden = true;
      ["dlUrl", "dlDir", "dlFilename", "dlConnections", "dlDefaultDir"].forEach((id) => { $(id).disabled = downloadBusy; });
      $("dlStart").disabled = downloadBusy;
      $("dlStart").textContent = downloadBusy ? "正在加入…" : "加入下载队列";
      return;
    }
    const active = downloadActive(job);
    progress.hidden = false;
    progress.classList.toggle("is-done", job.status === "completed");
    progress.classList.toggle("is-error", job.status === "error");
    const titles = {
      queued: "排队等待空闲下载位…",
      probing: "正在连接并探测服务器…", downloading: job.threads_used > 1 ? "多线程分段下载中…" : "正在下载…",
      cancelling: "正在取消…", cancelled: "下载已取消", completed: "下载完成", error: "下载失败",
    };
    $("dlStatusTitle").textContent = titles[job.status] || job.phase || "处理中…";
    const percent = job.status === "completed" ? 100 : job.percent;
    $("dlPercent").textContent = percent === null || percent === undefined ? "" : `${Number(percent).toFixed(1)}%`;
    const bar = $("dlBar");
    if (percent === null || percent === undefined) {
      bar.removeAttribute("value");
    } else {
      bar.max = 100;
      bar.value = Math.max(0, Math.min(100, Number(percent)));
    }
    const totalKnown = job.total_bytes !== null && job.total_bytes !== undefined;
    $("dlBytes").textContent = totalKnown
      ? `${formatData(job.bytes_downloaded)} / ${formatData(job.total_bytes)}`
      : (job.bytes_downloaded ? `已下载 ${formatData(job.bytes_downloaded)}` : "");
    const speed = formatSpeed(job.speed_bps);
    $("dlSpeed").textContent = speed ? `${job.status === "completed" ? "平均速度" : "速度"} ${speed}` : "";
    if (job.status === "queued") {
      $("dlThreads").textContent = `等待并发下载位（第 ${job.queue_position || "…"} 位）`;
    } else if (active) {
      $("dlThreads").textContent = job.status === "probing" ? "正在探测 Range 支持…" : (job.threads_used > 1 ? `${job.threads_used} 线程分段` : "单线程");
    } else if (job.status === "completed" && job.elapsed_seconds) {
      $("dlThreads").textContent = `${job.threads_used > 1 ? job.threads_used + " 线程分段" : "单线程"} · 用时 ${Number(job.elapsed_seconds).toFixed(1)} 秒`;
    } else {
      $("dlThreads").textContent = "";
    }
    const message = $("dlMessage");
    message.className = "dl-message" + (job.status === "completed" ? " is-success" : job.status === "error" ? " is-error" : "");
    const inInbox = downloadInInbox(job);
    const isVpk = String(job.filename || "").toLowerCase().endsWith(".vpk");
    if (job.status === "queued") {
      message.textContent = `当前最多同时下载 ${downloadConcurrency} 个任务，前面的任务完成或取消后会自动开始。`;
    } else if (job.status === "completed") {
      message.textContent = `已保存到：${job.path}${inInbox ? (isVpk ? (autoOrganizeEnabled ? " · 全部下载任务结束后会自动整理到方案库。" : " · 已放进待导入目录，可打开自动整理预览。") : " · 文件在待导入目录；自动整理只接收有效 VPK，压缩包请先解压。") : ""}`;
    } else if (job.status === "error") {
      message.textContent = job.error || "下载失败。";
    } else if (job.status === "cancelled") {
      message.textContent = "任务已取消，未完成的临时文件已经清理。";
    } else if (job.status === "cancelling") {
      message.textContent = "正在停止下载并清理临时文件…";
    } else {
      message.textContent = "";
    }
    ["dlUrl", "dlDir", "dlFilename", "dlConnections", "dlDefaultDir"].forEach((id) => { $(id).disabled = downloadBusy; });
    $("dlStart").disabled = downloadBusy;
    $("dlStart").textContent = downloadBusy ? "正在加入…" : "加入下载队列";
    $("dlCancel").hidden = !active;
    $("dlCancel").disabled = job.status === "cancelling";
    $("dlCancel").textContent = job.status === "cancelling" ? "取消中…" : (job.status === "queued" ? "取消排队" : "取消当前任务");
    $("dlOrganize").hidden = !(job.status === "completed" && inInbox && isVpk);
  }

  function scheduleDownloadPoll(delay = 320) {
    window.clearTimeout(downloadTimer);
    if (downloadJobs.some(downloadActive)) downloadTimer = window.setTimeout(pollDownload, delay);
  }

  async function pollDownload() {
    await refreshDownloadQueue(true);
  }

  async function createDownloadJob({ url, directory, filename = "", connections = 64, origin = "manual", previewUrl = "" }) {
    const data = await api("/api/download/start", "POST", {
      url, directory, filename: filename || null, connections, origin, preview_url: previewUrl || null,
    });
    if (data.resolved_from_workshop) data.job.resolved_from_workshop = data.resolved_from_workshop;
    return data.job;
  }

  function announceNewDownload(job) {
    rememberDownloadJob(job);
    downloadJobId = job.id;
    renderDownloader();
    if (job.resolved_from_workshop) {
      const item = job.resolved_from_workshop;
      showToast("已解析 Steam 工坊链接",
        `《${item.title || item.id}》将下载 ${downloadDisplayName(job)}${job.status === "queued" ? "（已排队）" : ""}。`);
    } else if (job.status === "queued") {
      showToast("已加入下载队列", `当前并发已满，排队第 ${job.queue_position || "…"} 位；轮到后会自动开始。`);
    } else {
      showToast("下载已开始", `${downloadDisplayName(job)} 正在下载，可在下载队列查看进度。`);
    }
    scheduleDownloadPoll(140);
  }

  async function enqueueDownload(config) {
    try {
      const job = await createDownloadJob(config);
      announceNewDownload(job);
      return job;
    } catch (error) {
      showDownloadError(error.message || "无法创建下载任务。");
      return null;
    }
  }

  async function addDownloadFromForm(origin = "manual") {
    if (downloadBusy) return null;
    const url = $("dlUrl").value.trim();
    const directory = $("dlDir").value.trim();
    const filename = $("dlFilename").value.trim();
    const connections = Number($("dlConnections").value || 8);
    try {
      const parsed = new URL(url);
      if (!["http:", "https:"].includes(parsed.protocol)) throw new Error("protocol");
    } catch (_) {
      showDownloadError("请输入有效的 http:// 或 https:// 下载地址。");
      return null;
    }
    if (!directory) {
      showDownloadError("请填写保存目录。");
      return null;
    }
    downloadBusy = true;
    renderDownloader();
    try {
      const job = await createDownloadJob({ url, directory, filename, connections, origin });
      announceNewDownload(job);
      return job;
    } catch (error) {
      showDownloadError(error.message || "无法创建下载任务。");
      return null;
    } finally {
      downloadBusy = false;
      renderDownloader();
      scheduleDownloadPoll(160);
    }
  }

  async function startDownload() {
    return addDownloadFromForm("manual");
  }

  async function cancelDownload(ident = downloadJobId) {
    const target = ident ? downloadJobs.find((job) => job.id === ident) : null;
    if (!target || !downloadActive(target)) return;
    if (target.id === downloadJobId) {
      $("dlCancel").disabled = true;
      $("dlCancel").textContent = "取消中…";
    }
    try {
      const data = await api("/api/download/cancel", "POST", { id: target.id });
      rememberDownloadJob(data.job);
      renderDownloader();
      scheduleDownloadPoll(120);
    } catch (error) {
      showToast("取消失败", error.message, "error");
      renderDownloader();
      scheduleDownloadPoll(500);
    }
  }

  async function retryDownload(ident) {
    const previous = downloadJobs.find((job) => job.id === ident);
    if (!previous || downloadBusy) return;
    downloadBusy = true;
    renderDownloader();
    try {
      const job = await createDownloadJob({
        url: previous.url,
        directory: previous.directory,
        filename: previous.requested_filename || previous.filename || "",
        connections: previous.connections || 64,
        origin: previous.origin || "manual",
        previewUrl: previous.preview_url || "",
      });
      rememberDownloadJob(job);
      downloadJobId = job.id;
      renderDownloader();
      showToast(job.status === "queued" ? "已加入下载队列" : "下载已开始",
        job.status === "queued" ? `当前并发已满，排队第 ${job.queue_position || "…"} 位。` : `${downloadDisplayName(job)} 正在重新下载。`);
      scheduleDownloadPoll(140);
    } catch (error) {
      showDownloadError(error.message || "无法再次下载。");
    } finally {
      downloadBusy = false;
      renderDownloader();
      scheduleDownloadPoll(160);
    }
  }

  async function changeDownloadConcurrency() {
    const select = $("dlConcurrency");
    const requested = Number(select.value);
    if (downloadQueueBusy || !Number.isInteger(requested)) return;
    downloadQueueBusy = true;
    renderDownloadQueue();
    try {
      const data = await api("/api/download/concurrency", "POST", { max_concurrent: requested });
      downloadConcurrency = Number(data.max_concurrent) || requested;
      showToast("并发设置已保存", `同时下载 ${downloadConcurrency} 个任务；等待中的任务会按顺序自动开始。`);
      await refreshDownloadQueue(false);
      scheduleDownloadPoll(140);
    } catch (error) {
      select.value = String(downloadConcurrency);
      showToast("设置失败", error.message || "无法保存并发设置。", "error");
    } finally {
      downloadQueueBusy = false;
      renderDownloader();
      scheduleDownloadPoll(160);
    }
  }

  async function clearFinishedDownloads() {
    if (downloadQueueBusy) return;
    downloadQueueBusy = true;
    renderDownloadQueue();
    try {
      const data = await api("/api/download/clear", "POST", {});
      showToast("已清除", `已清除 ${data.removed || 0} 个已结束任务。`);
      await refreshDownloadQueue(false);
    } catch (error) {
      showToast("清除失败", error.message || "无法清除已完成任务。", "error");
    } finally {
      downloadQueueBusy = false;
      renderDownloader();
      scheduleDownloadPoll(160);
    }
  }

  function openDownloader() {
    if (shutDown) return;
    if (!$("dlDir").value.trim() && currentState && currentState.inbox_path) $("dlDir").value = currentState.inbox_path;
    switchView("downloader");
    renderDownloader();
    refreshDownloadQueue(false);
    if (!downloadJobs.some(downloadActive) && !downloadBusy) window.setTimeout(() => $("dlUrl").focus(), 30);
  }

  function closeDownloader() {
    const pending = downloadJobs.filter(downloadActive).length;
    if (pending) showToast("下载在后台继续", `还有 ${pending} 个任务正在下载或排队；可以继续做其他操作，在左侧“下载器”查看进度。`);
    switchView("schemes");
  }

  function crashGrade(report) {
    const quality = report.evidence.quality;
    if (quality === "strong") return { cls: "strong", tag: "强线索", sub: "报错直接点名" };
    if (quality === "path") return { cls: "strong", tag: "路径命中", sub: "报错材质属于该模组" };
    if (quality === "heuristic") return { cls: "heuristic", tag: "仅嫌疑", sub: "需停用复测" };
    if (quality === "insufficient") return { cls: "weak", tag: "证据不足", sub: "不自动点名" };
    return { cls: "none", tag: "无有效报错", sub: "不猜模组" };
  }

  function renderCrashAutoScan(auto, gameRoot = "") {
    const box = $("crashAutoScan");
    if (!box) return;
    if (!auto) { box.innerHTML = ""; return; }
    const items = Array.isArray(auto.items) ? auto.items : [];
    const sourceLabels = { windows_event: "Windows 事件", local_log: "游戏日志", wer: "WER 报告" };
    const eligible = items.filter((item) => item.eligible).length;
    const rows = items.map((item, index) => {
      const used = Boolean(auto.used && item.selected);
      return `<div class="crash-auto-item${used ? " is-used" : ""}${item.eligible ? "" : " is-note"}">
        <span class="crash-auto-source">${esc(sourceLabels[item.source] || item.source)}</span>
        <div class="crash-auto-copy">
          <div><strong>${esc(item.name)}</strong><small>${esc(item.time || "")} · ${esc(item.label || "")}${item.classification ? ` · 识别：${esc(item.classification)}` : ""}</small></div>
          <p>${esc(item.summary || "")}</p>
        </div>
        <button type="button" class="crash-auto-use" data-crash-log-action="use" data-crash-log-index="${esc(index)}">${used ? "已自动采用" : "用这条分析"}</button>
      </div>`;
    }).join("");
    box.innerHTML = `<div class="crash-auto-head">
        <div class="crash-auto-icon" aria-hidden="true">⌕</div>
        <div><strong>本机报错日志自动检索</strong><p>${esc(auto.summary || "")}${auto.windows_error ? ` Windows 事件读取失败：${esc(auto.windows_error)}` : ""}${auto.wer_skipped ? ` 已跳过 ${esc(auto.wer_skipped)} 个无权限的系统保护 WER 报告。` : ""}</p></div>
        <button type="button" class="btn btn-ghost btn-small" data-crash-log-action="rescan">重新扫描本机</button>
      </div>
      ${rows || `<div class="crash-auto-empty">未检索到可读取的 L4D2 文本错误日志或崩溃事件。仍可粘贴报错、导入文本日志；已有的 .mdmp 转储在下方单独显示。</div>`}
      <div class="crash-auto-foot">只读扫描本机最近30天的 Windows Application 事件与游戏目录日志，不上传。当前读取的游戏目录：<code>${esc(gameRoot || "未知")}</code>。低价值的资源泄漏监控会列出但不会自动当作崩溃原因；手动粘贴/导入的日志优先于自动结果。</div>`;
  }

  function renderCrashReport(report) {
    crashReport = report;
    const cfg = report.config;
    const addon = report.addonlist;
    $("crashConfig").innerHTML = `
      <div class="crash-config-grid">
        <div><span>当前方案</span><strong>${esc(cfg.label)}</strong></div>
        <div><span>磁盘上已启用</span><strong>${esc(cfg.active_vpk_count)} 个 VPK</strong></div>
        <div><span>addonlist 正常启用</span><strong>${esc(addon.enabled_count)} 个</strong></div>
        <div><span>配置记录基线</span><strong>${cfg.recorded_at ? esc(cfg.recorded_at.replace("T", " ")) : "尚未记录"}</strong></div>
      </div>`;
    const warningParts = [];
    if (report.warnings.length) {
      warningParts.push(`<div class="crash-warning-list">${report.warnings.map((w) => `<div class="crash-warning"><span>!</span><p>${esc(w)}</p></div>`).join("")}</div>`);
    }
    if (addon.disabled_count) {
      warningParts.push(`<details class="crash-disabled-details"><summary>查看被 addonlist.txt 标为 0（禁用）的 ${esc(addon.disabled_count)} 个模组</summary><ul>${addon.disabled.map((m) => `<li><b>${esc(m.title || m.vpk_filename)}</b><code>${esc(m.vpk_filename)}</code><span>${esc(m.scheme)}</span></li>`).join("")}</ul><p>这是文件位置与游戏启用开关的差异。排查前建议确认你想让游戏实际加载哪些模组；“只保留通用底座”会移走主题模组，但不会替你额外打开被标 0 的通用模组。</p></details>`);
    }
    $("crashWarnings").innerHTML = warningParts.join("");

    const d = report.dumps;
    const latest = d.latest;
    if (latest) {
      const linkClass = latest.config_link === "current_config" ? "ok" : "warn";
      const third = latest.third_party.length
        ? `<div class="crash-third"><span>转储加载的第三方组件</span>${latest.third_party.map((x) => `<span class="crash-chip third">${esc(x)}</span>`).join("")}</div>` : "";
      const source = latest.source === "steam" ? "Steam 崩溃转储" : (latest.source === "game" ? "游戏目录转储" : "");
      const exception = latest.exception_code
        ? `<p class="crash-dump-meta">异常代码 ${esc(latest.exception_code)}${latest.exception_module ? ` · 模块 ${esc(latest.exception_module)}` : (latest.exception_address ? ` · 地址 ${esc(latest.exception_address)}` : "")}</p>` : "";
      const oom = latest.oom_allocation
        ? `<p class="crash-dump-meta">进程内存分配失败：attempted allocation size ${esc(latest.oom_allocation)} 字节${latest.heapsize_kb ? ` · 启动项含 -heapsize ${esc(latest.heapsize_kb)}` : ""}</p>` : "";
      $("crashDump").innerHTML = `
        <div class="crash-dump-card">
          <div class="crash-dump-head"><div><small>最新崩溃转储</small><strong>${esc(latest.time)}</strong></div><span class="crash-chip">${esc(latest.kind === "assert" ? "引擎断言 Assert" : latest.kind === "crash" ? "崩溃 Crash" : latest.kind)}</span></div>
          <div class="crash-dump-meta">${esc(formatData(latest.size))} · ${esc(source)} · ${latest.readable ? `可读取模块列表 ${esc(latest.modules_count)} 个` : "结构无法解析"} · 共 ${esc(d.count)} 个非空转储${d.failed_count ? `，另有 ${esc(d.failed_count)} 个失败/空文件已忽略` : ""}</div>
          ${exception}${oom}
          <p class="crash-link ${linkClass}">${esc(latest.config_link_text)}</p>
          <p class="crash-dump-note">${esc(latest.note)}</p>
          ${third}
        </div>`;
    } else {
      $("crashDump").innerHTML = `<div class="crash-empty">没有发现可用的非空崩溃转储${d.failed_count ? `（${esc(d.failed_count)} 个失败/空文件已忽略）` : ""}。可以粘贴报错文本，或直接做关闭模组的复测。</div>`;
    }

    const ev = report.evidence;
    const grade = crashGrade(report);
    renderCrashAutoScan(report.auto_scan || null, report.game_root || "");
    let suspectsHtml = "";
    if (ev.suspects.length) {
      suspectsHtml = `<div class="crash-suspect-list">${ev.suspects.map((s) => {
        const direct = s.confidence === "strong";
        const material = s.confidence === "material";
        const strongLook = direct || material;
        const score = Math.max(0, Math.min(100, Number(s.score) || 0));
        return `<article class="crash-suspect ${strongLook ? "is-strong" : "is-heuristic"}">
          <div class="crash-suspect-top"><span class="crash-chip ${strongLook ? "strong" : ""}">${direct ? "直接点名" : material ? "材质路径命中" : "资源类型嫌疑"}</span><span class="crash-chip scheme">${esc(s.scheme || "")}方案</span><span class="crash-suspect-id">${esc(s.id)}</span></div>
          <h5>${esc(s.title || s.vpk_filename)}</h5>
          <code>${esc(s.vpk_filename)}</code>
          <div class="crash-reasons">${s.reasons.map((r) => `<span>${esc(r)}</span>`).join("")}</div>
          ${strongLook ? "" : `<div class="crash-relevance"><span>同类资源关联度，不是故障概率</span><progress max="100" value="${score}"></progress></div>`}
        </article>`;
      }).join("")}</div>
      <p class="crash-suspect-note">${ev.quality === "strong" ? "报错文本包含了模组的编号、文件名或完整标题。请核对原始报错后，按下方方案停用复测。" : (ev.quality === "path" ? "这些活跃模组提供了日志报错路径对应的 VMT 文件，属于精确路径命中，但仍不是崩溃根因的最终证明。请优先停用这些模组复测；若同时存在显存或内存错误，也要按警告处理非模组因素。" : "这些模组只是包含与报错类型相符的资源，并没有被日志直接点名。排序不代表概率，尤其不要根据“关联度”单独认定某个模组有问题。")}</p>`;
    } else {
      suspectsHtml = `<div class="crash-no-suspect"><strong>没有点名任何模组</strong><span>${ev.quality === "heuristic" ? "报错类型有线索，但活跃模组中没有足够的同类资源可列。" : "请粘贴具体报错/堆栈，或直接做下方基线测试。未把猜测包装成结论。"}</span></div>`;
    }
    $("crashEvidence").innerHTML = `
      <div class="crash-evidence ${grade.cls}">
        <div class="crash-evidence-head"><div><span class="crash-quality ${grade.cls}">${esc(grade.tag)}</span><small>${esc(grade.sub)}</small></div><span class="crash-evidence-label">${esc(ev.label)}</span></div>
        ${report.auto_scan && report.auto_scan.used ? `<div class="crash-evidence-source">自动采用的本机日志：${esc((report.auto_scan.items.find((x) => x.selected) || {}).name || "本机日志")}</div>` : (report.text_source === "manual" ? `<div class="crash-evidence-source is-manual">本次优先使用你粘贴/导入的日志文本</div>` : "")}
        <p class="crash-summary">${esc(ev.summary)}</p>
        ${ev.matched ? `<div class="crash-match"><span>命中的报错片段</span><code>${esc(ev.matched)}</code></div>` : ""}
        <p class="crash-explanation">${esc(ev.explanation)}</p>
        ${suspectsHtml}
      </div>`;

    $("crashRecommendations").innerHTML = report.recommendations.map((plan) => {
      const first = plan.id === report.recommended_id && plan.action !== "none";
      const targetLabel = plan.target_label || "本次命中嫌疑";
      const targets = plan.targets && plan.targets.length ? `<div class="crash-plan-targets">${esc(targetLabel)}：${plan.targets.map((m) => `<span>${esc(m.title || m.vpk_filename)}</span>`).join("")}</div>` : "";
      const remain = plan.remaining_risk && plan.remaining_risk.length ? `<div class="crash-plan-remain">注意：仍有 ${esc(plan.remaining_risk.length)} 个嫌疑在通用底座中，这一步不会关闭它们。</div>` : "";
      const removeCount = Array.isArray(plan.removes) ? plan.removes.length : 0;
      const cta = plan.action === "activate"
        ? `只保留通用底座 · 关闭主题 ${removeCount} 个模组 →`
        : plan.action === "disable_selected"
          ? `仅关闭这 ${removeCount} 个报错模组 →`
          : `全部停用当前 ${removeCount} 个模组 →`;
      if (plan.action === "none") return `<div class="crash-plan is-muted"><strong>${esc(plan.title)}</strong><p>${esc(plan.description)}</p></div>`;
      return `<button type="button" class="crash-plan ${first ? "is-recommended" : ""} ${plan.tone === "baseline" ? "is-baseline" : ""}" data-crash-plan="${esc(plan.id)}">
        <div class="crash-plan-head"><strong>${esc(plan.title)}</strong><span class="crash-plan-tag">${first ? "建议先试" : plan.tone === "baseline" ? "基线测试" : "可逆测试"}</span></div>
        <p>${esc(plan.description)}</p>${targets}${remain}
        <span class="crash-plan-cta">${esc(cta)}</span>
      </button>`;
    }).join("");
    $("crashReport").hidden = false;
  }

  function updateCrashCharCount() {
    const count = $("crashText").value.length;
    $("crashCharCount").textContent = count ? `已输入 ${count.toLocaleString()} 字符` : "";
  }

  async function analyzeCrash(showMessage = false, force = false) {
    if (crashBusy) return;
    crashBusy = true;
    $("crashAnalyzeBtn").disabled = true;
    $("crashLoading").hidden = false;
    $("crashReport").hidden = true;
    try {
      const data = await api("/api/diagnostics/analyze", "POST", { text: $("crashText").value, force: Boolean(force) });
      crashAutoLogs = (data.report.auto_scan && data.report.auto_scan.items) || [];
      renderCrashReport(data.report);
      if (showMessage) showToast("排查已更新", "已重新读取转储、当前配置和报错文本。");
    } catch (error) {
      showToast("排查失败", error.message || "无法读取诊断信息。", "error");
      if (crashReport) $("crashReport").hidden = false;
    } finally {
      crashBusy = false;
      $("crashAnalyzeBtn").disabled = false;
      $("crashLoading").hidden = true;
    }
  }

  async function openCrashDialog() {
    if (shutDown || busy) return;
    switchView("crash");
    updateCrashCharCount();
    if (!crashReport) await analyzeCrash(false);
    if (activeView === "crash") $("crashText").focus();
  }

  async function runCrashPlan(planId) {
    if (busy || shutDown || !crashReport || !currentState) return;
    const plan = crashReport.recommendations.find((item) => item.id === planId);
    if (!plan || plan.action === "none") return;
    if (currentState.game_running) { showToast("游戏正在运行", "请先完全退出游戏，再执行关闭模组的测试。", "error"); return; }
    if (currentState.blocking) { showToast("请先处理异常文件", "当前目录有异常，管理器不会带着异常继续切换。", "error"); return; }
    const isActivate = plan.action === "activate";
    const isTargeted = plan.action === "disable_selected";
    const targetText = isActivate ? "仅通用底座" : isTargeted ? "仅指定报错模组" : "方案库原文件夹";
    const targetIds = Array.isArray(plan.payload && plan.payload.ids) ? plan.payload.ids : [];
    const ok = await askConfirm({
      title: `${plan.title}？`,
      text: `${plan.description} 这是可逆关闭，不会删除或修改模组内容。请确认游戏已经完全退出。`,
      routeHtml: routeHtml(crashReport.config.label, targetText),
      confirmText: isActivate ? "关闭主题并保留通用" : isTargeted ? `仅关闭 ${targetIds.length} 个报错模组` : "全部停用",
    });
    if (!ok) return;
    const endpoint = isActivate ? "/api/activate" : isTargeted ? "/api/diagnostics/disable-targets" : "/api/disable";
    await runAction(endpoint, plan.payload || {});
    await analyzeCrash(false);
    switchView("crash");
  }

  let modRows = [];

  function renderModManager(state) {
    if (!state || !$("modManagerList")) return;
    modRows = [];
    state.schemes.forEach((scheme, schemeIndex) => {
      scheme.mods.forEach((mod, modIndex) => {
        modRows.push({
          ...mod, schemeKey: scheme.key, schemeFolder: scheme.folder, schemeIndex, modIndex,
          schemeColor: CARD_STYLE[scheme.key]?.glyph || scheme.key,
        });
      });
    });
    $("modHeaderCount").textContent = state.total_mod_count;
    const downloadCount = modRows.filter((mod) => mod.downloaded).length;
    const downloadOption = [...$("modStatusFilter").options].find((option) => option.value === "downloaded");
    if (downloadOption) downloadOption.textContent = `管理器下载的（${downloadCount}）`;
    const physicalCount = modRows.filter((m) => m.active).length;
    const effectiveCount = state.effective_vpk_count ?? modRows.filter((m) => m.active && m.game_enabled !== false).length;
    const flaggedCount = Math.max(0, physicalCount - effectiveCount);
    const stats = conflictReport && conflictReport.stats;
    $("modStats").innerHTML = `
      <div class="mod-stat"><span>模组总数</span><strong>${esc(state.total_mod_count)}</strong><small>${esc(state.schemes.length)} 套方案已编入</small></div>
      <div class="mod-stat is-green"><span>游戏实际启用</span><strong>${esc(effectiveCount)}</strong><small>addonlist 标记为 1${flaggedCount ? ` · 另有 ${flaggedCount} 个标 0 未加载` : ""}</small></div>
      <div class="mod-stat"><span>已放入 addons</span><strong>${esc(physicalCount)}</strong><small>文件层面的启用数 · 待命 ${esc(modRows.length - physicalCount)} 个</small></div>
      <div class="mod-stat is-gold"><span>已知冲突关系</span><strong>${stats ? esc(stats.edges) : "…"}</strong><small>${stats ? `${esc(stats.conflicting_mods)} 个冲突模组 · ${esc(stats.universal_mods)} 个无冲突` : "正在读取冲突图…"}</small></div>`;
    const schemeFilter = $("modSchemeFilter");
    const signature = state.schemes.map((s) => `${s.key}:${s.mod_count}`).join("|");
    if (schemeFilter.dataset.signature !== signature) {
      const previous = schemeFilter.value;
      schemeFilter.innerHTML = `<option value="all">全部方案</option>` + state.schemes.map((s) =>
        `<option value="${esc(s.key)}">${esc(s.folder)}（${esc(s.mod_count)}）</option>`).join("");
      schemeFilter.value = [...schemeFilter.options].some((option) => option.value === previous) ? previous : "all";
      schemeFilter.dataset.signature = signature;
    }
    applyModFilters();
  }

  function applyModFilters() {
    if (!currentState || !$("modManagerList")) return;
    const q = $("modSearch").value.trim().toLowerCase();
    const scheme = $("modSchemeFilter").value;
    const status = $("modStatusFilter").value;
    const sort = $("modSort").value;
    const rowById = new Map(modRows.map((m) => [m.id, m]));
    // Any two mods that are both actually loaded by the game and conflict are
    // always highlighted, even if they were enabled outside this manager.
    const hotIds = new Set();
    if (conflictReport && conflictReport.mods) {
      for (const mod of modRows) {
        if (!(mod.active && mod.game_enabled)) continue;
        for (const c of conflictReport.mods[mod.id]?.conflicts || []) {
          const other = rowById.get(c.id);
          if (other && other.active && other.game_enabled) { hotIds.add(mod.id); hotIds.add(c.id); }
        }
      }
    }
    if (conflictFocus) {
      const sourceRow = rowById.get(conflictFocus.sourceId);
      const blockersStillLoaded = conflictFocus.ids.filter((id) => rowById.get(id)?.active && rowById.get(id)?.game_enabled);
      if (!sourceRow || (sourceRow.active && sourceRow.game_enabled) || !blockersStillLoaded.length) conflictFocus = null;
    }
    let rows = modRows.filter((mod) => {
      const hit = !q || `${mod.id} ${mod.title} ${mod.vpk_filename}`.toLowerCase().includes(q);
      const schemeHit = scheme === "all" || mod.schemeKey === scheme;
      const isEnabled = Boolean(mod.active && mod.game_enabled);
      const isFlagged = Boolean(mod.active && !mod.game_enabled);
      const statusHit = status === "all" || (status === "downloaded" ? Boolean(mod.downloaded)
        : status === "active" ? isEnabled : status === "flagged" ? isFlagged : !mod.active);
      return hit && schemeHit && statusHit;
    });
    rows = rows.slice().sort((a, b) => {
      if (sort === "title") return a.title.localeCompare(b.title, "zh-Hans-CN", { numeric: true, sensitivity: "base" });
      if (sort === "id") return String(a.id).localeCompare(String(b.id), "en", { numeric: true });
      return a.schemeIndex - b.schemeIndex || a.modIndex - b.modIndex;
    });
    const activeShown = modRows.filter((m) => m.active && m.game_enabled).length;
    const locked = Boolean(modBusyId) || busy || shutDown || currentState.game_running || currentState.blocking;
    $("modResultCount").textContent = `显示 ${rows.length} / ${modRows.length} 个模组 · 游戏实际启用 ${activeShown} 个 · 可单独开关`;
    $("modEmpty").hidden = rows.length !== 0;
    renderModConflictBanner();
    $("modManagerList").innerHTML = rows.map((mod) => {
      const enabled = Boolean(mod.active && mod.game_enabled);
      const flagged = Boolean(mod.active && !mod.game_enabled);
      const meta = conflictReport && conflictReport.mods && conflictReport.mods[mod.id];
      const conflicts = meta ? meta.conflicts : [];
      const liveConflicts = conflicts.filter((c) => rowById.get(c.id)?.game_enabled);
      const isFocusSource = Boolean(conflictFocus && conflictFocus.sourceId === mod.id);
      const isFocusBlocker = Boolean(enabled && conflictFocus && conflictFocus.ids.includes(mod.id));
      const isLivePair = Boolean(enabled && hotIds.has(mod.id));
      const isMarked = isFocusSource || isFocusBlocker || isLivePair;
      const statusText = enabled ? "已启用" : flagged ? "已放入 · 游戏标记禁用" : "待命 · 方案库";
      const stateClass = enabled ? "is-active" : flagged ? "is-flagged" : "";
      const itemClass = enabled ? " is-active" : flagged ? " is-flagged" : "";
      const conflictClass = isFocusSource ? " is-conflict-source" : isMarked ? " is-conflict-live" : "";
      let conflictBadgeText = `冲突 ${esc(meta ? meta.conflict_count : 0)} · 查看`;
      if (isFocusSource) conflictBadgeText = `待处理冲突 ${liveConflicts.length} · 已定位`;
      else if (isFocusBlocker) conflictBadgeText = `正在冲突 · 查看`;
      else if (isLivePair) conflictBadgeText = `冲突中 ${liveConflicts.length} · 查看`;
      const conflictBlock = !meta ? `<div class="mm-conflict-panel"><span class="mm-conflict-loading">正在读取冲突信息…</span></div>` : (meta.conflict_count ? `
        <div class="mm-conflict-panel" id="mm-conflicts-${esc(mod.id)}" hidden>
          <div class="mm-conflict-heading"><strong>与 ${esc(meta.conflict_count)} 个模组存在静态冲突</strong><span>来自同槽位或改写相同内部文件；冲突项不能同时加载</span></div>
          ${liveConflicts.length ? `<p class="mm-live-warning">其中 ${liveConflicts.length} 个当前已在游戏启用。直接开启会被阻止，可选择“关闭冲突项后启用”。</p>` : ""}
          <ul class="mm-conflict-list">${conflicts.map((c) => {
            const neighbor = rowById.get(c.id);
            const neighborState = neighbor && neighbor.active && neighbor.game_enabled ? "当前已启用" : neighbor && neighbor.active ? "已放入但游戏禁用" : "当前待命";
            const neighborLive = Boolean(neighbor && neighbor.active && neighbor.game_enabled);
            const neighborFocused = Boolean(conflictFocus && conflictFocus.ids.includes(c.id));
            return `<li class="${neighborLive ? "is-live" : ""}${neighborFocused ? " is-located-conflict" : ""}">
              <div class="mm-conf-neighbor"><b>${esc(c.title)}</b><span>${esc(neighborState)}</span><button type="button" class="mm-conflict-locate" data-mm-locate="${esc(c.id)}" title="滚动定位到这个模组">定位 →</button></div>
              <div class="mm-conf-meta"><code>#${esc(c.id)}</code><span>${esc(c.folder || c.scheme)}</span></div>
              <div class="mm-conf-reasons">${c.reasons.map((r) => `<span>${esc(r)}</span>`).join("")}</div>
              ${c.paths && c.paths.length ? `<details class="mm-conf-paths"><summary>查看冲突的内部资源路径（${esc(c.paths.length)}）</summary><code>${c.paths.map(esc).join("<br>")}</code></details>` : ""}
            </li>`;
          }).join("")}</ul>
        </div>` : "");
      const toggleTitle = locked ? (currentState.game_running ? "请先完全退出游戏" : currentState.blocking ? "请先处理异常文件" : "正在处理，请稍候") : enabled ? "停用这个模组（移回方案库并把游戏启用标记设为0）" : "启用这个模组（必要时移动到 addons 并把游戏启用标记设为1）";
      return `
      <article class="mm-item${itemClass}${conflictClass}" data-mod-id="${esc(mod.id)}" data-scheme="${esc(mod.schemeKey)}">
        <span class="mm-status-light" aria-hidden="true"></span>
        <div class="mm-thumb${mod.jpg_filename ? "" : " is-placeholder"}">
          <img src="/api/mod/thumb?id=${encodeURIComponent(mod.id)}" alt="" loading="lazy">
        </div>
        <div class="mm-item-main">
          <div class="mm-title-line"><h3>${esc(mod.title || mod.vpk_filename)}</h3><span class="mm-state ${stateClass}">${statusText}</span>
            ${meta && meta.conflict_count ? `<button type="button" class="mm-conflict-pill${isMarked ? " is-danger" : ""}" data-mm-conflict="${esc(mod.id)}" aria-expanded="false" aria-controls="mm-conflicts-${esc(mod.id)}">${conflictBadgeText}</button>` : `<span class="mm-conflict-pill is-clear">无冲突</span>`}
          </div>
          <div class="mm-meta"><code>#${esc(mod.id)}</code><span>${esc(mod.vpk_filename)}</span>${mod.downloaded ? '<span class="mm-origin" title="通过本管理器的下载器下载并导入">管理器下载</span>' : ""}</div>
        </div>
        <div class="mm-item-side">
          <button type="button" class="mm-info" data-mod-details="${esc(mod.id)}" title="查看缩略图、简介、模组功能与冲突详情">查看详情</button>
          <button type="button" class="mm-switch${enabled ? " is-on" : ""}" role="switch" aria-checked="${enabled}" aria-label="${enabled ? "停用" : "启用"}模组 ${esc(mod.title)}" data-mod-toggle="${esc(mod.id)}" title="${esc(toggleTitle)}" ${locked ? "disabled" : ""}><span></span></button>
          <span class="mm-scheme" data-scheme="${esc(mod.schemeKey)}">${esc(mod.schemeFolder || mod.schemeKey)}</span>
          <button type="button" class="mm-jump" data-mm-goto="${esc(mod.schemeKey)}">定位方案 →</button>
          <button type="button" class="mm-delete" data-mod-delete="${esc(mod.id)}" title="永久删除这个模组，删除前需要完整性校验和文字确认" ${locked ? "disabled" : ""}>删除模组</button>
        </div>
        ${conflictBlock}
      </article>`;
    }).join("");
    $("modManagerList").querySelectorAll(".mm-thumb img").forEach((img) => {
      img.addEventListener("error", () => {
        const box = img.closest(".mm-thumb");
        img.remove();
        if (box) { box.classList.add("is-placeholder"); box.insertAdjacentHTML("afterbegin", `<span class="mm-thumb-ph">L4D2<small>MOD</small></span>`); }
      }, { once: true });
    });
  }

  function renderModDetail(data) {
    const sizeText = (bytes) => { const n = Number(bytes) || 0; return n >= 1073741824 ? `${(n / 1073741824).toFixed(2)} GB` : n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : n >= 1024 ? `${(n / 1024).toFixed(1)} KB` : `${n} B`; };
    const info = data.addoninfo || {};
    const stateText = data.active ? (data.game_enabled ? "已启用 · 已放入 addons，addonlist=1" : "已放入 addons · addonlist 标记停用") : "待命 · 在方案库中";
    const desc = String(info.description || "").trim();
    const metaRows = [];
    if (info.author) metaRows.push(`<div><span>作者</span><strong>${esc(info.author)}</strong></div>`);
    if (info.version) metaRows.push(`<div><span>版本</span><strong>${esc(info.version)}</strong></div>`);
    if (info.title && info.title !== data.title) metaRows.push(`<div><span>addoninfo 标题</span><strong>${esc(info.title)}</strong></div>`);
    if (info.steam_app_id) metaRows.push(`<div><span>addoninfo AppID</span><strong>${esc(info.steam_app_id)}</strong></div>`);
    const resources = Array.isArray(data.resources) ? data.resources : [];
    const slots = Array.isArray(data.slots) ? data.slots : [];
    const conflicts = data.conflicts || { count: 0, items: [] };
    const workshopTags = data.workshop && Array.isArray(data.workshop.tags) ? data.workshop.tags : [];
    const vpk = (data.files || []).find((f) => f.kind === "vpk");
    const cover = data.thumbnail_available
      ? `<img src="/api/mod/thumb?id=${encodeURIComponent(data.id)}" alt="${esc(data.title)} 的模组缩略图">`
      : `<span class="mm-thumb-ph">L4D2<small>NO THUMBNAIL</small></span>`;
    $("modDetailBody").innerHTML = `
      <div class="mod-detail-hero">
        <div class="mod-detail-cover" id="modDetailCover">${cover}</div>
        <div class="mod-detail-intro">
          <div class="mod-detail-chips"><span class="mod-detail-chip is-scheme">${esc(data.scheme)} · ${esc(data.folder)}</span><span class="mod-detail-chip ${data.active ? "is-active" : ""}">${esc(stateText)}</span></div>
          <h3>${esc(data.title)}</h3>
          <p class="mod-detail-id">#${esc(data.id)} · <code>${esc(data.vpk_filename || "")}</code>${vpk ? ` · ${esc(sizeText(vpk.size))}` : ""}</p>
          ${desc ? `<p class="mod-detail-description">${esc(desc)}</p>` : `<p class="mod-detail-description is-missing">${data.inspection_error ? `无法读取 VPK 内说明：${esc(data.inspection_error)}` : info.found ? "这个模组的 addoninfo 没有填写简介。可查看下方资源类型了解它包含的内容。" : "这个 VPK 没有包含可读的 addoninfo 简介。管理器不会猜测，下面只展示由内部资源路径统计出的类型。"}</p>`}
          ${info.tagline ? `<p class="mod-detail-tagline">${esc(info.tagline)}</p>` : ""}
          ${workshopTags.length ? `<div class="mod-detail-tags">${workshopTags.map((t) => `<span>${esc(typeof t === "string" ? t : t.tag)}</span>`).join("")}</div>` : ""}
        </div>
      </div>
      <div class="mod-detail-columns">
        <section class="mod-detail-box"><h4>模组信息</h4>
          <div class="mod-detail-meta-list">${metaRows.length ? metaRows.join("") : `<p>${info.found ? "addoninfo 没有填写作者或版本。" : "没有可读的作者/版本元数据。"}</p>`}</div>
          <div class="mod-detail-facts"><div><span>内部文件</span><strong>${esc(data.entry_count ?? 0)} 个</strong></div><div><span>当前路径</span><strong>${data.active ? "游戏 addons" : "方案库"}</strong></div></div>
        </section>
        <section class="mod-detail-box"><h4>功能 / 内容组成</h4>
          ${resources.length ? `<div class="mod-resource-grid">${resources.map((r) => `<div class="mod-resource"><span>${esc(r.label)}</span><strong>${esc(r.count)}</strong></div>`).join("")}</div>` : `<p>没有可统计的资源清单。</p>`}
          <div class="mod-detail-slots"><span>识别到的替换槽位</span>${slots.length ? slots.map((s) => `<b>${esc(s.label)}</b>`).join("") : `<small>未识别到明确的角色或武器槽位；可能是脚本、音效、材质、地图或其他综合模组。</small>`}</div>
          <p class="mod-detail-caveat">功能是根据 addoninfo 简介和 VPK 内部资源类型推断的可见信息；没有说明的玩法逻辑不会被编造。</p>
        </section>
      </div>
      <section class="mod-detail-box mod-detail-conflicts"><h4>文件与冲突</h4>
        <div class="mod-detail-file"><span>VPK</span><code>${esc(data.vpk_filename || "")}</code><small>${vpk ? `${esc(sizeText(vpk.size))} · SHA-256 ${esc(String(vpk.sha256 || "").slice(0, 20))}…` : "找不到 VPK 文件"}</small></div>
        ${conflicts.count ? `<div class="mod-detail-conflict-count">与 ${esc(conflicts.count)} 个模组存在静态冲突</div><ul class="mod-detail-conflict-list">${conflicts.items.slice(0, 8).map((c) => `<li><b>${esc(c.title)}</b><span>${esc(c.scheme)} · ${esc((c.reasons || []).join("；"))}</span></li>`).join("")}</ul>` : `<p class="mod-detail-noflict">✓ 当前未检测到这个模组与其他模组的静态资源冲突。</p>`}
        ${data.workshop && data.workshop.steam_url ? `<a class="btn btn-ghost btn-small mod-detail-steam" href="${esc(data.workshop.steam_url)}" target="_blank" rel="noopener noreferrer">在 Steam 工坊查看此模组 ↗</a>` : ""}
      </section>`;
    const coverImg = $("modDetailCover").querySelector("img");
    if (coverImg) coverImg.addEventListener("error", () => { $("modDetailCover").classList.add("is-placeholder"); $("modDetailCover").innerHTML = `<span class="mm-thumb-ph">L4D2<small>NO THUMBNAIL</small></span>`; }, { once: true });
  }

  async function openModDetail(id) {
    if (!currentState || shutDown) return;
    const request = ++modDetailRequest;
    $("modDetailBody").innerHTML = `<div class="mod-detail-loading"><span class="ws-spinner"></span><span>正在读取 addoninfo、资源清单和缩略图…</span></div>`;
    modDetailDialog.showModal();
    try {
      const data = await api("/api/mod/details", "POST", { id });
      if (request !== modDetailRequest) return;
      renderModDetail(data);
    } catch (error) {
      if (request !== modDetailRequest) return;
      $("modDetailBody").innerHTML = `<div class="mod-detail-loading is-error">读取模组详情失败：${esc(error.message || "未知错误")}</div>`;
    }
  }

  function updateDeleteConfirmState() {
    const ok = Boolean(deleteModPreview && !deleteModBusy && $("deleteModConfirmInput").value.trim() === "删除");
    $("deleteModConfirmBtn").disabled = !ok;
    $("deleteModConfirmBtn").textContent = deleteModBusy ? "正在删除…" : "永久删除";
    $("deleteModConfirmInput").disabled = deleteModBusy;
    $("deleteModCancel").disabled = deleteModBusy;
    $("deleteModClose").disabled = deleteModBusy;
  }

  function renderDeleteModPreview() {
    const box = $("deleteModBody");
    const p = deleteModPreview;
    if (!p) return;
    const sizeText = (bytes) => bytes >= 1073741824 ? `${(bytes / 1073741824).toFixed(2)} GB` : bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : bytes >= 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${bytes} B`;
    const location = p.active ? (p.game_enabled ? "当前已启用 · 文件在 addons，addonlist=1" : "已放入 addons · addonlist 标记为停用") : "当前待命 · 文件在方案库";
    box.innerHTML = `
      <div class="delete-warning"><strong>${p.active ? "这是已启用的模组，删除会改变当前启用集合。" : "这是方案库中的待命模组。"}</strong><span>删除是永久的：会从磁盘移除 VPK 及其缩略图，并从方案目录和游戏 addonlist 中移除这个模组。不会删除其他模组；此操作不进入回收站，管理器内无法撤销。</span></div>
      <div class="delete-target"><strong>${esc(p.title)}</strong><div><span>工坊/目录编号 #${esc(p.id)}</span><span>${esc(p.scheme)} · ${esc(p.folder)}</span><span>${esc(location)}</span></div></div>
      <div class="delete-verified-badge">✓ 已通过 SHA-256 完整性校验 · ${esc(p.files.length)} 个文件 · 共 ${esc(sizeText(Number(p.total_bytes)))} · 指纹 ${esc((p.fingerprint_short || "").slice(0, 12))}…</div>
      <ul class="delete-file-list">${p.files.map((f) => `<li><span>${esc(f.kind)}</span><div><code>${esc(f.filename)}</code><small>${esc(sizeText(Number(f.size)))} · ${esc((f.sha256 || "").slice(0, 16))}…<br>${esc(f.path)}</small></div></li>`).join("")}</ul>`;
  }

  async function openDeleteModDialog(id) {
    if (!currentState || shutDown || busy || modBusyId || deleteModBusy) return;
    if (currentState.game_running) { showToast("游戏正在运行", "请先完全退出游戏，再删除模组。", "error"); return; }
    deleteModPreview = null;
    $("deleteModConfirmInput").value = "";
    $("deleteModError").hidden = true;
    $("deleteModBody").innerHTML = `<div class="delete-loading">正在重新读取文件、计算 SHA-256 并校验删除目标…</div>`;
    updateDeleteConfirmState();
    deleteModDialog.showModal();
    try {
      const data = await api("/api/mod/delete/preview", "POST", { id });
      if (!deleteModDialog.open) return;
      deleteModPreview = { ...data.preview, ticket: data.ticket };
      renderDeleteModPreview();
      $("deleteModConfirmInput").focus();
    } catch (error) {
      if (deleteModDialog.open) deleteModDialog.close();
      showToast("无法进入删除验证", error.message || "文件完整性校验失败。", "error");
    } finally {
      updateDeleteConfirmState();
    }
  }

  async function confirmDeleteMod() {
    const p = deleteModPreview;
    if (!p || deleteModBusy || $("deleteModConfirmInput").value.trim() !== "删除") return;
    deleteModBusy = true;
    $("deleteModError").hidden = true;
    updateDeleteConfirmState();
    try {
      const data = await api("/api/mod/delete/commit", "POST", { id: p.id, ticket: p.ticket, confirmation: "删除" });
      deleteModDialog.close();
      deleteModPreview = null;
      if (data.state) { renderState(data.state, true); lastStateSignature = JSON.stringify(data.state); }
      conflictFocus = null;
      await loadConflicts(true);
      if (currentState) renderModManager(currentState);
      showToast("模组已永久删除", data.message || `已删除「${p.title}」。`);
    } catch (error) {
      // A consumed/expired ticket or changed files require a new preview.
      deleteModPreview = null;
      $("deleteModError").textContent = `没有删除：${error.message || "验证或写入失败。"} 请关闭后重新开始删除验证。`;
      $("deleteModError").hidden = false;
      showToast("没有删除", error.message || "删除验证失败。", "error");
    } finally {
      deleteModBusy = false;
      updateDeleteConfirmState();
    }
  }

  function jumpToScheme(key) {
    const scheme = currentState ? currentState.schemes.find((s) => s.key === key) : null;
    switchView("schemes");
    searchInput.value = "";
    applySearch();
    if (!scheme) return;
    window.setTimeout(() => {
      const card = Array.from(grid.querySelectorAll(".scheme-card")).find((el) => el.dataset.key === scheme.key);
      if (!card) return;
      const details = card.querySelector(".mod-details");
      if (details) details.open = true;
      card.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 40);
  }

  async function loadConflicts(force = false) {
    if (conflictPromise && !force) return conflictPromise;
    conflictPromise = (async () => {
      try {
        conflictReport = await api("/api/conflicts");
        if (currentState) renderModManager(currentState);
        return conflictReport;
      } catch (error) {
        if (activeView === "mods") showToast("冲突关系读取失败", error.message || "请稍后刷新重试。", "error");
        return null;
      } finally {
        conflictPromise = null;
      }
    })();
    return conflictPromise;
  }

  function renderModConflictBanner() {
    const box = $("modConflictBanner");
    if (!box) return;
    if (!conflictFocus || !currentState) { box.hidden = true; box.innerHTML = ""; return; }
    const rowById = new Map(modRows.map((m) => [m.id, m]));
    const source = rowById.get(conflictFocus.sourceId);
    const blockers = conflictFocus.ids.map((id) => rowById.get(id)).filter((m) => m && m.active && m.game_enabled);
    if (!source || !blockers.length) { box.hidden = true; return; }
    const locked = Boolean(modBusyId) || busy || shutDown || currentState.game_running || currentState.blocking;
    box.hidden = false;
    box.innerHTML = `
      <div class="mm-conflict-banner-icon" aria-hidden="true">!</div>
      <div class="mm-conflict-banner-copy">
        <strong>已定位到 ${esc(blockers.length)} 个正在冲突的已启用模组</strong>
        <p>启用「${esc(source.title)}」会与 ${blockers.map((m) => `<b>${esc(m.title)}</b>`).join("、")} 冲突。已用<b class="mm-red-text">红色加粗</b>标出并滚动定位。也可以<b>强行同时启用</b>并保留冲突项，但可能闪退或互相覆盖。</p>
      </div>
      <div class="mm-conflict-banner-actions">
        <button type="button" class="btn btn-danger" data-conflict-action="replace" ${locked ? "disabled" : ""}>关闭冲突项并启用</button>
        <button type="button" class="btn btn-force" data-conflict-action="force" ${locked ? "disabled" : ""} title="不关闭任何冲突项，把两个冲突模组同时加载；可能导致闪退或效果被覆盖">强行同时启用</button>
        <button type="button" class="btn btn-ghost" data-conflict-action="cancel" ${locked ? "disabled" : ""}>取消</button>
      </div>`;
  }

  function locateModRow(id, pulse = true) {
    const row = document.querySelector(`.mm-item[data-mod-id="${CSS.escape(String(id))}"]`);
    if (!row) return false;
    row.scrollIntoView({ behavior: "smooth", block: "center" });
    if (pulse) {
      row.classList.remove("is-located");
      void row.offsetWidth;
      row.classList.add("is-located");
      window.setTimeout(() => row.classList.remove("is-located"), 2200);
    }
    return true;
  }

  function focusConflictMods(sourceId, conflicts, sourceOverride = null) {
    if (!currentState || !conflictReport) return false;
    const rowById = new Map(modRows.map((m) => [m.id, m]));
    const source = rowById.get(sourceId) || sourceOverride;
    const blockers = conflicts.filter((c) => {
      const row = rowById.get(c.id);
      return Boolean(row && row.active && row.game_enabled);
    });
    if (!source || !blockers.length) return false;
    conflictFocus = {
      sourceId, ids: blockers.map((c) => c.id), conflicts: blockers,
      previousFilters: { search: $("modSearch").value, scheme: $("modSchemeFilter").value, status: $("modStatusFilter").value, sort: $("modSort").value },
    };
    $("modSearch").value = "";
    $("modSchemeFilter").value = "all";
    $("modStatusFilter").value = "all";
    $("modSort").value = "scheme";
    renderModManager(currentState);
    const firstId = conflictFocus.ids[0];
    window.setTimeout(() => { if (conflictFocus) locateModRow(firstId, true); }, 90);
    showToast("已定位冲突模组", `「${source.title}」与 ${blockers.length} 个已启用模组冲突，已在列表中红色加粗标出。`, "error");
    return true;
  }

  function clearConflictFocus(restoreFilters = true) {
    if (!conflictFocus) return;
    const previous = conflictFocus.previousFilters;
    conflictFocus = null;
    if (restoreFilters && previous) {
      $("modSearch").value = previous.search;
      $("modSchemeFilter").value = previous.scheme;
      $("modStatusFilter").value = previous.status;
      $("modSort").value = previous.sort;
    }
    if (currentState) renderModManager(currentState); else renderModConflictBanner();
  }

  function locateConflictMod(id) {
    if (!currentState) return;
    $("modSearch").value = "";
    $("modSchemeFilter").value = "all";
    $("modStatusFilter").value = "all";
    applyModFilters();
    window.setTimeout(() => locateModRow(id, true), 50);
  }

  async function resolveConflictFocus() {
    if (!conflictFocus || busy || modBusyId || shutDown || !currentState) return;
    const focus = conflictFocus;
    const rowById = new Map(modRows.map((m) => [m.id, m]));
    const source = rowById.get(focus.sourceId);
    const blockers = focus.ids.map((id) => rowById.get(id)).filter((m) => m && m.active && m.game_enabled);
    if (!source || !blockers.length) { clearConflictFocus(false); return; }
    const conflictRows = blockers.map((m) => {
      const detail = focus.conflicts.find((c) => c.id === m.id) || {};
      return `<div class="conflict-ask-row"><strong>${esc(m.title)} <code>#${esc(m.id)}</code></strong><small>${esc(m.schemeFolder || m.schemeKey)} · ${esc((detail.reasons || []).join("；"))}</small></div>`;
    }).join("");
    const ok = await askConfirm({
      title: `关闭冲突项并启用「${source.title}」？`,
      text: `将停用当前已启用且冲突的 ${blockers.length} 个模组（移回方案库，不删除），然后启用目标模组。其它待命的冲突项不会动。`,
      routeHtml: `<div class="conflict-ask-list">${conflictRows}</div>`,
      confirmText: "确认关闭并启用",
    });
    if (!ok) return;
    modBusyId = source.id;
    renderModManager(currentState);
    try {
      const data = await api("/api/mod/toggle", "POST", { id: source.id, enabled: true, replace_conflicts: true });
      modBusyId = null;
      conflictFocus = null;
      if (data.state) { renderState(data.state, true); lastStateSignature = JSON.stringify(data.state); }
      showToast("模组已启用", data.message || "冲突项已关闭，目标模组已启用。");
      if (currentState) renderModManager(currentState);
    } catch (error) {
      modBusyId = null;
      if (currentState) renderModManager(currentState);
      showToast("没有执行", error.message || "模组操作失败。", "error");
    }
  }

  async function forceEnableConflictFocus() {
    if (!conflictFocus || busy || modBusyId || shutDown || !currentState) return;
    const focus = conflictFocus;
    const rowById = new Map(modRows.map((m) => [m.id, m]));
    const source = rowById.get(focus.sourceId);
    const blockers = focus.ids.map((id) => rowById.get(id)).filter((m) => m && m.active && m.game_enabled);
    if (!source || !blockers.length) { clearConflictFocus(false); return; }
    const conflictRows = blockers.map((m) => {
      const detail = focus.conflicts.find((c) => c.id === m.id) || {};
      return `<div class="conflict-ask-row"><strong>${esc(m.title)} <code>#${esc(m.id)}</code></strong><small>${esc(m.schemeFolder || m.schemeKey)} · ${esc((detail.reasons || []).join("；"))}</small></div>`;
    }).join("");
    const ok = await askConfirm({
      title: `强行同时启用「${source.title}」？`,
      text: `不会关闭任何冲突项。目标「${source.title}」和以下 ${blockers.length} 个已启用冲突模组会同时留在 addons，并保持 addonlist=1。它们改写相同槽位或内部文件，同时加载可能导致游戏闪退、模型/贴图错乱、音效异常或其中一个不生效。管理器仍会用红色标出冲突，方便你之后随时关闭。请确认你愿意承担这个风险。`,
      routeHtml: `<div class="conflict-ask-list">${conflictRows}</div><div class="conflict-force-warning">⚠ 强行同时启用 · 保留冲突项 · 可能导致闪退或覆盖</div>`,
      confirmText: "仍要同时启用",
    });
    if (!ok) return;
    modBusyId = source.id;
    renderModManager(currentState);
    try {
      const data = await api("/api/mod/toggle", "POST", { id: source.id, enabled: true, force_conflicts: true });
      modBusyId = null;
      conflictFocus = null;
      if (data.state) { renderState(data.state, true); lastStateSignature = JSON.stringify(data.state); }
      showToast("已强行同时启用冲突模组", data.message || `「${source.title}」与冲突项均保留启用，请进游戏验证稳定性。`, "error");
      if (currentState) renderModManager(currentState);
    } catch (error) {
      modBusyId = null;
      if (currentState) renderModManager(currentState);
      showToast("没有执行", error.message || "模组操作失败。", "error");
    }
  }

  async function toggleMod(id) {
    if (busy || modBusyId || shutDown || !currentState) return;
    const mod = modRows.find((m) => m.id === id);
    if (!mod) return;
    if (currentState.game_running) { showToast("游戏正在运行", "请先完全退出游戏，再调整单个模组。", "error"); return; }
    if (currentState.blocking) { showToast("请先处理异常文件", "当前方案库或 addons 有异常，暂时不能启停单个模组。", "error"); return; }
    const desired = !(mod.active && mod.game_enabled);
    conflictFocus = null;
    modBusyId = id;
    renderModManager(currentState);
    try {
      let data;
      try {
        data = await api("/api/mod/toggle", "POST", { id, enabled: desired, replace_conflicts: false });
      } catch (error) {
        if (desired && error.code === "MOD_CONFLICT" && error.details && Array.isArray(error.details.conflicts)) {
          modBusyId = null;
          if (focusConflictMods(id, error.details.conflicts, error.details.mod)) return;
          throw error;
        } else {
          throw error;
        }
      }
      modBusyId = null;
      conflictFocus = null;
      if (data.state) {
        renderState(data.state, true);
        lastStateSignature = JSON.stringify(data.state);
      }
      showToast(desired ? "模组已启用" : "模组已停用", data.message || "操作完成。");
      if (currentState) renderModManager(currentState);
    } catch (error) {
      modBusyId = null;
      if (currentState) renderModManager(currentState);
      showToast("没有执行", error.message || "模组操作失败。", "error");
    } finally {
      if (modBusyId) {
        modBusyId = null;
        if (currentState) renderModManager(currentState);
      }
    }
  }

  function switchView(view) {
    if (!VIEW_IDS[view]) view = "schemes";
    const previous = activeView;
    activeView = view;
    Object.entries(VIEW_IDS).forEach(([key, id]) => { $(id).hidden = key !== view; });
    document.querySelectorAll("[data-nav]").forEach((button) => {
      const on = button.dataset.nav === view;
      button.classList.toggle("is-active", on);
      if (on) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
    });
    document.title = `${VIEW_TITLES[view]} · L4D2 模组管理器`;
    document.body.dataset.view = view;
    try { window.history.replaceState(null, "", window.location.pathname + (view === "schemes" ? "" : `#${view}`)); } catch (_) { /* hash is optional */ }
    const pendingDownloads = downloadJobs.filter(downloadActive).length;
    if (previous === "downloader" && view !== "downloader" && pendingDownloads) {
      showToast("下载在后台继续", `还有 ${pendingDownloads} 个任务正在下载或排队，可在左侧“下载器”查看进度。`);
    }
    if (view === "downloader") {
      if (!$("dlDir").value.trim() && currentState && currentState.inbox_path) $("dlDir").value = currentState.inbox_path;
      renderDownloader();
      if (!downloadJobs.some(downloadActive) && !downloadBusy) window.setTimeout(() => $("dlUrl").focus(), 30);
    } else if (view === "crash") {
      updateCrashCharCount();
      if (!crashReport && !crashBusy) analyzeCrash(false);
    } else if (view === "mods") {
      if (currentState) renderModManager(currentState);
    } else if (view === "downloadmods") {
      if (currentState) $("modInboxPath").textContent = currentState.inbox_path;
      if (!workshopData && !workshopLoading) loadWorkshop(false);
    }
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  async function startModDownload() {
    if (busy || shutDown || !currentState) return;
    const url = $("modDlUrl").value.trim();
    const filename = $("modDlFilename").value.trim();
    try {
      const parsed = new URL(url);
      if (!["http:", "https:"].includes(parsed.protocol)) throw new Error("protocol");
    } catch (_) {
      showToast("请输入模组直链", "地址需要以 http:// 或 https:// 开头，并直接指向 VPK 文件。", "error");
      $("modDlUrl").focus();
      return;
    }
    const job = await enqueueDownload({
      url,
      directory: currentState.inbox_path,
      filename,
      connections: 64,
      origin: "mod",
    });
    if (job) openDownloader();
  }

  function formatWorkshopCount(value) {
    const number = Number(value) || 0;
    if (number >= 100000000) return `${(number / 100000000).toFixed(1)} 亿`;
    if (number >= 10000) return `${(number / 10000).toFixed(1)} 万`;
    if (number >= 1000) return `${(number / 1000).toFixed(1)}k`;
    return String(number);
  }

  function formatWorkshopDate(epoch) {
    if (!epoch) return "";
    const date = new Date(Number(epoch) * 1000);
    if (Number.isNaN(date.getTime())) return "";
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
  }

  function workshopItems() {
    const base = workshopData && Array.isArray(workshopData.items) ? workshopData.items : [];
    const ids = new Set(base.map((item) => item.id));
    const merged = base.map((item) => {
      const extra = workshopExtras.get(item.id);
      return extra && ["pending", "local_only"].includes(item.metadata_status) ? extra : item;
    });
    for (const [id, item] of workshopExtras) if (!ids.has(id)) merged.push(item);
    return merged;
  }

  function workshopBatchScope(scope) {
    if (scope === "search") {
      return {
        items: workshopSearch && Array.isArray(workshopSearch.items) ? workshopSearch.items : [],
        picks: workshopSearchPicks,
        barId: "wsSearchBatch",
        gridId: "wsSearchResults",
      };
    }
    return {
      items: workshopData ? workshopItems() : [],
      picks: workshopLibraryPicks,
        barId: "wsLibraryBatch",
      gridId: "wsGrid",
    };
  }

  function workshopDownloadable(item) {
    return Boolean(item && item.downloadable && item.file_url);
  }

  function workshopPickMarkup(item, scope) {
    const picks = scope === "search" ? workshopSearchPicks : workshopLibraryPicks;
    const disabled = !workshopDownloadable(item);
    return `<label class="ws-pick" title="${disabled ? "暂不可下载，取得官方文件地址后才能批量下载" : "选择用于批量加入下载队列"}"><input type="checkbox" data-ws-pick="${esc(item.id)}" data-ws-pick-scope="${scope}" ${picks.has(item.id) && !disabled ? "checked" : ""} ${disabled ? "disabled" : ""} aria-label="选择 ${esc(item.title)} 用于批量下载"><span>选择</span></label>`;
  }

  function renderWorkshopBatchBar(scope) {
    const source = workshopBatchScope(scope);
    const bar = $(source.barId);
    if (!bar) return;
    if (scope === "library" && !workshopData) {
      bar.hidden = true;
      return;
    }
    const available = source.items.filter(workshopDownloadable);
    for (const id of [...source.picks.keys()]) {
      if (!available.some((item) => item.id === id)) source.picks.delete(id);
    }
    const selected = available.filter((item) => source.picks.has(item.id));
    bar.hidden = available.length === 0;
    bar.querySelectorAll("[data-ws-batch-count]").forEach((node) => { node.textContent = String(selected.length); });
    bar.querySelectorAll("[data-ws-batch-total]").forEach((node) => { node.textContent = String(available.length); });
    const all = bar.querySelector('[data-ws-batch-action="all"]');
    const clear = bar.querySelector('[data-ws-batch-action="clear"]');
    const download = bar.querySelector('[data-ws-batch-action="download"]');
    if (all) {
      all.disabled = available.length === 0 || workshopBatchBusy;
      all.textContent = available.length > 0 && selected.length === available.length ? "取消全选" : "全选本页";
    }
    if (clear) clear.disabled = selected.length === 0 || workshopBatchBusy;
    if (download) {
      download.disabled = selected.length === 0 || workshopBatchBusy;
      download.textContent = workshopBatchBusy ? "正在加入队列…" : (selected.length ? `加入下载队列 (${selected.length})` : "加入下载队列");
    }
  }

  function setAllWorkshopPicks(scope) {
    const source = workshopBatchScope(scope);
    const available = source.items.filter(workshopDownloadable);
    if (available.length && available.every((item) => source.picks.has(item.id))) {
      source.picks.clear();
    } else {
      source.picks.clear();
      for (const item of available) source.picks.set(item.id, item);
    }
    if (scope === "search") renderWorkshopSearch();
    else renderWorkshop();
  }

  function clearWorkshopPicks(scope) {
    workshopBatchScope(scope).picks.clear();
    if (scope === "search") renderWorkshopSearch();
    else renderWorkshop();
  }

  async function queueSelectedWorkshopItems(scope) {
    if (workshopBatchBusy || shutDown || !currentState) return;
    const source = workshopBatchScope(scope);
    const chosen = source.items.filter((item) => source.picks.has(item.id) && workshopDownloadable(item));
    if (!chosen.length) return;
    const localOwned = chosen.filter((item) => item.in_catalog || item.local_match === "id");
    if (localOwned.length) {
      const ok = await askConfirm({
        title: `批量下载中有 ${localOwned.length} 个本地已有模组`,
        text: `选中的 ${chosen.length} 个模组中有 ${localOwned.length} 个已在方案库。继续会把新文件先下载到待导入目录，不会自动覆盖或删除现有模组；整理时请你再核对。`,
        routeHtml: `<span><b>选中 ${chosen.length} 个</b></span><span class="route-arrow">→</span><span>${localOwned.length} 个本地已有，仍要加入队列</span>`,
        confirmText: "全部加入队列",
      });
      if (!ok) return;
    }
    workshopBatchBusy = true;
    renderWorkshopBatchBar("search");
    renderWorkshopBatchBar("library");
    const failed = [];
    const succeeded = [];
    for (const item of chosen) {
      try {
        const job = await createDownloadJob({
          url: item.file_url,
          directory: currentState.inbox_path,
          filename: item.filename || "",
          connections: 64,
          origin: "batch",
          previewUrl: item.preview_url || "",
        });
        rememberDownloadJob(job);
        downloadJobId = job.id;
        succeeded.push(item.id);
      } catch (error) {
        failed.push({ title: item.title, error: error.message || "创建下载任务失败" });
      }
    }
    for (const id of succeeded) source.picks.delete(id);
    workshopBatchBusy = false;
    renderDownloader();
    scheduleDownloadPoll(140);
    if (scope === "search") renderWorkshopSearch();
    else renderWorkshop();
    refreshDownloadQueue(false);
    if (failed.length) {
      const names = failed.slice(0, 2).map((item) => item.title).join("、");
      showToast("部分加入失败", `已加入 ${succeeded.length} 个，失败 ${failed.length} 个：${names}${failed.length > 2 ? "…" : ""}`, "error");
    } else {
      showToast("已加入下载队列", `已加入 ${succeeded.length} 个模组；可在左侧“下载器”查看并发进度与等待队列。`);
    }
  }

  function renderWorkshop() {
    const grid = $("wsGrid");
    const button = $("wsRefreshBtn");
    if (!grid || !button) return;
    const data = workshopData;
    if (!data) {
      $("wsSummary").textContent = "正在读取方案库对应的工坊条目…";
      $("wsStatus").innerHTML = "";
      $("wsLibraryBatch").hidden = true;
      return;
    }
    const items = workshopItems();
    const keyOn = Boolean(data.key_configured);
    $("wsKeyState").textContent = keyOn ? "全站搜索已启用" : "未配置 Key · 全站搜索不可用";
    $("wsKeyState").className = `ws-key-state${keyOn ? " is-on" : ""}`;
    $("wsKeyToggle").textContent = keyOn ? "更新 / 清除 Key" : "设置 Key";
    $("wsKeyClear").hidden = !keyOn;
    $("wsSearchInput").disabled = !keyOn || workshopSearchBusy;
    $("wsSearchSort").disabled = !keyOn || workshopSearchBusy;
    $("wsSearchBtn").disabled = !keyOn || workshopSearchBusy;
    const status = data.status;
    const running = workshopLoading || status === "loading" || status === "refreshing";
    button.disabled = running;
    button.textContent = running ? "正在获取 Steam 资料…" : "刷新 Steam 资料";
    $("wsSummary").textContent = `方案库关联 ${data.local_count} 个工坊模组 · 已取得 ${data.cached_count} 条 Steam 公开资料 · 点击卡片查看详情`;
    let statusHtml = "";
    const updated = data.updated_at ? new Date(data.updated_at * 1000).toLocaleString("zh-CN", { hour12: false }) : "";
    if (status === "loading" || status === "refreshing") {
      statusHtml = `<div class="ws-notice is-loading"><span class="ws-spinner"></span><div><strong>正在从 Steam 获取公开工坊资料…</strong><p>已取得 ${esc(data.cached_count)} / ${esc(data.local_count)} 条。下面先显示本地已知的模组，官方资料到达后会自动更新。</p></div></div>`;
    } else if (status === "stale") {
      statusHtml = `<div class="ws-notice is-warn"><strong>Steam 接口暂时不可达，显示上次成功缓存</strong><p>${esc(data.last_error || "")} 上次更新：${esc(updated)}。点“刷新 Steam 资料”重试；已缓存的条目仍可下载。</p></div>`;
    } else if (status === "error") {
      statusHtml = `<div class="ws-notice is-error"><strong>暂时无法取得 Steam 公开资料</strong><p>${esc(data.last_error || "Steam 接口没有响应。")} 下方仍显示本地已知的工坊编号与模组；官方资料恢复后点“刷新 Steam 资料”即可补齐。</p></div>`;
    } else if (status === "ready") {
      statusHtml = `<div class="ws-notice is-ready"><span>✓</span><div>已同步 ${esc(data.cached_count)} 个公开工坊条目${updated ? ` · 上次更新 ${esc(updated)}` : ""}</div></div>`;
    } else if (status === "partial") {
      statusHtml = `<div class="ws-notice is-warn"><strong>部分工坊资料尚未取得</strong><p>${esc(data.last_error || "有些条目还没有缓存资料，可以刷新重试。")}</p></div>`;
    }
    $("wsStatus").innerHTML = statusHtml;
    const labels = { pending: "等待 Steam 资料", local_only: "本地资料 · Steam 资料暂缺", cached: "Steam 资料已缓存", official: "Steam 公开资料" };
    grid.innerHTML = items.map((item) => {
      const label = labels[item.metadata_status] || "Steam 工坊条目";
      const desc = item.short_description || (
        item.metadata_status === "pending" ? "正在等待 Steam 返回这个条目的公开资料与官方下载地址。" :
        item.metadata_status === "local_only" ? "已在本地方案库。Steam 公开资料暂未取得，因此暂时没有官方文件下载地址。" :
        item.in_catalog ? "Steam 公开资料已缓存，这个条目暂时没有简介。" : "来自 Steam 创意工坊的公开模组，暂无简介。");
      const meta = [];
      if (item.file_size) meta.push(formatData(item.file_size));
      if (item.time_updated) meta.push(`更新 ${formatWorkshopDate(item.time_updated)}`);
      meta.push(`#${item.id}`);
      return `<article class="ws-card${item.downloadable ? "" : " is-pending"}${item.metadata_status === "official" ? " is-found" : ""}" tabindex="0" role="button" data-ws-id="${esc(item.id)}" aria-label="查看 Steam 工坊模组：${esc(item.title)}">
        <div class="ws-thumb${item.thumbnail ? "" : " is-placeholder"}">
          ${item.thumbnail ? `<img src="${esc(item.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<span class="ws-thumb-mark">L4D2<small>STEAM WORKSHOP</small></span>`}
          ${item.downloadable ? `<span class="ws-dl-ready">官方公开文件</span>` : ""}
          ${item.in_catalog ? `<span class="ws-in-local is-owned">✓ 本地已有</span>` : `<span class="ws-in-local is-found">工坊查询结果</span>`}
          ${workshopPickMarkup(item, "library")}
        </div>
        <div class="ws-card-body">
          <h3>${esc(item.title)}</h3>
          <div class="ws-card-meta">${meta.map((x) => `<span>${esc(x)}</span>`).join("")}${item.subscriptions ? `<span>${esc(formatWorkshopCount(item.subscriptions))} 订阅</span>` : ""}</div>
          <p>${esc(desc)}</p>
        </div>
        <div class="ws-card-foot"><span class="ws-card-state">${item.in_catalog ? "✓ 本地已有 · " : ""}${esc(label)}</span><span class="ws-card-open">查看详情 →</span></div>
      </article>`;
    }).join("");
    grid.querySelectorAll("img").forEach((img) => {
      img.addEventListener("error", () => {
        const box = img.closest(".ws-thumb");
        img.remove();
        if (box) { box.classList.add("is-placeholder"); box.insertAdjacentHTML("afterbegin", `<span class="ws-thumb-mark">L4D2<small>STEAM WORKSHOP</small></span>`); }
      }, { once: true });
    });
    renderWorkshopBatchBar("library");
    renderWorkshopSearch();
  }

  function workshopSearchCardMarkup(item) {
    const thumb = item.preview_url || item.thumbnail || "";
    const desc = item.short_description || "Steam 返回的公开搜索结果，暂无简介。";
    const meta = [];
    if (item.file_size) meta.push(formatData(item.file_size));
    if (item.subscriptions) meta.push(`${formatWorkshopCount(item.subscriptions)} 订阅`);
    if (item.time_updated) meta.push(`更新 ${formatWorkshopDate(item.time_updated)}`);
    if (!meta.length) meta.push(`#${item.id}`);
    const ratingStars = Number(item.rating_stars || 0);
    const ratingVotes = Number(item.rating_votes || 0);
    const ratingHtml = ratingStars > 0 && ratingVotes > 0
      ? `<div class="ws-card-rating" title="Steam 官方 vote_data：${Math.round(Number(item.vote_score || 0) * 1000) / 10}% 贝叶斯评分"><span class="ws-card-stars" aria-hidden="true">${[1, 2, 3, 4, 5].map((i) => `<span class="${i <= ratingStars ? "is-on" : ""}">★</span>`).join("")}</span><strong>${ratingStars}/5</strong><small>${esc(formatWorkshopCount(ratingVotes))} 个评价</small></div>`
      : `<div class="ws-card-rating is-empty">暂无足够评价</div>`;
    return `<article class="ws-card is-found${item.downloadable ? "" : " is-pending"}" tabindex="0" role="button" data-ws-id="${esc(item.id)}" aria-label="查看全站工坊结果：${esc(item.title)}">
      <div class="ws-thumb${thumb ? "" : " is-placeholder"}">
        ${thumb ? `<img src="${esc(thumb)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<span class="ws-thumb-mark">L4D2<small>STEAM WORKSHOP</small></span>`}
        ${item.downloadable ? `<span class="ws-dl-ready">官方公开文件</span>` : ""}
        ${item.in_catalog ? `<span class="ws-in-local is-owned">✓ 本地已有</span>` : `<span class="ws-in-local is-found">全站搜索结果</span>`}
        ${workshopPickMarkup(item, "search")}
      </div>
      <div class="ws-card-body"><h3>${esc(item.title)}</h3>${ratingHtml}<div class="ws-card-meta">${meta.map((x) => `<span>${esc(x)}</span>`).join("")}${item.views ? `<span>${esc(formatWorkshopCount(item.views))} 浏览</span>` : ""}</div><p>${esc(desc)}</p></div>
      <div class="ws-card-foot"><span class="ws-card-state">${item.in_catalog ? "✓ 本地已有 · 无需重复下载" : `#${esc(item.id)} · 公开资料`}</span><span class="ws-card-open">查看详情 →</span></div>
    </article>`;
  }

  function bindWorkshopGridImages(grid) {
    grid.querySelectorAll("img").forEach((img) => {
      img.addEventListener("error", () => {
        const box = img.closest(".ws-thumb");
        img.remove();
        if (box) { box.classList.add("is-placeholder"); box.insertAdjacentHTML("afterbegin", `<span class="ws-thumb-mark">L4D2<small>STEAM WORKSHOP</small></span>`); }
      }, { once: true });
    });
  }

  function workshopCategoryState() {
    const cats = (workshopData && workshopData.categories) || [];
    const cat = cats.find((c) => c.id === workshopSearchCategory) || cats[0] || null;
    const sub = cat ? (cat.subcategories.find((s) => s.id === workshopSearchSubcategory) || cat.subcategories[0]) : null;
    return { cat, sub };
  }

  function renderWorkshopCategories() {
    const box = $("wsCategories");
    if (!box) return;
    const cats = (workshopData && workshopData.categories) || [];
    const keyOn = Boolean(workshopData && workshopData.key_configured);
    if (!cats.length) { box.innerHTML = ""; return; }
    const { cat, sub } = workshopCategoryState();
    workshopSearchCategory = cat.id;
    workshopSearchSubcategory = sub.id;
    const disabled = !keyOn || workshopSearchBusy ? " disabled" : "";
    const top = cats.map((c) => `<button type="button" class="ws-cat-chip${c.id === cat.id ? " is-active" : ""}" data-ws-category="${esc(c.id)}"${disabled}>${esc(c.label)}</button>`).join("");
    const groups = [];
    cat.subcategories.forEach((s) => {
      let group = groups.find((g) => g.name === s.group);
      if (!group) { group = { name: s.group, items: [] }; groups.push(group); }
      group.items.push(s);
    });
    const subHtml = groups.map((g) => `<div class="ws-subgroup">${g.name ? `<span class="ws-subgroup-name">${esc(g.name)}</span>` : ""}<div class="ws-sub-chips">${g.items.map((s) => `<button type="button" class="ws-sub-chip${s.id === sub.id ? " is-active" : ""}${s.preset ? " is-preset" : ""}" data-ws-subcategory="${esc(s.id)}"${disabled}>${esc(s.label)}</button>`).join("")}</div></div>`).join("");
    box.innerHTML = `<div class="ws-cat-row"><span class="ws-cat-label">分类</span><div class="ws-cat-chips">${top}</div><span class="ws-cat-hint">${esc(cat.hint || "")}</span></div>
      ${cat.subcategories.length > 1 ? `<div class="ws-sub-row"><span class="ws-cat-label">细分${cat.id === "people" ? "角色" : ""}</span><div class="ws-subgroups">${subHtml}</div></div>` : ""}`;
    $("wsSearchInput").placeholder = sub.preset
      ? `已选「${sub.label}」子类：留空即按此子类搜索；输入文字会改用你输入的关键词`
      : cat.id === "all"
        ? "搜索全站工坊模组：中文可直接搜（如 手电筒 / 消防斧 / 女巫）；留空 = 全站热门趋势"
        : `在「${cat.label}」内搜索标题/简介；留空 = 按当前分类浏览`;
  }

  function selectWorkshopCategory(categoryId, subcategoryId) {
    if (workshopSearchBusy) return;
    const cats = (workshopData && workshopData.categories) || [];
    const cat = cats.find((c) => c.id === categoryId) || cats[0];
    if (!cat) return;
    workshopSearchCategory = cat.id;
    workshopSearchSubcategory = subcategoryId || cat.subcategories[0].id;
    const sub = cat.subcategories.find((s) => s.id === workshopSearchSubcategory) || cat.subcategories[0];
    workshopSearchSubcategory = sub.id;
    if (sub.preset) $("wsSearchInput").value = "";
    renderWorkshopCategories();
    runWorkshopSearch(1);
  }

  function renderWorkshopSearch() {
    const status = $("wsSearchStatus");
    const grid = $("wsSearchResults");
    const pager = $("wsPager");
    if (!status || !grid) return;
    const keyOn = Boolean(workshopData && workshopData.key_configured);
    renderWorkshopCategories();
    $("wsSearchBtn").disabled = !keyOn || workshopSearchBusy;
    $("wsSearchInput").disabled = !keyOn || workshopSearchBusy;
    $("wsSearchSort").disabled = !keyOn || workshopSearchBusy;
    const categoryStateForTime = workshopCategoryState();
    const timeApplies = $("wsSearchSort").value === "trend" && !$("wsSearchInput").value.trim() && !(categoryStateForTime.sub && categoryStateForTime.sub.preset);
    $("wsSearchTimeRange").hidden = !timeApplies;
    $("wsSearchTimeRange").disabled = !keyOn || workshopSearchBusy || !timeApplies;
    $("wsSearchBtn").textContent = workshopSearchBusy ? "正在搜索…" : "搜索全站";
    if (!keyOn) {
      status.innerHTML = `<div class="ws-notice ws-search-locked"><strong>全站搜索未配置 Key</strong><p>仍可使用下方方案库关联的工坊卡片和按链接/ID 查询。点右上角“设置 Key”填入 Steam Web API Key 后即可搜索全站。</p></div>`;
      grid.innerHTML = "";
      $("wsSearchBatch").hidden = true;
      pager.hidden = true;
      return;
    }
    if (workshopSearchBusy) {
      status.innerHTML = `<div class="ws-search-loading"><span class="ws-spinner"></span><span>正在通过 Steam 官方 QueryFiles 查询全站工坊…网络不稳会自动重试（最多3次）。</span></div>`;
      return;
    }
    if (!workshopSearch) {
      status.textContent = "留空关键词看全站热门趋势，或输入关键词搜索整个 L4D2 创意工坊。";
      grid.innerHTML = "";
      $("wsSearchBatch").hidden = true;
      pager.hidden = true;
      return;
    }
    if (workshopSearch.error) {
      status.innerHTML = `<div class="ws-notice is-error ws-search-failure"><div><strong>全站搜索没有成功</strong><p>${esc(workshopSearch.error)}</p></div><button type="button" class="btn btn-ghost btn-small" data-ws-search-retry="${esc(workshopSearch.retryPage || 1)}">重新查询</button></div>`;
      grid.innerHTML = "";
      $("wsSearchBatch").hidden = true;
      pager.hidden = true;
      return;
    }
    const data = workshopSearch;
    const ownedHere = Number.isFinite(Number(data.local_owned_count)) ? Number(data.local_owned_count) : (Array.isArray(data.items) ? data.items.filter((item) => item.in_catalog).length : 0);
    const filterLabel = `${data.category_label || "全部工坊"}${data.category && data.category !== "all" && data.subcategory_label ? ` › ${data.subcategory_label}` : ""}`;
    const mapCurated = data.post_filter === "mapish";
    const countText = mapCurated ? `Steam 初筛 <b>${esc(Number(data.total).toLocaleString("zh-CN"))}</b> 条候选` : `找到 <b>${esc(Number(data.total).toLocaleString("zh-CN"))}</b> 个公开模组`;
    const mapNote = mapCurated ? `<div class="ws-map-note">地图（精选）不是 Steam 的独立官方标签：先用官方 Campaigns 标签，排除人物、武器、模型、音效、脚本、贴图、UI、道具等内容类型，再按标题/简介剔除明显非地图（本页剔除 ${esc(data.filtered_out_count || 0)} 条）。仍可能有人工误标或漏选；要查看全部官方 Campaigns 内容请选“Campaigns 综合”。</div>` : "";
    const expandedHtml = data.query_expanded ? `<div class="ws-query-expanded"><strong>中文智能匹配</strong><span>已把“${esc(data.query)}”与英文别名一起搜索：</span><code>${esc(data.search_text || "")}</code>${data.translated_query ? `<small>整句翻译来自 MyMemory（仅发送本次搜索词）；翻译不准确时仍会保留中文和相关英文词搜索。</small>` : `<small>使用管理器内置的 L4D2 中英术语表，没有把搜索词发到翻译服务。</small>`}</div>` : "";
    const staleHtml = data.stale ? `<div class="ws-notice is-warn ws-search-stale"><strong>Steam 暂时连接超时，未重新查询；下面保留上次成功的同一筛选结果</strong><p>${esc(data.warning || "这是上次成功缓存的结果。")}${data.cached_at ? ` · 缓存时间 ${esc(new Date(Number(data.cached_at) * 1000).toLocaleString("zh-CN"))}` : ""}</p><button type="button" class="btn btn-ghost btn-small" data-ws-search-retry="${esc(data.page)}">重新查询 Steam</button></div>` : "";
    status.innerHTML = `${staleHtml}<div class="ws-search-summary"><span><b class="ws-filter-label">${esc(filterLabel)}</b> · ${countText}${ownedHere ? ` · 本页 <b class="ws-owned-count">${esc(ownedHere)} 个本地已有</b>` : ""}</span><span>排序：${esc(data.sort_label)}${data.preset_used ? " · 子类标题/简介筛选" : ""}${data.query ? ` · 关键词“${esc(data.query)}”` : ""} · 第 ${esc(data.page)} / ${esc(data.pages)} 页</span></div>${expandedHtml}${mapNote}`;
    grid.innerHTML = data.items.map(workshopSearchCardMarkup).join("");
    bindWorkshopGridImages(grid);
    renderWorkshopBatchBar("search");
    pager.hidden = data.pages <= 1;
    $("wsPageInfo").textContent = `第 ${data.page} / ${data.pages} 页`;
    $("wsPrev").disabled = workshopSearchBusy || data.page <= 1;
    $("wsNext").disabled = workshopSearchBusy || data.page >= data.pages;
  }

  async function runWorkshopSearch(page = 1) {
    if (workshopSearchBusy) return;
    if (!workshopData || !workshopData.key_configured) {
      showToast("需要 Steam Web API Key", "点“设置 Key”填入后即可搜索全站。", "error");
      return;
    }
    const query = $("wsSearchInput").value.trim();
    const sort = $("wsSearchSort").value;
    if (query) {
      const state = workshopCategoryState();
      if (state.sub && state.sub.preset) {
        workshopSearchSubcategory = state.cat.subcategories[0].id;
        renderWorkshopCategories();
      }
    }
    workshopSearchBusy = true;
    workshopSearchPicks.clear();
    $("wsSearchResults").querySelectorAll("input[data-ws-pick]").forEach((box) => {
      box.checked = false;
      box.closest(".ws-card")?.classList.remove("is-picked");
    });
    renderWorkshopBatchBar("search");
    renderWorkshopSearch();
    try {
      workshopSearch = await api("/api/workshop/search", "POST", { query, sort, page: Number(page) || 1, page_size: 24, category: workshopSearchCategory, subcategory: workshopSearchSubcategory, time_range: $("wsSearchTimeRange").value });
    } catch (error) {
      workshopSearch = { error: error.message || "Steam 全站搜索失败。", retryPage: Number(page) || 1 };
    } finally {
      workshopSearchBusy = false;
      renderWorkshopSearch();
    }
  }

  async function saveWorkshopKey() {
    const input = $("wsKeyInput");
    const key = input.value.trim();
    if (!/^[0-9a-fA-F]{32}$/.test(key)) {
      showToast("Key 格式不正确", "请从 Steam 官方申请页复制完整32位字母数字 Key。", "error");
      input.focus();
      return;
    }
    $("wsKeySave").disabled = true;
    try {
      const data = await api("/api/workshop/settings", "POST", { api_key: key });
      input.value = "";
      if (workshopData) workshopData.key_configured = Boolean(data.configured);
      $("wsKeyPanel").hidden = true;
      workshopSearch = null;
      showToast("Steam 搜索已启用", "Key 只保存在本机；现在可以在“全站搜索”里搜索整个 L4D2 工坊。");
      renderWorkshop();
    } catch (error) {
      showToast("Key 没有保存", error.message || "请检查后重试。", "error");
    } finally {
      $("wsKeySave").disabled = false;
    }
  }

  async function clearWorkshopKey() {
    try {
      const data = await api("/api/workshop/settings", "POST", { clear: true });
      $("wsKeyInput").value = "";
      if (workshopData) workshopData.key_configured = Boolean(data.configured);
      workshopSearch = null;
      showToast("已清除本机 Key", data.message || "全站搜索已停用。");
      renderWorkshop();
    } catch (error) {
      showToast("清除失败", error.message || "请稍后重试。", "error");
    }
  }

  function scheduleWorkshopPoll() {
    window.clearTimeout(workshopPoll);
    if (workshopData && ["loading", "refreshing"].includes(workshopData.status)) {
      workshopPoll = window.setTimeout(() => loadWorkshop(false), 1500);
    }
  }

  async function loadWorkshop(force = false) {
    if (workshopLoading) return;
    workshopLoading = true;
    if (workshopData) renderWorkshop();
    try {
      const data = force ? await api("/api/workshop/refresh", "POST", {}) : await api("/api/workshop/library");
      workshopData = data;
    } catch (error) {
      workshopData = { ...(workshopData || { items: [], local_count: 0, cached_count: 0 }), status: "error", last_error: error.message || "Steam 接口请求失败", refreshing: false };
    } finally {
      workshopLoading = false;
      renderWorkshop();
      scheduleWorkshopPoll();
    }
  }

  function formatWorkshopCommentTime(stamp) {
    const value = Number(stamp || 0);
    if (!Number.isFinite(value) || value <= 0) return "时间未知";
    try {
      return new Date(value * 1000).toLocaleString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
    } catch (_) { return "时间未知"; }
  }

  function workshopTranslationView(part, commentId, source) {
    const key = `${part}:${commentId || ""}`;
    const state = workshopTranslations.get(key);
    let label = part === "description" ? "翻译成中文" : "翻译评论";
    let disabled = "";
    if (state && state.loading) { label = "翻译中…"; disabled = " disabled"; }
    else if (state && state.error) { label = "重试翻译"; }
    else if (state && state.text) { label = state.visible ? "查看原文" : "显示中文译文"; }
    const translated = Boolean(state && state.text && state.visible);
    const body = translated
      ? `<div class="ws-translated"><div class="ws-translated-head"><span>机器翻译 · ${esc(state.provider || "MyMemory")} · 中文</span><small>仅供参考，可能不准确</small></div><p>${esc(state.text)}</p></div>`
      : `<div class="ws-original-text">${esc(source || "这一项没有可显示的文字。")}</div>`;
    return { body, label, disabled, error: state && state.error ? `<div class="ws-translate-error">翻译失败：${esc(state.error)}</div>` : "" };
  }

  function renderWorkshopExtras() {
    const box = $("wsExtras");
    if (!box) return;
    if (!workshopRich || workshopRich.loading) {
      box.innerHTML = `<div class="ws-extras-state is-loading"><span class="ws-spinner"></span><span>正在读取公开工坊页面的完整描述、评分与玩家评论…</span></div>`;
      return;
    }
    if (workshopRich.error) {
      box.innerHTML = `<div class="ws-extras-state is-error"><div><strong>评分、完整描述和评论暂时没有读到</strong><p>${esc(workshopRich.error)}</p></div><button type="button" class="btn btn-ghost btn-small" data-ws-rich-retry="1">重新读取</button></div>`;
      return;
    }
    const data = workshopRich.data || {};
    const stars = Number(data.rating_stars || 0);
    const count = Number(data.rating_count || 0);
    const starHtml = [1, 2, 3, 4, 5].map((i) => `<span class="ws-star${i <= stars ? " is-on" : ""}" aria-hidden="true">★</span>`).join("");
    const description = String(data.description || "");
    const descView = workshopTranslationView("description", "", description);
    const comments = Array.isArray(data.comments) ? data.comments : [];
    const commentsHtml = comments.length ? comments.map((comment) => {
      const view = workshopTranslationView("comment", comment.id, comment.text);
      const initial = Array.from(String(comment.author || "S").trim())[0] || "S";
      return `<article class="ws-comment">
        <div class="ws-comment-head"><span class="ws-comment-avatar" aria-hidden="true">${esc(initial.toUpperCase())}</span><div class="ws-comment-who"><strong>${esc(comment.author || "Steam 用户")}</strong>${comment.is_author ? `<span class="ws-author-badge">作者</span>` : ""}<time>${esc(formatWorkshopCommentTime(comment.timestamp))}</time></div><button type="button" class="btn btn-ghost btn-small ws-translate-btn" data-ws-translate="comment" data-ws-comment-id="${esc(comment.id)}"${view.disabled}>${esc(view.label)}</button></div>
        <div class="ws-comment-body">${view.body}${view.error}</div>
      </article>`;
    }).join("") : `<div class="ws-no-comments">Steam 公开页面当前没有展示评论（可能暂无留言、评论区未开放，或页面尚未加载评论）。</div>`;
    box.innerHTML = `
      ${data.stale && data.warning ? `<div class="ws-extras-warning">${esc(data.warning)}</div>` : ""}
      <section class="ws-rating-panel">
        <div><span class="ws-rich-kicker">STEAM 工坊评价</span><div class="ws-stars" role="img" aria-label="${stars ? `${stars} 星，共 ${count} 个评价` : "暂无足够评价"}">${starHtml}<strong>${stars ? `${stars} / 5 星` : "暂无足够评价"}</strong></div></div>
        <div class="ws-rating-count"><strong>${count ? `${count.toLocaleString("zh-CN")} 个评价` : "未显示评价数"}</strong><span>五颗星来自 Steam 公开工坊页面；数字来自玩家评分，不是管理器评分。</span></div>
      </section>
      <section class="ws-rich-section">
        <div class="ws-rich-head"><div><span class="ws-rich-kicker">ABOUT THIS MOD</span><h4>模组描述</h4></div><button type="button" class="btn btn-ghost btn-small ws-translate-btn" data-ws-translate="description"${descView.disabled}>${esc(descView.label)}</button></div>
        <div class="ws-description-body">${descView.body}${descView.error}</div>
      </section>
      <section class="ws-rich-section">
        <div class="ws-rich-head"><div><span class="ws-rich-kicker">PLAYER COMMENTS</span><h4>玩家评论 <small>公开页面展示 ${esc(comments.length)} 条</small></h4></div><span class="ws-rich-source">Steam 公开留言 · 只读</span></div>
        <div class="ws-comments">${commentsHtml}</div>
      </section>
      <p class="ws-rich-foot">评分、完整描述与评论只读自 Steam 公开工坊页面，最多缓存 6 小时。翻译按需把这段公开文字发送到 MyMemory 机器翻译并返回中文，仅作参考；不会发送你的 Steam Key、本地路径或账号信息。</p>`;
  }

  async function loadWorkshopExtras(item, force = false) {
    if (!item || !item.id) return;
    const requestId = ++workshopRichRequest;
    workshopRich = { itemId: item.id, loading: true, data: null, error: "" };
    workshopTranslations = new Map();
    renderWorkshopExtras();
    try {
      const data = await api("/api/workshop/details", "POST", { id: item.id, force: Boolean(force) });
      if (requestId !== workshopRichRequest) return;
      workshopRich = { itemId: item.id, loading: false, data, error: "" };
      if (data.description && activeWorkshopItem && activeWorkshopItem.id === item.id && !activeWorkshopItem.short_description) {
        const placeholder = document.querySelector("#wsDetail .ws-detail-desc");
        if (placeholder) placeholder.hidden = true;
      }
    } catch (error) {
      if (requestId !== workshopRichRequest) return;
      workshopRich = { itemId: item.id, loading: false, data: null, error: error.message || "读取公开工坊页面失败。" };
    }
    renderWorkshopExtras();
  }

  async function handleWorkshopTranslation(part, commentId = "") {
    if (!workshopRich || !workshopRich.itemId || !activeWorkshopItem || workshopRich.itemId !== activeWorkshopItem.id) return;
    const key = `${part}:${commentId || ""}`;
    const current = workshopTranslations.get(key);
    if (current && current.loading) return;
    if (current && current.text) {
      current.visible = !current.visible;
      renderWorkshopExtras();
      return;
    }
    workshopTranslations.set(key, { loading: true, visible: true });
    renderWorkshopExtras();
    try {
      const data = await api("/api/workshop/translate", "POST", { id: workshopRich.itemId, part, comment_id: commentId });
      if (!activeWorkshopItem || workshopRich.itemId !== activeWorkshopItem.id) return;
      workshopTranslations.set(key, { loading: false, text: data.translated, provider: data.provider || "MyMemory", visible: true });
    } catch (error) {
      if (!activeWorkshopItem || workshopRich.itemId !== activeWorkshopItem.id) return;
      workshopTranslations.set(key, { loading: false, error: error.message || "翻译服务暂时不可用。" });
    }
    renderWorkshopExtras();
  }

  function renderWorkshopDetail(item) {
    activeWorkshopItem = item;
    const localOwned = Boolean(item.in_catalog || item.local_match === "id");
    const localWhere = item.local_scheme ? `本管理器方案库的「${item.local_scheme}」方案中` : "本管理器方案库中";
    const dateUpdate = formatWorkshopDate(item.time_updated);
    const dateCreate = formatWorkshopDate(item.time_created);
    const tags = Array.isArray(item.tags) && item.tags.length ? `<div class="ws-detail-tags">${item.tags.map((t) => `<span>${esc(t)}</span>`).join("")}</div>` : "";
    const stats = [
      item.subscriptions ? `订阅 ${formatWorkshopCount(item.subscriptions)}` : "",
      item.favorited ? `收藏 ${formatWorkshopCount(item.favorited)}` : "",
      item.views ? `浏览 ${formatWorkshopCount(item.views)}` : "",
    ].filter(Boolean);
    const thumb = item.thumbnail || item.preview_url || "";
    $("wsDetail").innerHTML = `
      <div class="ws-detail-head">
        <div class="ws-detail-cover${thumb ? "" : " is-placeholder"}">
          ${thumb ? `<img src="${esc(thumb)}" alt="${esc(item.title)} 的工坊预览图" referrerpolicy="no-referrer">` : `<span class="ws-thumb-mark">L4D2<small>STEAM WORKSHOP</small></span>`}
        </div>
        <div class="ws-detail-intro">
          <div class="ws-detail-chips"><span class="ws-chip-steam">Steam 创意工坊</span><span class="ws-chip-id">#${esc(item.id)}</span>${localOwned ? `<span class="ws-chip-local">✓ 本地已有${item.local_scheme ? ` · ${esc(item.local_scheme)}` : ""}</span>` : `<span class="ws-chip-new">新工坊条目</span>`}</div>
          ${localOwned ? `<div class="ws-owned-banner"><strong>✓ 本地已经有这个模组，无需重复下载</strong><span>相同 Steam 工坊 ID 已在${esc(localWhere)}。可以到“模组管理”查看或启用${item.local_title && item.local_title !== item.title ? `（本地标题：${esc(item.local_title)}）` : ""}。如果只是想更新版本，仍可在下方选择重新下载；待导入整理不会自动覆盖本地已有模组。</span></div>` : ""}
          <h3>${esc(item.title)}</h3>
          <div class="ws-detail-stats">${stats.map((s) => `<span>${esc(s)}</span>`).join("")}${dateUpdate ? `<span>更新于 ${esc(dateUpdate)}</span>` : ""}${dateCreate ? `<span>创建于 ${esc(dateCreate)}</span>` : ""}</div>
          <p class="ws-detail-desc">${esc(item.short_description || (item.metadata_status === "pending" ? "正在等待 Steam 返回这个条目的公开资料。" : item.metadata_status === "local_only" ? "当前只取得本地已知资料，Steam 暂未返回公开信息。" : "Steam 公开资料已缓存，这个条目暂时没有简介。"))}</p>
          ${tags}
        </div>
      </div>
      <div class="ws-detail-facts">
        <div><span>Steam 工坊编号</span><code>${esc(item.id)}</code></div>
        <div><span>VPK 文件名</span><code>${esc(item.filename || "等待 Steam 资料")}</code></div>
        <div><span>文件大小</span><strong>${item.file_size ? esc(formatData(item.file_size)) : "未知"}</strong></div>
        <div><span>文件地址</span><strong class="${item.downloadable ? "is-ready" : "is-not-ready"}">${item.downloadable ? "Steam 官方公开地址可用" : "暂未取得官方文件地址"}</strong></div>
      </div>
      <div id="wsExtras" class="ws-extras"></div>
      <div class="ws-detail-actions">
        <button type="button" id="wsDownloadBtn" class="btn ${localOwned ? "btn-ghost" : "btn-primary"}" ${item.downloadable ? "" : "disabled"}>${item.downloadable ? (localOwned ? `仍要重新下载 ${item.filename ? esc(item.filename) : "这个模组"}` : (item.filename ? `加入下载队列 ${esc(item.filename)}` : "加入下载队列")) : "等待 Steam 资料后下载"}</button>
        <a class="btn btn-ghost" href="${esc(item.steam_url || `https://steamcommunity.com/sharedfiles/filedetails/?id=${encodeURIComponent(item.id)}`)}" target="_blank" rel="noopener noreferrer">在 Steam 中查看 ↗</a>
        <button type="button" id="wsDetailClose" class="btn btn-ghost">关闭</button>
      </div>
      <p class="ws-detail-note">${item.downloadable ? (localOwned ? "本地已有仍要重新下载时需要再次确认。加入队列后新文件会先保存到待导入目录，不会自动删除或覆盖已有版本。可以继续打开其他模组详情加入队列，在左侧“下载器”查看并发与排队状态。" : "点击后会加入下载队列，不会打断你继续浏览或打开其他模组详情；在左侧“下载器”可看到同时下载和排队的任务。多个模组会按并发数自动开始，全部任务结束后有效 VPK 会进入自动整理预览。") : "尚无可用的公开 file_url。如果这是私有/已删除条目，或 Steam 接口暂时不可达，管理器不会绕过限制；可以在资料恢复后刷新，或直接打开 Steam 页面查看。"}</p>`;
    const download = $("wsDownloadBtn");
    if (download) download.addEventListener("click", () => queueWorkshopDownload(item));
    $("wsDetailClose").addEventListener("click", () => workshopDialog.close());
    const img = $("wsDetail").querySelector("img");
    if (img) img.addEventListener("error", () => { img.remove(); img.closest(".ws-detail-cover")?.classList.add("is-placeholder"); }, { once: true });
    loadWorkshopExtras(item);
  }

  function openWorkshopDetail(item) {
    if (!item) return;
    renderWorkshopDetail(item);
    workshopDialog.showModal();
  }

  async function queueWorkshopDownload(item) {
    if (!item || !item.downloadable || !item.file_url) {
      showToast("暂不可下载", item && item.metadata_status === "pending" ? "Steam 公开资料还没取得，请稍后刷新重试。" : "Steam 没有为这个条目返回可用的官方公开文件地址。", "error");
      return;
    }
    if (busy || shutDown || !currentState) return;
    const localOwned = Boolean(item.in_catalog || item.local_match === "id");
    if (localOwned) {
      if (workshopDialog.open) workshopDialog.close();
      const ok = await askConfirm({
        title: "本地已经有这个模组了",
        text: `相同 Steam 工坊 ID 已在${item.local_scheme ? `本管理器方案库的「${item.local_scheme}」方案` : "本管理器方案库"}中，无需重复下载。只有想更新版本时才需要继续；重新下载的新文件会先放到待导入目录，不会自动覆盖或删除已有模组。`,
        routeHtml: `<span><b>✓ 本地已有</b></span><span class="route-arrow">→</span><span>仍要重新下载</span>`,
        confirmText: "仍要重新下载",
      });
      if (!ok) { openWorkshopDetail(item); return; }
    }
    if (workshopDialog.open) workshopDialog.close();
    await enqueueDownload({
      url: item.file_url,
      directory: currentState.inbox_path,
      filename: item.filename || "",
      connections: 64,
      origin: "workshop",
      previewUrl: item.preview_url || "",
    });
  }

  function openMenuView(target) {
    if (target === "downloader") openDownloader();
    else if (target === "crash") openCrashDialog();
    else switchView(target);
  }

  function mountToolViews() {
    const downloaderCard = $("dlTemplate").querySelector(".modal-card");
    const crashCard = $("crashTemplate").querySelector(".modal-card");
    if (downloaderCard) downloaderView.appendChild(downloaderCard);
    if (crashCard) crashView.appendChild(crashCard);
    $("dlTemplate").remove();
    $("crashTemplate").remove();
  }

  function wireEvents() {
    grid.addEventListener("click", (event) => {
      const button = event.target.closest("[data-action='activate']");
      if (button) requestActivate(button.dataset.key);
    });
    document.querySelectorAll(".open-btn").forEach((button) => {
      button.addEventListener("click", () => openFolder(button.dataset.open));
    });
    $("refreshBtn").addEventListener("click", () => refresh(true));
    $("disableBtn").addEventListener("click", requestDisable);
    $("launchBtn").addEventListener("click", launchGame);
    $("organizeBtn").addEventListener("click", openOrganizer);
    $("downloadBtn").addEventListener("click", openDownloader);
    $("crashBtn").addEventListener("click", openCrashDialog);
    $("crashClose").addEventListener("click", () => switchView("schemes"));
    $("crashAnalyzeBtn").addEventListener("click", () => analyzeCrash(true, true));
    $("crashAutoScan").addEventListener("click", (event) => {
      const button = event.target.closest("[data-crash-log-action]");
      if (!button || crashBusy) return;
      if (button.dataset.crashLogAction === "rescan") { analyzeCrash(true, true); return; }
      const item = crashAutoLogs[Number(button.dataset.crashLogIndex)];
      if (!item || !item.text) return;
      $("crashText").value = String(item.text).slice(0, 60000);
      updateCrashCharCount();
      analyzeCrash(false, false);
    });
    $("crashRecommendations").addEventListener("click", (event) => {
      const button = event.target.closest("[data-crash-plan]");
      if (button) runCrashPlan(button.dataset.crashPlan);
    });
    $("crashText").addEventListener("input", updateCrashCharCount);
    $("crashFileBtn").addEventListener("click", () => $("crashFile").click());
    $("crashFile").addEventListener("change", async () => {
      const file = $("crashFile").files[0];
      if (!file) return;
      if (file.size > 20 * 1024 * 1024) { showToast("日志过大", "请选 20 MB 以内的文本日志。", "error"); $("crashFile").value = ""; return; }
      try {
        let text = await file.text();
        if (text.length > 60000) { text = text.slice(-60000); showToast("已截取日志尾部", "只保留最后 60000 个字符用于排查。"); }
        $("crashText").value = text;
        updateCrashCharCount();
        await analyzeCrash(false);
      } catch (_) { showToast("无法读取日志", "请确认它是纯文本 .txt 或 .log 文件。", "error"); }
      $("crashFile").value = "";
    });
    $("orgClose").addEventListener("click", closeOrganizer);
    $("orgCancel").addEventListener("click", closeOrganizer);
    $("orgRescan").addEventListener("click", scanOrganizer);
    $("orgApply").addEventListener("click", applyOrganizer);
    $("openInboxBtn").addEventListener("click", () => openFolder("inbox"));
    $("dlClose").addEventListener("click", closeDownloader);
    $("dlDismiss").addEventListener("click", closeDownloader);
    $("dlStart").addEventListener("click", startDownload);
    $("dlCancel").addEventListener("click", () => cancelDownload());
    $("dlQueueList").addEventListener("click", (event) => {
      const focus = event.target.closest("[data-dl-focus]");
      if (focus) {
        downloadJobId = focus.dataset.dlFocus;
        renderDownloader();
        return;
      }
      const cancel = event.target.closest("[data-dl-cancel]");
      if (cancel) {
        cancelDownload(cancel.dataset.dlCancel);
        return;
      }
      const retry = event.target.closest("[data-dl-retry]");
      if (retry) retryDownload(retry.dataset.dlRetry);
    });
    $("dlConcurrency").addEventListener("change", changeDownloadConcurrency);
    $("dlClearFinished").addEventListener("click", clearFinishedDownloads);
    $("dlDefaultDir").addEventListener("click", () => {
      if (currentState && currentState.inbox_path) $("dlDir").value = currentState.inbox_path;
    });
    $("storageSettingsOpen").addEventListener("click", openStorageSettings);
    $("dlStorageSettings").addEventListener("click", openStorageSettings);
    $("autoOrganizeToggle").addEventListener("change", changeAutoOrganizeSetting);
    $("rebindGameBtn").addEventListener("click", openRebindDialog);
    $("rebindClose").addEventListener("click", () => rebindDialog.close());
    $("rebindCancel").addEventListener("click", () => rebindDialog.close());
    $("rebindDialog").addEventListener("click", (event) => { if (event.target === rebindDialog) rebindDialog.close(); });
    $("rebindConfirmBtn").addEventListener("click", confirmRebind);
    $("rebindPathInput").addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); confirmRebind(); } });
    $("rebindPathInput").addEventListener("input", () => {
      $("rebindError").hidden = true;
      scheduleRebindCheck();
    });
    $("rebindDetectBtn").addEventListener("click", () => {
      const prefill = Boolean(currentState && currentState.game_root_valid === false && !$("rebindPathInput").value.trim());
      loadRebindDetection(prefill);
    });
    $("rebindCandidateList").addEventListener("change", () => {
      const value = $("rebindCandidateList").value;
      if (!value) return;
      $("rebindPathInput").value = value;
      $("rebindError").hidden = true;
      scheduleRebindCheck(0);
    });
    $("storageClose").addEventListener("click", () => storageDialog.close());
    $("storageDialog").addEventListener("click", (event) => { if (event.target === storageDialog) storageDialog.close(); });
    $("storageSaveBtn").addEventListener("click", () => saveStorageSettings(false));
    $("storageSaveAll").addEventListener("click", () => saveStorageSettings(false));
    $("storageResetBtn").addEventListener("click", async () => {
      if (!storageInfo || storageWorking) return;
      $("storageInboxInput").value = storageInfo.original_inbox_path;
      await saveStorageSettings(true);
    });
    $("storageOpenInbox").addEventListener("click", () => openFolder("inbox"));
    $("localScanBtn").addEventListener("click", scanLocalMods);
    $("localScanResults").addEventListener("change", (event) => {
      const box = event.target.closest("[data-local-mod-index]");
      if (!box) return;
      const index = Number(box.dataset.localModIndex);
      if (box.checked) localScanSelected.add(index); else localScanSelected.delete(index);
      updateLocalImportState();
    });
    $("localSelectAll").addEventListener("change", () => {
      const count = localScanData && Array.isArray(localScanData.items) ? localScanData.items.length : 0;
      localScanSelected = $("localSelectAll").checked ? new Set(Array.from({ length: count }, (_, i) => i)) : new Set();
      $("localScanResults").querySelectorAll("[data-local-mod-index]").forEach((box) => { box.checked = localScanSelected.has(Number(box.dataset.localModIndex)); });
      updateLocalImportState();
    });
    $("localImportBtn").addEventListener("click", importSelectedLocalMods);
    $("modDetailCloseBtn").addEventListener("click", () => modDetailDialog.close());
    modDetailDialog.addEventListener("click", (event) => { if (event.target === modDetailDialog) modDetailDialog.close(); });
    modDetailDialog.addEventListener("close", () => { if (!modDetailDialog.open) modDetailRequest += 1; });
    $("deleteModConfirmInput").addEventListener("input", () => {
      $("deleteModError").hidden = true;
      updateDeleteConfirmState();
    });
    $("deleteModConfirmBtn").addEventListener("click", confirmDeleteMod);
    $("deleteModClose").addEventListener("click", () => { if (!deleteModBusy) deleteModDialog.close(); });
    $("deleteModCancel").addEventListener("click", () => { if (!deleteModBusy) deleteModDialog.close(); });
    deleteModDialog.addEventListener("close", () => { if (!deleteModBusy) { deleteModPreview = null; $("deleteModConfirmInput").value = ""; updateDeleteConfirmState(); } });
    $("dlOrganize").addEventListener("click", () => {
      closeDownloader();
      openOrganizer();
    });
    searchInput.addEventListener("input", applySearch);
    document.querySelectorAll("[data-nav]").forEach((button) => {
      button.addEventListener("click", () => {
        const target = button.dataset.nav;
        if (target === "downloader") openDownloader();
        else if (target === "crash") openCrashDialog();
        else switchView(target);
      });
    });
    $("modSearch").addEventListener("input", applyModFilters);
    $("modSchemeFilter").addEventListener("change", applyModFilters);
    $("modStatusFilter").addEventListener("change", applyModFilters);
    $("modSort").addEventListener("change", applyModFilters);
    $("modManagerList").addEventListener("click", (event) => {
      const infoButton = event.target.closest("[data-mod-details], .mm-thumb");
      if (infoButton) { openModDetail(infoButton.dataset.modDetails || infoButton.closest(".mm-item")?.dataset.modId); return; }
      const deleteButton = event.target.closest("[data-mod-delete]");
      if (deleteButton) { openDeleteModDialog(deleteButton.dataset.modDelete); return; }
      const toggle = event.target.closest("[data-mod-toggle]");
      if (toggle) { toggleMod(toggle.dataset.modToggle); return; }
      const locate = event.target.closest("[data-mm-locate]");
      if (locate) { locateConflictMod(locate.dataset.mmLocate); return; }
      const conflictButton = event.target.closest("[data-mm-conflict]");
      if (conflictButton) {
        const modId = conflictButton.dataset.mmConflict;
        const meta = conflictReport && conflictReport.mods && conflictReport.mods[modId];
        const rowById = new Map(modRows.map((m) => [m.id, m]));
        const live = (meta ? meta.conflicts : []).filter((c) => rowById.get(c.id)?.active && rowById.get(c.id)?.game_enabled);
        if (live.length && !conflictFocus) { focusConflictMods(modId, live); return; }
        const panel = $(`mm-conflicts-${modId}`);
        if (!panel) return;
        const willOpen = panel.hidden;
        panel.hidden = !willOpen;
        conflictButton.setAttribute("aria-expanded", String(willOpen));
        conflictButton.textContent = conflictButton.textContent.replace(willOpen ? "查看" : "收起", willOpen ? "收起" : "查看");
        return;
      }
      const button = event.target.closest("[data-mm-goto]");
      if (button) jumpToScheme(button.dataset.mmGoto);
    });
    $("modConflictBanner").addEventListener("click", (event) => {
      const action = event.target.closest("[data-conflict-action]");
      if (!action || action.disabled) return;
      if (action.dataset.conflictAction === "replace") resolveConflictFocus();
      else if (action.dataset.conflictAction === "force") forceEnableConflictFocus();
      else if (action.dataset.conflictAction === "cancel") clearConflictFocus(true);
    });
    $("modDlStart").addEventListener("click", startModDownload);
    for (const id of ["modDlUrl", "modDlFilename"]) {
      $(id).addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); startModDownload(); } });
    }
    $("modOpenInbox").addEventListener("click", () => openFolder("inbox"));
    $("modOpenOrganizer").addEventListener("click", openOrganizer);
    $("modOpenDownloader").addEventListener("click", openDownloader);
    $("wsRefreshBtn").addEventListener("click", async () => {
      if (workshopLoading) return;
      await loadWorkshop(true);
      if (workshopData && ["loading", "refreshing"].includes(workshopData.status)) showToast("正在刷新 Steam 资料", "本地卡片先保留，官方资料返回后会自动更新。");
    });
    $("wsGrid").addEventListener("click", (event) => {
      if (event.target.closest(".ws-pick")) return;
      const card = event.target.closest(".ws-card");
      if (!card) return;
      openWorkshopDetail(workshopItems().find((item) => item.id === card.dataset.wsId));
    });
    $("wsGrid").addEventListener("keydown", (event) => {
      if ((event.key === "Enter" || event.key === " ") && event.target.matches(".ws-card")) {
        event.preventDefault();
        openWorkshopDetail(workshopItems().find((item) => item.id === event.target.dataset.wsId));
      }
    });
    $("wsClose").addEventListener("click", () => workshopDialog.close());
    $("wsDetail").addEventListener("click", (event) => {
      const translate = event.target.closest("[data-ws-translate]");
      if (translate) { handleWorkshopTranslation(translate.dataset.wsTranslate, translate.dataset.wsCommentId || ""); return; }
      const retry = event.target.closest("[data-ws-rich-retry]");
      if (retry && activeWorkshopItem) loadWorkshopExtras(activeWorkshopItem, true);
    });
    $("workshopDialog").addEventListener("click", (event) => { if (event.target === workshopDialog) workshopDialog.close(); });
    $("wsSearchForm").addEventListener("submit", (event) => { event.preventDefault(); runWorkshopSearch(1); });
    $("wsSearchStatus").addEventListener("click", (event) => {
      const retry = event.target.closest("[data-ws-search-retry]");
      if (retry && !workshopSearchBusy && workshopData && workshopData.key_configured) runWorkshopSearch(Number(retry.dataset.wsSearchRetry) || 1);
    });
    $("wsSearchSort").addEventListener("change", () => { if (workshopSearch && !workshopSearchBusy) runWorkshopSearch(1); else if (!workshopSearchBusy) renderWorkshopSearch(); });
    $("wsSearchTimeRange").addEventListener("change", () => { if (workshopSearch && !workshopSearchBusy) runWorkshopSearch(1); });
    $("wsCategories").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-ws-category], button[data-ws-subcategory]");
      if (!button || button.disabled) return;
      if (button.dataset.wsCategory) selectWorkshopCategory(button.dataset.wsCategory, null);
      else selectWorkshopCategory(workshopSearchCategory, button.dataset.wsSubcategory);
    });
    $("wsPrev").addEventListener("click", () => { if (workshopSearch && workshopSearch.page > 1) runWorkshopSearch(workshopSearch.page - 1); });
    $("wsNext").addEventListener("click", () => { if (workshopSearch && workshopSearch.page < workshopSearch.pages) runWorkshopSearch(workshopSearch.page + 1); });
    $("wsSearchResults").addEventListener("click", (event) => {
      if (event.target.closest(".ws-pick")) return;
      const card = event.target.closest(".ws-card");
      if (card) openWorkshopDetail((workshopSearch && workshopSearch.items || []).find((item) => item.id === card.dataset.wsId));
    });
    $("wsSearchResults").addEventListener("keydown", (event) => {
      if ((event.key === "Enter" || event.key === " ") && event.target.matches(".ws-card")) {
        event.preventDefault();
        openWorkshopDetail((workshopSearch && workshopSearch.items || []).find((item) => item.id === event.target.dataset.wsId));
      }
    });
    for (const [gridId, scope] of [["wsGrid", "library"], ["wsSearchResults", "search"]]) {
      $(gridId).addEventListener("change", (event) => {
        const box = event.target.closest("input[data-ws-pick]");
        if (!box) return;
        const source = workshopBatchScope(scope);
        const item = source.items.find((entry) => entry.id === box.dataset.wsPick);
        if (!workshopDownloadable(item)) return;
        if (box.checked) source.picks.set(item.id, item);
        else source.picks.delete(item.id);
        box.closest(".ws-card")?.classList.toggle("is-picked", box.checked);
        renderWorkshopBatchBar(scope);
      });
    }
    document.querySelectorAll(".ws-batch").forEach((bar) => {
      bar.addEventListener("click", (event) => {
        const button = event.target.closest("[data-ws-batch-action]");
        if (!button || button.disabled) return;
        const scope = bar.dataset.wsBatchScope;
        if (button.dataset.wsBatchAction === "all") setAllWorkshopPicks(scope);
        else if (button.dataset.wsBatchAction === "clear") clearWorkshopPicks(scope);
        else if (button.dataset.wsBatchAction === "download") queueSelectedWorkshopItems(scope);
      });
    });
    $("wsKeyToggle").addEventListener("click", () => {
      $("wsKeyPanel").hidden = !$("wsKeyPanel").hidden;
      if (!$("wsKeyPanel").hidden) $("wsKeyInput").focus();
    });
    $("wsKeySave").addEventListener("click", saveWorkshopKey);
    $("wsKeyClear").addEventListener("click", clearWorkshopKey);
    $("wsKeyInput").addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); saveWorkshopKey(); } });
    $("wsLookupForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      if (workshopLookupBusy) return;
      const query = $("wsLookupInput").value.trim();
      const message = $("wsLookupMessage");
      if (!query) {
        message.hidden = false; message.className = "ws-lookup-message is-error";
        message.textContent = "请粘贴创意工坊页面链接或数字 ID。";
        $("wsLookupInput").focus();
        return;
      }
      workshopLookupBusy = true;
      $("wsLookupBtn").disabled = true;
      $("wsLookupBtn").textContent = "正在向 Steam 查询…";
      message.hidden = false; message.className = "ws-lookup-message is-loading";
      message.textContent = "正在通过 Steam 官方公开详情接口查询… 网络不稳时可能要等待十几秒。";
      try {
        const data = await api("/api/workshop/lookup", "POST", { query });
        workshopExtras.set(data.item.id, data.item);
        message.hidden = true;
        $("wsLookupInput").value = "";
        renderWorkshop();
        openWorkshopDetail(data.item);
        if (!workshopData) loadWorkshop(false);
      } catch (error) {
        message.hidden = false; message.className = "ws-lookup-message is-error";
        message.textContent = error.message || "无法查询这个工坊条目。";
        showToast("没有查到工坊模组", error.message || "请检查链接或稍后重试。", "error");
      } finally {
        workshopLookupBusy = false;
        $("wsLookupBtn").disabled = false;
        $("wsLookupBtn").textContent = "查询并查看";
      }
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "/" && !["INPUT", "TEXTAREA"].includes(document.activeElement.tagName) && !confirmDialog.open && !shutdownDialog.open && !organizeDialog.open) {
        event.preventDefault();
        if (activeView === "schemes") searchInput.focus();
        else if (activeView === "mods") $("modSearch").focus();
      }
    });
    $("shutdownBtn").addEventListener("click", () => { shutdownDialog.showModal(); });
    $("shutdownDialog").addEventListener("close", async () => {
      if (shutdownDialog.returnValue !== "confirm") return;
      try {
        const data = await api("/api/shutdown", "POST", {});
        shutDown = true;
        $("shutdownBtn").disabled = true;
        $("refreshBtn").disabled = true;
        $("downloadBtn").disabled = true;
        $("crashBtn").disabled = true;
        $("dlStart").disabled = true;
        $("dlCancel").disabled = true;
        $("disableBtn").disabled = true;
        grid.querySelectorAll("button").forEach((button) => { button.disabled = true; });
        showToast("管理器已关闭", data.message || "现在可以关闭此页面。");
        setGameBadge(null);
        $("gameBadgeText").textContent = "管理器服务已关闭";
      } catch (error) {
        showToast("关闭失败", error.message, "error");
      }
    });
  }

  async function poll() {
    if (busy || orgScanning || shutDown || document.hidden || confirmDialog.open || shutdownDialog.open || organizeDialog.open) return;
    try {
      const data = await api("/api/state");
      const sig = JSON.stringify(data.state);
      if (sig !== lastStateSignature) {
        renderState(data.state, true);
      }
      maybeAutoOrganizeAfterDownload();
    } catch (_) { /* a failed poll must not disturb an open dialog */ }
  }

  mountToolViews();
  wireEvents();
  const initialQuery = new URLSearchParams(window.location.search);
  const initialHash = window.location.hash.replace("#", "");
  const hasDeepLink = ["organizer", "downloader", "crash"].some((key) => initialQuery.get(key) === "1") ||
    (initialHash !== "schemes" && Boolean(VIEW_IDS[initialHash]));
  if (!hasDeepLink) switchView("schemes");
  refresh(false);
  loadAutoOrganizeSetting();
  refreshDownloadQueue(false);
  loadConflicts();
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) return;
    refreshDownloadQueue(true);
    maybeAutoOrganizeAfterDownload();
  });
  if (initialQuery.get("organizer") === "1") {
    window.setTimeout(openOrganizer, 350);
  }
  if (initialQuery.get("downloader") === "1") {
    window.setTimeout(openDownloader, 350);
  }
  if (initialQuery.get("crash") === "1") {
    window.setTimeout(openCrashDialog, 350);
  }
  if (VIEW_IDS[initialHash] && initialHash !== "schemes") {
    window.setTimeout(() => openMenuView(initialHash), 350);
  }
  window.addEventListener("hashchange", () => {
    const hash = window.location.hash.replace("#", "");
    if (VIEW_IDS[hash]) {
      if (hash === "downloader") openDownloader();
      else if (hash === "crash") openCrashDialog();
      else switchView(hash);
    }
  });
  window.setInterval(poll, 3500);
})();
