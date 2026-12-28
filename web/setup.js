(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const token = document.querySelector('meta[name="manager-token"]').content;
  const pathUI = window.L4D2PathUI;
  let detected = null;
  let autoLibrary = "";
  let autoInbox = "";
  let checkSeq = 0;
  let checkTimer = null;
  function renderCandidates(list) {
    const select = $("setupCandidateList");
    select.innerHTML = "";
    if (!Array.isArray(list) || list.length < 2) { select.hidden = true; return; }
    list.forEach((item) => {
      const option = document.createElement("option");
      option.value = item.game_root;
      option.textContent = `${item.game_root}  —  ${item.source || "检测结果"}`;
      select.appendChild(option);
    });
    select.hidden = false;
    select.value = $("setupGameRoot").value.trim();
  }
  function derive(root) {
    const base = String(root || "").trim().replace(/[\\/]+$/, "");
    return { library: base ? `${base}\\L4D2模组方案库` : "", inbox: base ? `${base}\\L4D2新模组待导入` : "" };
  }
  function updateDerived(force = false, root = null) {
    const next = derive(root === null ? $("setupGameRoot").value : root);
    if (force || !$("setupLibraryRoot").value.trim() || $("setupLibraryRoot").value === autoLibrary) $("setupLibraryRoot").value = next.library;
    if (force || !$("setupInboxPath").value.trim() || $("setupInboxPath").value === autoInbox) $("setupInboxPath").value = next.inbox;
    autoLibrary = next.library; autoInbox = next.inbox;
  }
  function error(message) { $("setupError").textContent = message || ""; $("setupError").hidden = !message; }
  function showPathCheck(html, valid = null) {
    const box = $("setupPathCheck");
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
  function renderDiagnostics(value) {
    const wrap = $("setupDiagnostics");
    const html = pathUI ? pathUI.renderDiagnostics(value) : "";
    $("setupDiagnosticsBody").innerHTML = html;
    wrap.hidden = !html;
  }
  async function validatePath() {
    const raw = $("setupGameRoot").value;
    const seq = ++checkSeq;
    if (!raw.trim()) { showPathCheck(""); return; }
    try {
      const response = await fetch("/api/game/validate", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Manager-Token": token },
        body: JSON.stringify({ game_root: raw }),
      });
      const data = await response.json();
      if (seq !== checkSeq) return;
      if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`);
      showPathCheck(pathUI.renderCheck(data.check), data.check.valid);
      if (data.check.valid) updateDerived(false, data.check.root);
    } catch (err) {
      if (seq !== checkSeq) return;
      const message = pathUI ? pathUI.escapeHtml(err.message || String(err)) : "";
      showPathCheck(`<div class="game-check is-invalid"><div class="game-check-head is-bad"><span class="game-check-badge">!</span><strong>无法校验这个路径</strong></div><p class="game-check-hint">${message}</p></div>`, false);
    }
  }
  function schedulePathCheck(delay = 220) {
    window.clearTimeout(checkTimer);
    checkTimer = window.setTimeout(validatePath, delay);
  }
  async function loadStatus(manual = false) {
    try {
      const response = await fetch("/api/setup/status", { cache: "no-store" });
      const data = await response.json();
      $("setupVersion").textContent = `v${data.version || ""}`;
      if (data.initialized) { window.location.replace("/"); return; }
      detected = data.detected || {};
      if (!data.can_initialize) { error(data.catalog_error || "目录已存在但未初始化，请备份后重新解压。"); $("setupInitBtn").disabled = true; }
      const candidates = Array.isArray(detected.candidates) ? detected.candidates : [];
      if (detected.found) {
        $("setupGameRoot").value = detected.game_root;
        updateDerived(true);
        $("setupDetectedNote").textContent = candidates.length > 1
          ? `找到 ${candidates.length} 个安装位置，请确认选的是你实际启动的那一个（${detected.source}）`
          : `已自动找到（${detected.source}）`;
      } else {
        $("setupDetectedNote").textContent = manual ? "没有自动找到，请手动粘贴游戏根目录。" : "没有自动找到，请手动填写。";
      }
      renderCandidates(candidates);
      renderDiagnostics(detected);
      schedulePathCheck(0);
      error("");
    } catch (err) {
      $("setupDetectedNote").textContent = "";
      error(`读取管理器状态失败：${err.message || err}`);
    }
  }
  $("setupDetectBtn").addEventListener("click", async () => {
    $("setupDetectedNote").textContent = "正在自动检测…";
    await loadStatus(true);
  });
  $("setupGameRoot").addEventListener("input", () => {
    updateDerived(false);
    schedulePathCheck();
  });
  $("setupCandidateList").addEventListener("change", () => {
    $("setupGameRoot").value = $("setupCandidateList").value;
    updateDerived(false);
    schedulePathCheck(0);
  });
  $("setupInitBtn").addEventListener("click", async () => {
    error("");
    const body = { game_root: $("setupGameRoot").value.trim(), library_root: $("setupLibraryRoot").value.trim(), inbox_path: $("setupInboxPath").value.trim() };
    if (!body.game_root) { error("请填写 L4D2 游戏根目录。"); $("setupGameRoot").focus(); return; }
    $("setupInitBtn").disabled = true;
    $("setupWorking").textContent = "正在创建目录并校验游戏路径…";
    try {
      const response = await fetch("/api/setup/initialize", { method: "POST", headers: { "Content-Type": "application/json", "X-Manager-Token": token }, body: JSON.stringify(body) });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`);
      $("setupWorking").textContent = "初始化完成，正在进入管理器…";
      window.location.replace("/");
    } catch (err) {
      error(err.message || String(err));
      $("setupWorking").textContent = "";
      $("setupInitBtn").disabled = false;
    }
  });
  loadStatus(false);
})();
