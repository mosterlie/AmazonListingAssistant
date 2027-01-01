/**
 * 系统管理 → 定时任务页签前端逻辑 (admin)
 * 当前任务: 每日自动发货 (开关 / 每日执行时间 / 剩余小时阈值) + 最近执行状态与日志
 */
(function () {
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, c =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function toast(msg, type) {
    if (typeof showToast === "function") { showToast(msg, type || "success"); return; }
    const t = document.createElement("div");
    t.className = `toast-msg toast-${type || "success"}`;
    t.innerText = msg;
    document.body.appendChild(t);
    setTimeout(() => t.remove(), 3500);
  }

  function statusText(s) {
    return {
      success: "成功", partial: "部分成功", failed: "失败",
      running: "执行中", empty: "无符合条件的订单",
    }[String(s || "")] || (s || "—");
  }

  function renderLogs(d) {
    const box = document.getElementById("autoShipLogsBox");
    if (!box) return;
    const logs = (d && d.logs) || [];
    if (!logs.length) {
      box.innerHTML = `<div style="padding:18px; text-align:center; color:#94a3b8; font-size:0.78rem;">暂无执行日志</div>`;
      return;
    }
    box.innerHTML = logs.map(l => {
      const ok = l.status === "success";
      const color = ok ? "#16a34a" : "#dc2626";
      const remain = Number(l.remaining_minutes);
      const remainTxt = Number.isFinite(remain)
        ? (remain < 0 ? `超时 ${Math.abs(remain)} 分钟` : `剩余 ${remain} 分钟`) : "";
      return `<div style="padding:8px 12px; border-bottom:1px solid #f1f5f9; font-size:0.78rem; line-height:1.55;">
        <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
          <span style="color:${color}; font-weight:700;">${ok ? "✅ 成功" : "❌ 失败"}</span>
          <b style="color:#0f172a;">${esc(l.order_sn)}</b>
          ${l.deadline_at ? `<span style="color:#64748b;">截止 ${esc(l.deadline_at)}</span>` : ""}
          ${remainTxt ? `<span style="color:${remain <= 0 ? "#dc2626" : "#b45309"}; font-weight:700;">${remainTxt}</span>` : ""}
          <span style="color:#94a3b8; margin-left:auto;">${esc((l.shipped_at || l.created_at || "").slice(0, 19))}</span>
        </div>
        <div style="color:#475569; margin-top:2px;">${esc(l.message || "")}${
          l.tracking_no ? ` · 运单号 <b>${esc(l.tracking_no)}</b>` : ""}</div>
      </div>`;
    }).join("");
  }

  function setBadge(enabled, running) {
    const el = document.getElementById("autoShipStateBadge");
    if (!el) return;
    if (running) {
      el.innerText = "⏳ 运行中";
      el.style.cssText = "background:#eff6ff; color:#1d4ed8; border-color:#bfdbfe;";
    } else if (enabled) {
      el.innerText = "🟢 已启用";
      el.style.cssText = "background:#f0fdf4; color:#15803d; border-color:#bbf7d0;";
    } else {
      el.innerText = "⚪ 已关闭";
      el.style.cssText = "background:#f1f5f9; color:#475569; border-color:#cbd5e1;";
    }
  }

  async function loadAutoShipStatus() {
    const hint = document.getElementById("autoShipConfigHint");
    const lastBox = document.getElementById("autoShipLastBox");
    try {
      const res = await fetch("/api/fulfillment/auto-ship/status", { cache: "no-store" });
      const b = await res.json();
      if (!res.ok || b.code !== 0) throw new Error(b.detail || b.msg || "读取失败");
      const d = b.data || {};
      const cfg = d.config || {};
      const enEl = document.getElementById("autoShipEnabledInput");
      const timeEl = document.getElementById("autoShipTimeInput");
      const hoursEl = document.getElementById("autoShipHoursInput");
      if (enEl) enEl.checked = cfg.enabled !== false;
      if (timeEl) timeEl.value = cfg.time || "20:30";
      if (hoursEl) hoursEl.value = cfg.hours != null ? cfg.hours : 5;
      setBadge(cfg.enabled !== false, !!d.running);
      if (hint) {
        hint.innerText = `当前符合条件（剩余 ≤ ${cfg.hours} 小时）的待发货订单：${d.matched_now || 0} 单`;
      }
      if (lastBox) {
        const last = d.last_run;
        if (!last) {
          lastBox.innerHTML = "尚未执行过自动发货" + (d.running ? " · ⏳ 当前正在执行…" : "");
        } else {
          const st = String(last.status || "");
          const color = st === "success" ? "#16a34a" : (st === "partial" ? "#b45309" : "#dc2626");
          lastBox.innerHTML = `<div><b>上次执行</b> ${esc(last.finished_at || last.started_at || "—")}
            · ${last.trigger === "scheduled" ? "定时" : "手动"}
            · <b style="color:${color};">${esc(statusText(st))}</b></div>
            <div>共 <b>${last.total || 0}</b> 单 · 成功 <b style="color:#16a34a;">${last.success || 0}</b> 单
            · 失败 <b style="color:#dc2626;">${last.failed || 0}</b> 单${
              last.message ? ` · ${esc(last.message)}` : ""}</div>
            ${d.running ? `<div style="color:#0369a1;">⏳ 当前正在执行…</div>` : ""}`;
        }
      }
      const lr = await fetch("/api/fulfillment/auto-ship/logs?limit=30", { cache: "no-store" });
      const lb = await lr.json();
      if (lr.ok && lb.code === 0) renderLogs(lb.data || {});
    } catch (e) {
      if (hint) hint.innerText = "定时任务配置加载失败: " + (e.message || "未知错误");
    }
  }

  async function saveAutoShipConfig() {
    const enEl = document.getElementById("autoShipEnabledInput");
    const timeEl = document.getElementById("autoShipTimeInput");
    const hoursEl = document.getElementById("autoShipHoursInput");
    const btn = document.getElementById("autoShipSaveBtn");
    const enabled = !!(enEl && enEl.checked);
    const time = String((timeEl && timeEl.value) || "").trim();
    const hoursRaw = String((hoursEl && hoursEl.value) || "").trim();
    if (!/^\d{2}:\d{2}$/.test(time)) {
      toast("请选择有效的每日执行时间", "error");
      return;
    }
    const hours = Number(hoursRaw);
    if (!isFinite(hours) || hours <= 0 || hours > 240) {
      toast("剩余发货时间阈值需为 0~240 之间的数字", "error");
      return;
    }
    if (btn) { btn.disabled = true; btn.innerText = "⏳ 保存中…"; }
    try {
      const res = await fetch("/api/fulfillment/auto-ship/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled, time, hours }),
      });
      const b = await res.json().catch(() => ({}));
      if (!res.ok || b.code !== 0) throw new Error(b.detail || b.msg || "保存失败");
      toast(b.msg || "自动发货配置已保存", "success");
      await loadAutoShipStatus();
    } catch (e) {
      toast("保存失败: " + (e.message || "未知错误"), "error");
    } finally {
      if (btn) { btn.disabled = false; btn.innerText = "💾 保存配置"; }
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const tab = document.querySelector('.settings-nav-item[data-tab="scheduled"]');
    if (tab) tab.addEventListener("click", loadAutoShipStatus);
    document.getElementById("autoShipRefreshBtn")?.addEventListener("click", loadAutoShipStatus);
    document.getElementById("autoShipSaveBtn")?.addEventListener("click", saveAutoShipConfig);
    loadAutoShipStatus();
  });

  window.loadAutoShipStatus = loadAutoShipStatus;
  window.saveAutoShipConfig = saveAutoShipConfig;
})();
