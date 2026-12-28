(() => {
  "use strict";
  const KIND_LABELS = {
    root: "游戏根目录",
    left4dead2_folder: "left4dead2 文件夹",
    addons_folder: "addons 文件夹",
    executable: "left4dead2.exe 文件",
  };

  function escapeHtml(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function kindLabel(kind) {
    return KIND_LABELS[kind] || "路径";
  }

  function factHtml(label, exists, missingText, warn = false) {
    const cls = exists ? "is-ok" : warn ? "is-warn" : "is-bad";
    const mark = exists ? "✓" : warn ? "—" : "✗";
    const text = exists ? "已找到" : missingText;
    return `<li class="game-check-fact ${cls}"><span>${escapeHtml(label)}</span><b>${mark} ${escapeHtml(text)}</b></li>`;
  }

  function renderCheck(check) {
    if (!check) return "";
    const valid = Boolean(check.valid);
    const issues = Array.isArray(check.issues) ? check.issues : [];
    const warnings = Array.isArray(check.warnings) ? check.warnings : [];
    const kind = check.input_kind || "root";
    const normalized = kind !== "root";
    const parts = [];
    const heading = valid ? "可以使用：已识别到完整的 L4D2 游戏目录" : "还不可用：这不是有效的 L4D2 游戏目录";
    parts.push(`<div class="game-check-head ${valid ? "is-ok" : "is-bad"}"><span class="game-check-badge">${valid ? "✓" : "!"}</span><strong>${escapeHtml(heading)}</strong></div>`);
    parts.push(`<p class="game-check-kind">按“${escapeHtml(kindLabel(kind))}”识别${normalized ? "，已自动归一化到游戏根目录" : ""}</p>`);
    parts.push(`<p class="game-check-root"><span>游戏根目录</span><code>${escapeHtml(check.root || "")}</code></p>`);
    parts.push('<ul class="game-check-facts">');
    parts.push(factHtml("left4dead2.exe", Boolean(check.exe_exists), "缺少"));
    parts.push(factHtml("left4dead2 文件夹", Boolean(check.game_dir_exists), "缺少"));
    parts.push(factHtml("left4dead2\\addons", Boolean(check.addons_exists), "还不存在（初始化时会创建）", true));
    parts.push("</ul>");
    if (issues.length) {
      parts.push(`<ul class="game-check-issues">${issues.map((issue) => `<li>${escapeHtml(issue.message || issue.code)}</li>`).join("")}</ul>`);
    }
    if (warnings.length) {
      parts.push(`<ul class="game-check-warnings">${warnings.map((item) => `<li>${escapeHtml(item.message || item.code)}</li>`).join("")}</ul>`);
    }
    if (!valid && check.is_absolute === false) {
      parts.push('<p class="game-check-hint">请粘贴从资源管理器复制的完整路径，例如 C:\\Program Files (x86)\\Steam\\steamapps\\common\\Left 4 Dead 2；也支持直接粘贴 left4dead2.exe、left4dead2 或 addons 的路径。</p>');
    } else if (!valid && check.root_exists) {
      parts.push('<p class="game-check-hint">如果这里确实是游戏目录，可在 Steam 中右键 Left 4 Dead 2 → 属性 → 已安装文件 → 验证游戏文件的完整性。也可以直接粘贴 left4dead2.exe 的完整路径。</p>');
    } else if (!valid) {
      parts.push('<p class="game-check-hint">目录不存在时请检查路径拼写；支持直接粘贴 left4dead2.exe、left4dead2 或 addons 的路径。</p>');
    }
    return `<div class="game-check ${valid ? "is-valid" : "is-invalid"}">${parts.join("")}</div>`;
  }

  function renderDiagnostics(detected) {
    const diag = detected && detected.diagnostics;
    if (!diag) return "";
    const attempts = Array.isArray(diag.attempts) ? diag.attempts : [];
    const checks = Array.isArray(diag.manifest_checks) ? diag.manifest_checks : [];
    const libraries = Array.isArray(diag.libraries) ? diag.libraries : [];
    const candidates = Array.isArray(detected.candidates) ? detected.candidates : [];
    const parts = [];
    const checked = Number(diag.checked) || 0;
    const valid = Number(diag.valid) || 0;
    const rejected = Number(diag.rejected) || 0;
    const duplicates = Number(diag.duplicates) || 0;
    parts.push(
      `<p class="game-diag-summary">已检查 <b>${checked}</b> 个位置：<b class="is-ok">${valid}</b> 个有效` +
      (rejected ? `、<b class="is-bad">${rejected}</b> 个不符合` : "") +
      (duplicates ? `、${duplicates} 个重复` : "") +
      `。Steam 库 ${libraries.length} 个，找到 ${Number(diag.manifests_found) || 0} 份 appmanifest_550.acf。</p>`
    );
    if (!libraries.length) {
      parts.push('<p class="game-diag-muted">没有读到 Steam 注册表或库配置；这次只检查了常见安装位置。</p>');
    }
    if (checks.length) {
      parts.push('<div class="game-diag-section"><h5>Steam 库与安装清单</h5><ul class="game-diag-list">');
      checks.forEach((check) => {
        let status;
        let cls;
        if (!check.exists) {
          status = "未找到 appmanifest_550.acf";
          cls = "is-muted";
        } else if (!check.parsed) {
          status = check.error || "清单无法解析";
          cls = "is-bad";
        } else {
          status = `已读取 installdir=${check.installdir}` +
            (check.stateflags ? `，StateFlags=${check.stateflags}${check.stateflags === "4" ? "（完整安装）" : ""}` : "");
          cls = "is-ok";
        }
        parts.push(`<li class="${cls}"><code>${escapeHtml(check.library || check.path)}</code><span>${escapeHtml(status)}</span></li>`);
      });
      parts.push("</ul></div>");
    }
    if (candidates.length) {
      parts.push('<div class="game-diag-section"><h5>可用的完整安装</h5><ul class="game-diag-list">');
      candidates.forEach((candidate) => {
        parts.push(`<li class="is-ok"><code>${escapeHtml(candidate.game_root)}</code><span>${escapeHtml(candidate.source || "")}</span></li>`);
      });
      parts.push("</ul></div>");
    }
    const rejectedAttempts = attempts.filter((attempt) =>
      attempt && attempt.status === "rejected" && (attempt.root_exists || attempt.kind === "manifest" || attempt.manifest));
    if (rejectedAttempts.length) {
      parts.push('<div class="game-diag-section"><h5>未通过校验的位置</h5><ul class="game-diag-list">');
      rejectedAttempts.forEach((attempt) => {
        const reasons = (attempt.issues || []).map((issue) => issue.message || issue.code).join("；") || "缺少必要条件";
        parts.push(`<li class="is-bad"><code>${escapeHtml(attempt.path)}</code><span>${escapeHtml(reasons)}</span></li>`);
      });
      parts.push("</ul></div>");
    }
    const quietAttempts = attempts.filter((attempt) =>
      attempt && attempt.status === "rejected" && !(attempt.root_exists || attempt.kind === "manifest" || attempt.manifest));
    if (quietAttempts.length) {
      parts.push(`<p class="game-diag-muted">另有 ${quietAttempts.length} 个常见回退位置不存在，已跳过。</p>`);
    }
    if (!detected.found) {
      parts.push('<p class="game-diag-empty">自动检测没有找到完整安装。可以检查上面未通过的清单/目录，或在输入框手动填写游戏根目录。</p>');
    }
    return parts.join("");
  }

  window.L4D2PathUI = Object.freeze({ escapeHtml, kindLabel, renderCheck, renderDiagnostics });
})();
