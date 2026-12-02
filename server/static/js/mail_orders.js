/** 邮件订单页面: 结构化查询指定发件人的邮件 (数据来自 mail_messages) */
const mqState = { page: 1, page_size: 20, total: 0, pages: 0, loading: false };

function esc(s) {
  return String(s == null ? "" : s).replace(/[<>&"]/g,
    c => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;" }[c]));
}

function fmtMoneyText(v) {
  const t = String(v || "").trim();
  return t ? "¥" + t : "—";
}

function mqParams() {
  const p = new URLSearchParams({
    page: mqState.page,
    page_size: mqState.page_size,
    keyword: (document.getElementById("mqKeyword").value || "").trim(),
    sku: (document.getElementById("mqSku").value || "").trim(),
    order_sn: (document.getElementById("mqOrder").value || "").trim(),
    sender: (document.getElementById("mqSender").value || "").trim(),
    date_from: document.getElementById("mqFrom").value || "",
    date_to: document.getElementById("mqTo").value || "",
  });
  return p.toString();
}

async function loadMailOrders() {
  const tbody = document.getElementById("mailTableBody");
  if (mqState.loading) return;
  mqState.loading = true;
  tbody.innerHTML = `<tr><td colspan="9" style="text-align:center; padding:36px; color:var(--text-muted);">⏳ 加载中...</td></tr>`;
  try {
    const res = await fetch("/api/mail/orders?" + mqParams());
    const body = await res.json();
    if (body.code !== 0) throw new Error(body.msg || "查询失败");
    const d = body.data || {};
    mqState.total = d.total || 0;
    mqState.pages = d.pages || 0;
    const rows = d.items || [];
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="9" style="text-align:center; padding:36px; color:var(--text-muted);">
        暂无数据，点右上角「📥 同步邮件」抓取指定发件人的邮件</td></tr>`;
    } else {
      tbody.innerHTML = rows.map(r => `
        <tr>
          <td style="font-size:0.74rem; color:#475569; text-align:center; white-space:nowrap;">${esc((r.received_at || "").slice(0, 16))}</td>
          <td style="max-width:118px; overflow:hidden; color:#334155;">
            <div style="font-size:0.74rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${esc(r.sender_name || "")}">${esc(r.sender_name || "—")}</div>
            <div style="color:#94a3b8; font-size:0.68rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${esc(r.sender_email || "")}">${esc(r.sender_email || "")}</div>
          </td>
          <td style="max-width:132px; overflow:hidden; font-size:0.74rem; text-align:left; text-overflow:ellipsis; white-space:nowrap;" title="${esc(r.sku || "")}">${esc(r.sku || "—")}</td>
          <td style="max-width:260px; overflow:hidden; font-size:0.76rem; color:#0f172a; text-overflow:ellipsis; white-space:nowrap;" title="${esc(r.product_title || r.subject || "")}">${esc(r.product_title || r.subject || "—")}</td>
          <td style="font-size:0.74rem; text-align:center; white-space:nowrap;">${r.order_sn ? `<span class="copy-chip" data-v="${esc(r.order_sn)}" onclick="copyMailValue(this)">${esc(r.order_sn)}</span>` : `<span style="color:#cbd5e1;">—</span>`}</td>
          <td style="font-size:0.74rem; text-align:center; white-space:nowrap;">${esc(r.item_condition || "—")}</td>
          <td style="font-size:0.76rem; text-align:center; ${Number(r.qty) > 1 ? "color:#dc2626; font-weight:700;" : ""}">${Number(r.qty) || 0}</td>
          <td style="font-size:0.74rem; text-align:right; white-space:nowrap;">${esc(fmtMoneyText(r.amount))}</td>
          <td style="font-size:0.74rem; text-align:right; white-space:nowrap; color:#64748b;">${esc(fmtMoneyText(r.tax))}</td>
          <td style="font-size:0.74rem; text-align:center; white-space:nowrap; color:#64748b;">${Number(r.points) || 0}</td>
          <td style="font-size:0.74rem; text-align:right; white-space:nowrap; color:#b45309;">${esc(fmtMoneyText(r.amazon_fee))}</td>
          <td style="font-size:0.74rem; text-align:right; white-space:nowrap; ${Number(r.net_profit) ? "color:#16a34a; font-weight:700;" : ""}">${esc(fmtMoneyText(r.net_profit))}</td>
          <td style="text-align:center; white-space:nowrap;"><a href="javascript:void 0" onclick="openMailDetail(${r.id})" style="color:#2563eb; font-size:0.76rem; text-decoration:none;">详情</a></td>
        </tr>`).join("");
    }
    const st = d.stats || {};
    document.getElementById("mqStats").innerText =
      `共 ${mqState.total} 封 · 涉及 SKU ${st.skus || 0} 个 · 订单 ${st.orders || 0} 个` +
      (st.latest ? ` · 最新 ${String(st.latest).slice(0, 16)}` : "");
    document.getElementById("mqPageInfo").innerText =
      `第 ${mqState.page} / ${Math.max(1, mqState.pages)} 页`;
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan="9" style="text-align:center; padding:30px; color:#dc2626;">读取失败: ${esc(e.message)}</td></tr>`;
  } finally {
    mqState.loading = false;
  }
}

function copyMailValue(el) {
  const v = el.dataset.v || "";
  if (!v) return;
  const done = () => { el.style.color = "#16a34a"; setTimeout(() => { el.style.color = ""; }, 800); };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(v).then(done).catch(() => {});
  }
}

async function ingestMail() {
  const btn = document.getElementById("mailIngestBtn");
  const hint = document.getElementById("mailSyncHint");
  btn.disabled = true;
  const old = btn.innerText;
  btn.innerText = "⏳ 同步中...";
  hint.innerText = "正在读取服务器与本地邮件库（首次较慢，约 1 分钟）…";
  try {
    const res = await fetch("/api/mail/ingest?limit=200&with_local=true", { method: "POST" });
    const body = await res.json();
    hint.innerText = body.msg || "同步完成";
    if (body.code === 0) {
      mqState.page = 1;
      await loadMailOrders();
    }
  } catch (e) {
    hint.innerText = "同步失败: " + e.message;
  } finally {
    btn.disabled = false;
    btn.innerText = old || "📥 同步邮件";
  }
}

async function openMailDetail(id) {
  const modal = document.getElementById("mailDetailModal");
  const body = document.getElementById("mailDetailBody");
  document.getElementById("mailDetailTitle").innerText = "邮件详情";
  document.getElementById("mailDetailSub").innerText = "加载中...";
  modal.style.display = "flex";
  body.innerHTML = "⏳ 加载中...";
  try {
    const res = await fetch(`/api/mail/orders/${id}`);
    const d = (await res.json()).data || {};
    document.getElementById("mailDetailTitle").innerText = d.subject || "邮件详情";
    document.getElementById("mailDetailSub").innerText =
      `${d.sender_name || ""} <${d.sender_email || ""}> · ${d.received_at || ""}`;
    const kv = (k, v) => `<div style="display:flex; gap:10px; padding:4px 0; border-bottom:1px dashed #e2e8f0;">
      <span style="width:72px; color:#64748b; font-size:0.76rem; flex:none;">${k}</span>
      <span style="font-size:0.8rem; color:#0f172a; flex:1; word-break:break-all;">${v || "—"}</span></div>`;
    body.innerHTML =
      kv("订单号", esc(d.order_sn)) +
      kv("SKU", esc(d.sku)) +
      kv("商品", esc(d.product_title)) +
      kv("商品状况", esc(d.item_condition)) +
      kv("数量", esc(d.qty)) +
      kv("价格", esc(d.amount ? "¥" + d.amount : "")) +
      kv("税费", esc(d.tax ? "¥" + d.tax : "")) +
      kv("授予的亚马逊积分", esc(d.points || "")) +
      kv("佣金", esc(d.amazon_fee ? "¥" + d.amazon_fee : "")) +
      kv("您的收益", d.net_profit ? `<span style="color:#16a34a; font-weight:700;">¥${esc(d.net_profit)}</span>` : "") +
      kv("来源", d.source === "local" ? "本地缓存" : "服务器 IMAP") +
      `<div style="margin-top:10px; font-size:0.78rem; font-weight:700; color:#334155;">正文</div>
       <pre style="white-space:pre-wrap; word-break:break-all; font-size:0.76rem; color:#334155;
         background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:10px; margin-top:6px;
         max-height:320px; overflow:auto;">${esc(d.body || "（无正文）")}</pre>`;
  } catch (e) {
    body.innerHTML = `<div style="color:#dc2626;">读取失败: ${esc(e.message)}</div>`;
  }
}

function closeMailDetail() {
  document.getElementById("mailDetailModal").style.display = "none";
}

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("mqSearchBtn").addEventListener("click", () => { mqState.page = 1; loadMailOrders(); });
  document.getElementById("mqResetBtn").addEventListener("click", () => {
    ["mqKeyword", "mqSku", "mqOrder", "mqSender", "mqFrom", "mqTo"].forEach(id => {
      const el = document.getElementById(id); if (el) el.value = "";
    });
    mqState.page = 1;
    loadMailOrders();
  });
  document.getElementById("mqPrevBtn").addEventListener("click", () => {
    if (mqState.page > 1) { mqState.page -= 1; loadMailOrders(); }
  });
  document.getElementById("mqNextBtn").addEventListener("click", () => {
    if (mqState.page < mqState.pages) { mqState.page += 1; loadMailOrders(); }
  });
  document.getElementById("mailIngestBtn").addEventListener("click", ingestMail);
  ["mqKeyword", "mqSku", "mqOrder", "mqSender"].forEach(id =>
    document.getElementById(id).addEventListener("keydown", e => {
      if (e.key === "Enter") { mqState.page = 1; loadMailOrders(); }
    }));
  loadMailOrders();
});
