(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const token = document.querySelector('meta[name="manager-token"]').content;
  let detected = null;
  let autoLibrary = "";
  let autoInbox = "";
  function derive(root) {
    const base = String(root || "").trim().replace(/[\\/]+$/, "");
    return { library: base ? `${base}\\L4D2模组方案库` : "", inbox: base ? `${base}\\L4D2新模组待导入` : "" };
  }
  function updateDerived(force = false) {
    const next = derive($("setupGameRoot").value);
    if (force || !$("setupLibraryRoot").value.trim() || $("setupLibraryRoot").value === autoLibrary) $("setupLibraryRoot").value = next.library;
    if (force || !$("setupInboxPath").value.trim() || $("setupInboxPath").value === autoInbox) $("setupInboxPath").value = next.inbox;
    autoLibrary = next.library; autoInbox = next.inbox;
  }
  function error(message) { $("setupError").textContent = message || ""; $("setupError").hidden = !message; }
  async function loadStatus(manual = false) {
    try {
      const response = await fetch("/api/setup/status", { cache: "no-store" });
      const data = await response.json();
      $("setupVersion").textContent = `v${data.version || ""}`;
      if (data.initialized) { window.location.replace("/"); return; }
      detected = data.detected || {};
      if (!data.can_initialize) { error(data.catalog_error || "目录已存在但未初始化，请备份后重新解压。"); $("setupInitBtn").disabled = true; }
      if (detected.found) {
        $("setupGameRoot").value = detected.game_root;
        updateDerived(true);
        $("setupDetectedNote").textContent = `已自动找到（${detected.source}）`;
      } else {
        $("setupDetectedNote").textContent = manual ? "没有自动找到，请手动粘贴游戏根目录。" : "没有自动找到，请手动填写。";
      }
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
  $("setupGameRoot").addEventListener("input", () => updateDerived(false));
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
