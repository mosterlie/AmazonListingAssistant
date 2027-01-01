/**
 * 订单管理页面逻辑 (妙手订单包裹)
 * - 列表: /api/orders (分页 + 关键词/状态/店铺/平台/时间筛选)
 * - 详情: /api/orders/{id} (含商品明细)
 * - 同步: /api/orders/sync (按状态 + 时间范围拉取, 需 order:sync 权限)
 */
const orderState = {
  page: 1, page_size: 50, total: 0, pages: 0, loading: false,
  selected: new Set(),   // 批量选择: 订单 id (跨页保留)
  rows: [],              // 当前页数据 (履约模式下附带 fm_docs)
};
let orderStatusOptions = [];

const ORDER_STATUS_STYLE = {
  unpaid: { bg: "#fef3c7", color: "#b45309", text: "未付款" },
  wait_confirmed: { bg: "#fef9c3", color: "#a16207", text: "待审核" },
  wait_seller_send: { bg: "#ffedd5", color: "#c2410c", text: "待发货" },
  wait_receiver_confirm: { bg: "#dcfce7", color: "#15803d", text: "已发货" },   // 已发货=绿色
  finished: { bg: "#f0fdf4", color: "#15803d", text: "已完成" },
  cancelled: { bg: "#f1f5f9", color: "#64748b", text: "已关闭" },
  returned: { bg: "#fef2f2", color: "#dc2626", text: "已退款" },
  refunding: { bg: "#fdf2f8", color: "#be185d", text: "售后中" },
};

function escapeHtml(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, m => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[m]));
}

/* 初道轨迹描述可能带 HTML 实体 (如 &#8658; 配达完了), 展示/复制前先解码一次 */
function decodeEntities(s) {
  return String(s == null ? "" : s)
    .replace(/&#(\d+);/g, (m, d) => String.fromCharCode(Number(d)))
    .replace(/&#x([0-9a-f]+);/gi, (m, h) => String.fromCharCode(parseInt(h, 16)))
    .replace(/&(amp|lt|gt|quot|apos|nbsp);/gi, (m, n) => ({
      amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ",
    }[n.toLowerCase()]));
}

async function orderApi(url, options = {}) {
  const method = String((options && options.method) || "GET").toUpperCase();
  const maxAttempts = method === "GET" ? 3 : 1;   // 仅 GET 幂等请求自动重试网络抖动
  let resp = null;
  let netErr = null;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    try {
      resp = await fetch(url, { headers: { "Content-Type": "application/json" }, ...options });
      netErr = null;
      break;
    } catch (e) {
      netErr = e;
      if (attempt < maxAttempts) {
        await new Promise(r => setTimeout(r, 350 * attempt));   // 350ms / 700ms 退避后重试
      }
    }
  }
  if (netErr || !resp) {
    throw new Error("网络连接中断，请重试（" + ((netErr && netErr.message) || "Failed to fetch") + "）");
  }
  if (resp.status === 401) { window.location.href = "/login"; throw new Error("未登录"); }
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok || body.code !== 0) throw new Error(body.detail || body.msg || "请求失败");
  return body;
}

function statusChip(status, text) {
  const conf = ORDER_STATUS_STYLE[status] || { bg: "#f1f5f9", color: "#475569" };
  const label = text || conf.text || status || "—";
  // 已发货: 普通文字即可, 其余状态保持彩色胶囊
  if (status === "wait_receiver_confirm" || /已发货/.test(String(label))) {
    return `<span style="font-size:0.76rem; color:#334155;">${escapeHtml(label)}</span>`;
  }
  return `<span style="display:inline-block; padding:2px 9px; border-radius:9999px; font-size:0.72rem;
    font-weight:700; white-space:nowrap; background:${conf.bg}; color:${conf.color};">${escapeHtml(label)}</span>`;
}

function fmtMoney(amount, currency) {
  const n = Number(amount || 0);
  const cur = currency === "JPY" ? "JP¥" : (currency ? currency + " " : "");
  return `${cur}${n.toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
}

/* 人民币估算: 金额 ÷ 23 (悬停提示用) */
const CNY_RATE = 23;
function cnyTip(amount) {
  const cny = Number(amount || 0) / CNY_RATE;
  return `约 ¥${cny.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}（按 ${CNY_RATE} 汇率折算）`;
}

/* ───────── 单据附件 (采购单/采购发票/发货单/配送轨迹/签收单/物流发票/清关证明) ───────── */
/* 履约工作台模式下, 附件列改用履约素材分类 (数据来自 fm_* 体系) */
const FM_VARIANT = window.FM_VARIANT === "fulfillment";
const DOC_TYPES = FM_VARIANT ? [
  { key: "invoice_purchase", label: "采购发票", icon: "📄" },
  { key: "purchase_order_shot", label: "采购单截图", icon: "🧾" },
  { key: "transfer_voucher", label: "转账凭证", icon: "💳" },
  { key: "delivery_note", label: "发货单", icon: "📦" },
  { key: "receipt", label: "签收单", icon: "✍️" },
  { key: "invoice_forwarder", label: "货代发票", icon: "🚚" },
  { key: "tax_cert", label: "清关报税", icon: "🛃" },
] : [
  { key: "purchase_order", label: "采购单", icon: "🧾" },
  { key: "purchase_invoice", label: "采购发票", icon: "🧮" },
  { key: "delivery_note", label: "发货单", icon: "📦" },
  { key: "delivery_track", label: "配送轨迹", icon: "🛣️" },
  { key: "receipt", label: "签收单", icon: "✍️" },
  { key: "logistics_invoice", label: "物流发票", icon: "🚚" },
  { key: "customs_cert", label: "清关证明", icon: "🛃" },
];
const docState = { orderId: 0, docType: "", orderSn: "", selected: new Set() };

function docTypeMeta(key) {
  return DOC_TYPES.find(d => d.key === key) || { key: key, label: key, icon: "📎" };
}

/* 单元格: 未上传显示小「＋」; 已有附件则显示每份文件的超小预览 + 曲别针
   (曲别针点开详情: 查看/下载/批量下载/删除/继续上传) */
function docCell(o, key) {
  if (FM_VARIANT) {
    // 履约: 列表直接展示素材快照 (点击放大), 图标按钮进入素材详情
    const meta = docTypeMeta(key);
    const n = Number((o.fm_docs && o.fm_docs[key]) || 0);
    if (!n) return `<span class="fm-doc-none" title="${meta.label}：暂无">-</span>`;
    const previews = ((o.fm_doc_previews || {})[key]) || [];
    const thumbs = previews.map(p => `<img class="fm-doc-thumb" src="${escapeHtml(encodeURI(p.url))}" alt=""
      title="${escapeHtml(p.file_name || meta.label)}（点击放大）"
      data-full="${escapeHtml(encodeURI(p.url))}"
      onclick="openOrderImg(this.dataset.full)"
      onerror="this.style.display='none'">`).join("");
    return `<span class="order-doc-cell">${thumbs}<button type="button" class="fm-doc-icon"
      title="${meta.label} · ${n} 个文件（点击查看全部）"
      onclick="openFmMaterials(${o.fm_order_id || 0}, ${o.id}, '${escapeHtml(o.order_sn || "")}')">${meta.icon}<b>${n}</b></button></span>`;
  }
  const info = (o.docs && o.docs[key]) || {};
  const count = info.count || 0;
  const previews = info.previews || [];
  const meta = docTypeMeta(key);
  const sn = escapeHtml(o.order_sn || "");
  if (!count) {
    return `<button type="button" class="order-doc-add order-doc-add-xs"
      title="上传${meta.label}" onclick="pickOrderDoc(${o.id}, '${key}', '${sn}')">＋</button>`;
  }
  const thumbs = previews.map(p => `<img class="order-doc-mini" src="${escapeHtml(p.url)}" alt=""
      data-src="${escapeHtml(p.url)}" title="${escapeHtml(p.file_name || meta.label)}（点击预览）"
      onclick="openOrderImg(this.dataset.src, this.dataset.src)"
      onerror="this.style.display='none'">`).join("");
  const clipBtn = `<button type="button" class="order-doc-clip"
      title="${meta.label} · ${count} 个附件（查看详情 / 批量下载）"
      onclick="openOrderDocs(${o.id}, '${key}', '${sn}')">📎</button>`;
  return `<span class="order-doc-cell">${thumbs}${clipBtn}</span>`;
}

/* 文件类型徽标: 每种扩展名独立配色 (ext-<扩展名>), 一眼区分文件类型 */
const DOC_TYPE_EXTS = [
  "pdf", "doc", "docx", "xls", "xlsx", "csv", "txt",
  "jpg", "jpeg", "png", "webp", "gif", "bmp", "heic",
  "zip", "rar", "7z",
];

function docFileType(fileName) {
  const ext = (String(fileName || "").split(".").pop() || "").toLowerCase();
  const key = DOC_TYPE_EXTS.includes(ext) ? ext : "file";
  return { ext: key === "file" ? "FILE" : key.toUpperCase(), cls: `ext-${key}` };
}

function pickOrderDoc(orderId, docType, orderSn) {
  if (FM_VARIANT) {
    showToast("列表不支持直接上传附件，请在「补录」中统一上传素材", "error");
    return;
  }
  docState.orderId = orderId;
  docState.docType = docType;
  docState.orderSn = orderSn || "";
  const input = document.getElementById("orderDocInput");
  input.value = "";
  input.click();
}

async function uploadOrderDocs(fileList) {
  const files = [...(fileList || [])];
  if (!files.length || !docState.orderId) return;
  const fd = new FormData();
  fd.append("doc_type", docState.docType);
  files.forEach(f => fd.append("files", f));
  try {
    const resp = await fetch(`/api/orders/${docState.orderId}/docs`, { method: "POST", body: fd });
    if (resp.status === 401) { window.location.href = "/login"; return; }
    const body = await resp.json().catch(() => ({}));
    if (!resp.ok || body.code !== 0) throw new Error(body.detail || body.msg || "上传失败");
    showToast(body.msg || "上传成功", "success");
    await loadOrders();
    if (document.getElementById("orderDocModal").style.display === "flex") await renderDocList();
  } catch (e) {
    showToast("上传失败: " + e.message, "error");
  }
}

async function openOrderDocs(orderId, docType, orderSn) {
  if (FM_VARIANT) {
    // 履约: 附件列直接打开履约素材清单 (只读), 不再走订单附件弹窗
    const row = (orderState.rows || []).find(r => Number(r.id) === Number(orderId));
    return openFmMaterials(row && row.fm_order_id || 0, orderId, orderSn);
  }
  docState.orderId = orderId;
  docState.docType = docType;
  docState.orderSn = orderSn || "";
  docState.selected.clear();
  const meta = docTypeMeta(docType);
  document.getElementById("orderDocTitle").innerText = `${meta.icon} ${meta.label}`;
  document.getElementById("orderDocSub").innerText =
    (orderSn ? orderSn + " · " : "") + "支持图片 / PDF / Office 文档 / 压缩包，可上传多份";
  document.getElementById("orderDocModal").style.display = "flex";
  await renderDocList();
}

async function renderDocList() {
  const box = document.getElementById("orderDocBody");
  box.innerHTML = `<div style="text-align:center; padding:30px; color:#94a3b8;">⏳ 加载中...</div>`;
  try {
    const body = await orderApi(`/api/orders/${docState.orderId}/docs`);
    const docs = (body.data || []).filter(d => d.doc_type === docState.docType);
    if (!docs.length) {
      docState.selected.clear();
      box.innerHTML = `<div style="text-align:center; padding:30px; color:#94a3b8;">
        暂无文件，点击下方「＋ 上传文件」添加</div>`;
      syncDocSelectionUI();
      return;
    }
    // 已删除的文件从选择集中剔除
    const validIds = new Set(docs.map(d => d.id));
    [...docState.selected].forEach(id => { if (!validIds.has(id)) docState.selected.delete(id); });
    box.innerHTML = docs.map(d => {
      const t = docFileType(d.file_name);
      return `
      <div class="order-doc-item">
        <input type="checkbox" class="doc-row-check" value="${d.id}"
          ${docState.selected.has(d.id) ? "checked" : ""}
          style="width:15px; height:15px; cursor:pointer; flex-shrink:0;">
        <div class="order-doc-thumb${d.preview_url ? " order-doc-thumb-zoom" : ""}"
          ${d.preview_url
            ? `data-src="${escapeHtml(d.preview_url)}" data-dl="${escapeHtml(d.relative_url || "")}"
               title="点击放大预览" onclick="openOrderImg(this.dataset.src, this.dataset.dl)"`
            : ""}>
          ${d.preview_url
            ? `<img src="${escapeHtml(d.preview_url)}" alt=""
                 style="object-fit:${d.is_image ? "cover" : "contain"}; background:#fff;">`
            : `<span class="order-doc-ext-big ${t.cls}">${t.ext}</span>`}
        </div>
        <div style="flex:1; min-width:0;">
          <div class="order-doc-name">
            <span class="order-doc-file">${escapeHtml(d.file_name)}</span>
            <span class="order-doc-ext ${t.cls}" title="文件类型">${t.ext}</span>
          </div>
          <div style="font-size:0.72rem; color:#94a3b8; margin-top:3px;">
            ${escapeHtml(d.size_text || "")} · ${escapeHtml((d.created_at || "").slice(0, 16))}</div>
        </div>
        <a class="btn btn-outline btn-sm" style="padding:3px 9px; font-size:0.72rem; text-decoration:none;"
          href="/api/orders/docs/${d.id}/download" target="_blank">下载</a>
        <button class="btn btn-outline btn-sm" type="button"
          style="padding:3px 9px; font-size:0.72rem; color:#dc2626; border-color:#fecaca;"
          onclick="deleteOrderDoc(${d.id})">删除</button>
      </div>`;
    }).join("");
    syncDocSelectionUI();
  } catch (e) {
    if (e.message !== "未登录") {
      box.innerHTML = `<div style="text-align:center; padding:30px; color:#dc2626;">
        加载失败: ${escapeHtml(e.message)}</div>`;
    }
  }
}

async function deleteOrderDoc(id) {
  if (!confirm("确定删除该附件吗？删除后文件不可恢复。")) return;
  try {
    const resp = await fetch(`/api/orders/docs/${id}`, { method: "DELETE" });
    const body = await resp.json().catch(() => ({}));
    if (!resp.ok || body.code !== 0) throw new Error(body.detail || body.msg || "删除失败");
    showToast("附件已删除", "success");
    docState.selected.delete(Number(id));
    await loadOrders();
    await renderDocList();
  } catch (e) {
    showToast("删除失败: " + e.message, "error");
  }
}

/* ───────── 附件批量选择 / 批量删除 ───────── */
function syncDocSelectionUI() {
  const bar = document.getElementById("orderDocToolbar");
  const countEl = document.getElementById("orderDocSelCount");
  const all = document.getElementById("orderDocCheckAll");
  const boxes = [...document.querySelectorAll("#orderDocBody .doc-row-check")];
  const count = docState.selected.size;
  if (bar) bar.style.display = boxes.length ? "flex" : "none";
  if (countEl) countEl.innerText = `已选 ${count} 个`;
  if (all) {
    all.checked = boxes.length > 0 && boxes.every(b => b.checked);
    all.indeterminate = boxes.some(b => b.checked) && !all.checked;
  }
}

async function batchDeleteOrderDocs() {
  const ids = [...docState.selected];
  if (!ids.length) { showToast("请先勾选要删除的附件", "error"); return; }
  if (!confirm(`确定删除选中的 ${ids.length} 个附件吗？删除后文件不可恢复。`)) return;
  try {
    const body = await orderApi("/api/orders/docs/batch-delete", {
      method: "POST",
      body: JSON.stringify({ ids }),
    });
    docState.selected.clear();
    showToast(body.msg || "已删除", "success");
    await renderDocList();
    await loadOrders();
  } catch (e) {
    showToast("批量删除失败: " + e.message, "error");
  }
}

function uploadMoreDocs() {
  if (!docState.orderId) return;
  const input = document.getElementById("orderDocInput");
  input.value = "";
  input.click();
}

/* 批量下载: 该订单该类型下全部附件打包为 zip */
function downloadDocsZip() {
  if (!docState.orderId || !docState.docType) return;
  const url = `/api/orders/${docState.orderId}/docs/zip?doc_type=${encodeURIComponent(docState.docType)}`;
  window.open(url, "_blank");
}

function closeOrderDocs() {
  document.getElementById("orderDocModal").style.display = "none";
}

/* ───────── 批量上传单据 (勾选多单 → 同一批文件写入每单的对应单据) ───────── */
const batchUploadState = { ids: [], picking: "", files: {} };
let batchUploading = false;

/* 同一文件去重键: 同名 + 同大小 + 同修改时间 */
function batchFileKey(f) {
  return `${f.name}__${f.size}__${f.lastModified}`;
}

function openBatchUpload() {
  const ids = [...orderState.selected];
  if (!ids.length) { showToast("请先勾选要上传的订单", "error"); return; }
  if (ids.length > 200) { showToast("单次最多批量上传 200 单，请减少勾选", "error"); return; }
  batchUploadState.ids = ids;
  batchUploadState.picking = "";
  batchUploadState.files = {};
  document.getElementById("orderBatchUploadSub").innerText =
    `已选 ${ids.length} 单 · 同一批文件会分别上传到这些订单的对应单据`;
  const prog = document.getElementById("orderBatchUploadProgress");
  prog.style.display = "none";
  prog.innerHTML = "";
  const btn = document.getElementById("orderBatchUploadStart");
  btn.disabled = false;
  btn.innerText = "开始上传";
  renderBatchUploadRows();
  document.getElementById("orderBatchUploadModal").style.display = "flex";
}

function renderBatchUploadRows() {
  const box = document.getElementById("orderBatchUploadRows");
  if (!box) return;
  box.innerHTML = DOC_TYPES.map(dt => {
    const files = batchUploadState.files[dt.key] || [];
    const chips = files.length
      ? `<div style="display:flex; flex-wrap:wrap; gap:4px;">${files.map((f, i) => `
          <span class="tag-badge" style="display:inline-flex; align-items:center; gap:4px; padding:1px 7px;
            border-radius:9999px; background:#eff6ff; color:#1d4ed8; border:1px solid #bfdbfe;
            font-size:0.68rem; max-width:260px;">
            <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(f.name)}</span>
            <span style="cursor:pointer; color:#64748b; font-weight:700;" title="移除"
              onclick="removeBatchFile('${dt.key}', ${i})">✕</span>
          </span>`).join("")}</div>`
      : `<span style="font-size:0.74rem; color:#94a3b8;">未选择文件</span>`;
    return `<div style="display:flex; align-items:flex-start; gap:10px; padding:8px 10px;
        border:1px solid #e2e8f0; border-radius:8px;">
      <span style="font-size:1.05rem; line-height:1.5; flex-shrink:0;">${dt.icon}</span>
      <div style="flex:1; min-width:0;">
        <div style="font-size:0.8rem; font-weight:700; color:#334155;">
          ${dt.label}
          ${files.length ? `<span style="color:#2563eb;">· ${files.length} 个文件</span>` : ""}
        </div>
        <div style="margin-top:4px;">${chips}</div>
      </div>
      <button class="btn btn-outline btn-sm" type="button"
        style="padding:2px 9px; font-size:0.72rem; flex-shrink:0;"
        onclick="pickBatchDocFiles('${dt.key}')">选择文件</button>
    </div>`;
  }).join("");
}

function pickBatchDocFiles(key) {
  batchUploadState.picking = key;
  const input = document.getElementById("orderBatchUploadInput");
  input.value = "";
  input.click();
}

function removeBatchFile(key, index) {
  const list = batchUploadState.files[key] || [];
  list.splice(index, 1);
  batchUploadState.files[key] = list;
  renderBatchUploadRows();
}

function clearBatchUpload() {
  batchUploadState.files = {};
  renderBatchUploadRows();
}

function closeBatchUpload() {
  if (batchUploading) { showToast("正在上传，请稍候…", "error"); return; }
  const modal = document.getElementById("orderBatchUploadModal");
  if (modal) modal.style.display = "none";
  batchUploadState.ids = [];
  batchUploadState.files = {};
  batchUploadState.picking = "";
}

async function startBatchUpload() {
  if (batchUploading) return;
  const ids = [...batchUploadState.ids];
  if (!ids.length) { showToast("请先勾选要上传的订单", "error"); return; }
  const tasks = DOC_TYPES.filter(dt => (batchUploadState.files[dt.key] || []).length);
  if (!tasks.length) { showToast("请先为至少一类单据选择文件", "error"); return; }

  const btn = document.getElementById("orderBatchUploadStart");
  const prog = document.getElementById("orderBatchUploadProgress");
  batchUploading = true;
  btn.disabled = true;
  btn.innerText = "⏳ 上传中...";
  prog.style.display = "block";

  let savedFiles = 0, okOrders = 0, failOrders = 0, errs = [];
  const retryTypes = [];        // 未完全成功的单据类型 (保留文件, 便于重试)
  for (let i = 0; i < tasks.length; i += 1) {
    const dt = tasks[i];
    prog.innerHTML = `正在上传「${dt.icon} ${dt.label}」（${i + 1}/${tasks.length}）…`;
    const fd = new FormData();
    fd.append("order_ids", ids.join(","));
    fd.append("doc_type", dt.key);
    (batchUploadState.files[dt.key] || []).forEach(f => fd.append("files", f));
    try {
      const resp = await fetch("/api/orders/docs/batch-upload", { method: "POST", body: fd });
      if (resp.status === 401) { window.location.href = "/login"; return; }
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok || body.code !== 0) throw new Error(body.detail || body.msg || "上传失败");
      const d = body.data || {};
      savedFiles += (d.saved || []).length;
      okOrders = Math.max(okOrders, d.ok_orders || 0);
      const failed = d.failed || [];
      failed.forEach(x => {
        failOrders += 1;
        errs.push(`${dt.label} #${x.order_id}: ${x.reason || "失败"}`);
      });
      if (failed.length) retryTypes.push(dt.key);
      else delete batchUploadState.files[dt.key];   // 该类全部成功: 清空, 避免重复上传
    } catch (e) {
      if (e.message === "未登录") return;
      errs.push(`${dt.label}: ${e.message}`);
      retryTypes.push(dt.key);
    }
  }

  batchUploading = false;
  btn.disabled = false;
  btn.innerText = "开始上传";

  const parts = [`已上传 ${savedFiles} 个文件`];
  if (okOrders) parts.push(`覆盖 ${okOrders} 单`);
  if (failOrders) parts.push(`${failOrders} 单失败`);
  const msg = parts.join("，");
  const hasErr = errs.length > 0;
  prog.innerHTML = `${hasErr ? "⚠️" : "✅"} ${escapeHtml(msg)}` + (hasErr
    ? `<div style="margin-top:4px; color:#b45309;">${escapeHtml(errs.slice(0, 6).join("；"))}${
      errs.length > 6 ? ` 等 ${errs.length} 项` : ""}</div>`
    : "");
  showToast(msg, hasErr ? "error" : "success");

  await loadOrders();
  if (retryTypes.length) renderBatchUploadRows();   // 失败的类型保留文件, 供修正后重试
  else setTimeout(() => { if (!batchUploading) closeBatchUpload(); }, 1200);
}

const batchUploadInputEl = document.getElementById("orderBatchUploadInput");
if (batchUploadInputEl) {
  batchUploadInputEl.addEventListener("change", function () {
    const key = batchUploadState.picking;
    if (!key) return;
    const list = batchUploadState.files[key] || [];
    const seen = new Set(list.map(batchFileKey));
    [...(this.files || [])].forEach(f => {
      const k = batchFileKey(f);
      if (seen.has(k)) return;
      seen.add(k);
      list.push(f);
    });
    batchUploadState.files[key] = list;
    renderBatchUploadRows();
  });
}

const orderDocInputEl = document.getElementById("orderDocInput");
if (orderDocInputEl) {
  orderDocInputEl.addEventListener("change", function () {
    uploadOrderDocs(this.files);
  });
}

/* ───────────── 筛选项 / 统计 ───────────── */
async function loadOrderFilters() {
  if (FM_VARIANT) {
    // 履约: 筛选项来自履约模块自身数据
    try {
      const body = await orderApi("/api/fulfillment/meta");
      const d = body.data || {};
      const statusSel = document.getElementById("orderStatus");
      // 默认视图不展示已关闭订单; 需要时显式选「已关闭」
      const opts = (d.order_statuses || []).slice();
      [["cancelled", "已关闭"], ["returned", "已退还"]].forEach(([code, text]) => {
        if (!opts.some(s => s.code === code)) opts.push({ code, text, count: 0 });
      });
      statusSel.innerHTML = `<option value="">全部状态（不含关闭/退还）</option>` +
        opts.map(s => `<option value="${escapeHtml(s.code)}">${escapeHtml(s.text)}${s.count ? `（${s.count}）` : ""}</option>`).join("");
      const shopSel = document.getElementById("orderShop");
      if (shopSel) {          // 店铺筛选已移除, 保留兼容 (旧模板)
        shopSel.innerHTML = `<option value="">全部店铺</option>` +
          (d.shops || []).map(n => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join("");
      }
    } catch (e) {
      /* 筛选项失败不影响列表 */
    }
    return;
  }
  try {
    const body = await orderApi("/api/orders/filters");
    const d = body.data || {};
    orderStatusOptions = d.status_options || [];

    const statusSel = document.getElementById("orderStatus");
    statusSel.innerHTML = `<option value="">全部状态（不含已关闭）</option>` + orderStatusOptions.map(s => {
      const conf = ORDER_STATUS_STYLE[s.value] || {};
      return `<option value="${s.value}">${escapeHtml(s.label || conf.text || s.value)}</option>`;
    }).join("");

    const shopSel = document.getElementById("orderShop");
    if (shopSel) {          // 店铺筛选已移除, 保留兼容 (旧模板)
      shopSel.innerHTML = `<option value="">全部店铺</option>` + (d.shops || []).map(s =>
        `<option value="${escapeHtml(s.shop_id)}">${escapeHtml(s.shop_name || s.shop_id)}</option>`).join("");
    }


    // 总数与各状态数量合并为「一块」汇总: 共 8 单 · 已发货 8 · 待发货 2
    const stats = d.stats || {};
    const parts = orderStatusOptions
      .filter(s => stats[s.value])
      .map(s => {
        const conf = ORDER_STATUS_STYLE[s.value] || {};
        return `<span style="color:${conf.color || "#475569"}; font-weight:700;">${escapeHtml(s.label)} ${stats[s.value]}</span>`;
      });
    const summary = `共 ${d.total || 0} 单` + (parts.length ? ` · ${parts.join(" · ")}` : "");
    document.getElementById("orderStatBar").innerHTML =
      `<span class="tag-badge" style="background:#f1f5f9; color:#475569; border:none; padding:3px 10px;
        white-space:normal; line-height:1.5;">${summary}</span>`;
  } catch (e) {
    if (e.message !== "未登录") showToast("加载筛选项失败: " + e.message, "error");
  }
}

/* ───────── 运单轨迹 (与运单管理同源: 初道 gettrack) ───────── */
const trackState = { orderId: 0, data: null, trackingNo: "" };

/* 轨迹状态徽标: 按关键词着色 (签收=绿 / 异常退回=红 / 运输派送=蓝 / 揽收=靛)
   opts.orderId 存在且未送达时, 点击可人工标记送达
   运单状态为空或 "-" (物流未回传) 同样可点, 这是人工标记送达的兜底场景 */
function trackChip(name, opts) {
  const o = opts || {};
  const s = String(name || "").trim();
  const noStatus = !s || s === "-";
  if (noStatus) {
    const label = `<span style="color:#cbd5e1;">${s ? escapeHtml(s) : "—"}</span>`;
    if (!o.orderId) return label;
    const sn = String(o.orderSn || "").replace(/['"\\]/g, "");
    return `<span style="cursor:pointer;" title="点击标记为已送达"
      onclick="confirmMarkDelivered(${Number(o.orderId)}, '${sn}')">${label}</span>`;
  }
  let bg = "#f1f5f9", color = "#475569";
  const done = /签收|妥投|已送达|投递成功|delivered|标记送达/i.test(s);
  const isMarked = /标记送达/.test(s);
  if (isMarked) { bg = "#dcfce7"; color = "#1d4ed8"; }   // 人工标记: 绿底蓝字, 区别于派送妥投
  else if (done) { bg = "#dcfce7"; color = "#15803d"; }
  else if (/退回|退件|退运|异常|失败|丢失|扣留|销毁|return|failed|exception|expired/i.test(s)) {
    bg = "#fef2f2"; color = "#dc2626";
  } else if (/派送|派件|运输|转运|已发出|出库|清关|离港|到港|到达|transit|out for delivery|departed|arrived/i.test(s)) {
    bg = "#eff6ff"; color = "#1d4ed8";
  } else if (/揽收|收寄|已收件|pick ?up|collected/i.test(s)) { bg = "#eef2ff"; color = "#4338ca"; }
  const style = `display:inline-block; padding:2px 9px; border-radius:9999px; font-size:0.72rem;
    font-weight:700; white-space:nowrap; background:${bg}; color:${color};`;
  if ((!done || isMarked) && o.orderId) {
    const sn = String(o.orderSn || "").replace(/['"\\]/g, "");
    const curDay = String(o.trackTime || "").slice(0, 10);
    return `<span style="${style} cursor:pointer;" title="${isMarked ? "点击修改送达日期" : "点击标记为已送达"}"
      onclick="confirmMarkDelivered(${Number(o.orderId)}, '${sn}', '${curDay}')">${escapeHtml(s)}</span>`;
  }
  return `<span style="${style}">${escapeHtml(s)}</span>`;
}

/* 运单状态下方的登记提示 (与状态胶囊分开渲染, 轨迹刷新时不会被覆盖)
   0 = 未在线登记 (红) / 2 = 在线缺信息 (橙, 文档里有单但缺国内单号) */
function unregInline(o) {
  const d = o || {};
  const reg = Number(d.online_registered);
  if (Number(d.online_unreg_ignored) || (reg !== 0 && reg !== 2)) return "";
  const oid = Number(d.id || 0);
  if (reg === 2) {
    return `<div class="unreg-inline" style="color:#f59e0b;"
      title="发货文档里有这个订单，但缺少国内单号等必要信息，点击可忽略该提醒"
      onclick="event.stopPropagation(); confirmDismissUnreg(${oid})">在线缺信息</div>`;
  }
  return `<div class="unreg-inline" title="发货文档（在线登记表）中没有这个订单，点击取消该提醒"
    onclick="event.stopPropagation(); confirmDismissUnreg(${oid})">未在线登记</div>`;
}

/* 取消「未在线登记」提醒: 确认后不再显示 (写入 fm_orders.online_unreg_ignored) */
function confirmDismissUnreg(orderId) {
  if (!orderId) return;
  const overlay = document.createElement("div");
  overlay.className = "custom-modal";
  overlay.style.zIndex = "10060";
  overlay.innerHTML = `
    <div class="custom-modal-backdrop"></div>
    <div class="custom-modal-dialog" style="max-width:420px;">
      <div class="custom-modal-header" style="padding:10px 16px !important;">
        <div style="display:flex; align-items:center; gap:8px;">
          <span style="font-size:1.1rem;">📋</span>
          <h3 style="margin:0; font-size:0.92rem; color:#0f172a; font-weight:700;">取消登记提醒</h3>
        </div>
      </div>
      <div class="custom-modal-body" style="padding:14px 16px !important; font-size:0.84rem;
        color:#334155; line-height:1.7;">
        确认后，该订单的「未在线登记 / 在线缺信息」提醒将不再显示。<br>
        <span style="color:#64748b; font-size:0.78rem;">此操作只隐藏提醒，不影响订单本身；后续同步也不会再提示该单。</span>
      </div>
      <div class="custom-modal-footer" style="padding:8px 16px !important;">
        <button class="btn btn-outline" type="button" data-cancel
          style="padding:5px 14px; font-size:0.82rem;">取消</button>
        <button class="btn btn-primary" type="button" data-ok
          style="padding:5px 16px; font-size:0.84rem;">确认取消提醒</button>
      </div>
    </div>`;
  document.body.appendChild(overlay);
  const close = () => overlay.remove();
  overlay.addEventListener("click", e => {
    if (e.target === overlay || e.target.closest("[data-cancel]")
        || e.target.closest(".custom-modal-backdrop")) close();
  });
  overlay.querySelector("[data-ok]").addEventListener("click", async function () {
    this.disabled = true;
    this.textContent = "处理中…";
    try {
      await orderApi(`/api/fulfillment/orders/${orderId}/dismiss-unreg`, { method: "POST" });
      close();
      showToast("已取消该提醒", "success");
      await loadOrders();
    } catch (e) {
      this.disabled = false;
      this.textContent = "确认取消提醒";
      if (e.message !== "未登录") showToast("操作失败：" + e.message, "error");
    }
  });
  return overlay;
}

/* 待发货: 店小秘剩余发货时间, 紧凑小红字 (精确到分钟, 超时前置「超」) */
function shipDeadlineInline(o) {
  const dl = String(o.ship_deadline_at || "").trim();
  if (!dl) return "";
  const end = new Date(dl.replace(/-/g, "/")).getTime();
  if (isNaN(end)) return "";
  const diff = end - Date.now();
  const leftMin = Math.max(0, Math.floor(Math.abs(diff) / 60000));
  const dLeft = Math.floor(leftMin / 1440);
  const hLeft = Math.floor((leftMin % 1440) / 60);
  const mLeft = leftMin % 60;
  // 紧凑展示: 1d10h23m / 10h23m / 42m
  const txt = dLeft > 0 ? `${dLeft}d${hLeft}h${mLeft}m`
    : hLeft > 0 ? `${hLeft}h${mLeft}m` : `${mLeft}m`;
  const over = diff <= 0;
  return `<div style="font-size:0.62rem; font-weight:700; line-height:1.2;
    color:${over ? "#dc2626" : "#ea580c"};"
    title="发货截止 ${escapeHtml(dl)}${over ? "（已超时）" : ""}">${over ? "超" : ""}${txt}</div>`;
}

function markToday() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/* 人工标记送达确认框 (与其他弹框同款样式); curDay 传入则视为修改已登记日期 */
function confirmMarkDelivered(orderId, orderSn, curDay) {
  if (!orderId) return;
  const editing = /^\d{4}-\d{2}-\d{2}$/.test(String(curDay || ""));
  const initDay = editing ? String(curDay) : markToday();
  const overlay = document.createElement("div");
  overlay.className = "custom-modal";
  overlay.style.zIndex = "10060";
  overlay.innerHTML = `
    <div class="custom-modal-backdrop"></div>
    <div class="custom-modal-dialog" style="max-width:430px;">
      <div class="custom-modal-header" style="padding:10px 16px !important;">
        <div style="display:flex; align-items:center; gap:8px;">
          <span style="font-size:1.15rem;">📦</span>
          <h3 style="margin:0; font-size:0.92rem; color:#0f172a; font-weight:700;">${editing ? "修改送达日期" : "标记为已送达"}</h3>
        </div>
      </div>
      <div class="custom-modal-body" style="padding:14px 16px !important; font-size:0.84rem;
        color:#334155; line-height:1.7;">
        ${editing
          ? `订单 <b>${escapeHtml(orderSn || "—")}</b> 已标记为送达，可修改登记的送达日期。<br>`
          : `订单 <b>${escapeHtml(orderSn || "—")}</b> 的物流信息尚未更新，实际已经送到了吗？<br>`}
        <span style="color:#64748b; font-size:0.78rem;">确认后运单状态将手工标记为「标记送达」，后续轨迹同步不会覆盖该状态。</span>
        <div style="display:flex; align-items:center; gap:8px; margin-top:12px;">
          <label style="font-size:0.8rem; color:#334155; white-space:nowrap;">送达日期</label>
          <input type="date" id="markDeliveredDate" class="form-input"
            value="${escapeHtml(initDay)}" max="${escapeHtml(markToday())}"
            style="flex:1; padding:6px 10px; font-size:0.82rem;">
        </div>
      </div>
      <div class="custom-modal-footer" style="padding:8px 16px !important;">
        <button class="btn btn-outline" type="button" data-cancel
          style="padding:5px 14px; font-size:0.82rem;">取消</button>
        <button class="btn btn-primary" type="button" data-ok
          style="padding:5px 16px; font-size:0.84rem;">${editing ? "保存日期" : "确认送达"}</button>
      </div>
    </div>`;
  document.body.appendChild(overlay);
  const close = () => overlay.remove();
  overlay.addEventListener("click", e => {
    if (e.target === overlay || e.target.closest("[data-cancel]")
        || e.target.closest(".custom-modal-backdrop")) close();
  });
  overlay.querySelector("[data-ok]").addEventListener("click", async function () {
    const dateEl = overlay.querySelector("#markDeliveredDate");
    const day = String((dateEl && dateEl.value) || "").trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) {
      showToast("请选择送达日期", "error");
      return;
    }
    this.disabled = true;
    this.textContent = "处理中…";
    try {
      await orderApi(FM_VARIANT
        ? `/api/fulfillment/orders/${orderId}/mark-delivered`
        : `/api/orders/${orderId}/mark-delivered`, {
          method: "POST", body: JSON.stringify({ delivered_date: day }),
        });
      close();
      showToast(`${editing ? "送达日期已更新" : "已标记为送达"}（${day}）`, "success");
      await loadOrders();
    } catch (e) {
      this.disabled = false;
      this.textContent = editing ? "保存日期" : "确认送达";
      if (e.message !== "未登录") showToast("标记失败：" + e.message, "error");
    }
  });
  return overlay;
}

/* ── 运单号跳转查询 (与运单管理页一致: 自动复制 + 打开对应网站) ── */
const SAGAWA_URL = "https://k2k.sagawa-exp.co.jp/p/sagawa/web/okurijoinput.jsp";

/* 是否佐川急便单号: 承运商命中, 或 日本目的地 + 12 位纯数字 (妙手尾程号特征) */
function isSagawaTracking(o) {
  const no = String(o.tracking_no || "").trim();
  const company = String(o.tracking_company || "");
  if (/佐川|sagawa/i.test(company)) return true;
  if (company) return false;
  return /^\d{12}$/.test(no) && String(o.dest_country || "").toUpperCase() === "JP";
}

/* 通用复制 (订单号/运单号等), 失败时退回 execCommand */
function copyTextValue(text, label) {
  const v = String(text || "").trim();
  if (!v) return;
  const tip = `${label || "内容"}: ${v}`;
  const done = () => showToast("已复制 " + tip);
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(v).then(done)
      .catch(() => fallbackCopyValue(v, tip));
  } else {
    fallbackCopyValue(v, tip);
  }
}

function fallbackCopyValue(v, tip) {
  const ta = document.createElement("textarea");
  ta.value = v;
  ta.style.cssText = "position:fixed; left:-9999px; top:0;";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  document.body.removeChild(ta);
  showToast(ok ? "已复制 " + tip : "复制失败，请手动选择", ok ? "success" : "error");
}

function copyTrackingNo(no) {
  copyTextValue(no, "运单号");
}

/* ── 国内快递识别: 单号前缀/公司名 → 百度搜索单号查轨迹 ── */
const baiduTrackUrl = n => `https://www.baidu.com/s?wd=${encodeURIComponent(n)}`;
const CN_CARRIERS = [
  { code: "yuantong", name: "圆通速递", test: n => /^YT\d{10,}$/i.test(n) },
  { code: "jtexpress", name: "极兔速递", test: n => /^JT\d{10,}$/i.test(n) },
  { code: "shunfeng", name: "顺丰速运", test: n => /^SF\d{10,}$/i.test(n) },
  { code: "debangwuliu", name: "德邦快递", test: n => /^(DPK|DOP)/i.test(n) },
  { code: "jd", name: "京东物流", test: n => /^(JD|JDV|JDX)\d+/i.test(n) },
  // 中国邮政: 国际/EMS 单号 AA123456789CN; 国内邮政快递包裹 96/98 开头 13 位纯数字 (如 9823963396343)
  { code: "youzhengguonei", name: "中国邮政",
    test: n => /^[A-Z]{2}\d{9}CN$/i.test(n) || /^(96|98)\d{11}$/.test(n) },
  { code: "baishiwuliu", name: "百世快递", test: n => /^(HTKY|BSHT)/i.test(n) },
  { code: "youshuwuliu", name: "优速快递", test: n => /^UC\d+/i.test(n) },
  { code: "tiantian", name: "天天快递", test: n => /^TT\d+/i.test(n) },
  { code: "kuayue", name: "跨越速运", test: n => /^KYE/i.test(n) },
  { code: "anne", name: "安能物流", test: n => /^ANE/i.test(n) },
  { code: "zhaijisong", name: "宅急送", test: n => /^ZJS/i.test(n) },
  // 申通: 773 开头的 15 位数字, 必须排在纯数字规则之前
  { code: "shentong", name: "申通快递", test: n => /^77[3-9]\d{12}$/.test(n) },
  { code: "yunda", name: "韵达速递", test: n => /^(31|43|45|46|50)\d{11,}$/.test(n) },
  { code: "zhongtong", name: "中通快递", test: n => /^(7[3-9]|68)\d{9,12}$/.test(n) },
  // 兜底: 纯数字但前缀无法区分(中通/申通/韵达重叠) → 百度搜索单号自动识别承运商
  { code: "", name: "自动识别", test: n => /^\d{10,16}$/.test(n) },
];

/* 返回 {code, name, url}: 按单号前缀识别快递公司, 统一跳百度搜索单号查轨迹 */
function resolveCnCarrier(no, company) {
  const s = String(no || "").trim();
  const cp = String(company || "").trim();
  const byName = cp
    ? CN_CARRIERS.find(c => cp.includes(c.name) || cp.includes(c.name.slice(0, 2)))
    : null;
  const hit = byName || CN_CARRIERS.find(c => c.test(s));
  if (!hit) {
    return { code: "", name: "快递查询", url: baiduTrackUrl(s) };
  }
  return { code: hit.code, name: hit.name, url: baiduTrackUrl(s) };
}

/* 国内单号 + 查询按钮 (按钮上直接显示快递公司简称, 不使用悬停提示) */
function cnTrackingCell(no, company) {
  const s = String(no || "").trim();
  if (!s) return "";
  const c = resolveCnCarrier(s, company);
  const short = c.name.replace(/^中国/, "").replace(/(速递|快递|速运|物流)$/, "") || c.name;
  return `<span class="copy-chip" data-v="${escapeHtml(s)}"
      style="cursor:pointer;" onclick="copyTextValue(this.dataset.v, '国内单号')"
      >${escapeHtml(s)}</span><a class="mini-tag" href="${escapeHtml(c.url)}"
      target="_blank" rel="noopener"
      onclick="copyTextValue('${escapeHtml(s)}', '国内单号')">${escapeHtml(short)} ↗</a>`;
}

/* 上一次运单号 (人工修改前的值): 灰色删除线显示在当前单号下方 */
function prevTrackingLine(o) {
  const prev = String(o.prev_tracking_no || "").trim();
  const cur = String(o.tracking_no || "").trim();
  if (!prev || prev === cur) return "";
  return `<div style="font-size:0.68rem; color:#94a3b8; text-decoration:line-through;
    margin-top:2px; max-width:96px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;"
    title="${escapeHtml(prev)}">${escapeHtml(prev)}</div>`;
}

/* 运单号单元格右侧的跳转图标: 自动复制单号并打开对应查询网站 */
function trackJumpCell(o) {
  const no = String(o.tracking_no || "").trim();
  if (!no) return `<span style="color:#cbd5e1;">—</span>`;
  const sagawa = isSagawaTracking(o);
  return `<div class="cell-flex"><span class="copy-chip" data-v="${escapeHtml(no)}"
      title="${escapeHtml(no)}（点击复制运单号）"
      onclick="copyTrackingNo(this.dataset.v)">${escapeHtml(no)}</span>
    <button class="mini-tag" type="button" data-no="${escapeHtml(no)}"
      data-site="${sagawa ? "sagawa" : "track17"}"
      title="${sagawa ? "佐川急便" : "17TRACK"} 查询轨迹（自动复制单号）"
      onclick="jumpTrackingSite(this)">↗</button></div>`;
}

function jumpTrackingSite(btn) {
  const no = btn.dataset.no || "";
  if (!no) return;
  const url = btn.dataset.site === "sagawa"
    ? SAGAWA_URL
    : "https://t.17track.net/zh-cn#nums=" + encodeURIComponent(no);
  copyTrackingNo(no);
  window.open(url, "_blank");
}

/* 合单标记: 同一运单号下还有别的订单时, 状态旁只显示数量, 悬停列出合并的 amazon 订单号 */
function mergeChip(o) {
  const list = Array.isArray(o.merged_orders) ? o.merged_orders : [];
  if (!list.length) return "";
  const shown = list.slice(0, 5).join("、");
  const tip = `与 ${shown}${list.length > 5 ? ` 等 ${list.length} 单` : ""} 共用运单号 `
    + `${o.tracking_no || ""}（点击复制合并的订单号）`;
  return `<span title="${escapeHtml(tip)}" data-v="${escapeHtml(list.join(", "))}"
    onclick="copyTextValue(this.dataset.v, '合并订单号')"
    style="display:inline-block; margin-left:4px; padding:0 5px; border-radius:9999px;
    font-size:0.66rem; font-weight:700; background:#ede9fe; color:#6d28d9; white-space:nowrap;
    cursor:pointer;">${list.length}</span>`;
}

/* 补录状态: 采购日期 / 国内包裹数 / 国内单号 三项齐全才算已补录; 点击打开补录弹窗 */
function isSupplemented(o) {
  return !!(String(o.purchase_date || "").trim()
    && Number(o.domestic_package_count || 0) > 0
    && String(o.domestic_tracking_no || "").trim());
}

/* 轨迹接口按妙手订单 id 查询: 履约页的数据主键是 fm_orders.id, 需用来源 id (src_id) */
function trackOrderId(o) {
  return FM_VARIANT ? Number(o.src_id || 0) : Number(o.id || 0);
}

/* 最新轨迹单元格: 单行截断 + 时间, 点击打开时间线弹窗 */
/* 采购时间: 优先取本月最早的一次采购 (多张采购单时时间最小的那个) */
function purchaseDateArg(o) {
  const now = new Date();
  const ym = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
  const all = (o.purchase_dates || [])
    .map(d => String(d || "").slice(0, 10)).filter(Boolean).sort();
  const thisMonth = all.filter(d => d.startsWith(ym));
  const pick = (thisMonth.length ? thisMonth : all)[0] || String(o.purchase_date || "").slice(0, 10);
  return String(pick).replace(/[^\d-]/g, "");
}

/* 送达判定关键词 (配达完了 / 签收成功 / お届け完了 ...)
   注意: 不能用裸「配達/配达/受取」, 否则「配達中」「受取人不在」等未送达状态会被误判为已送达 */
const DELIVERED_RE = /签收|妥投|配达完了|配達完了|配達済み|お届け済み|お届け完了|受取済み|受取完了|delivered|已送达|投递成功|标记送达/i;
/* 轨迹停滞提醒阈值 (天, 含当天: 满 5 天即提醒) */
const TRACK_STALE_DAYS = 3;

/* 最新轨迹距今天数 (无法解析返回 null) */
function trackStaleDays(time) {
  const t = trackParseTime(time);
  if (isNaN(t)) return null;
  return Math.floor((Date.now() - t) / 86400000);
}

/* 亚马逊最迟送达日期动态标签: 距超期 <=2天 → 差n日; 已超期 → 已超期 */
function deliveryDeadlineState(raw) {
  const t = trackParseTime(raw);
  if (isNaN(t)) return null;
  const diff = t - Date.now();
  if (diff <= 0) return { overdue: true, days: 0, text: "已超期" };
  const days = Math.ceil(diff / 86400000);
  if (days > 2) return null;
  return { overdue: false, days, text: `差${days}天` };
}

function deliveryDeadlineTitle(raw, st) {
  return `亚马逊最迟送达 ${raw}` + (st ? (st.overdue ? "（已超期）" : `（${st.text}）`) : "");
}

/* 送达判定后返回标签 HTML (未送达且配置了最迟送达日期才渲染; 超过 2 天时隐藏待动态刷新) */
function deliveryTagHtml(o) {
  const raw = String((o && o.latest_delivery_at) || "").trim();
  if (!raw) return "";
  const desc = decodeEntities(String((o && o.track_desc) || "").trim());
  if (DELIVERED_RE.test(String((o && o.track_status_name) || "")) || DELIVERED_RE.test(desc)) return "";
  const st = deliveryDeadlineState(raw);
  const cls = st ? (st.overdue ? " overdue" : " due") : "";
  const tip = deliveryDeadlineTitle(raw, st);
  return `<span class="dl-badge js-dl-tag${cls}" data-dl="${escapeHtml(raw)}" title="${escapeHtml(tip)}"${
    st ? "" : ` style="display:none;"`}>${escapeHtml(st ? st.text : "")}</span>`;
}

/* 每分钟刷新动态标签 (跨过「差2日 → 差1日 → 已超期」阈值自动变化) */
function refreshDeliveryTags() {
  document.querySelectorAll(".js-dl-tag[data-dl]").forEach(el => {
    const raw = String(el.dataset.dl || "").trim();
    const st = deliveryDeadlineState(raw);
    el.className = "dl-badge js-dl-tag" + (st ? (st.overdue ? " overdue" : " due") : "");
    el.style.display = st ? "" : "none";
    el.textContent = st ? st.text : "";
    el.title = deliveryDeadlineTitle(raw, st);
  });
}
setInterval(refreshDeliveryTags, 10000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refreshDeliveryTags();
});
window.addEventListener("focus", refreshDeliveryTags);

function trackSummaryCell(o) {
  const desc = decodeEntities(String(o.track_desc || "").trim());
  const time = String(o.track_time || "").trim();
  const dlTag = deliveryTagHtml(o);
  // 无轨迹文本但配置了最迟送达日期时也保留占位, 便于超过 2 天后到期/超期时动态显示标签
  if (!desc && !time && !dlTag) return `<span style="color:#cbd5e1;">—</span>`;
  const oid = trackOrderId(o);
  const pdate = purchaseDateArg(o);
  // 超过阈值没有轨迹更新: 醒目标识; 已送达 / 已标记送达的订单不再提醒
  const statusDone = DELIVERED_RE.test(String(o.track_status_name || ""));
  const staleDays = time ? trackStaleDays(time) : null;
  const stale = !statusDone && !DELIVERED_RE.test(desc) && staleDays !== null
    && staleDays >= TRACK_STALE_DAYS;
  const tip = stale ? `已 ${staleDays} 天无轨迹更新` : "";
  const tags = `${dlTag}${stale
    ? `<span class="stale-badge" title="${escapeHtml(tip)}">停${staleDays}天</span>` : ""}`;
  return `<div class="track-summary${stale ? " stale" : ""}"${oid ? ` onclick="openOrderTrack(${oid}, '${pdate}', '${escapeHtml(String(o.tracking_no || ""))}')"` : ""}
      ${tip ? `title="${escapeHtml(tip)}"` : ""}>
    <div class="track-line">
      <div class="track-intl-desc" style="font-size:0.76rem; color:#334155; line-height:1.4; white-space:nowrap;
        overflow:hidden; text-overflow:ellipsis;">${escapeHtml(desc || "—")}</div>
      ${tags ? `<div class="track-badges">${tags}</div>` : ""}
    </div>
    ${time ? `<div style="font-size:0.68rem; color:#94a3b8; margin-top:2px;">🕐 ${escapeHtml(time)}</div>` : ""}
  </div>`;
}

/* 国内轨迹送达判定: 命中「已签收/已送达/他人代收/已由某人收取」等且不含未完成语义 */
function isCnTrackDelivered(desc) {
  const s = String(desc || "");
  if (/未签收|待签收|待代收|待送达|预计送达|将送达|派送中|运输中/.test(s)) return false;
  return /已签收|签收成功|签收人|已送达|已投递|投递成功|本人签收|代签收|代收|已由.{0,40}收取|已收取|已妥投|妥投|delivered/i.test(s);
}

/* 国内轨迹单元格: 独立列展示, 与最新轨迹(国际)分开 */
function domesticTrackSummaryCell(o) {
  const cnDesc = decodeEntities(String(o.domestic_track_desc || "").trim());
  const cnTime = String(o.domestic_track_time || "").trim();
  const cnNo = String(o.domestic_tracking_no || "").trim();
  const rowId = Number(o.fm_order_id || o.id || 0);
  if (cnDesc) {
    const done = isCnTrackDelivered(cnDesc);
    return `<div class="cn-track${done ? "" : " undelivered"}"${rowId
        ? ` onclick="openDomesticTrackModal(${rowId})"` : ""}
        title="国内轨迹：${escapeHtml(cnDesc)}（点击查看完整路径）">
        <div class="cn-track-desc" style="font-size:0.76rem; color:#0f172a; line-height:1.4; white-space:nowrap;
          overflow:hidden; text-overflow:ellipsis;">${
            done ? `<span class="cn-delivered-badge">已送达</span>`
                 : `<span class="cn-undelivered-badge">未送达</span>`}${escapeHtml(cnDesc)}</div>
        ${cnTime ? `<div style="font-size:0.68rem; color:#0f172a; margin-top:2px;">🕐 ${escapeHtml(cnTime)}</div>` : ""}
      </div>`;
  }
  if (cnNo) {
    return `<div class="cn-track cn-track-idle" title="点击操作列「同步国内轨迹」按钮，用无头浏览器查询百度轨迹">
        <div style="font-size:0.72rem; color:#0f172a; line-height:1.4;">未同步</div>
      </div>`;
  }
  return `<span style="color:#cbd5e1;">—</span>`;
}

/* 轨迹概览节点: 采购 → 快件电子信息已经收到 → 作业中心(无则第二个节点) → 最新轨迹 */
function trackSteps(details, purchaseDate) {
  const list = details || [];
  const descOf = t => decodeEntities((t && t.track_description) || "").trim();
  const latest = list[0] || null;                        // 轨迹按时间倒序, 第一条即当前
  // 仅有「快件电子信息」轨迹时才展示该节点, 没有则不额外增加
  const infoNode = list.find(t => /快件电子信息/.test(descOf(t)));
  const center = list.find(t => /作业中心/.test(descOf(t)))
    || (list.length > 1 ? list[list.length - 2] : null);  // 无该节点时默认取第二个节点

  const steps = [{ label: "采购", time: purchaseDate || "" }];
  const pushNode = (node, fallback) => {
    if (!node) return;
    const label = descOf(node) || fallback;
    const time = node.track_occur_date || "";
    if (steps.some(s => s.label === label && s.time === time)) return;
    steps.push({ label, time });
  };
  pushNode(infoNode, "快件电子信息已经收到");
  pushNode(center, "到达作业中心");
  pushNode(latest, "最新轨迹");

  // 未送达时追加「当前」节点并高亮, 表示仍在途 (没有任何轨迹时不加, 避免看起来像有轨迹)
  const delivered = DELIVERED_RE.test(descOf(latest) || "");
  if (latest && !delivered) {
    const now = new Date();
    const pad2 = n => String(n).padStart(2, "0");
    steps.push({
      label: "当前",
      time: `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())} ` +
            `${pad2(now.getHours())}:${pad2(now.getMinutes())}:00`,
      current: true,
    });
  }

  // 采购固定在第一位, 其余轨迹节点按时间升序
  const head = steps.shift();
  steps.sort((a, b) => String(a.time).localeCompare(String(b.time)));
  steps.unshift(head);
  steps.forEach((s, i) => {
    if (i === 0) { s.gap = ""; s.restTip = ""; return; }
    s.gap = daysBetween(steps[i - 1].time, s.time);
    const r = restDaysBetween(steps[i - 1].time, s.time);
    s.restTip = `含休息日 ${r.total}（节假日 ${r.holiday}、周末 ${r.weekend}）`;
  });
  return steps;
}

/* 两个时间之间的间隔 (用于横向进度条上方标注): 格式 2d5h */
function trackParseTime(v) {
  const t = String(v || "").trim();
  if (!t) return NaN;
  return new Date(t.replace(/-/g, "/")).getTime();
}

function daysBetween(a, b) {
  const t1 = trackParseTime(a), t2 = trackParseTime(b);
  if (isNaN(t1) || isNaN(t2)) return "";
  const hours = Math.max(0, Math.round((t2 - t1) / 3600000));
  const d = Math.floor(hours / 24);
  return d > 0 ? `${d}d${hours % 24}h` : `${hours % 24}h`;   // 当天不显示 0d
}

/* 法定节假日 (可维护): 国务院公布的放假日期 */
const CN_HOLIDAYS = new Set([
  "2025-01-01",
  "2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31", "2025-02-01", "2025-02-02", "2025-02-03", "2025-02-04",
  "2025-04-04", "2025-04-05", "2025-04-06",
  "2025-05-01", "2025-05-02", "2025-05-03", "2025-05-04", "2025-05-05",
  "2025-05-31", "2025-06-01", "2025-06-02",
  "2025-10-01", "2025-10-02", "2025-10-03", "2025-10-04", "2025-10-05", "2025-10-06", "2025-10-07", "2025-10-08",
  "2026-01-01", "2026-01-02", "2026-01-03",
  "2026-02-15", "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20", "2026-02-21",
  "2026-04-04", "2026-04-05", "2026-04-06",
  "2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04", "2026-05-05",
  "2026-06-19", "2026-06-20", "2026-06-21",
  "2026-09-25", "2026-09-26", "2026-09-27",
  "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04", "2026-10-05", "2026-10-06", "2026-10-07",
]);

/* 区间内的休息日: 法定节假日 + 周末 */
function restDaysBetween(a, b) {
  const t1 = trackParseTime(a), t2 = trackParseTime(b);
  if (isNaN(t1) || isNaN(t2) || t2 <= t1) return { total: 0, holiday: 0, weekend: 0 };
  const pad2 = n => String(n).padStart(2, "0");
  // 只统计中间完整跨越的日期: 不含起始日与结束日
  // 例: 5.1 18:00 → 5.4 22:00, 中间只有 5.2、5.3
  const cur = new Date(t1);
  cur.setHours(0, 0, 0, 0);
  cur.setDate(cur.getDate() + 1);
  const end = new Date(t2);
  end.setHours(0, 0, 0, 0);
  let holiday = 0, weekend = 0;
  while (cur < end) {
    const key = `${cur.getFullYear()}-${pad2(cur.getMonth() + 1)}-${pad2(cur.getDate())}`;
    const wd = cur.getDay();
    if (CN_HOLIDAYS.has(key)) holiday += 1;
    else if (wd === 0 || wd === 6) weekend += 1;
    cur.setDate(cur.getDate() + 1);
  }
  return { total: holiday + weekend, holiday, weekend };
}

/* 横向进度条: 最上方概览 (段与段之间标注间隔天数) */
function trackStepBar(details, purchaseDate) {
  const steps = trackSteps(details, purchaseDate);
  if (!steps.length) return "";
  return `<div class="wb-steps">${steps.map((s, i) => `
    <div class="wb-step ${i < steps.length - 1 ? "done" : ""}${s.current ? " current" : ""}">
      ${s.gap ? `<div class="wb-step-gap" data-tip="${escapeHtml(s.restTip || "")}">${escapeHtml(s.gap)}</div>` : ""}
      <div class="wb-step-dot"></div>
      <div class="wb-step-label">${escapeHtml(s.label)}</div>
      <div class="wb-step-time">${escapeHtml(String(s.time || "").slice(0, 16) || "—")}</div>
    </div>`).join("")}</div>`;
}

/* 轨迹查询成功后回填当前行 (状态 / 最新轨迹 / 更新时间), 免刷新整页 */
function patchTrackRow(orderId, d) {
  const tr = document.querySelector(`#orderTableBody tr[data-oid="${orderId}"]`)
    || document.querySelector(`#orderTableBody tr[data-src="${orderId}"]`);
  if (!tr) return;
  const st = tr.querySelector(".js-track-status");
  // 只更新状态胶囊, 不动「未在线登记」红字 (原来整格覆盖会把红字刷掉, 刷新后又出现)
  const chip = tr.querySelector(".js-track-chip");
  if (chip) {
    chip.innerHTML = trackChip(d.track_status_name, {
      orderId: Number(tr.dataset.oid || 0), orderSn: "",
    });
  }
  // 运单已上网/已流转: 「未在线登记」不再适用, 直接移除
  const unreg = tr.querySelector(".unreg-inline");
  if (unreg) {
    const s = String(d.track_status_name || "").trim();
    const stillPending = !s || s === "-" || s === "未上网" || s === "未收寄" || s === "待揽收";
    if (!stillPending) unreg.remove();
  }
  const desc = tr.querySelector(".js-track-desc");
  if (desc) {
    const current = (orderState.rows || []).find(r =>
      Number(r.id) === Number(orderId) || Number(r.src_id) === Number(orderId)) || null;
    if (current) {
      current.track_desc = d.last_track_desc || "";
      current.track_time = d.last_track_time || "";
      current.track_status_name = d.track_status_name || "";
    }
    desc.innerHTML = trackSummaryCell(Object.assign({
      id: FM_VARIANT ? 0 : orderId,
      src_id: FM_VARIANT ? orderId : 0,
      purchase_date: tr.dataset.purchase || "",
    }, current || {}, {
      track_desc: d.last_track_desc, track_time: d.last_track_time,
      // 必须带上最新运单状态, 否则「标记送达/派送妥投」判定失效, 停 N 天标签会重新冒出来
      track_status_name: d.track_status_name,
    }));
  }
  const at = tr.querySelector(".js-track-at");
  if (at) at.innerText = (d.track_refreshed_at || "").slice(0, 16) || "—";
}

/* 轨迹弹窗内的单号 (运单号/初岛号/跨境运单号): 统一样式, 点击复制 */
function trackNoItem(label, value) {
  const v = String(value || "").trim();
  if (!v) return "";
  return `${label} <b style="color:#0f172a; cursor:pointer;"
    data-v="${escapeHtml(v)}"
    onclick="copyTextValue(this.dataset.v, '${label}')">${escapeHtml(v)}</b>`;
}

async function openOrderTrack(orderId, purchaseDate, trackingNo) {
  if (!orderId) { showToast("该订单未关联妙手订单，暂无轨迹可查", "error"); return; }
  trackState.orderId = orderId;
  trackState.data = null;
  trackState.trackingNo = String(trackingNo || "").trim();
  const modal = document.getElementById("orderTrackModal");
  const sub = document.getElementById("orderTrackSub");
  const bodyEl = document.getElementById("orderTrackBody");
  if (!modal || !bodyEl) return;
  sub.innerText = "正在查询初道轨迹...";
  bodyEl.innerHTML = `<div style="text-align:center; padding:34px; color:#94a3b8;">⏳ 查询中...</div>`;
  // 17TRACK 按钮不随加载状态变化: 有预置运单号即可直接查
  const jumpBtn = document.getElementById("orderTrackJumpBtn");
  if (jumpBtn) {
    jumpBtn.dataset.loading = "";
    jumpBtn.innerText = "↗ 17TRACK 查询";
    jumpBtn.disabled = !trackState.trackingNo;
  }
  modal.style.display = "flex";
  try {
    const res = await orderApi(`/api/orders/${orderId}/track`);
    const d = res.data || {};
    trackState.data = d;
    const crossNo = String(d.channel_hawbcode || "").trim();
    const sgInfo = d.sagawa || {};
    sub.innerHTML = [
      trackNoItem("运单号", d.tracking_no),
      trackNoItem("初岛号", d.chudao_no === d.tracking_no ? "" : d.chudao_no),
      trackNoItem("跨境运单号", crossNo),
      d.track_status_name ? trackChip(d.track_status_name) : "",   // 与列表「运单状态」列同为彩色胶囊
      d.tracking_company ? escapeHtml(d.tracking_company) : "",
      d.receiver_city ? `📍 ${escapeHtml(d.receiver_city)}` : "",
      sgInfo.found ? `<span style="display:inline-block; padding:2px 8px; border-radius:9999px;
        background:#fef3c7; color:#92400e; font-size:0.72rem; font-weight:700;"
        title="佐川官网实时轨迹">佐川 ${escapeHtml(sgInfo.status || "")}${
          sgInfo.status_zh ? "（" + escapeHtml(sgInfo.status_zh) + "）" : ""}</span>`
        : (sgInfo.status === "該当なし" ? `<span style="display:inline-block; padding:2px 8px;
            border-radius:9999px; background:#f1f5f9; color:#64748b; font-size:0.72rem;"
            title="佐川官网暂无该单号数据">佐川 該当なし</span>` : ""),
    ].filter(Boolean).join(" · ") || "—";
    if (jumpBtn) {
      jumpBtn.disabled = !(crossNo || d.tracking_no || trackState.trackingNo);
    }
    patchTrackRow(orderId, d);

    const details = d.details || [];
    const stepBar = trackStepBar(details, purchaseDate);
    const transit = transitSummary(details, purchaseDate);
    const transitBar = transit
      ? `<div class="wb-transit ${transit.delivered ? "done" : "doing"}">${escapeHtml(transit.text)}</div>`
      : "";
    if (!details.length) {
      bodyEl.innerHTML = `${transitBar}${stepBar}<div style="text-align:center; padding:34px; color:#94a3b8;">
        该运单暂无轨迹记录${d.last_track_desc ? `<div style="margin-top:8px; color:#64748b; font-size:0.82rem;">${escapeHtml(decodeEntities(d.last_track_desc))}</div>` : ""}</div>`;
      return;
    }
    bodyEl.innerHTML = transitBar + stepBar + `<div class="wb-timeline">` + details.map((t, i) => `
      <div class="wb-timeline-item">
        <div class="wb-timeline-time">🕐 ${escapeHtml(t.track_occur_date || "")}${t.track_location ? " · " + escapeHtml(t.track_location) : ""}
          ${i === 0 ? `<span style="display:inline-block; margin-left:6px; padding:0 6px; border-radius:9999px;
            background:#dbeafe; color:#1d4ed8; font-size:0.66rem; font-weight:700;">最新</span>` : ""}</div>
        <div class="wb-timeline-desc">${t.track_source === "sagawa"
          ? `<span style="display:inline-block; margin-right:5px; padding:0 5px; border-radius:4px;
              background:#fef3c7; color:#92400e; font-size:0.66rem; font-weight:700;">佐川</span>` : ""}${escapeHtml(decodeEntities(t.track_description) || "—")}</div>
      </div>`).join("") + `</div>`;
  } catch (e) {
    if (e.message === "未登录") return;
    sub.innerText = "查询失败";
    if (jumpBtn) {
      jumpBtn.dataset.loading = "";
      jumpBtn.innerText = "↗ 17TRACK 查询";
      jumpBtn.disabled = true;
    }
    bodyEl.innerHTML = `<div style="text-align:center; padding:34px; color:#dc2626;">❌ 轨迹查询失败: ${escapeHtml(e.message)}</div>`;
  }
}

function closeOrderTrack() {
  const modal = document.getElementById("orderTrackModal");
  if (modal) modal.style.display = "none";
  trackState.orderId = 0;
  trackState.data = null;
}

/* 运送时长: 首条轨迹(无则用采购时间) → 签收时间(已送达) 或 当前时间 */
function transitSummary(details, purchaseDate) {
  const list = details || [];
  const descOf = t => decodeEntities((t && t.track_description) || "").trim();
  const latest = list[0] || null;
  const earliest = list.length ? list[list.length - 1] : null;
  const startStr = (earliest && earliest.track_occur_date) || purchaseDate || "";
  const start = trackParseTime(startStr);
  if (isNaN(start)) return null;
  const delivered = DELIVERED_RE.test(descOf(latest));
  const end = delivered ? trackParseTime((latest && latest.track_occur_date) || "") : Date.now();
  if (isNaN(end) || end <= start) return null;
  const diff = end - start;
  const days = Math.floor(diff / 86400000);
  const hours = Math.floor((diff % 86400000) / 3600000);
  const span = days > 0 ? `${days} 天 ${hours} 小时` : `${hours} 小时`;
  return { delivered, text: delivered ? `共运送 ${span}` : `已运送 ${span}` };
}

function copyOrderTrack() {
  const d = trackState.data;
  if (!d) { showToast("暂无轨迹可复制", "error"); return; }
  const lines = [`运单号: ${d.tracking_no || "—"}`];
  if (d.chudao_no && d.chudao_no !== d.tracking_no) lines.push(`初岛号: ${d.chudao_no}`);
  if (d.channel_hawbcode) lines.push(`跨境运单号: ${d.channel_hawbcode}`);
  if (d.tracking_company) lines.push(`物流公司: ${d.tracking_company}`);
  if (d.track_status_name) lines.push(`运单状态: ${d.track_status_name}`);
  if (d.last_track_time) lines.push(`更新时间: ${d.last_track_time}`);
  lines.push("");
  (d.details || []).forEach(t => lines.push(
    `[${t.track_occur_date || ""}] ${decodeEntities(t.track_description) || ""}`.trim()));
  const text = lines.join("\n");
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text)
      .then(() => showToast("轨迹已复制"))
      .catch(() => fallbackCopyTrack(text));
  } else {
    fallbackCopyTrack(text);
  }
}

function fallbackCopyTrack(text) {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.cssText = "position:fixed; left:-9999px; top:0;";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  document.body.removeChild(ta);
  showToast(ok ? "轨迹已复制" : "复制失败，请手动选择文本", ok ? "success" : "error");
}

/* 17TRACK 查询: 优先用跨境运单号, 没有则退回运单号 */
function jumpOrderTrack() {
  const d = trackState.data || {};
  const no = String(d.channel_hawbcode || d.tracking_no || trackState.trackingNo || "").trim();
  if (!no) { showToast("该订单没有运单号", "error"); return; }
  window.open("https://t.17track.net/zh-cn#nums=" + encodeURIComponent(no), "_blank");
}

/* ───────── 国内物流轨迹: 百度无头同步 + 轨迹路径弹窗 ───────── */
const domesticTrackState = { orderId: 0, data: null };
const CN_TRACK_BUSY = {};

function findOrderRowById(orderId) {
  const id = Number(orderId) || 0;
  if (!id) return null;
  return (orderState.rows || []).find(r =>
    Number(r.id) === id || Number(r.fm_order_id) === id) || null;
}

function domesticTrackCellNo(o) {
  return String((o && o.domestic_tracking_no) || "").trim();
}

async function syncDomesticTrack(orderId, btn) {
  const oid = Number(orderId) || 0;
  if (!oid || CN_TRACK_BUSY[oid]) return;
  const row = findOrderRowById(oid);
  const rawNo = domesticTrackCellNo(row);
  if (!rawNo || ["待补录", "待补充", "待定", "待填", "暂无", "无"].includes(rawNo)) {
    showToast("该订单未填写国内单号，请先补录", "error");
    return;
  }
  CN_TRACK_BUSY[oid] = true;
  const oldOpacity = btn ? btn.style.opacity : "";
  if (btn) { btn.disabled = true; btn.style.opacity = "0.45"; btn.style.cursor = "wait"; }
  showToast("正在用无头浏览器同步国内轨迹，请稍候…", "success");
  try {
    const res = await orderApi(`/api/fulfillment/orders/${oid}/domestic-track/refresh`, {
      method: "POST", body: "{}",
    });
    const d = res.data || {};
    const details = Array.isArray(d.domestic_track_details) ? d.domestic_track_details : [];
    if (row) {
      row.domestic_track_desc = d.domestic_track_desc || "";
      row.domestic_track_time = d.domestic_track_time || "";
      row.domestic_track_details = details;
      row.domestic_track_refreshed_at = d.domestic_track_refreshed_at || "";
      row.domestic_track_carrier = d.carrier || "";
      row.domestic_track_warnings = Array.isArray(d.warnings) ? d.warnings : [];
    }
    const tr = document.querySelector(`#orderTableBody tr[data-oid="${oid}"]`);
    if (tr && row) {
      const cell = tr.querySelector(".js-track-cn");
      if (cell) cell.innerHTML = domesticTrackSummaryCell(row);
    }
    showToast(d.cached
      ? `国内轨迹远程刷新受限，已展示上次同步结果${details.length ? `（${details.length} 个节点）` : ""}`
      : `国内轨迹已同步${details.length ? `（${details.length} 个节点）` : ""}`,
      d.cached ? "error" : "success");
    openDomesticTrackModal(oid, row || {
      id: oid,
      domestic_tracking_no: d.tracking_no || rawNo,
      domestic_track_desc: d.domestic_track_desc || "",
      domestic_track_time: d.domestic_track_time || "",
      domestic_track_details: details,
      domestic_track_refreshed_at: d.domestic_track_refreshed_at || "",
      domestic_track_carrier: d.carrier || "",
      domestic_track_warnings: Array.isArray(d.warnings) ? d.warnings : [],
    });
  } catch (e) {
    if (e.message !== "未登录") showToast("国内轨迹同步失败：" + (e.message || "未知错误"), "error");
  } finally {
    CN_TRACK_BUSY[oid] = false;
    if (btn) { btn.disabled = false; btn.style.opacity = oldOpacity; btn.style.cursor = ""; }
  }
}

function openDomesticTrackModal(orderId, data) {
  const oid = Number(orderId) || 0;
  const row = data || findOrderRowById(oid);
  if (!row) { showToast("订单数据已刷新，请重试", "error"); return; }
  let details = row.domestic_track_details;
  if (typeof details === "string") {
    try { details = JSON.parse(details || "[]"); } catch (e) { details = []; }
  }
  if (!Array.isArray(details)) details = [];
  const no = domesticTrackCellNo(row);
  const desc = decodeEntities(String(row.domestic_track_desc || "").trim());
  const time = String(row.domestic_track_time || "").trim();
  const refreshed = String(row.domestic_track_refreshed_at || "").trim();
  let carrier = String(row.domestic_track_carrier || "").trim();
  if (!carrier && no) {
    try { carrier = resolveCnCarrier(no).name || ""; } catch (e) { carrier = ""; }
  }
  const warnings = Array.isArray(row.domestic_track_warnings) ? row.domestic_track_warnings : [];

  domesticTrackState.orderId = oid;
  domesticTrackState.data = { no, desc, time, refreshed, details, carrier };

  let modal = document.getElementById("domesticTrackModal");
  if (!modal) {
    modal = document.createElement("div");
    modal.id = "domesticTrackModal";
    modal.className = "custom-modal";
    modal.innerHTML = `
      <div class="custom-modal-backdrop"></div>
      <div class="custom-modal-dialog" style="max-width:660px; max-height:86vh; display:flex; flex-direction:column;">
        <div class="custom-modal-header">
          <div style="display:flex; align-items:center; gap:8px; min-width:0;">
            <span style="font-size:1.3rem;">🚚</span>
            <div style="min-width:0;">
              <h3 style="margin:0; font-size:1.02rem; color:#0f172a; font-weight:700;">国内物流轨迹</h3>
              <div style="font-size:0.74rem; color:var(--text-muted); margin-top:2px; word-break:break-all;"
                id="domesticTrackSub">—</div>
            </div>
          </div>
          <button class="custom-modal-close" type="button" onclick="closeDomesticTrackModal()">✕</button>
        </div>
        <div class="custom-modal-body" id="domesticTrackBody" style="padding:12px 18px 14px !important;"></div>
        <div class="custom-modal-footer">
          <button type="button" class="btn btn-outline" onclick="copyDomesticTrack()">📋 复制轨迹</button>
          <button type="button" class="btn btn-primary" onclick="closeDomesticTrackModal()">关闭</button>
        </div>
      </div>`;
    document.body.appendChild(modal);
    modal.addEventListener("click", e => {
      if (e.target === modal || e.target.closest(".custom-modal-backdrop")) closeDomesticTrackModal();
    });
  }
  modal.style.display = "flex";
  const subEl = modal.querySelector("#domesticTrackSub");
  const bodyEl = modal.querySelector("#domesticTrackBody");
  subEl.innerHTML = [
    no ? `国内单号 <b style="color:#0f172a; cursor:pointer;" data-no="${escapeHtml(no)}"
      onclick="copyTextValue(this.dataset.no, '国内单号')">${escapeHtml(no)}</b>` : "",
    carrier ? escapeHtml(carrier) : "",
    refreshed ? `同步于 ${escapeHtml(refreshed)}` : "",
  ].filter(Boolean).join(" · ") || "—";

  if (!details.length) {
    bodyEl.innerHTML = `<div style="text-align:center; padding:34px; color:#94a3b8;">
      ${desc ? `<div style="font-size:0.86rem; color:#334155; line-height:1.5; margin-bottom:6px;">${escapeHtml(desc)}</div>` : ""}
      该订单暂无完整国内轨迹路径，请点击操作列「同步国内轨迹」按钮获取</div>`;
    return;
  }
  const warnHtml = warnings.length
    ? `<div style="margin-bottom:10px; padding:8px 10px; background:#fffbeb; border:1px solid #fde68a;
        border-radius:8px; font-size:0.74rem; color:#92400e;">⚠️ 部分单号未查到：${warnings.map(w => escapeHtml(w)).join("；")}</div>`
    : "";
  const cnDone = isCnTrackDelivered(desc);
  bodyEl.innerHTML = `
    ${warnHtml}
    <div class="cn-track-summary">
      <div class="cn-track-summary-label">最新状态
        <span class="${cnDone ? "cn-delivered-badge" : "cn-undelivered-badge"}">${cnDone ? "已送达" : "未送达"}</span></div>
      <div class="cn-track-summary-desc">${escapeHtml(desc || "—")}</div>
      ${time ? `<div class="cn-track-summary-time">🕐 ${escapeHtml(time)}</div>` : ""}
    </div>
    <div style="font-size:0.82rem; font-weight:800; color:#334155; margin:12px 0 8px;">
      🛣️ 轨迹路径（${details.length} 个节点）</div>
    <div class="wb-timeline">${details.map((t, i) => `
      <div class="wb-timeline-item">
        <div class="wb-timeline-time">🕐 ${escapeHtml(t.time || "")}
          ${i === 0 ? `<span style="display:inline-block; margin-left:6px; padding:0 6px; border-radius:9999px;
            background:#dbeafe; color:#1d4ed8; font-size:0.66rem; font-weight:700;">最新</span>` : ""}</div>
        <div class="wb-timeline-desc">${escapeHtml(t.desc || "—")}</div>
      </div>`).join("")}</div>`;
}

function closeDomesticTrackModal() {
  const modal = document.getElementById("domesticTrackModal");
  if (modal) modal.style.display = "none";
  domesticTrackState.orderId = 0;
  domesticTrackState.data = null;
}

function copyDomesticTrack() {
  const d = domesticTrackState.data;
  if (!d || !(d.details || []).length) { showToast("暂无可复制的国内轨迹", "error"); return; }
  const lines = [`国内单号: ${d.no || "—"}`];
  if (d.carrier) lines.push(`快递公司: ${d.carrier}`);
  if (d.desc) lines.push(`最新状态: ${d.desc}`);
  if (d.time) lines.push(`更新时间: ${d.time}`);
  lines.push("");
  (d.details || []).forEach(t => lines.push(`[${t.time || ""}] ${t.desc || ""}`.trim()));
  const text = lines.join("\n");
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text)
      .then(() => showToast("国内轨迹已复制"))
      .catch(() => fallbackCopyTrack(text));
  } else {
    fallbackCopyTrack(text);
  }
}

/* ───────────── 列表 ───────────── */
/* 履约模式: 批量拉取本页订单的履约素材份数 (附件列图标展示, 不支持列表直传) */
async function attachFmMaterials(rows) {
  if (!rows.length) return;
  const ids = rows.map(r => r.id).join(",");
  const sns = rows.map(r => r.order_sn).filter(Boolean).join(",");
  try {
    const body = await orderApi(
      "/api/fulfillment/materials-summary?order_ids=" + encodeURIComponent(ids) +
      "&order_sns=" + encodeURIComponent(sns));
    const map = (body && body.data) || {};
    rows.forEach(r => {
      const info = map[String(r.id)] || map["sn:" + (r.order_sn || "")] || null;
      r.fm_order_id = info ? Number(info.fm_order_id || 0) : 0;
      r.fm_docs = info ? (info.counts || {}) : {};
    });
  } catch (e) {
    rows.forEach(r => { r.fm_docs = {}; r.fm_order_id = 0; });
  }
}

async function loadOrders() {
  const tbody = document.getElementById("orderTableBody");
  if (orderState.loading) return;
  orderState.loading = true;
  orderState.page_size = Number(document.getElementById("orderPageSize").value || 50);
  const params = new URLSearchParams({
    keyword: document.getElementById("orderKeyword").value.trim(),
    status: document.getElementById("orderStatus").value,
    sku: (document.getElementById("orderSku")?.value || "").trim(),
    date_from: document.getElementById("orderDateFrom").value,
    date_to: document.getElementById("orderDateTo").value,
    page: orderState.page,
    page_size: orderState.page_size,
  });
  tbody.innerHTML = `<tr><td colspan="26" class="order-state-cell"><div class="order-state-inner">⏳ 加载中...</div></td></tr>`;
  try {
    // 履约工作台: 列表数据来自履约模块 (fm_orders + 包裹/采购/发票/清关报税), 字段与订单管理同构
    const body = await orderApi((FM_VARIANT ? "/api/fulfillment/orders?" : "/api/orders?") + params.toString());
    const d = body.data || {};
    orderState.total = d.total || 0;
    orderState.pages = d.pages || 0;
    const rows = FM_VARIANT ? (d.items || []) : (d.rows || []);
    if (FM_VARIANT) {
      // 履约接口已直接返回素材份数(fm_docs), 这里仅补齐缺失场景
      rows.forEach(r => { if (!r.fm_docs) r.fm_docs = {}; });
    }
    orderState.rows = rows;
    renderOrderRows(tbody, rows);
    renderOrderPager();
    if (window.syncOrderStickyHeader) window.syncOrderStickyHeader();
  } catch (e) {
    if (e.message !== "未登录") {
      tbody.innerHTML = `<tr><td colspan="26" class="order-state-cell">
        <div class="order-state-inner is-error">⚠️ 列表加载失败：${escapeHtml(e.message)}
        <div style="margin-top:10px;">
          <button type="button" class="btn btn-outline" style="padding:4px 14px; font-size:0.78rem;"
            onclick="loadOrders()">🔄 重新加载</button>
        </div></div></td></tr>`;
    }
  } finally {
    orderState.loading = false;
  }
}

/* 商品图单元格: 56×56 缩略图, 点击放大; 无图显示灰色占位框 */
function orderImgCell(o) {
  const big = o.cover_img_big || o.cover_img || "";
  if (!big) return orderImgPlaceholder();
  const thumb = o.cover_img || big;
  return `<img src="${escapeHtml(thumb)}" alt="" loading="lazy" data-big="${escapeHtml(big)}" data-thumb="${escapeHtml(thumb)}"
    style="width:36px; height:36px; object-fit:cover; border-radius:6px; border:1px solid #e2e8f0;
           background:#f8fafc; cursor:zoom-in; display:block; margin:0 auto;"
    onclick="openOrderImg(this.dataset.big, this.dataset.thumb)" onerror="orderImgFallback(this)">`;
}

function orderImgPlaceholder() {
  return `<div style="width:36px; height:36px; border-radius:6px; background:#f1f5f9;
    border:1px dashed #cbd5e1; display:flex; align-items:center; justify-content:center;
    color:#94a3b8; font-size:0.62rem; margin:0 auto;">无图</div>`;
}

function orderImgFallback(img) {
  const ph = document.createElement("div");
  ph.innerHTML = orderImgPlaceholder();
  img.replaceWith(ph.firstElementChild);
}

/* 采购价: 未填时与「采购单截图」列一致显示 "-", 点击后转为输入框; 与补录弹窗共用同一字段 */
function purchasePriceDash(oid) {
  return `<span class="fm-doc-none" title="采购价：未填（点击填写）"
    data-oid="${Number(oid)}" style="cursor:pointer; font-size:0.76rem;"
    onclick="startPurchasePriceEdit(this)">-</span>`;
}

function purchasePriceCell(o) {
  const price = String((o && o.purchase_price) || "").trim();
  return `<input class="pp-input" type="number" step="0.01" min="0"
    value="${escapeHtml(price)}" data-oid="${Number(o.id)}" data-old="${escapeHtml(price)}"
    placeholder="-" title="采购价：可直接输入，失焦或回车保存"
    onkeydown="if(event.key==='Enter'){this.blur();}"
    onblur="savePurchasePrice(this)">`;
}

/* 点击 "-" 就地切换成输入框 */
function startPurchasePriceEdit(el) {
  const oid = Number(el.dataset.oid || 0);
  if (!oid) return;
  const td = el.parentElement;
  if (!td) return;
  td.innerHTML = `<input class="pp-input" type="number" step="0.01" min="0"
    data-oid="${oid}" data-old="" placeholder="-"
    title="采购价：失焦或回车保存（Esc 取消）">`;
  const input = td.querySelector("input");
  input.onkeydown = (e) => {
    if (e.key === "Enter") input.blur();
    else if (e.key === "Escape") { input.dataset.old = "__cancel__"; input.blur(); }
  };
  input.onblur = () => {
    if (input.dataset.old === "__cancel__") {
      td.innerHTML = purchasePriceDash(oid);
      return;
    }
    savePurchasePrice(input);
  };
  input.focus();
}

/* 保存采购价 (空串=清空并回到 "-"); 履约工作台走 /api/fulfillment 接口 */
async function savePurchasePrice(el) {
  const oid = Number(el.dataset.oid || 0);
  if (!oid) return;
  const td = el.parentElement;
  const val = String(el.value || "").trim();
  const old = String(el.dataset.old || "");
  const backToDash = () => { if (td) td.innerHTML = purchasePriceDash(oid); };
  if (val === old) { el.value = old; el.classList.remove("saving"); return; }  // 没改动
  if (val && !/^\d{1,7}(\.\d{1,2})?$/.test(val)) {
    el.classList.add("err");
    showToast("采购价需为数字（最多两位小数）", "error");
    setTimeout(() => el.classList.remove("err"), 1500);
    return;
  }
  el.classList.add("saving");
  try {
    const r = await orderApi(FM_VARIANT
      ? `/api/fulfillment/orders/${oid}/purchase-price`
      : `/api/orders/${oid}/purchase-price`, {
      method: "POST", body: JSON.stringify({ purchase_price: val }),
    });
    const saved = String((r.data && r.data.purchase_price) || "");
    if (!saved) {
      el.value = "";
      el.dataset.old = "";
      showToast("采购价已清空", "success");
      return;
    }
    el.value = saved;
    el.dataset.old = saved;
    showToast(`采购价已保存：${saved}`, "success");
  } catch (e) {
    el.value = old;
    el.dataset.old = old;
    if (e.message !== "未登录") showToast("保存失败: " + e.message, "error");
  } finally {
    el.classList.remove("saving");
  }
}

/* 收益 (邮件 net_profit, 日元): 按 24 汇率换算人民币, 两位小数, 绿色 */
const PROFIT_RATE = 24;
function mailProfitCell(o) {
  const v = Number((o && o.mail_profit) || 0);
  if (!v) return `<span style="color:#cbd5e1;">-</span>`;
  const cny = (v / PROFIT_RATE).toFixed(2);
  return `<span title="日元收益 ¥${escapeHtml(String(o.mail_profit))} ÷ ${PROFIT_RATE} ≈ ¥${cny} 人民币"
    style="color:#16a34a;">¥${cny}</span>`;
}

/* 运费 (来自客户账单总应收; 可在列表直接改, 只改订单值不动账单) */
function billFreightDash(oid) {
  return `<span class="fm-doc-none" title="运费：未填（点击填写）"
    data-oid="${Number(oid)}" style="cursor:pointer; font-size:0.76rem;"
    onclick="startBillFreightEdit(this)">-</span>`;
}

function billFreightCell(o) {
  const v = String((o && o.bill_freight) || "").trim();
  return `<input class="pp-input" type="number" step="0.01" min="0"
    value="${escapeHtml(v)}" data-oid="${Number(o.id)}" data-old="${escapeHtml(v)}"
    placeholder="-" title="运费：可直接输入，失焦或回车保存（不影响账单表）"
    onkeydown="if(event.key==='Enter'){this.blur();}"
    onblur="saveBillFreight(this)">`;
}

/* 其他扣费 (核算时从利润扣除; 列表可直接改) */
function otherFeeDash(oid) {
  return `<span class="fm-doc-none" title="其他扣费：未填（点击填写）"
    data-oid="${Number(oid)}" style="cursor:pointer; font-size:0.76rem;"
    onclick="startOtherFeeEdit(this)">-</span>`;
}

function otherFeeCell(o) {
  const v = String((o && o.other_fee) || "").trim();
  return `<input class="pp-input" type="number" step="0.01" min="0"
    value="${escapeHtml(v)}" data-oid="${Number(o.id)}" data-old="${escapeHtml(v)}"
    placeholder="-" title="其他扣费：失焦或回车保存（利润会扣除该金额）"
    onkeydown="if(event.key==='Enter'){this.blur();}"
    onblur="saveOtherFee(this)">`;
}

function startOtherFeeEdit(el) {
  const oid = Number(el.dataset.oid || 0);
  if (!oid) return;
  const td = el.parentElement;
  if (!td) return;
  td.innerHTML = `<input class="pp-input" type="number" step="0.01" min="0"
    data-oid="${oid}" data-old="" placeholder="-"
    title="其他扣费：失焦或回车保存（Esc 取消）">`;
  const input = td.querySelector("input");
  input.onkeydown = (e) => {
    if (e.key === "Enter") input.blur();
    else if (e.key === "Escape") { input.dataset.old = "__cancel__"; input.blur(); }
  };
  input.onblur = () => {
    if (input.dataset.old === "__cancel__") { td.innerHTML = otherFeeDash(oid); return; }
    saveOtherFee(input);
  };
  input.focus();
}

async function saveOtherFee(el) {
  const oid = Number(el.dataset.oid || 0);
  if (!oid) return;
  const td = el.parentElement;
  const val = String(el.value || "").trim();
  const old = String(el.dataset.old || "");
  if (val === old) { el.value = old; return; }
  if (val && !/^\d{1,8}(\.\d{1,2})?$/.test(val)) {
    el.classList.add("err");
    showToast("其他扣费需为数字（最多两位小数）", "error");
    setTimeout(() => el.classList.remove("err"), 1500);
    return;
  }
  el.classList.add("saving");
  try {
    const r = await orderApi(`/api/fulfillment/orders/${oid}/other-fee`, {
      method: "POST", body: JSON.stringify({ other_fee: val }),
    });
    const saved = String((r.data && r.data.other_fee) || "");
    if (!saved) { el.value = ""; el.dataset.old = ""; showToast("其他扣费已清空", "success"); return; }
    el.value = saved;
    el.dataset.old = saved;
    showToast(`其他扣费已保存：${saved}`, "success");
  } catch (e) {
    el.value = old;
    el.dataset.old = old;
    if (e.message !== "未登录") showToast("保存失败: " + e.message, "error");
  } finally {
    el.classList.remove("saving");
  }
}

/* 备注 (列表可直接编辑, 交互与运费列一致; 过长省略展示, 悬停 title 浮框展示全文) */
function remarkCell(o) {
  const v = String((o && o.remark) || "").trim();
  return `<input class="pp-input remark-input" type="text" maxlength="500"
    value="${escapeHtml(v)}" data-oid="${Number(o.id)}" data-old="${escapeHtml(v)}"
    placeholder="-" title="${escapeHtml(v)}"
    oninput="this.title=this.value"
    onkeydown="if(event.key==='Enter'){this.blur();}else if(event.key==='Escape'){this.dataset.cancel='1';this.blur();}"
    onblur="saveRemark(this)">`;
}

async function saveRemark(el) {
  const oid = Number(el.dataset.oid || 0);
  if (!oid) return;
  const val = String(el.value || "").trim();
  const old = String(el.dataset.old || "").trim();
  if (el.dataset.cancel === "1") {
    el.dataset.cancel = "";
    el.value = old;
    el.title = old;
    return;
  }
  if (val === old) {
    el.value = old;
    el.title = old;
    return;
  }
  el.classList.add("saving");
  try {
    const r = await orderApi(`/api/fulfillment/orders/${oid}/remark`, {
      method: "POST", body: JSON.stringify({ remark: val }),
    });
    const saved = String((r.data && r.data.remark) || "").trim();
    el.value = saved;
    el.dataset.old = saved;
    el.title = saved;
    const row = orderState.rows.find(x => Number(x.id) === oid);
    if (row) row.remark = saved;
    showToast(saved ? "备注已保存" : "备注已清空", "success");
  } catch (e) {
    el.value = old;
    el.title = old;
    if (e.message !== "未登录") showToast("保存失败: " + e.message, "error");
  } finally {
    el.classList.remove("saving");
  }
}

function startBillFreightEdit(el) {
  const oid = Number(el.dataset.oid || 0);
  if (!oid) return;
  const td = el.parentElement;
  if (!td) return;
  td.innerHTML = `<input class="pp-input" type="number" step="0.01" min="0"
    data-oid="${oid}" data-old="" placeholder="-"
    title="运费：失焦或回车保存（Esc 取消）">`;
  const input = td.querySelector("input");
  input.onkeydown = (e) => {
    if (e.key === "Enter") input.blur();
    else if (e.key === "Escape") { input.dataset.old = "__cancel__"; input.blur(); }
  };
  input.onblur = () => {
    if (input.dataset.old === "__cancel__") {
      td.innerHTML = billFreightDash(oid);
      return;
    }
    saveBillFreight(input);
  };
  input.focus();
}

async function saveBillFreight(el) {
  const oid = Number(el.dataset.oid || 0);
  if (!oid) return;
  const td = el.parentElement;
  const val = String(el.value || "").trim();
  const old = String(el.dataset.old || "");
  const backToDash = () => { if (td) td.innerHTML = billFreightDash(oid); };
  if (val === old) { el.value = old; return; }
  if (val && !/^\d{1,8}(\.\d{1,2})?$/.test(val)) {
    el.classList.add("err");
    showToast("运费需为数字（最多两位小数）", "error");
    setTimeout(() => el.classList.remove("err"), 1500);
    return;
  }
  el.classList.add("saving");
  try {
    const r = await orderApi(`/api/fulfillment/orders/${oid}/bill-freight`, {
      method: "POST", body: JSON.stringify({ bill_freight: val }),
    });
    const saved = String((r.data && r.data.bill_freight) || "");
    if (!saved) { el.value = ""; el.dataset.old = ""; showToast("运费已清空", "success"); return; }
    el.value = saved;
    el.dataset.old = saved;
    showToast(`运费已保存：${saved}`, "success");
  } catch (e) {
    el.value = old;
    el.dataset.old = old;
    if (e.message !== "未登录") showToast("保存失败: " + e.message, "error");
  } finally {
    el.classList.remove("saving");
  }
}

/* 商品标识: 取在线产品库的中文标识, 最多显示 4 个字; 右侧 🇺🇸 图标复制英文标识
   - 中文标识优先 online_label_zh (adsAutoAna 在线产品), 兜底妙手 AI 标识
   - 英文标识 online_label_en; 缺失时图标置灰并提示 */
function productCell(o) {
  const d = (o && typeof o === "object") ? o : {};
  // 完整标识: 中文在上, 英文在下 (各自点击复制, 列宽不够时由 CSS 省略)
  const zh = String(d.online_label_zh || d.product_label || d.product_label_short || "").trim();
  const en = String(d.online_label_en || "").trim();
  if (!zh && !en) {
    return `<span style="color:#cbd5e1; font-size:0.72rem;">待识别</span>`;
  }
  const zhHtml = zh
    ? `<div class="prod-cn" title="${escapeHtml(zh)}（点击复制中文标识）" data-v="${escapeHtml(zh)}"
        onclick="copyTextValue(this.dataset.v, '商品标识')">${escapeHtml(zh)}</div>`
    : `<div class="prod-cn" style="color:#cbd5e1;">待识别</div>`;
  const enHtml = en
    ? `<div class="prod-en" data-v="${escapeHtml(en)}"
        onclick="copyTextValue(this.dataset.v, '英文标识')">${escapeHtml(en)}</div>`
    : `<div class="prod-en"
        onclick="showToast('该产品暂无英文标识', 'error')">—</div>`;
  return `<div class="prod-cell">${zhHtml}${enHtml}</div>`;
}

/* 在线产品: 按订单 SKU 查看当前子体 / 父体 / 兄弟 SKU (跨库读 adsAutoAna 的 online_products) */
async function openOnlineProduct(sku) {
  const s = String(sku || "").trim();
  if (!s) return;
  const overlay = document.createElement("div");
  overlay.className = "custom-modal";
  overlay.style.zIndex = "10060";
  overlay.innerHTML = `
    <div class="custom-modal-backdrop"></div>
    <div class="custom-modal-dialog" style="max-width:1040px;">
      <div class="custom-modal-header" style="padding:8px 14px !important;">
        <div style="min-width:0;">
          <h3 style="margin:0; font-size:0.92rem; color:#0f172a; font-weight:700;">🔗 在线产品关系</h3>
          <div data-sub style="font-size:0.72rem; color:#94a3b8; margin-top:1px; overflow:hidden;
            text-overflow:ellipsis; white-space:nowrap;">SKU：${escapeHtml(s)}</div>
        </div>
        <button class="custom-modal-close" type="button" data-close>✕</button>
      </div>
      <div class="custom-modal-body" data-body
        style="padding:0 14px 14px !important; max-height:70vh; overflow:auto;">
        <div style="text-align:center; padding:30px; color:#94a3b8; font-size:0.82rem;">⏳ 查询中…</div>
      </div>
    </div>`;
  document.body.appendChild(overlay);
  const close = () => overlay.remove();
  overlay.addEventListener("click", e => {
    if (e.target === overlay || e.target.closest("[data-close]")
        || e.target.closest(".custom-modal-backdrop")) close();
  });

  const body = overlay.querySelector("[data-body]");
  const card = (p, tag = "", highlight = false) => {
    if (!p) return "";
    const img = p.image
      ? `<img src="${escapeHtml(p.image)}" alt="" style="width:56px;height:56px;object-fit:cover;
          border-radius:6px;border:1px solid #e2e8f0;background:#f8fafc;flex-shrink:0;">`
      : `<span style="width:56px;height:56px;border-radius:6px;border:1px dashed #e2e8f0;flex-shrink:0;"></span>`;
    const meta = [p.attr, p.price, p.status, p.fnsku].filter(Boolean).map(escapeHtml).join(" · ");
    return `<div style="display:flex; gap:10px; align-items:flex-start; padding:8px 10px;
        border:1px solid ${highlight ? "#93c5fd" : "#e8eef6"}; border-radius:8px;
        background:${highlight ? "#f5f9ff" : "#fcfdff"}; margin-bottom:8px;">
        ${img}
        <div style="flex:1; min-width:0;">
          <div style="font-size:0.8rem; color:#0f172a; font-weight:700;">
            ${escapeHtml(p.sku || "—")}${tag ? `<span style="margin-left:6px; padding:0 6px;
              border-radius:9999px; background:#dbeafe; color:#1d4ed8; font-size:0.64rem;
              font-weight:700;">${tag}</span>` : ""}
          </div>
          <div style="font-size:0.72rem; color:#64748b; margin-top:2px;">
            ASIN：${escapeHtml(p.asin || "—")}${p.parent_asin ? ` · 父 ASIN：${escapeHtml(p.parent_asin)}` : ""}
          </div>
          <div style="font-size:0.74rem; color:#334155; margin-top:3px; line-height:1.45;
            overflow:hidden; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical;">
            ${escapeHtml(p.title || "—")}
          </div>
          ${meta ? `<div style="font-size:0.7rem; color:#94a3b8; margin-top:3px;">${meta}</div>` : ""}
        </div>
      </div>`;
  };

  try {
    const res = await orderApi(`/api/fulfillment/online-product?sku=${encodeURIComponent(s)}`);
    const d = res.data || {};
    if (!d.found) {
      body.innerHTML = `<div style="text-align:center; padding:26px; color:#94a3b8; font-size:0.82rem;">
        在线产品库中未找到该 SKU${d.error ? `（${escapeHtml(d.error)}）` : ""}</div>`;
      return;
    }
    // 价格格式化: 按币种选符号, 千分位, 无小数
    const money = (v, cur) => {
      const n = Number(v);
      if (v === "" || v == null || isNaN(n)) return "";
      const sym = { JPY: "¥", CNY: "¥", USD: "$", EUR: "€", GBP: "£" }[String(cur || "").toUpperCase()] || "";
      return `${sym}${n.toLocaleString("zh-CN", { maximumFractionDigits: 0 })}`;
    };
    // 标题栏在 SKU 后补充商品标识(中文) + 英文标识
    const subEl = overlay.querySelector("[data-sub]");
    if (subEl && (d.label_zh || d.label_en)) {
      const zh = d.label_zh || "";
      const en = d.label_en || "";
      subEl.innerHTML = `SKU：${escapeHtml(s)}`
        + (zh ? `　·　<span class="olp-sub-zh" data-copy="${escapeHtml(zh)}"
            title="点击复制商品标识"
            onclick="copyTextValue(this.dataset.copy, '商品标识')">${escapeHtml(zh)}</span>` : "")
        + (en ? `　<span class="olp-sub-en" data-copy="${escapeHtml(en)}"
            title="点击复制英文标识"
            onclick="copyTextValue(this.dataset.copy, '英文标识')">${escapeHtml(en)}</span>` : "");
    }

    const sibs = d.siblings || [];
    // 全部子 SKU (含当前) 按 SKU 排序, 当前项高亮
    const children = [d.self, ...sibs].filter(Boolean)
      .sort((a, b) => String(a.sku || "").localeCompare(String(b.sku || ""), "en"));

    // 父体统计: 所有子 SKU 的最低价 / 中位数
    const priceNums = children
      .map(x => Number(x.price))
      .filter(n => !isNaN(n) && n > 0)
      .sort((a, b) => a - b);
    let statMin = "", statMed = "", statMinVal = "", statMedVal = "";
    if (priceNums.length) {
      const cur = (children.find(x => x.price) || {}).currency || "JPY";
      const mid = priceNums.length % 2
        ? priceNums[(priceNums.length - 1) / 2]
        : (priceNums[priceNums.length / 2 - 1] + priceNums[priceNums.length / 2]) / 2;
      statMin = money(priceNums[0], cur);
      statMed = money(mid, cur);
      statMinVal = String(Math.round(priceNums[0]));
      statMedVal = String(Math.round(mid));
    }
    const amazonUrl = asin => `https://www.amazon.co.jp/dp/${encodeURIComponent(asin)}`;
    const jumpIcon = (asin, label) => asin
      ? `<a class="olp-jump" href="${amazonUrl(asin)}" target="_blank" rel="noopener"
          title="在亚马逊打开${label}：${escapeHtml(asin)}"
          onclick="event.stopPropagation()"><svg viewBox="0 0 24 24" width="12" height="12"
            fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"
            stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>
            <polyline points="15 3 21 3 21 9"></polyline><line x1="10" y1="14" x2="21" y2="3"></line></svg></a>`
      : "";
    const copySpan = (text, label) => {
      const v = String(text || "");
      return `<span class="olp-copy" data-copy="${escapeHtml(v)}"
        title="点击复制${label}"
        onclick="copyTextValue(this.dataset.copy, '${label}')">${escapeHtml(v || "—")}</span>`;
    };
    const childRow = p => {
      const asin = String(p.asin || "");
      const img = p.image
        ? `<img src="${escapeHtml(p.image)}" alt="" class="olp-img"
            data-big="${escapeHtml(p.image_big || p.image)}"
            title="点击放大" onclick="openOrderImg(this.dataset.big, this.src)">`
        : `<span class="olp-img ph"></span>`;
      const priceTxt = money(p.price, p.currency);
      const landedTxt = money(p.landed_price, p.currency);
      const priceHtml = priceTxt
        ? `<span class="olp-price" data-copy="${Math.round(Number(p.price) || 0)}"
            title="点击复制价格${landedTxt && landedTxt !== priceTxt ? `（到手价 ${landedTxt}）` : ""}"
            onclick="copyTextValue(this.dataset.copy, '价格')">${escapeHtml(priceTxt)}</span>`
        : "";
      return `<div class="olp-child${p.is_self ? " is-self" : ""}"${p.is_self ? ' data-self="1"' : ""}>
          ${img}
          <div class="olp-meta">
            <div class="olp-sku"><span class="olp-sku-txt">${copySpan(p.sku, "子 SKU")}</span>${p.is_self ? `<b class="olp-cur">当前</b>` : ""}</div>
            <div class="olp-asin">${copySpan(asin, "ASIN")}${jumpIcon(asin, "子体")}${priceHtml}</div>
            <div class="olp-attr">${copySpan(p.attr_raw || p.attr, "属性")}</div>
            <div class="olp-zh">${copySpan(p.attr_zh, "属性中文")}</div>
          </div>
        </div>`;
    };
    body.innerHTML = `
      <div class="olp-head">
        <div class="olp-head-row">
          <span class="olp-head-title">父体</span>
          <span class="olp-head-sub">子 SKU ${children.length} 个</span>
        </div>
        ${d.parent ? `<div class="olp-parent">
          ${d.parent.image
        ? `<img src="${escapeHtml(d.parent.image)}" alt="" class="olp-img olp-parent-img"
            data-big="${escapeHtml(d.parent.image_big || d.parent.image)}" title="点击放大"
            onclick="openOrderImg(this.dataset.big, this.src)">`
        : `<span class="olp-parent-ph"></span>`}
          <div class="olp-parent-meta">
            <div class="olp-parent-sku">${copySpan(d.parent.sku, "父 SKU")}
              <span class="olp-parent-asin">${copySpan(d.parent.asin, "父 ASIN")}</span>
              ${jumpIcon(d.parent.asin, "父体")}</div>
            <div class="olp-parent-title">${copySpan(d.parent.title, "标题")}</div>
          </div>
          ${(statMin || statMed) ? `<div class="olp-parent-stat">
            ${statMin ? `<div class="row"><span>最低</span><b class="olp-price"
              data-copy="${escapeHtml(statMinVal)}" title="点击复制最低价"
              onclick="copyTextValue(this.dataset.copy, '最低价')">${escapeHtml(statMin)}</b></div>` : ""}
            ${statMed ? `<div class="row"><span>中位</span><b class="olp-price"
              data-copy="${escapeHtml(statMedVal)}" title="点击复制中位价"
              onclick="copyTextValue(this.dataset.copy, '中位价')">${escapeHtml(statMed)}</b></div>` : ""}
          </div>` : ""}
        </div>` : `<div class="olp-empty">未找到父体行</div>`}
      </div>
      <div class="olp-grid">${children.map(childRow).join("")}</div>`;

    // 自动滚动到当前子 SKU (避开 sticky 父体, 居中显示其上下文)
    const selfEl = body.querySelector('[data-self="1"]');
    if (selfEl) {
      requestAnimationFrame(() => {
        const head = body.querySelector(".olp-head");
        const headH = head ? head.offsetHeight : 0;
        const br = body.getBoundingClientRect();
        const er = selfEl.getBoundingClientRect();
        body.scrollTop += (er.top - br.top) - headH
          - Math.max(0, (br.height - headH - er.height) / 2);
      });
    }
  } catch (e) {
    body.innerHTML = `<div style="text-align:center; padding:26px; color:#dc2626; font-size:0.82rem;">
      查询失败：${escapeHtml(e.message || "")}</div>`;
  }
}

function openOrderImg(src, fallback) {
  if (!src) return;
  const modal = document.getElementById("orderImgModal");
  const img = document.getElementById("orderImgLarge");
  img.dataset.fallback = fallback || "";
  img.style.visibility = "visible";
  // 原图 (如亚马逊 CDN) 加载失败时退回缩略图; 再失败提示
  img.onerror = function () {
    const fb = this.dataset.fallback;
    if (fb && this.src !== fb) {
      this.dataset.fallback = "";
      this.src = fb;
      return;
    }
    this.style.visibility = "hidden";
    showToast("图片加载失败，可尝试刷新重试", "error");
  };
  img.src = src;
  // 置顶显示: 在线产品/补录等弹窗层级更高时, 大图仍要压在最上层
  modal.style.zIndex = "10090";
  modal.style.display = "flex";
}

function closeOrderImg() {
  const modal = document.getElementById("orderImgModal");
  if (modal) modal.style.display = "none";
  const img = document.getElementById("orderImgLarge");
  if (img) {
    img.onerror = null;              // 先解绑, 避免清空 src 时触发「图片加载失败」提示
    img.removeAttribute("src");
    img.dataset.fallback = "";
  }
}

/* 操作列图标 (内联 SVG, 线条风格): view=详情 edit=补录 copy=复制 track=轨迹 */
const ROW_ICONS = {
  view: `<path d="M4 2h5l3 3v9H4z"/><path d="M9 2v3h3"/>
         <path d="M5.8 8h4.4M5.8 10.4h4.4"/>`,
  edit: `<path d="m10.6 3.4 2 2L7 11l-2.6.6L5 9z"/><path d="M3 14h10"/>`,
  copy: `<rect x="5.2" y="5.2" width="7" height="7" rx="1.6"/>
         <path d="M10.8 3.6h-6a1.6 1.6 0 0 0-1.6 1.6v6"/>`,
  track: `<path d="M12.2 6.8c0 3.2-4.2 6.4-4.2 6.4S3.8 10 3.8 6.8a4.2 4.2 0 1 1 8.4 0z"/>
          <circle cx="8" cy="6.8" r="1.5"/>`,
  /* 国内轨迹: 货车 */
  cn: `<path d="M2.2 4.5h7v6.2h-7z"/><path d="M9.2 6.5h2.5l2 2.1v2.1H9.2z"/>
       <circle cx="4.6" cy="11.9" r="1.3"/><circle cx="11.1" cy="11.9" r="1.3"/>`,
  /* 发货: 打包箱 + 向上出库箭头 */
  ship: `<path d="M3 7.8h10v6H3z"/>
         <path d="M3 10h2.4"/>
         <path d="M8 2.2v4.8"/>
         <path d="m5.9 4.1 2.1-2.2 2.1 2.2"/>`,
};

/* 套装二: 彩色徽章底 (row-act-view/edit/copy/track, 配色见 app.css) */
function rowIconBtn(kind, title, onclick, extraClass = "") {
  /* 不设 title: 避免鼠标悬停出现浏览器原生浮框 (仅保留 aria-label 供读屏) */
  return `<button class="btn btn-outline btn-sm row-act row-act-${kind}${extraClass}" type="button"
    aria-label="${escapeHtml(title)}" onclick="${onclick}">
    <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor"
      stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${ROW_ICONS[kind] || ""}</svg>
  </button>`;
}

/* 操作列发货按钮: 仅待发货且有运单号的订单显示 */
function canShipOrder(o) {
  if (!o) return false;
  const st = String(o.package_status || o.order_status || "");
  return st === "wait_seller_send" && !!String(o.tracking_no || "").trim();
}

let SHIP_BUSY = {};
/* 发货: 调店小秘发货接口, 等待2s核验发货成功, 更新本地已发货并消除倒计时 */
async function shipFulfillmentOrder(orderId) {
  const oid = Number(orderId) || 0;
  if (!oid || SHIP_BUSY[oid]) return;
  SHIP_BUSY[oid] = true;
  const row = document.querySelector(`#orderTableBody tr[data-oid="${oid}"]`);
  const btn = row ? row.querySelector(".row-act-ship") : null;
  if (btn) { btn.disabled = true; btn.style.opacity = "0.5"; }
  showToast("正在调用店小秘发货，请稍候…", "success");
  try {
    const res = await orderApi(`/api/fulfillment/orders/${oid}/ship`, {
      method: "POST", body: JSON.stringify({}),
    });
    showToast((res && res.msg) || "发货成功，订单已更新为已发货", "success");
    await loadOrders();
  } catch (e) {
    if (e.message !== "未登录") showToast("发货失败：" + (e.message || "未知错误"), "error");
  } finally {
    SHIP_BUSY[oid] = false;
    if (btn) { btn.disabled = false; btn.style.opacity = ""; }
  }
}

/* 复制按钮 + 悬停浮层: 仅复制 (保持原效果) / 复制跳转 (复制完打开货代在线链接) */
function copySplitBtn(orderId) {
  return `<span class="copy-split">
    ${rowIconBtn("copy", "复制整行（可直接粘贴到在线表格）", `copyOrderRow(${orderId})`)}
    <span class="copy-split-menu">
      <button type="button" class="copy-split-item" onclick="copyOrderRow(${orderId})">仅复制</button>
      <button type="button" class="copy-split-item jump" onclick="copyOrderRowAndJump(${orderId})">复制跳转</button>
    </span>
  </span>`;
}

function renderOrderRows(tbody, rows) {
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="26" class="order-state-cell"><div class="order-state-inner">
      🧾 暂无订单数据，点击右上角「🔄 批量更新」拉取</div></td></tr>`;
    syncOrderSelectionUI();
    return;
  }
  tbody.innerHTML = rows.map(o => `
    <tr data-oid="${o.id}" data-src="${o.src_id || 0}" data-purchase="${purchaseDateArg(o)}">
      <td style="text-align:center; padding:8px 4px;">
        <input type="checkbox" class="order-row-check" value="${o.id}"
          ${orderState.selected.has(o.id) ? "checked" : ""}
          style="width:14px; height:14px; cursor:pointer;">
      </td>
      <td style="max-width:0; overflow:hidden;">
        ${o.order_sn ? `<span class="copy-chip" data-v="${escapeHtml(o.order_sn)}"
            style="display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
                   font-weight:700; color:#0f172a; font-size:0.84rem;"
            title="${escapeHtml(o.order_sn)}（点击复制）"
            onclick="copyTextValue(this.dataset.v, '订单号')">${escapeHtml(o.order_sn)}</span>`
          : `<span style="color:#cbd5e1;">—</span>`}
      </td>
      <td style="text-align:center;">${orderImgCell(o)}</td>
      <td style="text-align:center;">${productCell(o)}</td>
      <td style="font-size:0.76rem; color:#334155; max-width:100px; white-space:nowrap; text-align:center;">
        ${skuCell(o)}
      </td>
      <td title="${escapeHtml(cnyTip(o.order_amount))}"
        style="text-align:right; font-size:0.76rem; color:#334155; white-space:nowrap;">${fmtMoney(o.order_amount, o.currency)}</td>
      <td style="font-size:0.78rem; color:#475569; white-space:nowrap;">${escapeHtml((o.gmt_order || "").slice(0, 16) || "—")}</td>
      <td style="text-align:center; white-space:nowrap;">
        <div style="display:flex; flex-direction:column; align-items:center; gap:1px;">
          <div>${statusChip(o.package_status, o.package_status_text)}${mergeChip(o)}</div>
          ${shipDeadlineInline(o)}
        </div>
      </td>
      <td style="font-size:0.78rem; white-space:nowrap; max-width:108px; overflow:hidden;">
        ${o.tracking_no ? `${trackJumpCell(o)}
            ${prevTrackingLine(o)}
            ${o.tracking_company ? `<div style="font-size:0.68rem; color:#94a3b8; margin-top:2px; max-width:96px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${escapeHtml(o.tracking_company)}">${escapeHtml(o.tracking_company)}</div>` : ""}`
          : `<span style="color:#cbd5e1;">—</span>`}
      </td>
      <td class="js-track-status" style="text-align:center; white-space:nowrap;">
        <span class="js-track-chip">${trackChip(o.track_status_name, {
          orderId: Number(o.id), orderSn: o.order_sn, trackTime: o.track_time || "",
        })}</span>${unregInline(o)}
      </td>
      <td class="js-track-cn cn-track-cell">${domesticTrackSummaryCell(o)}</td>
      <td class="js-track-desc track-desc-cell">${trackSummaryCell(o)}</td>
      <td class="js-track-at track-time-cell" style="font-size:0.72rem; color:#64748b; text-align:center;">
        ${escapeHtml((o.track_refreshed_at || "").slice(0, 16) || "—")}
      </td>
      <td style="text-align:center; white-space:nowrap; font-size:0.76rem;">${mailProfitCell(o)}</td>
      <td style="text-align:center; white-space:nowrap; font-size:0.76rem; color:#334155;">${purchasePriceCell(o)}</td>
      <td style="text-align:center; white-space:nowrap; font-size:0.76rem; color:#334155;">${billFreightCell(o)}</td>
      <td style="text-align:center; white-space:nowrap; font-size:0.76rem; color:#334155;">${otherFeeCell(o)}</td>
      <td style="text-align:center; white-space:nowrap; font-size:0.76rem; color:#334155;">${remarkCell(o)}</td>
      ${DOC_TYPES.map(dt => `<td class="doc-cell">${docCell(o, dt.key)}</td>`).join("")}
      <td style="text-align:center; padding:2px 2px;">
        <div style="display:flex; flex-direction:column; gap:2px; align-items:center;">
          <div style="display:flex; gap:4px;">
            ${rowIconBtn("view", "查看订单详情", `openOrderDetail(${o.id})`)}
            ${rowIconBtn("edit", "补录信息（采购日期 / 国内包裹数量 / 国内单号）",
              `openOrderSupplement(${o.id})`,
              isSupplemented(o) ? "" : " supp-pending")}
          </div>
          <div style="display:flex; gap:4px;">
            ${copySplitBtn(o.id)}
            ${window.FM_CAN_EDIT === false ? "" : rowIconBtn("cn",
              "同步国内轨迹（百度无头查询并展示轨迹路径）",
              `syncDomesticTrack(${Number(o.id) || 0}, this)`)}
            ${canShipOrder(o) ? rowIconBtn("ship", "发货（调用店小秘完成发货）", `shipFulfillmentOrder(${Number(o.id) || 0})`) : ""}
          </div>
        </div>
      </td>
    </tr>`).join("");
  syncOrderSelectionUI();
}

/* ───────── 批量选择 ───────── */
function syncOrderSelectionUI() {
  const bar = document.getElementById("orderSelBar");
  const hint = document.getElementById("orderSelHint");
  const count = orderState.selected.size;
  if (bar) bar.style.display = count ? "inline-flex" : "none";
  if (hint) hint.innerHTML = `已选 <b>${count}</b> 单`;
  const all = document.getElementById("orderCheckAll");
  const boxes = [...document.querySelectorAll("#orderTableBody .order-row-check")];
  if (all) {
    all.checked = boxes.length > 0 && boxes.every(b => b.checked);
    all.indeterminate = boxes.some(b => b.checked) && !all.checked;
  }
}

function renderOrderPager() {
  const { page, pages, total } = orderState;
  document.getElementById("orderPageInfo").innerText =
    total ? `第 ${page} / ${pages} 页 · 共 ${total} 单` : "共 0 单";
  document.getElementById("orderPrevBtn").disabled = page <= 1;
  document.getElementById("orderNextBtn").disabled = pages === 0 || page >= pages;
  if (FM_VARIANT) {
    const bar = document.getElementById("orderStatBar");
    if (bar) {
      bar.innerHTML =
        `<span class="tag-badge" style="background:#f1f5f9; color:#475569; border:none;">共 ${orderState.total} 单</span>` +
        `<span class="tag-badge" style="background:#eff6ff; color:#1d4ed8; border:none;">当前页 ${orderState.rows.length} 单</span>`;
    }
  }
}

function gotoOrderPage(delta) {
  const target = orderState.page + delta;
  if (target < 1 || (orderState.pages && target > orderState.pages)) return;
  orderState.page = target;
  loadOrders();
}

function resetOrderFilters() {
  ["orderKeyword", "orderDateFrom", "orderDateTo", "orderSku"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = "";
  });
  ["orderStatus", "orderShop"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = "";
  });
  orderState.page = 1;
  loadOrders();
}

/* ───────────── 详情 ───────────── */
/* 采购链接: 点击复制（供右侧复制按钮调用） */
function copyPurchaseLink(el) {
  const txt = String((el && (el.dataset.link || el.innerText)) || "").trim();
  if (!txt) return;
  const shortTxt = txt.length > 60 ? txt.slice(0, 60) + "…" : txt;
  const done = () => showToast("已复制采购链接：" + shortTxt, "success");
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(txt).then(done).catch(() => fallbackCopyText(txt, done));
  } else {
    fallbackCopyText(txt, done);
  }
}

/* 采购链接展示: 仅显示部分（超出省略），点击链接直接新窗口打开，右侧带复制按钮 */
function purchaseLinkCell(link, escFn) {
  const url = String(link || "").trim();
  if (!url) return "";
  const esc = typeof escFn === "function" ? escFn : escapeHtml;
  const safeUrl = esc(url);
  const isValidHttp = /^https?:\/\//i.test(url);
  const linkHtml = isValidHttp
    ? `<a href="${safeUrl}" target="_blank" rel="noopener noreferrer" title="${safeUrl}"
         onclick="event.stopPropagation();"
         style="display:inline-block; max-width:240px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:#2563eb; text-decoration:none; vertical-align:bottom; cursor:pointer;">${safeUrl}</a>`
    : `<span title="${safeUrl}"
         style="display:inline-block; max-width:240px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:#64748b; vertical-align:bottom;">${safeUrl}</span>`;
  return `<span style="display:inline-flex; align-items:center; justify-content:flex-end; gap:6px; max-width:100%; min-width:0; flex-wrap:nowrap;">
      ${linkHtml}
      <button type="button" class="btn btn-outline btn-sm" data-link="${safeUrl}" title="复制完整采购链接"
        onclick="event.stopPropagation(); copyPurchaseLink(this)"
        style="flex-shrink:0; padding:1px 7px; font-size:0.7rem; line-height:1.4; white-space:nowrap;">📋 复制</button>
    </span>`;
}
function fallbackCopyText(txt, done) {
  try {
    const ta = document.createElement("textarea");
    ta.value = txt; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select(); document.execCommand("copy");
    document.body.removeChild(ta); done();
  } catch (e) { showToast("复制失败，请手动复制", "error"); }
}

async function openOrderDetail(id) {
  if (FM_VARIANT && typeof openFmDetailModal === "function") return openFmDetailModal(id);
  const modal = document.getElementById("orderDetailModal");
  const bodyEl = document.getElementById("orderDetailBody");
  document.getElementById("orderDetailTitle").innerText = "订单详情";
  document.getElementById("orderDetailSub").innerText = "加载中...";
  bodyEl.innerHTML = `<div style="text-align:center; padding:36px; color:#94a3b8;">⏳ 正在加载...</div>`;
  modal.style.display = "flex";
  try {
    const body = await orderApi(`/api/orders/${id}`);
    const o = body.data || {};
    const items = o.items || [];
    const raw = o.raw || {};
    const orderInfo = raw.orderInfo || {};
    const consignee = raw.consigneeInfo || {};
    const logistics = raw.logisticsAgentProductInfo || {};

    document.getElementById("orderDetailTitle").innerText = o.order_sn || "订单详情";
    document.getElementById("orderDetailSub").innerHTML =
      `${escapeHtml(o.platform_name || o.platform || "")} · ${escapeHtml(clipShopName(o))} · ${statusChip(o.package_status, o.package_status_text)}`;

    const infoRow = (label, value) =>
      `<div style="display:flex; justify-content:space-between; gap:12px; padding:5px 0; border-bottom:1px dashed #e2e8f0;">
         <span style="color:#64748b; font-size:0.78rem;">${label}</span>
         <span style="font-size:0.8rem; color:#0f172a; text-align:right;">${value || "—"}</span>
       </div>`;

    const itemCards = items.map(it => {
      const qty = Number(it.quantity) || 0;
      const lineTotal = Number(it.originalPrice) || 0;
      // originalPrice 是这一行的总价, 除以件数得到单价
      const unit = qty > 0 ? Math.round(lineTotal / qty) : lineTotal;
      return `
      <div style="display:flex; gap:10px; padding:10px; border:1px solid #e2e8f0; border-radius:8px; margin-bottom:8px;">
        <img src="${escapeHtml(it.picUrl || it.originalPicUrl || "")}" alt=""
          style="width:56px; height:56px; object-fit:cover; border-radius:6px; background:#f1f5f9; flex-shrink:0;"
          onerror="this.style.visibility='hidden'">
        <div style="flex:1; min-width:0;">
          <div style="font-size:0.8rem; color:#0f172a; line-height:1.45;">${escapeHtml(it.title || "—")}</div>
          <div style="font-size:0.72rem; color:#94a3b8; margin-top:4px;">
            SKU: ${escapeHtml(it.platformOuterSkuId || it.platformItemId || "—")}
            ${it.skuSubName ? " · " + escapeHtml(it.skuSubName) : ""}
          </div>
        </div>
        <div style="text-align:right; flex-shrink:0; min-width:72px;">
          <div style="font-size:0.68rem; color:#94a3b8;">单价</div>
          <div style="font-size:0.84rem; font-weight:700; color:#0f172a;">${fmtMoney(unit, o.currency)}</div>
          <div style="font-size:0.7rem; color:#64748b; margin-top:2px;">× ${qty} 件</div>
          <div style="font-size:0.72rem; color:#475569; margin-top:1px;">共 ${fmtMoney(lineTotal, o.currency)}</div>
        </div>
      </div>`;
    }).join("");

    // 运单号: 当前值 + 上一次值(删除线), 支持在详情内直接修改
    const prevNo = String(o.prev_tracking_no || "").trim();
    const curNo = String(o.tracking_no || "").trim();
    const trackingRow = `
      <div style="padding:5px 0; border-bottom:1px dashed #e2e8f0;">
        <div style="display:flex; justify-content:space-between; gap:12px;">
          <span style="color:#64748b; font-size:0.78rem;">运单号</span>
          <span style="font-size:0.8rem; text-align:right;">
            ${prevNo && prevNo !== curNo ? `<span
              style="color:#94a3b8; text-decoration:line-through; margin-right:6px;">${escapeHtml(prevNo)}</span>` : ""}
            <span id="orderTrackingCurrent" data-v="${escapeHtml(curNo)}"
              style="color:#0f172a; font-weight:700;">${curNo ? escapeHtml(curNo) : "—"}</span>
            ${Number(o.tracking_no_manual) === 1 ? `<span title="人工修正过, 妙手同步不会覆盖"
              style="font-size:0.66rem; color:#b45309; background:#fef3c7; border-radius:9999px;
              padding:1px 6px; margin-left:4px;">人工</span>` : ""}
            <button class="btn btn-outline btn-sm" type="button"
              style="padding:0 6px; font-size:0.68rem; margin-left:6px;"
              onclick="startEditTrackingNo()">✏️ 修改</button>
          </span>
        </div>
        <div id="orderTrackingEditBox" style="display:none; align-items:center; gap:6px; margin-top:6px;">
          <input type="text" id="orderTrackingInput" class="form-input" placeholder="输入新的运单号"
            style="flex:1; padding:4px 8px; font-size:0.76rem;"
            onkeydown="if(event.key==='Enter'){saveTrackingNo(${o.id})}">
          <button class="btn btn-primary btn-sm" type="button" style="padding:3px 10px; font-size:0.72rem;"
            onclick="saveTrackingNo(${o.id})">保存</button>
          <button class="btn btn-outline btn-sm" type="button" style="padding:3px 10px; font-size:0.72rem;"
            onclick="cancelEditTrackingNo()">取消</button>
        </div>
      </div>`;

    bodyEl.innerHTML = `
      <div style="display:grid; grid-template-columns:1fr 1fr; gap:0 24px;">
        <div>
          <div style="font-weight:700; font-size:0.85rem; color:#334155; margin-bottom:6px;">📋 订单信息</div>
          ${infoRow("平台订单号", escapeHtml(o.order_sn))}
          ${infoRow("妙手包裹号", escapeHtml(o.app_package_no))}
          ${infoRow("平台 / 站点", escapeHtml((o.platform_name || o.platform || "") + (o.site ? " · " + o.site : "")))}
          ${infoRow("店铺", escapeHtml(clipShopName(o)))}
          ${infoRow("商品标识", escapeHtml(o.product_label))}
          ${infoRow("简版标识", productCell(o))}
          ${infoRow("平台状态", escapeHtml(o.platform_status))}
          ${infoRow("下单时间", escapeHtml(o.gmt_order))}
          ${infoRow("支付时间", escapeHtml(o.gmt_pay))}
          ${infoRow("发货时间", escapeHtml(o.gmt_delivery))}
          ${infoRow("最迟发货", escapeHtml(o.gmt_last_delivery))}
          ${infoRow("最迟送达", o.latest_delivery_at
            ? `<span style="color:#ea580c; font-weight:700;">${escapeHtml(o.latest_delivery_at)}</span> ${deliveryTagHtml(o)}` : "")}
        </div>
        <div>
          <div style="font-weight:700; font-size:0.85rem; color:#334155; margin-bottom:6px;">💰 金额 / 收货 / 物流</div>
          ${infoRow("订单金额", fmtMoney(o.order_amount, o.currency))}
          ${infoRow("支付金额", fmtMoney(o.pay_amount, o.currency))}
          ${infoRow("商品金额", fmtMoney(o.product_amount, o.currency))}
          ${infoRow("平台佣金", fmtMoney(o.commission_fee, o.currency))}
          ${infoRow("收货地区", escapeHtml([consignee.countryName || consignee.country, consignee.state].filter(Boolean).join(" / ")))}
          ${trackingRow}
          ${infoRow("物流公司", escapeHtml(logistics.logisticsCompany || logistics.productName || "—"))}
          ${infoRow("配送城市", escapeHtml(o.receiver_city))}
          ${infoRow("采购日期", escapeHtml(o.purchase_date))}
          ${infoRow("国内包裹数", o.domestic_package_count ? String(o.domestic_package_count) : "")}
          ${infoRow("国内单号", o.domestic_tracking_no
        ? cnTrackingCell(o.domestic_tracking_no) : "")}
          ${infoRow("采购链接", purchaseLinkCell(o.purchase_link, escapeHtml))}
          ${infoRow("买家留言", escapeHtml(orderInfo.buyerMessage))}
          ${infoRow("备注", escapeHtml(orderInfo.appNote || orderInfo.sellerNote))}
        </div>
      </div>
      <div style="margin-top:16px;">
        <div style="font-weight:700; font-size:0.85rem; color:#334155; margin-bottom:8px;">📦 商品明细（${items.length}）</div>
        ${itemCards || `<div style="color:#94a3b8; font-size:0.8rem;">无商品明细</div>`}
      </div>`;
  } catch (e) {
    if (e.message !== "未登录") {
      document.getElementById("orderDetailSub").innerText = "加载失败";
      bodyEl.innerHTML = `<div style="text-align:center; padding:36px; color:#dc2626;">❌ ${escapeHtml(e.message)}</div>`;
    }
  }
}

function closeOrderDetail() {
  document.getElementById("orderDetailModal").style.display = "none";
}

/* ───────── 一键复制整行 (TSV + HTML 表格, 可直接粘贴到在线表格) ───────── */
/* 采购日期统一输出 YYYYMMDD (2026-10-03 / 2026/10/03 → 20261003) */
function fmtPurchaseDateYmd(v) {
  const s = String(v == null ? "" : v).trim();
  if (!s) return "";
  const m = s.match(/(\d{4})\D{0,2}(\d{1,2})\D{0,2}(\d{1,2})/);
  if (m) return `${m[1]}${m[2].padStart(2, "0")}${m[3].padStart(2, "0")}`;
  const digits = s.replace(/\D/g, "");
  return digits.length >= 8 ? digits.slice(0, 8) : digits;
}

/* 产品图片链接: 优先放大图 */
function clipImageUrl(o) {
  const it = (o.items || [])[0] || {};
  return it.originalPicUrl || it.picUrl || o.cover_img_big || o.cover_img || "";
}

/* 产品名称及备注: 第 1 行 SKU, 第 2 行商品标识全称 */
function clipProductName(o) {
  const it = (o.items || [])[0] || {};
  const sku = String(o.sku || it.platformOuterSkuId || it.platformItemId
    || it.platformSkuId || "").trim();
  const label = String(o.product_label || it.title || "").trim();
  return [sku, label].filter(Boolean).join("\n");
}

/* 店铺名替换: 复制到表格时用对外店铺简称 (妙手店铺名带卖家 ID 后缀, 如 A3IM82P5RF6MRV-fe-JP) */
const CLIP_SHOP_ALIAS = { "A3IM82P5RF6MRV": "金梧汇辰" };
function clipShopName(o) {
  const name = String(o.shop_name || "").trim();
  if (!name) return "";
  if (CLIP_SHOP_ALIAS[name]) return CLIP_SHOP_ALIAS[name];
  const hit = Object.keys(CLIP_SHOP_ALIAS).find(k => name.includes(k));
  return hit ? CLIP_SHOP_ALIAS[hit] : name;
}

/* 商品件数: items 里 quantity 之和 (一个包裹里装了几件商品) */
function clipItemQty(o) {
  return (o.items || []).reduce((s, it) => s + (Number(it.quantity) || 0), 0);
}

/* SKU 列: 多件时显示「n件 + SKU 全称」(n 标红); 单件照常显示 SKU
   单击复制 SKU 全称, 双击复制第一个「-」之前的内容 */
function skuCell(o) {
  const sku = String(o.sku || "").trim();
  const qty = clipItemQty(o);
  if (!sku && qty <= 1) return `<span style="color:#cbd5e1;">—</span>`;
  const tip = (sku || "—") + (qty > 1 ? `（共 ${qty} 件）` : "") + "（单击复制 SKU，双击复制第一个 - 前的内容）";
  const label = (qty > 1 ? `<b style="color:#dc2626;">${qty}件</b>` : "") +
    (sku ? escapeHtml(sku) : `<span style="color:#94a3b8;">—</span>`);
  return `<div class="cell-flex"><span class="copy-chip" title="${escapeHtml(tip)}"
      data-v="${escapeHtml(sku)}"
      style="min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; cursor:pointer;"
      onclick="skuClickCopy(this)" ondblclick="skuDblCopy(this)">${label}</span>
    ${sku ? `<button type="button" class="sku-rel-btn mini-tag" data-opsku="${escapeHtml(sku)}"
      title="查看父体 / 兄弟 SKU" onclick="openOnlineProduct(this.dataset.opsku)">🔗</button>` : ""}</div>`;
}

/* 单击复制 SKU 全称: 延迟 220ms, 双击时取消, 避免两次点击各复制一次 */
function skuClickCopy(el) {
  const sku = el.dataset.v || "";
  clearTimeout(el._copyTimer);
  el._copyTimer = setTimeout(() => copyTextValue(sku, "SKU"), 220);
}

/* 双击复制 SKU 第一个「-」之前的内容 (没有 - 则复制整个 SKU) */
function skuDblCopy(el) {
  clearTimeout(el._copyTimer);
  const sku = String(el.dataset.v || "").trim();
  const head = sku.split("-")[0].trim();
  copyTextValue(head || sku, "SKU（- 前）");
}

/* 亚马逊售卖单价: 子 SKU 售价 × 件数 → 7000（11件共77000） */
function clipUnitPrice(o) {
  const it = (o.items || [])[0] || {};
  const unit = Math.round(Number(o.online_price || it.originalPrice || 0) || 0);
  const qty = clipItemQty(o);
  if (!unit) return null;
  return { unit, qty, total: unit * qty };
}

function clipUnitPriceText(o) {
  const d = clipUnitPrice(o);
  if (!d) return "";
  return d.qty > 1 ? `${d.unit}（${d.qty}件共${d.total}）` : String(d.unit);
}

function clipUnitPriceHtml(o) {
  const d = clipUnitPrice(o);
  if (!d) return "";
  return d.qty > 1
    ? `${d.unit}<span style="color:#ff0000;">（${d.qty}件共${d.total}）</span>`
    : String(d.unit);
}

/* 国内包裹数量文案: 1（8件商品）; 只 1 件商品时不加括号 (纯文本版) */
function clipPackageCountText(o) {
  const cnt = Number(o.domestic_package_count || 0) || 0;
  if (!cnt) return "";
  const qty = clipItemQty(o);
  return qty > 1 ? `${cnt}（${qty}件商品）` : String(cnt);
}

/* 同上, 件数部分标红 (仅 HTML 剪贴板/在线表格生效) */
function clipPackageCountHtml(o) {
  const cnt = Number(o.domestic_package_count || 0) || 0;
  if (!cnt) return "";
  const qty = clipItemQty(o);
  return qty > 1
    ? `${cnt}<span style="color:#ff0000;">（${qty}件商品）</span>`
    : String(cnt);
}

/* 复制列的顺序: 与目标在线表格的列顺序一致 (无值自动留空) */
/* type: image=下载图片后内嵌单元格; multiline=单元格内换行; html=富文本单元格 */
const CLIP_COLUMNS = [
  {
    label: "采购日期",
    value: o => fmtPurchaseDateYmd(o.purchase_date) || "待补录",
    html: o => {
      const v = fmtPurchaseDateYmd(o.purchase_date);
      return v ? escapeHtml(v) : `<span style="color:#ff0000;"><font color="#ff0000">待补录</font></span>`;
    },
    tdStyle: o => (fmtPurchaseDateYmd(o.purchase_date) ? "" : "color:#ff0000;"),
  },
  { label: "仓库发货日期", value: () => "" },
  { label: "产品图片", type: "image", value: o => clipImageUrl(o) },
  { label: "产品名称及备注", type: "multiline", value: o => clipProductName(o) },
  {
    label: "国内包裹数量",
    value: o => clipPackageCountText(o) || "待补录",   // 纯文本: 1（8件商品）
    html: o => clipPackageCountHtml(o)                  // 富文本: 件数红色
      || `<span style="color:#ff0000;"><font color="#ff0000">待补录</font></span>`,
    tdStyle: o => (clipPackageCountHtml(o) ? "" : "color:#ff0000;"),
  },
  {
    label: "国内单号",
    value: o => o.domestic_tracking_no || "待补录",
    html: o => (o.domestic_tracking_no
      ? escapeHtml(o.domestic_tracking_no)
      : `<span style="color:#ff0000;"><font color="#ff0000">待补录</font></span>`),
    tdStyle: o => (o.domestic_tracking_no ? "" : "color:#ff0000;"),
  },
  { label: "国际单号", value: o => o.tracking_no },
  { label: "订单号", value: o => o.order_sn },
  { label: "收件人名字", value: o => {
      const c = (o.raw && o.raw.consigneeInfo) || {};
      return c.name || c.receiverName || c.consigneeName || "";
    } },
  {
    label: "亚马逊售卖单价",
    value: o => clipUnitPriceText(o),   // 7000（11件共77000）
    html: o => clipUnitPriceHtml(o),    // 件数与合计部分标红
  },
  { label: "换单号", value: () => "" },
  { label: "采购订单号", value: () => "" },
  { label: "店铺", value: o => clipShopName(o) },
  { label: "备注", value: o => {
      const oi = (o.raw && o.raw.orderInfo) || {};
      return oi.appNote || oi.sellerNote || oi.buyerMessage || "";
    } },
  { label: "与客户沟通", value: () => "" },
  { label: "出库重量", value: () => "" },
];

/* 写入剪贴板: 同时放 text/html(表格) 与 text/plain(TSV), 在线表格两种都能识别
   html 可为 Promise<Blob|string>: 图片需先下载, 用 Promise 保证仍在用户点击手势内写入 */
async function writeRichClipboard(html, text) {
  const toBlob = h => (h instanceof Blob ? h : new Blob([String(h)], { type: "text/html" }));
  if (navigator.clipboard && window.ClipboardItem && window.isSecureContext) {
    try {
      await navigator.clipboard.write([new ClipboardItem({
        "text/html": html instanceof Promise ? html.then(toBlob) : toBlob(html),
        "text/plain": new Blob([text], { type: "text/plain" }),
      })]);
      return true;
    } catch (e) {
      // 回退: 部分浏览器不支持 ClipboardItem 的 Promise 值, 等 HTML 就绪后再写一次
      try {
        const ready = html instanceof Promise ? await html : html;
        await navigator.clipboard.write([new ClipboardItem({
          "text/html": toBlob(ready),
          "text/plain": new Blob([text], { type: "text/plain" }),
        })]);
        return true;
      } catch (e2) { /* 继续回退到纯文本 */ }
    }
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try { await navigator.clipboard.writeText(text); return true; } catch (e) { /* 继续回退 */ }
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.cssText = "position:fixed; left:-9999px; top:0;";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  document.body.removeChild(ta);
  return ok;
}

/* 单个单元格 HTML: 图片放 https 外链图 (Excel/WPS 粘贴时会自动下载嵌入),
   多行文本用 <br> 换行; 所有单元格统一水平/垂直居中 (在线文档粘贴后即居中) */
const CLIP_TD_CENTER = `align="center" style="text-align:center; vertical-align:middle;"`;

function clipCellHtml(col, raw, order) {
  if (col.type === "image") {
    return raw ? `<td ${CLIP_TD_CENTER}><img src="${escapeHtml(raw)}"
        width="80" height="80" style="width:80px;height:80px;"></td>`
      : `<td ${CLIP_TD_CENTER}></td>`;
  }
  if (col.type === "multiline") {
    return `<td align="center" style="text-align:center; vertical-align:middle; white-space:pre-wrap;">${
      escapeHtml(raw).replace(/\r?\n/g, "<br>")}</td>`;
  }
  // 富文本列 (如「国内包裹数量」件数标红): 直接输出列自带的 html
  if (col.html && order) {
    const rich = col.html(order);
    if (rich) {
      // 部分在线文档会把「整格只有一个 span」的样式扁平化, 允许列在 td 上补样式兜底
      const extra = typeof col.tdStyle === "function"
        ? String(col.tdStyle(order) || "").trim() : "";
      return extra
        ? `<td align="center" style="text-align:center; vertical-align:middle; ${extra}">${rich}</td>`
        : `<td ${CLIP_TD_CENTER}>${rich}</td>`;
    }
  }
  return `<td ${CLIP_TD_CENTER}>${escapeHtml(raw.replace(/\s*\n\s*/g, " ").trim())}</td>`;
}

/* 单行 HTML 表格 */
function buildClipRowHtml(values, order) {
  return `<table><tbody><tr>${CLIP_COLUMNS.map((col, i) =>
    clipCellHtml(col, values[i] || "", order)).join("")}</tr></tbody></table>`;
}

/* 剪贴板纯文本: 单元格内换行替换成空格 (TSV 里换行会被识别成新行) */
function clipCellText(v) {
  return String(v == null ? "" : v).replace(/\s*\n\s*/g, " ").trim();
}

/* 复制单行订单: 未补录先弹框提醒, 补录完整直接复制
   jump=true (复制跳转): 复制成功后打开货代管理默认货代的在线链接 */
async function copyOrderRow(orderId, jump = false) {
  if (FM_VARIANT) {
    // 履约: 直接用列表行数据 (含补录/包裹/收货人), 不再请求订单接口
    const o = (orderState.rows || []).find(r => Number(r.id) === Number(orderId));
    if (!o) { showToast("订单数据已刷新，请重试", "error"); return false; }
    const missing = suppMissingFields(o);
    if (missing.length) { openSuppWarnModal(o, missing, jump); return false; }
    const ok = await doCopyOrderRow(o);
    if (!ok) return false;
    if (jump) await jumpToForwarderLink();
    else showToast(lastCopyHint, "success");
    return true;
  }
  try {
    const body = await orderApi(`/api/orders/${orderId}`);
    const o = body.data || {};
    const missing = suppMissingFields(o);
    if (missing.length) { openSuppWarnModal(o, missing, jump); return false; }
    const ok = await doCopyOrderRow(o);
    if (!ok) return false;
    if (jump) await jumpToForwarderLink();
    else showToast(lastCopyHint, "success");
    return true;
  } catch (e) {
    if (e.message !== "未登录") showToast("复制失败: " + e.message, "error");
    return false;
  }
}

/* 复制跳转 (操作列悬停菜单) */
async function copyOrderRowAndJump(orderId) {
  await copyOrderRow(orderId, true);
}

/* 复制: 仅复制已勾选的订单 → 纯数据行表格 (不含表头), 可直接粘贴到在线文档
   未勾选先提示选择; 勾选中有未补录的则弹框列出缺项, 确认后再复制 */
async function copyOrdersRows(jump = false) {
  const ids = [...orderState.selected];
  if (!ids.length) { showToast("请先勾选要复制的订单", "error"); return; }
  if (ids.length > 100) { showToast("单次最多复制 100 单，请减少勾选", "error"); return; }
  let orders = [];
  if (FM_VARIANT) {
    orders = ids.map(id => (orderState.rows || []).find(r => Number(r.id) === Number(id)))
      .filter(Boolean);
    if (!orders.length) { showToast("订单数据已刷新，请重试", "error"); return; }
  } else {
    try {
      const results = await Promise.all(ids.map(id =>
        orderApi(`/api/orders/${id}`).then(b => b.data).catch(() => null)));
      orders = results.filter(Boolean);
    } catch (e) {
      if (e.message !== "未登录") showToast("复制失败: " + e.message, "error");
      return;
    }
  }
  if (!orders.length) { showToast("订单数据加载失败，请重试", "error"); return; }

  const pending = orders.filter(o => suppMissingFields(o).length);
  if (pending.length) { openBatchSuppWarn(pending, orders, jump); return; }
  const ok = await writeOrdersRows(orders, jump);
  if (ok && jump) await jumpToForwarderLink();
}

/* 复制跳转 (顶部工具栏): 勾选订单复制后打开货代在线链接 */
async function copyOrdersRowsAndJump() {
  await copyOrdersRows(true);
}

/* 实际写入剪贴板: 多行订单 (无表头), 粘贴到在线表格即成一整块数据
   silent=true 时不弹复制结果提示 (交给跳转逻辑合并提示) */
async function writeOrdersRows(orders, silent = false) {
  const rows = orders.map(o => CLIP_COLUMNS.map(c => {
    let v = "";
    try { v = c.value(o); } catch (e) { v = ""; }
    return String(v == null ? "" : v);
  }));
  const bodyRows = orders.map((o, idx) =>
    `<tr>${CLIP_COLUMNS.map((col, i) =>
      clipCellHtml(col, rows[idx][i] || "", o)).join("")}</tr>`).join("");
  const html = `<table><tbody>${bodyRows}</tbody></table>`;
  const text = rows.map(r => r.map(clipCellText).join("\t")).join("\n");

  const ok = await writeRichClipboard(html, text);
  const pending = orders.filter(o => suppMissingFields(o).length).length;
  const extra = pending ? `；其中 ${pending} 单未补录` : "";
  if (!ok) { showToast("复制失败，请检查浏览器剪贴板权限", "error"); return false; }
  lastCopyHint = `已复制 ${orders.length} 单${extra}`;
  if (!silent) showToast(lastCopyHint, "success");
  return true;
}

/* 申诉导出: 按亚马逊「フルフィルメント記録」模板导出已勾选订单 (未勾选先提示选择) */
function exportOrdersAppealXlsx() {
  let ids = [...orderState.selected];
  if (!ids.length) { showToast("请先勾选要导出的订单", "error"); return; }
  if (ids.length > 200) { showToast("单次最多导出 200 单，请减少勾选", "error"); return; }
  if (FM_VARIANT) {
    // 履约行 id 为 fm_orders.id, 申诉导出需要订单模块的原始行 id
    ids = ids.map(id => {
      const r = (orderState.rows || []).find(x => Number(x.id) === Number(id));
      return r ? Number(r.src_id || 0) : 0;
    }).filter(Boolean);
    if (!ids.length) {
      showToast("勾选订单尚未同步到订单模块，无法导出申诉表", "error");
      return;
    }
  }
  showToast(`正在导出申诉表格 ${ids.length} 单...`);
  window.location.href = `/api/orders/export-appeal-xlsx?ids=${ids.join(",")}`;
}

/* 补录缺项: 采购日期 / 国内包裹数量 / 国内单号 (空数组表示已补录) */
function suppMissingFields(o) {
  const miss = [];
  if (!String(o.purchase_date || "").trim()) miss.push("采购日期");
  if (!(Number(o.domestic_package_count || 0) > 0)) miss.push("国内包裹数量");
  if (!String(o.domestic_tracking_no || "").trim()) miss.push("国内单号");
  return miss;
}

let suppWarnOrder = null;
let suppWarnBatch = null;   // 批量复制待确认: {pending:[未补录订单], orders:[全部订单]}
let suppWarnJump = false;   // 单行复制: 点「仍要复制」后是否继续跳转货代在线链接
let lastCopyHint = "";      // 最近一次复制的结果文案 (拼进跳转提示)

/* 批量复制前的未补录提醒: 列出未补录订单及缺项, 确认后仍可复制 */
function openBatchSuppWarn(pending, orders, jump = false) {
  suppWarnOrder = null;
  suppWarnBatch = { pending: pending, orders: orders };
  suppWarnJump = !!jump;
  const modal = document.getElementById("orderSuppWarnModal");
  if (!modal) {   // 兜底: 弹窗不存在时用 toast 提醒, 不复制
    showToast(`有 ${pending.length} 单未补录，请先补录再复制`, "error");
    return;
  }
  document.getElementById("suppWarnSub").innerText =
    `已选 ${orders.length} 单，其中 ${pending.length} 单未补录`;
  document.getElementById("suppWarnMissing").innerHTML =
    pending.slice(0, 20).map(o => {
      const miss = suppMissingFields(o);
      return `<div style="flex-basis:100%; display:flex; align-items:center; gap:5px; flex-wrap:wrap;">
        <span style="font-size:0.76rem; font-weight:700; color:#0f172a;">${
          escapeHtml(o.order_sn || o.app_package_no || o.id)}</span>
        ${miss.map(m => `<span style="display:inline-block; padding:1px 7px; border-radius:9999px;
          font-size:0.68rem; font-weight:700; background:#fef2f2; color:#dc2626;
          border:1px solid #fecaca;">缺 ${escapeHtml(m)}</span>`).join("")}
      </div>`;
    }).join("") + (pending.length > 20
      ? `<div style="flex-basis:100%; font-size:0.72rem; color:#94a3b8;">
          … 另有 ${pending.length - 20} 单未补录</div>`
      : "");
  const goBtn = document.getElementById("suppWarnGoBtn");
  if (goBtn) goBtn.style.display = "none";   // 批量场景不提供单条「去补录」
  modal.style.display = "flex";
}

function openSuppWarnModal(o, missing, jump = false) {
  suppWarnOrder = o;
  suppWarnBatch = null;
  suppWarnJump = !!jump;
  const goBtn = document.getElementById("suppWarnGoBtn");
  if (goBtn) goBtn.style.display = "";
  const modal = document.getElementById("orderSuppWarnModal");
  if (!modal) {   // 兜底: 弹窗不存在时用 toast 提醒, 不复制
    showToast(`尚未补录（缺 ${missing.join(" / ")}），请先补录`, "error");
    return;
  }
  document.getElementById("suppWarnSub").innerText =
    `订单号 ${o.order_sn || o.app_package_no || o.id || "—"}`;
  document.getElementById("suppWarnMissing").innerHTML = missing.map(m =>
    `<span style="display:inline-block; padding:2px 10px; border-radius:9999px; font-size:0.72rem;
      font-weight:700; background:#fef2f2; color:#dc2626; border:1px solid #fecaca;">缺 ${escapeHtml(m)}</span>`
  ).join("");
  modal.style.display = "flex";
}

function closeSuppWarnModal() {
  const m = document.getElementById("orderSuppWarnModal");
  if (m) m.style.display = "none";
  suppWarnOrder = null;
  suppWarnBatch = null;
  suppWarnJump = false;
}

function suppWarnGoSupplement() {
  const id = suppWarnOrder && suppWarnOrder.id;
  closeSuppWarnModal();
  if (id) openOrderSupplement(id);
}

async function suppWarnCopyAnyway() {
  const o = suppWarnOrder;
  const batch = suppWarnBatch;
  const jump = suppWarnJump;
  closeSuppWarnModal();
  if (batch) {
    const ok = await writeOrdersRows(batch.orders, jump);
    if (ok && jump) await jumpToForwarderLink();
    return;
  }
  if (o) {
    const ok = await doCopyOrderRow(o);
    if (ok && jump) await jumpToForwarderLink();
    else if (ok) showToast(lastCopyHint, "success");
  }
}

/* 实际写入剪贴板: 按 CLIP_COLUMNS 生成一行数据; 返回是否复制成功 */
async function doCopyOrderRow(o) {
  try {
    const values = CLIP_COLUMNS.map(c => {
      let v = "";
      try { v = c.value(o); } catch (e) { v = ""; }
      return String(v == null ? "" : v);
    });
    // 图片下载完成前先用纯文本兜底, 保证复制不阻塞
    const html = buildClipRowHtml(values, o);
    const text = values.map(clipCellText).join("\t");
    const ok = await writeRichClipboard(html, text);
    if (!ok) { showToast("复制失败，请检查浏览器剪贴板权限", "error"); return false; }
    lastCopyHint = `已复制 ${values.length} 个字段`;
    return true;
  } catch (e) {
    if (e.message !== "未登录") showToast("复制失败: " + e.message, "error");
    return false;
  }
}

/* 复制跳转: 打开「货代管理」默认货代的在线链接 (新标签页) */
let forwarderLinkCache = null;   // 会话内缓存, 避免每次点击都请求
async function jumpToForwarderLink() {
  let link = forwarderLinkCache;
  if (!link) {
    try {
      const body = await orderApi("/api/forwarders/default-link");
      link = body.data || null;
    } catch (e) {
      if (e.message !== "未登录") showToast("获取货代在线链接失败: " + e.message, "error");
      return;
    }
    forwarderLinkCache = link;
  }
  if (!link || !link.url) {
    showToast(lastCopyHint + "，但货代管理还没有登记「在线链接」", "error");
    return;
  }
  const opened = window.open(link.url, "_blank", "noopener");
  if (!opened) {   // 被浏览器拦截时给出可点击兜底提示
    showToast(`${lastCopyHint}；跳转被浏览器拦截，请允许弹窗后重试`, "error");
    return;
  }
  showToast(`${lastCopyHint}，已打开「${link.forwarder_name || "货代"}」在线链接`, "success");
}

/* ───────── 补录信息 (采购日期 / 国内包裹数量 / 国内单号) ───────── */
let supplementOrderId = 0;

/* 报关金额: 每 kg 3 USD → 重量(g) / 1000 * 3, 保留两位小数 */
function calcOrderCustomsUsd(weightG) {
  const s = String(weightG == null ? "" : weightG).trim();
  const w = Number(s);
  if (!s || !isFinite(w) || w < 0) return "";
  return (w * 3 / 1000).toFixed(2);
}

function updateSupCustomsAmount() {
  const wEl = document.getElementById("supProductWeight");
  const cEl = document.getElementById("supCustomsAmount");
  if (cEl) cEl.value = calcOrderCustomsUsd(wEl ? wEl.value : "");
}

/* 城市为空时从地址中提取: 静岡市駿河区… → 静岡市; 大分市牧… → 大分市 */
function deriveCityFromOrderAddress(address, province) {
  let s = String(address == null ? "" : address).replace(/\s+/g, "");
  if (!s) return "";
  const p = String(province == null ? "" : province).replace(/\s+/g, "");
  if (p && s.indexOf(p) === 0 && s.length > p.length) {
    s = s.slice(p.length);
  } else if (!p) {
    const mpre = s.match(/^(.{1,5}?[都道府県省])(.+)$/);
    if (mpre && /^.{1,12}?[市区町村]/.test(mpre[2])) s = mpre[2];
  }
  let m = s.match(/^(.{1,12}?市)/);
  if (m) return m[1];
  m = s.match(/^(.{1,12}?[区町村])/);
  return m ? m[1] : "";
}

async function openOrderSupplement(orderId) {
  const modal = document.getElementById("orderSupplementModal");
  const sub = document.getElementById("orderSuppSub");
  if (!modal) return;
  supplementOrderId = Number(orderId) || 0;
  sub.innerText = "加载中...";
  // 先铺默认值: 采购日期=当天, 包裹数量=1 (加载失败也保持可用)
  const now = new Date();
  const pad = n => String(n).padStart(2, "0");
  const todayStr = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  document.getElementById("supPurchaseDate").value = todayStr;
  document.getElementById("supPackageCount").value = 1;
  document.getElementById("supTrackingNo").value = "";   // 空着提交 → 后端按「待补录」记录
  const priceEl = document.getElementById("supPurchasePrice");
  if (priceEl) priceEl.value = "";
  const linkEl0 = document.getElementById("supPurchaseLink");
  if (linkEl0) linkEl0.value = "";
  const weightEl0 = document.getElementById("supProductWeight");
  if (weightEl0) weightEl0.value = "";
  const customsEl0 = document.getElementById("supCustomsAmount");
  if (customsEl0) customsEl0.value = "";
  const cityEl0 = document.getElementById("supCity");
  if (cityEl0) cityEl0.value = "";
  const priceWrap = document.getElementById("supPriceWrap");
  if (priceWrap) priceWrap.style.display = "";   // 订单管理 / 履约工作台均支持采购价
  modal.style.display = "flex";
  try {
    const body = FM_VARIANT
      ? await orderApi(`/api/fulfillment/orders/${supplementOrderId}/supplement`)
      : await orderApi(`/api/orders/${supplementOrderId}`);
    const o = body.data || {};
    sub.innerText = o.order_sn || "—";
    document.getElementById("supPurchaseDate").value = o.purchase_date || todayStr;
    document.getElementById("supPackageCount").value = Number(o.domestic_package_count) > 0
      ? o.domestic_package_count : 1;
    const supTrackingNo = String(o.domestic_tracking_no || "").trim();
    document.getElementById("supTrackingNo").value = supTrackingNo === "待补录" ? "" : supTrackingNo;
    if (priceEl) priceEl.value = o.purchase_price || "";
    const linkEl = document.getElementById("supPurchaseLink");
    if (linkEl) linkEl.value = o.purchase_link || "";
    const weightEl = document.getElementById("supProductWeight");
    if (weightEl) weightEl.value = o.product_weight_g || "";
    const customsEl = document.getElementById("supCustomsAmount");
    if (customsEl) customsEl.value = o.customs_amount_usd || calcOrderCustomsUsd(weightEl ? weightEl.value : "");
    // 城市: 默认读取订单详情, 不可编辑; 详情列缺失时再从收货人接口补取
    const cityEl = document.getElementById("supCity");
    if (cityEl) {
      cityEl.value = o.receiver_city || "";
      if (FM_VARIANT && supplementOrderId && !cityEl.value) {
        const oid = supplementOrderId;
        fetch(`/api/fulfillment/orders/${oid}/receiver`, { cache: "no-store" })
          .then(r => r.json()).then(b => {
            if (supplementOrderId !== oid || !b || b.code !== 0 || !b.data) return;
            const d = b.data || {};
            const city = d.city || deriveCityFromOrderAddress(
              d.address1 || d.address_full || d.short_address, d.province);
            if (city) cityEl.value = city;
          }).catch(() => {});
      }
    }
  } catch (e) {
    if (e.message !== "未登录") showToast("加载失败: " + e.message, "error");
  }
  /* 履约: 补录弹窗内附加全部素材的统一上传区 */
  if (window.FM_VARIANT === "fulfillment" && typeof renderFmSupplementMaterials === "function") {
    renderFmSupplementMaterials(supplementOrderId);
  }
}

function closeOrderSupplement() {
  const modal = document.getElementById("orderSupplementModal");
  if (modal) modal.style.display = "none";
  supplementOrderId = 0;
}

/* 收集并校验补录字段, 校验不过返回 null */
function collectOrderSupplement() {
  const payload = {
    purchase_date: document.getElementById("supPurchaseDate").value || "",
    domestic_package_count: Number(document.getElementById("supPackageCount").value || 0),
    domestic_tracking_no: (document.getElementById("supTrackingNo").value || "").trim(),
  };
  if (!payload.purchase_date) { showToast("请选择采购日期", "error"); return null; }
  if (!(payload.domestic_package_count > 0)) { showToast("请填写国内包裹数量", "error"); return null; }
  // 采购价选填, 与列表内联编辑共用同一字段
  const priceEl = document.getElementById("supPurchasePrice");
  const price = priceEl ? String(priceEl.value || "").trim() : "";
  if (price && !/^\d{1,7}(\.\d{1,2})?$/.test(price)) {
    showToast("采购价需为数字（最多两位小数）", "error");
    return null;
  }
  payload.purchase_price = price;
  // 商品重量(g) 选填; 报关金额由后端按 3 USD/kg 自动计算
  const weightEl = document.getElementById("supProductWeight");
  const weight = weightEl ? String(weightEl.value || "").trim() : "";
  if (weight && !/^\d{1,7}(\.\d{1,3})?$/.test(weight)) {
    showToast("商品重量需为数字（g，最多三位小数）", "error");
    return null;
  }
  payload.product_weight_g = weight;
  // 报关金额: 默认随重量自动计算, 但允许手动修改; 清空则仍按重量自动计算
  const customsEl = document.getElementById("supCustomsAmount");
  let customs = customsEl ? String(customsEl.value || "").trim() : "";
  if (!customs && weight) customs = calcOrderCustomsUsd(weight);
  if (customs && !/^\d{1,7}(\.\d{1,2})?$/.test(customs)) {
    showToast("报关金额需为数字（USD，最多两位小数）", "error");
    return null;
  }
  if (customs && customsEl) customsEl.value = customs;
  payload.customs_amount_usd = customs;
  const linkEl = document.getElementById("supPurchaseLink");
  let link = linkEl ? String(linkEl.value || "").trim() : "";
  if (link) {
    // 兼容粘贴的分享文案: 提取其中第一个 http(s) 链接
    const m = link.match(/https?:\/\/[^\s，,。;；、<>"']+/i);
    if (m) link = m[0];
    if (link.length > 2000) { showToast("采购链接过长（最多 2000 字符）", "error"); return null; }
    if (!/^https?:\/\//i.test(link)) {
      showToast("采购链接需以 http:// 或 https:// 开头", "error");
      return null;
    }
    if (linkEl) linkEl.value = link;
  }
  payload.purchase_link = link;
  // 国内单号可不填: 不填按「待补录」记录 (后续发货文档回补会自动替换), 不再阻断提交
  if (!payload.domestic_tracking_no) payload.domestic_tracking_no = "待补录";
  return payload;
}

/* 只提交补录字段, 不负责关闭弹窗 / 刷新列表 */
async function postOrderSupplement(payload) {
  const api = FM_VARIANT
    ? `/api/fulfillment/orders/${supplementOrderId}/supplement`
    : `/api/orders/${supplementOrderId}/supplement`;
  return orderApi(api, { method: "POST", body: JSON.stringify(payload) });
}

async function saveOrderSupplement() {
  if (!supplementOrderId) return;
  const btn = document.getElementById("suppSaveBtn");
  const payload = collectOrderSupplement();
  if (!payload) return;

  btn.disabled = true;
  try {
    const body = await postOrderSupplement(payload);
    showToast(body.msg || "补录信息已保存", "success");
    closeOrderSupplement();
    await loadOrders();
  } catch (e) {
    if (e.message !== "未登录") showToast("保存失败: " + e.message, "error");
  } finally {
    btn.disabled = false;
  }
}

/* ───────── 运单号人工修改 (保留上一次单号用于对比) ───────── */
function startEditTrackingNo() {
  const box = document.getElementById("orderTrackingEditBox");
  const input = document.getElementById("orderTrackingInput");
  const cur = document.getElementById("orderTrackingCurrent");
  if (!box || !input) return;
  input.value = (cur && cur.dataset.v) || "";
  box.style.display = "flex";
  input.focus();
  input.select();
}

function cancelEditTrackingNo() {
  const box = document.getElementById("orderTrackingEditBox");
  if (box) box.style.display = "none";
}

async function saveTrackingNo(orderId) {
  const input = document.getElementById("orderTrackingInput");
  const no = ((input && input.value) || "").trim();
  if (!no) { showToast("请输入运单号", "error"); return; }
  try {
    const body = await orderApi(`/api/orders/${orderId}/tracking-no`, {
      method: "POST",
      body: JSON.stringify({ tracking_no: no }),
    });
    showToast(body.msg || "运单号已更新", "success");
    await openOrderDetail(orderId);   // 详情重载: 展示 旧值(删除线) → 当前值
    await loadOrders();               // 列表同步
  } catch (e) {
    showToast("修改失败: " + e.message, "error");
  }
}

/* ───────────── 批量更新 (妙手订单 + 运单轨迹) ───────────── */
const TRACK_BATCH_SIZE = 20;      // 每批轨迹查询单数 (避免单请求过久)
const TRACK_MAX_PER_RUN = 1000;   // 单次批量更新轨迹上限
let syncRunning = false;          // 批量更新进行中 (此时禁止关闭弹窗)
let syncDone = false;             // 本轮已完成: 按钮变「完成」, 点击只关弹窗

/* 时间范围: 胶囊单选 (替代下拉); 0 = 不限时间 */
const SYNC_DAY_OPTIONS = [
  { value: 1, label: "最近 1 天" },
  { value: 3, label: "最近 3 天" },
  { value: 7, label: "最近 7 天" },
  { value: 15, label: "最近 15 天" },
  { value: 30, label: "最近 30 天" },
  { value: 90, label: "最近 90 天" },
  { value: 0, label: "不限时间（全量）" },
];

/* 动态追加「最近 N 天」选项 (实际建议天数, 不局限固定档位) */
function syncDayOptions(extraDays) {
  const list = SYNC_DAY_OPTIONS.slice();
  const d = Number(extraDays || 0);
  if (d > 0 && !list.some(o => Number(o.value) === d)) {
    const opt = { value: d, label: `最近 ${d} 天`, isDynamic: true };
    // 插入到按天数升序的位置 (0 不限时间始终最后)
    const idx = list.findIndex(o => Number(o.value) === 0 || Number(o.value) > d);
    if (idx < 0) list.push(opt); else list.splice(idx, 0, opt);
  }
  return list;
}

function chipHtml(o, defaultValue) {
  return `
    <label class="sync-day-chip" style="display:inline-flex; align-items:center; gap:5px;
      padding:5px 12px; border-radius:9999px; border:1px solid #cbd5e1; background:#fff;
      font-size:0.8rem; color:#334155; cursor:pointer; user-select:none;">
      <input type="radio" name="syncDayRadio" value="${o.value}"
        ${o.value === defaultValue ? "checked" : ""} style="width:13px; height:13px; cursor:pointer;">
      ${escapeHtml(o.label)}
    </label>`;
}

function renderSyncDayChips(defaultValue = 1, extraDays = 0) {
  const box = document.getElementById("syncDayChips");
  if (!box) return;
  box.innerHTML = syncDayOptions(extraDays).map(o => chipHtml(o, defaultValue)).join("");
  const paint = () => {
    box.querySelectorAll("label.sync-day-chip").forEach(lab => {
      const inp = lab.querySelector("input");
      const on = !!(inp && inp.checked);
      lab.style.background = on ? "#eff6ff" : "#fff";
      lab.style.borderColor = on ? "#93c5fd" : "#cbd5e1";
      lab.style.color = on ? "#1d4ed8" : "#334155";
      lab.style.fontWeight = on ? "700" : "400";
    });
  };
  box.querySelectorAll("input").forEach(inp => inp.addEventListener("change", () => {
    paint();
    box.dataset.userTouched = "1";
  }));
  paint();
}

/* 读取已选范围 (单选): 未选返回 null */
function readSyncDays() {
  const el = document.querySelector("#syncDayChips input:checked");
  return el ? Number(el.value) : null;
}

/* 同步前置: 登录「登陆账号配置」中的第一套账号并同步登录态 (参考 adsAutoAna 自动化任务)
   成功后保持登录态直到调用 endSyncLogin(); 失败时 orderApi 直接抛错中止本次同步 */
async function startSyncLogin(progEl, btn, taskId = "") {
  if (progEl) progEl.innerHTML = "🔍 正在检查当前登录态；如未登录将自动启动 9222 登录并同步登录态（可能需几十秒）…";
  if (btn) btn.innerText = "⏳ 检查登录态";
  // 心跳: 登录/同步登录态期间每 12 秒写一条等待日志, 避免看起来卡死
  let waited = 0;
  const hb = taskId ? setInterval(() => {
    waited += 12;
    appendSyncTaskLog(taskId, `⏳ 登录/同步登录态进行中，已等待 ${waited}s…`);
  }, 12000) : null;
  try {
    const url = "/api/orders/sync/session/start" +
      (taskId ? `?task_id=${encodeURIComponent(taskId)}` : "");
    const r = await orderApi(url, { method: "POST" });
    return r.data || {};
  } finally {
    if (hb) clearInterval(hb);
  }
}

/* 同步完成(成功/失败)后退出两站登录并清理登录态 */
async function endSyncLogin() {
  try {
    const r = await orderApi("/api/orders/sync/session/end", { method: "POST" });
    return r.data || {};
  } catch (e) {
    if (e.message !== "未登录") console.warn("退出登录失败:", e.message);
    return {};
  }
}

/* ───────── 订单同步详细进度日志 (滚动日志弹窗, 同广告分析采集任务日志) ───────── */
const syncLogState = { taskId: "", timer: null, afterId: 0, logs: [], running: false, startedAt: 0 };

function syncLogModal() { return document.getElementById("orderSyncLogModal"); }

function ensureSyncLogModal() {
  let modal = syncLogModal();
  if (modal) return modal;
  modal = document.createElement("div");
  modal.id = "orderSyncLogModal";
  modal.style.cssText = "position:fixed;inset:0;z-index:10060;display:none;align-items:center;justify-content:center;background:rgba(15,23,42,.55);padding:16px;";
  modal.innerHTML = `<div style="width:min(780px,96vw);max-height:88vh;display:flex;flex-direction:column;background:#fff;border-radius:12px;box-shadow:0 20px 60px rgba(15,23,42,.35);overflow:hidden;">
    <div style="display:flex;align-items:center;gap:10px;padding:14px 18px;border-bottom:1px solid #e2e8f0;">
      <div style="flex:1;min-width:0;">
        <div data-synclog-title style="font-weight:700;font-size:1rem;color:#0f172a;">订单同步进度</div>
        <div data-synclog-status style="font-size:0.78rem;color:#64748b;margin-top:2px;">准备中…</div>
      </div>
      <button type="button" class="btn btn-outline btn-sm" data-synclog-close>关闭</button>
    </div>
    <div data-synclog-banner style="display:none; margin:10px 16px 0; padding:12px 14px; border-radius:10px; text-align:center;"></div>
    <div style="padding:12px 16px;overflow:auto;">
      <div data-synclog-lines style="min-height:220px;max-height:52vh;overflow-y:auto;background:#0f172a;color:#d1fae5;border-radius:8px;padding:10px 12px;font:12px/1.6 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;white-space:pre-wrap;word-break:break-word;"></div>
    </div>
  </div>`;
  document.body.appendChild(modal);
  modal.querySelector("[data-synclog-close]").onclick = () => {
    if (syncLogState.running) { showToast("同步进行中，请稍候…", "error"); return; }
    modal.style.display = "none";
  };
  modal.onclick = (e) => {
    if (e.target === modal && !syncLogState.running) modal.style.display = "none";
  };
  return modal;
}

function setSyncLogStatus(text) {
  const modal = syncLogModal();
  if (!modal) return;
  const el = modal.querySelector("[data-synclog-status]");
  if (!el) return;
  const t = text || "";
  el.textContent = t;
  // 只有失败/完成才用红/绿; 普通进度(①②③/⏳/🔐…)一律中性灰, 避免看起来像报错
  if (t.startsWith("❌")) {
    el.style.cssText = "font-size:0.86rem; font-weight:700; margin-top:2px; color:#b91c1c;";
  } else if (t.startsWith("✅")) {
    el.style.cssText = "font-size:0.86rem; font-weight:700; margin-top:2px; color:#15803d;";
  } else {
    el.style.cssText = "font-size:0.78rem; font-weight:400; margin-top:2px; color:#64748b;";
  }
}

function renderSyncLogPanel() {
  const modal = syncLogModal();
  if (!modal) return;
  const box = modal.querySelector("[data-synclog-lines]");
  if (!box) return;
  const hasContent = box.dataset.ready === "1";
  const stick = !hasContent || (box.scrollHeight - box.scrollTop - box.clientHeight) <= 48;
  const prevTop = box.scrollTop;
  const logs = syncLogState.logs || [];
  const lineHtml = (x) => {
    const msg = String(x.message || "");
    const ts = `<span style="color:#94a3b8;">[${escapeHtml(String(x.created_at || "").slice(11, 19))}]</span> `;
    if (/同步任务完成/.test(msg)) {
      return `<div style="margin:4px 0; padding:6px 8px; border-radius:6px; background:rgba(22,163,74,.28); color:#bbf7d0; font-weight:700;">${ts}${escapeHtml(msg)}</div>`;
    }
    if (/同步任务失败/.test(msg)) {
      return `<div style="margin:4px 0; padding:6px 8px; border-radius:6px; background:rgba(220,38,38,.3); color:#fecaca; font-weight:700;">${ts}${escapeHtml(msg)}</div>`;
    }
    return `<div>${ts}${escapeHtml(msg)}</div>`;
  };
  box.innerHTML = logs.length
    ? logs.map(lineHtml).join("")
    : `<div style="color:#94a3b8;">等待同步日志…</div>`;
  box.dataset.ready = "1";
  box.scrollTop = stick ? box.scrollHeight : prevTop;
}

async function syncLogPoll() {
  const taskId = syncLogState.taskId;
  if (!taskId) return;
  try {
    const r = await orderApi(`/api/orders/sync/task/logs?task_id=${encodeURIComponent(taskId)}&after_id=${Number(syncLogState.afterId || 0)}&limit=500`);
    const d = r.data || {};
    for (const it of d.items || []) {
      if (Number(it.id) > Number(syncLogState.afterId || 0)) {
        syncLogState.logs.push(it);
        syncLogState.afterId = Number(it.id);
      }
    }
    if (Number(d.last_id || 0) > Number(syncLogState.afterId || 0)) {
      syncLogState.afterId = Number(d.last_id);
    }
    if (syncLogState.logs.length > 3000) syncLogState.logs = syncLogState.logs.slice(-2000);
    renderSyncLogPanel();
  } catch (e) { /* ignore */ }
}

async function beginOrderSyncTask(trigger, label) {
  let taskId = "";
  try {
    const r = await orderApi("/api/orders/sync/task/start", {
      method: "POST", body: JSON.stringify({ trigger }),
    });
    taskId = ((r.data || {}).task_id) || "";
  } catch (e) {
    if (e.message === "未登录") throw e;
  }
  syncLogState.taskId = taskId;
  syncLogState.afterId = 0;
  syncLogState.logs = [];
  syncLogState.running = true;
  syncLogState.startedAt = Date.now();
  const modal = ensureSyncLogModal();
  modal.style.display = "flex";
  const bannerEl = modal.querySelector("[data-synclog-banner]");
  if (bannerEl) { bannerEl.style.display = "none"; bannerEl.innerHTML = ""; }
  const titleEl = modal.querySelector("[data-synclog-title]");
  if (titleEl) titleEl.textContent = label || "订单同步进度";
  setSyncLogStatus("⏳ 正在启动同步任务…");
  renderSyncLogPanel();
  if (taskId) {
    await syncLogPoll();
    if (syncLogState.timer) clearInterval(syncLogState.timer);
    syncLogState.timer = setInterval(syncLogPoll, 800);
  }
  return taskId;
}

async function appendSyncTaskLog(taskId, message) {
  if (!taskId) return;
  try {
    await orderApi("/api/orders/sync/task/log", {
      method: "POST", body: JSON.stringify({ task_id: taskId, message }),
    });
  } catch (e) { /* ignore */ }
}

async function finishOrderSyncTask(ok, message) {
  const taskId = syncLogState.taskId;
  if (syncLogState.timer) { clearInterval(syncLogState.timer); syncLogState.timer = null; }
  if (taskId) {
    try {
      await orderApi("/api/orders/sync/task/end", {
        method: "POST", body: JSON.stringify({
          task_id: taskId,
          message: (ok ? "✅ 同步任务完成：" : "❌ 同步任务失败：") + (message || ""),
        }),
      });
    } catch (e) { /* ignore */ }
    await syncLogPoll();
  }
  syncLogState.running = false;
  setSyncLogStatus((ok ? "✅ " : "❌ ") + (message || (ok ? "同步完成" : "同步失败")));
  showSyncDoneBanner(ok, message);
}

/* 执行完成: 弹窗内醒目横幅 (成功绿 / 失败红 + 耗时) */
function showSyncDoneBanner(ok, message) {
  const modal = syncLogModal();
  if (!modal) return;
  const banner = modal.querySelector("[data-synclog-banner]");
  const statusEl = modal.querySelector("[data-synclog-status]");
  if (statusEl) {
    statusEl.style.cssText = "font-size:0.86rem; font-weight:700; margin-top:2px; " +
      (ok ? "color:#15803d;" : "color:#b91c1c;");
  }
  if (!banner) return;
  const durMs = syncLogState.startedAt ? (Date.now() - syncLogState.startedAt) : 0;
  const dur = durMs > 0
    ? (durMs >= 60000 ? `${Math.floor(durMs / 60000)}分${Math.round((durMs % 60000) / 1000)}秒` : `${(durMs / 1000).toFixed(1)}秒`)
    : "";
  const title = ok ? "✅ 同步任务已完成" : "❌ 同步任务失败";
  const detail = message || (ok ? "全部步骤执行完毕" : "请查看下方日志定位原因");
  banner.style.display = "block";
  banner.style.background = ok ? "#dcfce7" : "#fee2e2";
  banner.style.border = ok ? "2px solid #16a34a" : "2px solid #dc2626";
  banner.style.color = ok ? "#14532d" : "#7f1d1d";
  banner.innerHTML = `
    <div style="font-size:1.15rem; font-weight:800; letter-spacing:0.5px;">${title}</div>
    <div style="margin-top:4px; font-size:0.84rem; font-weight:600; word-break:break-word;">${escapeHtml(detail)}</div>
    ${dur ? `<div style="margin-top:4px; font-size:0.74rem; opacity:0.75;">耗时 ${dur}</div>` : ""}`;
  const logs = modal.querySelector("[data-synclog-lines]");
  if (logs) logs.scrollTop = logs.scrollHeight;
}

/* 国内轨迹批量同步: 只查有国内单号且当前未送达的订单, 已送达跳过 */
async function syncPendingDomesticTracks(sourceIds, progEl, taskId = "") {
  const ids = (sourceIds || []).map(x => Number(x) || 0).filter(x => x > 0).slice(0, 400);
  if (!ids.length) return "";
  const res0 = await orderApi(
    "/api/fulfillment/orders/domestic-tracks/pending?limit=200&source_ids=" +
    encodeURIComponent(ids.join(",")));
  const pending = ((res0.data || {}).items || []);
  if (!pending.length) {
    if (taskId) await appendSyncTaskLog(taskId, "③-3 国内轨迹：无需同步（均已送达或未填国内单号）");
    return "国内轨迹：无需同步";
  }
  if (taskId) {
    await appendSyncTaskLog(taskId,
      `③-3 国内轨迹：待同步 ${pending.length} 单（仅未送达，已送达自动跳过）`);
  }
  let ok = 0, cached = 0, fail = 0;
  for (let i = 0; i < pending.length; i++) {
    const o = pending[i] || {};
    const no = String(o.domestic_tracking_no || o.order_sn || "").trim();
    if (progEl) progEl.innerHTML = `③-3 正在同步国内轨迹 ${i + 1} / ${pending.length}：${escapeHtml(no)} …`;
    if (taskId) await appendSyncTaskLog(taskId, `国内轨迹 [${i + 1}/${pending.length}] ${no} 查询中…`);
    try {
      const res = await orderApi(`/api/fulfillment/orders/${Number(o.id)}/domestic-track/refresh`, {
        method: "POST", body: "{}",
      });
      const d = res.data || {};
      if (d.cached) cached += 1; else ok += 1;
      if (taskId) {
        const latest = String(d.domestic_track_desc || "").replace(/\s+/g, " ").slice(0, 44);
        await appendSyncTaskLog(taskId,
          `国内轨迹 [${i + 1}/${pending.length}] ${no}: ${d.cached ? "远程受限，保留上次结果" : ("成功 · " + latest)}`);
      }
    } catch (e) {
      fail += 1;
      if (e.message === "未登录") throw e;
      if (taskId) await appendSyncTaskLog(taskId, `国内轨迹 [${i + 1}/${pending.length}] ${no}: 失败 ${e.message || ""}`);
    }
  }
  let msg = `国内轨迹同步完成：成功 ${ok} 单`;
  if (cached) msg += `，保留上次结果 ${cached} 单`;
  if (fail) msg += `，失败 ${fail} 单`;
  return msg;
}

/* 执行同步各步骤 (妙手 → 履约落库 → 轨迹 → 登记 → 邮件), 进度写入任务日志 */
async function executeOrderSyncSteps(opts) {
  const { statuses, days, withTrack, withDomestic, withMail, withDxmSync,
          taskId, prog, btn } = opts;
  const setProg = (html) => { if (prog) prog.innerHTML = html; };
  const dayLabel = days > 0 ? `近 ${days} 天` : "不限时间";
  setSyncLogStatus(`① 正在从妙手同步 ${statuses.length} 个状态的订单（${dayLabel}）…`);
  if (btn) btn.innerText = "⏳ 同步订单...";
  setProg(`① 正在从妙手拉取 ${statuses.length} 个状态的订单（${dayLabel}，单页 200 条、间隔 1.1 秒）…`);
  const body = await orderApi("/api/orders/sync", {
    method: "POST",
    body: JSON.stringify({ statuses, days, task_id: taskId || "",
      latest_only: true }),
  });
  const d = body.data || {};
  // 手动同步: 轨迹刷新包含本次同步的全部订单 (含已「派送妥投」订单), 与单票查询口径一致
  const ids = Array.isArray(d.all_ids) && d.all_ids.length
    ? d.all_ids
    : (Array.isArray(d.ids) ? d.ids : []);
  const summary = `✅ 订单同步完成：新增 ${d.inserted || 0} / 更新 ${d.updated || 0}`;
  let fmMsg = "", trackMsg = "", regMsg = "", mailMsg = "", dxmMsg = "";

  if (FM_VARIANT) {
    if (btn) btn.innerText = "⏳ 写入履约数据...";
    setSyncLogStatus("② 正在写入履约订单 / 包裹…");
    setProg(summary + `<div style="margin-top:4px;">⏳ 正在写入履约订单 / 包裹…</div>`);
    try {
      const fbody = await orderApi("/api/fulfillment/orders/sync", {
        method: "POST",
        body: JSON.stringify({ days, pull: false, order_sn: "",
          backfill_domestic: false, auto_registration: !!withDomestic,
          task_id: taskId || "" }),
      });
      fmMsg = (fbody && fbody.msg) || "履约数据已更新";
      setProg(summary + `<div style="margin-top:4px;">✅ ${escapeHtml(fmMsg)}</div>`);
      if (withDomestic) {
        const bg = (fbody.data || {}).registration_background || {};
        if (bg.started) regMsg = "在线登记检查已转后台异步刷新";
        else if (bg.queued) regMsg = "在线登记检查后台执行中，本轮结束后自动补刷";
        else if (bg.error) regMsg = "在线登记后台启动失败: " + bg.error;
        else regMsg = "在线登记检查已转后台异步刷新";
      }
    } catch (e) {
      if (e.message === "未登录") throw e;
      fmMsg = "履约数据写入失败: " + e.message;
      setProg(summary + `<div style="margin-top:4px; color:#dc2626;">❌ ${escapeHtml(fmMsg)}</div>`);
    }
  }

  // 店小秘同步订单 (同步/近1日/自定义均执行, 确保新单先进入店小秘再回刷剩余发货时间)
  if (withDxmSync) {
    if (btn) btn.innerText = "⏳ 同步店小秘订单...";
    setSyncLogStatus("②-5 正在调用店小秘「同步订单」并等待完成…");
    setProg(summary + (fmMsg ? `<div style="margin-top:4px;">${escapeHtml(fmMsg)}</div>` : "")
      + `<div style="margin-top:4px;">⏳ 正在调用店小秘「同步订单」并等待完成…</div>`);
    try {
      const xbody = await orderApi("/api/orders/dxm-sync", {
        method: "POST",
        body: JSON.stringify({ task_id: taskId || "" }),
      });
      dxmMsg = "店小秘同步订单完成：" + ((xbody && xbody.msg) || "完成");
    } catch (e) {
      if (e.message === "未登录") throw e;
      dxmMsg = "店小秘同步订单失败: " + e.message;
      if (taskId) await appendSyncTaskLog(taskId, `②-5 ${dxmMsg}`);
    }
    setProg(summary + (fmMsg ? `<div style="margin-top:4px;">${escapeHtml(fmMsg)}</div>` : "")
      + `<div style="margin-top:4px;">${dxmMsg.startsWith("店小秘同步订单失败") ? "❌" : "✅"} ${escapeHtml(dxmMsg)}</div>`);
  }

  // 邮件同步与轨迹/登记互不依赖：后台并行执行，缩短整体耗时
  let mailPromise = null;
  if (withMail) {
    mailPromise = (async () => {
      try {
        const md = await orderApi(
          `/api/mail/ingest?days=${days > 0 ? days : 3650}&with_local=true&task_id=${encodeURIComponent(taskId || "")}`,
          { method: "POST" });
        const mdata = md.data || {};
        return md.code === 0
          ? `📬 邮件同步完成：新增 ${mdata.inserted || 0} 封 / 跳过 ${mdata.skipped || 0} 封`
          : `📬 邮件同步失败：${md.msg || "未知错误"}`;
      } catch (e) {
        return { __error: (e && e.message) ? e.message : "未知错误" };
      }
    })();
  }

  if (withTrack) {
    if (btn) btn.innerText = "⏳ 更新轨迹...";
    setSyncLogStatus("③ 正在并行同步国际轨迹与国内轨迹…");
    setProg(summary + (fmMsg ? `<div style="margin-top:4px;">${escapeHtml(fmMsg)}</div>` : "")
      + `<div style="margin-top:4px;">⏳ 正在并行同步国际轨迹与国内轨迹…</div>`);
    // 国际轨迹与国内轨迹互不依赖: 两个独立任务并行执行
    const intlPromise = (async () => {
      try {
        return await refreshTracksInBatches(ids, prog, taskId, true);
      } catch (e) {
        if (e.message === "未登录") throw e;
        return "轨迹更新失败: " + e.message;
      }
    })();
    const domesticPromise = (async () => {
      try {
        return await syncPendingDomesticTracks(ids, prog, taskId);
      } catch (e) {
        if (e.message === "未登录") throw e;
        return "国内轨迹同步失败: " + e.message;
      }
    })();
    const [intlMsg, domMsg] = await Promise.all([intlPromise, domesticPromise]);
    trackMsg = [intlMsg, domMsg].filter(Boolean).join("；");
  }

  if (withDomestic && FM_VARIANT) {
    // 在线登记检查已改为后端异步后台刷新，这里不再等待（也不阻塞同步结束）
    const pre = summary
      + (fmMsg ? `<div style="margin-top:4px;">${escapeHtml(fmMsg)}</div>` : "")
      + (trackMsg ? `<div style="margin-top:4px;">${escapeHtml(trackMsg)}</div>` : "");
    setProg(pre + `<div style="margin-top:4px;">🔄 ${escapeHtml(regMsg || "在线登记检查已转后台异步刷新")}（不阻塞同步，完成后下次刷新列表可见）</div>`);
  }

  if (withMail) {
    if (btn) btn.innerText = "⏳ 等待邮件同步...";
    setSyncLogStatus("⑤ 等待邮件同步完成…");
    const pre = summary
      + (fmMsg ? `<div style="margin-top:4px;">${escapeHtml(fmMsg)}</div>` : "")
      + (trackMsg ? `<div style="margin-top:4px;">${escapeHtml(trackMsg)}</div>` : "")
      + (regMsg ? `<div style="margin-top:4px;">${escapeHtml(regMsg)}</div>` : "");
    setProg(pre + `<div style="margin-top:4px;">📬 正在等待后台邮件同步完成…</div>`);
    const mr = await mailPromise;
    if (mr && typeof mr === "object" && mr.__error) {
      if (mr.__error === "未登录") throw new Error("未登录");
      mailMsg = "📬 邮件同步失败: " + mr.__error;
    } else {
      mailMsg = String(mr || "");
    }
  }
  setSyncLogStatus("✅ 同步步骤完成，正在刷新列表…");
  return { summary, d, bodyMsg: body.msg || "", fmMsg, trackMsg, regMsg, mailMsg, dxmMsg };
}

/* 统一流程: 创建日志任务 → 强制全新登录第一套账号 → 同步各步骤 → 退出登录 → 收尾日志 */
async function runSyncWorkflow(opts) {
  const { trigger, label, statuses, days, withTrack, withDomestic, withMail,
          withDxmSync, btn, prog, errorPrefix, onSuccess, onError } = opts;
  let loginStarted = false;
  let taskId = "";
  let ok = false;
  let finishMsg = "";
  try {
    taskId = await beginOrderSyncTask(trigger, label);
    setSyncLogStatus("🔍 正在检查当前登录态…");
    if (prog) {
      prog.style.display = "block";
      prog.innerHTML = "🔍 正在检查当前登录态；如未登录将自动启动 9222 登录并同步登录态（可能需几十秒）…";
    }
    if (btn) btn.innerText = "⏳ 检查登录态";
    await appendSyncTaskLog(taskId, "🔍 检查当前登录态（赛狐 / 店小秘 Cookie 是否有效）…");
    const login = await startSyncLogin(prog, btn, taskId);
    if (!login.ok) throw new Error(login.message || "登录第一套账号失败");
    loginStarted = true;
    if (login.reused) {
      await appendSyncTaskLog(taskId, `♻️ ${login.message || "已复用进行中的同步登录态"}`);
      setSyncLogStatus("♻️ 已复用登录态，开始同步…");
    } else if (login.already_logged_in || login.skipped_login) {
      await appendSyncTaskLog(taskId, `✅ ${login.message || "检测到已登录态，跳过登录"}`);
      setSyncLogStatus("✅ 已登录，跳过登录，开始同步…");
    } else {
      await appendSyncTaskLog(taskId, `✅ 未登录/登录态失效，已启动 9222 登录并同步登录态：${login.message || "成功"}`);
    }
    const r = await executeOrderSyncSteps({
      statuses, days, withTrack, withDomestic, withMail, withDxmSync,
      taskId, prog, btn, trigger,
    });
    finishMsg = String(r.mailMsg || r.regMsg || r.trackMsg || r.dxmMsg || r.fmMsg || r.bodyMsg || r.summary || "同步完成")
      .replace(/^[✅❌📬]\s*/g, "");
    ok = true;
    if (onSuccess) await onSuccess(r, taskId);
  } catch (e) {
    const em = (e && e.message) ? e.message : String(e);
    ok = false;
    finishMsg = em;
    if (em !== "未登录") {
      await appendSyncTaskLog(taskId, `❌ 同步失败：${em}`);
      if (onError) onError(em);
      showToast((errorPrefix || "同步失败: ") + em, "error");
    }
  } finally {
    if (loginStarted) {
      const endInfo = await endSyncLogin();
      if (taskId && endInfo && endInfo.message) {
        await appendSyncTaskLog(taskId,
          (endInfo.skipped_logout ? "🔒 " : "🔓 ") + endInfo.message);
      }
    }
    if (taskId) await finishOrderSyncTask(ok, finishMsg);
  }
  return ok;
}

/* 直接点击同步: 只拉取近 1 日「待发货」订单并写入履约表 (展示详细同步进度日志) */
async function simplePullOrders() {
  const btn = document.getElementById("orderSyncBtn");
  if (btn) btn.disabled = true;
  try {
    await runSyncWorkflow({
      trigger: "quick",
      label: "直接点击同步（近 1 日待发货）",
      statuses: ["wait_seller_send"],
      days: 1,
      withTrack: false,
      withDomestic: false,
      withMail: false,
      withDxmSync: true,
      btn,
      errorPrefix: "拉取失败: ",
      onSuccess: async (r) => {
        const msg = `已拉取待发货：新增 ${r.d.inserted || 0} / 更新 ${r.d.updated || 0}`
          + (r.fmMsg ? `；${r.fmMsg}` : "")
          + (r.dxmMsg ? `；${r.dxmMsg}` : "");
        showToast(msg, (r.d.failed && r.d.failed.length) ? "error" : "success");
        await loadOrders();
      },
    });
  } finally {
    if (btn) { btn.disabled = false; btn.innerText = "同步 ▾"; }
  }
}

/* 近1日: 与自定义同步选择「最近 1 天」完全同流程 (8 状态 + 履约落库 + 轨迹 + 登记 + 邮件) */
async function quickSyncOrders() {
  const btn = document.getElementById("orderSyncBtn");
  const statuses = ["unpaid", "wait_confirmed", "wait_seller_send", "wait_receiver_confirm",
    "finished", "cancelled", "returned", "refunding"];
  if (btn) btn.disabled = true;
  try {
    await runSyncWorkflow({
      trigger: "near1d",
      label: "近1日同步（同自定义最近 1 天）",
      statuses, days: 1,
      withTrack: true,
      withDomestic: true,
      withMail: true,
      withDxmSync: true,
      btn,
      errorPrefix: "同步失败: ",
      onSuccess: async (r) => {
        const msg = r.summary
          + (r.fmMsg ? `；${r.fmMsg}` : "")
          + (r.dxmMsg ? `；${r.dxmMsg}` : "")
          + (r.trackMsg ? `；${r.trackMsg}` : "")
          + (r.regMsg ? `；${r.regMsg}` : "")
          + (r.mailMsg ? `；${r.mailMsg}` : "");
        showToast(msg, (r.d.failed && r.d.failed.length) ? "error" : "success");
        await loadOrderFilters();
        orderState.page = 1;
        await loadOrders();
      },
    });
  } finally {
    if (btn) { btn.disabled = false; btn.innerText = "同步 ▾"; }
  }
}

/* 按最早「未配达」订单估算需要同步的时间范围 (默认选择仍为最近 1 天) */
async function loadSyncSuggestHint() {
  const el = document.getElementById("syncSuggestHint");
  if (!el) return;
  el.innerHTML = "⏳ 正在按最早未配达订单估算需要同步的时间范围…";
  try {
    const r = await fetch("/api/orders/sync/suggest");
    const b = await r.json();
    const d = (b && b.data) || {};
    if (!d.earliest_order_sn) {
      el.innerHTML = "✅ 当前没有未配达订单，选「最近 1 天」即可";
      return;
    }
    const days = Math.max(1, Number(d.suggested_days) || 1);
    // 按实际天数动态加入「最近 N 天」芯片 (不局限于固定选项)
    const box = document.getElementById("syncDayChips");
    if (box && !box.querySelector(`input[name="syncDayRadio"][value="${days}"]`)) {
      const tmp = document.createElement("div");
      tmp.innerHTML = syncDayOptions(days).map(o => chipHtml(o, 0)).join("");
      box.innerHTML = tmp.innerHTML;
      const rePaint = () => {
        box.querySelectorAll("label.sync-day-chip").forEach(lab => {
          const on = !!(lab.querySelector("input") || {}).checked;
          lab.style.background = on ? "#eff6ff" : "#fff";
          lab.style.borderColor = on ? "#93c5fd" : "#cbd5e1";
          lab.style.color = on ? "#1d4ed8" : "#334155";
          lab.style.fontWeight = on ? "700" : "400";
        });
      };
      box.querySelectorAll("input").forEach(inp => inp.addEventListener("change", () => {
        rePaint();
        box.dataset.userTouched = "1";
      }));
      const dyn = box.querySelector(`input[name="syncDayRadio"][value="${days}"]`);
      if (dyn && box.dataset.userTouched !== "1") dyn.checked = true;
      rePaint();
    }
    const hint = d.options_hint || `最近 ${days} 天`;
    const msgHtml = escapeHtml(d.message).replace(
      `「${escapeHtml(hint)}」`,
      `<b style="color:#1d4ed8;">「${escapeHtml(hint)}」</b>`);
    el.innerHTML = `💡 ${msgHtml}<br>已默认选择推荐时间范围「${escapeHtml(hint)}」，可按需手动调整`;
    markSuggestedDayChip(Object.assign({}, d, { suggested_option: days, suggested_days: days }));
  } catch (e) {
    el.innerHTML = "";
  }
}

/* 给被建议的时间范围芯片加特殊样式 + 「建议」角标 */
function markSuggestedDayChip(d) {
  const box = document.getElementById("syncDayChips");
  if (!box) return;
  box.querySelectorAll("label.sync-day-chip").forEach(lab => {
    lab.classList.remove("sync-day-suggest");
    lab.querySelectorAll(".sync-day-badge").forEach(x => x.remove());
  });
  const val = String(d.suggested_option !== undefined && d.suggested_option !== null
    ? Number(d.suggested_option)
    : (Number(d.suggested_days) > 90 ? 0 : Number(d.suggested_days)));
  const target = [...box.querySelectorAll("label.sync-day-chip")].find(l => {
    const inp = l.querySelector("input");
    return inp && String(inp.value) === val;
  });
  if (!target) return;
  target.classList.add("sync-day-suggest");
  if (box.dataset.userTouched !== "1") {
    const inp = target.querySelector("input");
    if (inp && !inp.checked) {
      inp.checked = true;
      inp.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
  const badge = document.createElement("span");
  badge.className = "sync-day-badge";
  badge.innerText = "建议";
  target.appendChild(badge);
}

function openSyncModal() {
  const box = document.getElementById("syncStatusChecks");
  if (!orderStatusOptions.length) {
    orderStatusOptions = [
      { value: "unpaid", label: "未付款" }, { value: "wait_confirmed", label: "待审核" },
      { value: "wait_seller_send", label: "待发货" }, { value: "wait_receiver_confirm", label: "已发货" },
      { value: "finished", label: "已完成" }, { value: "cancelled", label: "未发货退款关闭" },
      { value: "returned", label: "已发货退款" }, { value: "refunding", label: "售后中" },
    ];
  }
  box.innerHTML = orderStatusOptions.map(s => `
    <label style="display:inline-flex; align-items:center; gap:5px; font-size:0.8rem; color:#334155; cursor:pointer;">
      <input type="checkbox" value="${s.value}" checked style="width:14px; height:14px;"> ${escapeHtml(s.label)}
    </label>`).join("");
  renderSyncDayChips(1);
  const dayBox = document.getElementById("syncDayChips");
  if (dayBox) dayBox.dataset.userTouched = "";
  loadSyncSuggestHint();
  document.getElementById("syncProgress").style.display = "none";
  document.getElementById("syncProgress").innerHTML = "";
  ["syncWithTrack", "syncWithDomestic", "syncWithMail"].forEach(id => {
    const el = document.getElementById(id);
    if (el && !el.dataset.touched) el.checked = true;
  });
  document.getElementById("syncStartBtn").disabled = false;
  document.getElementById("syncStartBtn").innerText = "开始更新";
  syncDone = false;
  document.getElementById("orderSyncModal").style.display = "flex";
}

function closeSyncModal() {
  if (syncRunning) { showToast("正在批量更新，请稍候…", "error"); return; }  // 更新中不允许关闭
  document.getElementById("orderSyncModal").style.display = "none";
}

/* ───────── 每日自动同步结果 (工具栏「📋 每日同步」) ───────── */
function closeDailySyncModal() {
  const m = document.getElementById("orderDailySyncModal");
  if (m) m.style.display = "none";
}

async function openDailySyncModal() {
  const m = document.getElementById("orderDailySyncModal");
  if (!m) return;
  m.style.display = "flex";
  await loadDailySyncStatus();
}

function dailySyncRow(label, value) {
  return `<div style="display:flex; gap:8px; padding:6px 0; border-bottom:1px dashed #e2e8f0;">
    <div style="width:92px; flex:none; color:#64748b;">${label}</div>
    <div style="flex:1; color:#0f172a;">${value}</div></div>`;
}

/* 读取运行状态 + 执行记录, 渲染「同步记录」列表 */
let dailySyncLogsCache = [];
let dailySyncStatusCache = {};

async function loadDailySyncStatus() {
  const body = document.getElementById("dailySyncBody");
  if (!body) return;
  body.innerHTML = "加载中…";
  try {
    const [st, lg] = await Promise.all([
      orderApi("/api/orders/daily-sync/status"),
      orderApi("/api/orders/daily-sync/logs?limit=30"),
    ]);
    dailySyncLogsCache = (lg.data || []);
    dailySyncStatusCache = st.data || {};
    renderDailySyncList(dailySyncStatusCache);
  } catch (e) {
    if (e.message === "未登录") return;
    body.innerHTML = `<div style="color:#dc2626;">读取失败: ${escapeHtml(e.message)}</div>`;
  }
}

/* 顶部状态 + 记录表格 (点击某行进详情) */
function renderDailySyncList(d) {
  const body = document.getElementById("dailySyncBody");
  if (!body) return;
  d = d || {};
  const cfg = d.config || {};
  const running = d.running
    ? `<span style="color:#dc2626; font-weight:700;">● 正在运行</span>
       （${d.trigger === "scheduled" ? "定时" : "手动"}，开始于 ${escapeHtml(
         String(d.started_at || "").replace("T", " ").slice(0, 19))}）`
    : `<span style="color:#16a34a; font-weight:700;">● 空闲</span>`;
  const rows = dailySyncLogsCache.map((l, i) => {
    const s = l.steps || {};
    const ms = s.miaoshou || {}, cd = s.chudao || {}, sg = s.sagawa || {};
    const brief = `妙手 ${ms.fetched || 0} · 轨迹 ${cd.refreshed || 0} · 佐川签收 ${sg.delivered || 0}`;
    const okTag = l.ok ? `<span style="color:#16a34a; font-weight:700;">成功</span>`
                       : `<span style="color:#dc2626; font-weight:700;">失败</span>`;
    return `<tr onclick="openDailySyncDetail(${i})" style="cursor:pointer;"
        onmouseover="this.style.background='#f8fafc'" onmouseout="this.style.background=''">
      <td style="padding:6px 8px; white-space:nowrap;">${escapeHtml(l.started_at || "—")}</td>
      <td style="padding:6px 8px; text-align:center;">${l.trigger_type === "scheduled" ? "定时" : "手动"}</td>
      <td style="padding:6px 8px; text-align:center;">近 ${l.days || 0} 天</td>
      <td style="padding:6px 8px; text-align:center;">${l.duration_s || 0}s</td>
      <td style="padding:6px 8px; text-align:center;">${okTag}</td>
      <td style="padding:6px 8px; color:#64748b; white-space:nowrap;">${brief}</td>
      <td style="padding:6px 8px; text-align:center; color:#2563eb;">详情 ›</td>
    </tr>`;
  }).join("");
  body.innerHTML =
    dailySyncRow("运行状态", running) +
    dailySyncRow("计划", `每日 ${escapeHtml(cfg.time || "02:00")} · 近 ${cfg.days || 30} 天` +
      (cfg.enabled === false ? ` · <span style="color:#dc2626;">已停用</span>` : "")) +
    `<div style="margin-top:10px; font-weight:700; color:#334155;">执行记录（点击行查看详情）</div>
     <div style="max-height:300px; overflow:auto; margin-top:6px; border:1px solid #e2e8f0; border-radius:8px;">
       <table style="width:100%; border-collapse:collapse; font-size:0.78rem;">
         <thead><tr style="background:#f8fafc; color:#64748b;">
           <th style="padding:6px 8px; text-align:left;">执行时间</th>
           <th style="padding:6px 8px;">触发</th>
           <th style="padding:6px 8px;">覆盖</th>
           <th style="padding:6px 8px;">耗时</th>
           <th style="padding:6px 8px;">结果</th>
           <th style="padding:6px 8px; text-align:left;">概要</th>
           <th></th>
         </tr></thead>
         <tbody>${rows || `<tr><td colspan="7" style="padding:18px; text-align:center;
           color:#94a3b8;">暂无执行记录</td></tr>`}</tbody>
       </table>
     </div>`;
}

/* 单条记录详情 (返回列表用缓存, 不再请求接口) */
function openDailySyncDetail(i) {
  const body = document.getElementById("dailySyncBody");
  const l = dailySyncLogsCache[i];
  if (!body || !l) return;
  const steps = l.steps || {};
  const ms = steps.miaoshou || {}, cd = steps.chudao || {}, sg = steps.sagawa || {};
  const fm = steps.fulfillment || {}, doc = steps.ship_doc || {};
  body.innerHTML =
    `<div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:4px;">
       <div style="font-weight:700; color:#334155;">同步详情</div>
       <button class="btn btn-outline btn-sm" type="button"
         onclick="renderDailySyncList(dailySyncStatusCache)"
         style="padding:3px 10px;">‹ 返回列表</button>
     </div>` +
    dailySyncRow("执行时间", `${escapeHtml(l.started_at || "")} ～ ${escapeHtml(l.finished_at || "")}`) +
    dailySyncRow("方式与结果", `${l.trigger_type === "scheduled" ? "定时" : "手动"} · 近 ${l.days || 0} 天 · ` +
      `${l.duration_s || 0} 秒 · ` +
      (l.ok ? `<span style="color:#16a34a; font-weight:700;">成功</span>`
            : `<span style="color:#dc2626; font-weight:700;">失败</span>`)) +
    dailySyncRow("① 妙手同步", `拉取 ${ms.fetched || 0} 条，新增 ${ms.inserted || 0}，更新 ${ms.updated || 0}，涉及 ${ms.ids || 0} 单`) +
    dailySyncRow("② 初岛轨迹", `成功 ${cd.refreshed || 0} 单，失败 ${cd.failed || 0} 单`) +
    dailySyncRow("③ 佐川轨迹", sg.checked === undefined ? "未执行" :
      `候选 ${sg.checked || 0} 单，命中 ${sg.queried || 0}，签收 ${sg.delivered || 0}，` +
      `无数据 ${sg.missing || 0}，更新轨迹 ${sg.updated || 0}，失败 ${sg.failed || 0}`) +
    dailySyncRow("④ 履约同步", fm.error
      ? `<span style="color:#dc2626;">${escapeHtml(fm.error)}</span>`
      : `${fm.orders || 0} 单 / ${fm.packages || 0} 包裹`) +
    dailySyncRow("⑤ 发货文档", doc.error
      ? `<span style="color:#dc2626;">${escapeHtml(doc.error)}</span>`
      : `回补国内单号 ${doc.domestic_backfilled || 0} 单，未在线登记 ${doc.registered_missing || 0} 单`) +
    (l.error ? dailySyncRow("失败原因", `<span style="color:#dc2626;">${escapeHtml(l.error)}</span>`) : "");
}

/* 批量更新轨迹: 按批次调用 /api/orders/tracks/refresh, 进度写回弹窗/任务日志 */
async function refreshTracksInBatches(ids, progEl, taskId = "", includeFinal = false) {
  const list = (ids || []).slice(0, TRACK_MAX_PER_RUN);
  if (!list.length) {
    // 妙手同步返回 0 条时也不能跳过: 由后端兜底取近 30 天未签收订单
    try {
      const res = await orderApi("/api/orders/tracks/refresh", {
        method: "POST",
        body: JSON.stringify({ ids: [], task_id: taskId || "",
          include_final: !!includeFinal }),
      });
      const d = res.data || {};
      return `轨迹更新完成（兜底）：成功 ${(d.refreshed || []).length} 单`;
    } catch (e) {
      if (e.message === "未登录") return "轨迹更新中断：登录已失效";
      return "轨迹更新失败: " + e.message;
    }
  }
  let ok = 0, fail = 0;
  for (let i = 0; i < list.length; i += TRACK_BATCH_SIZE) {
    const chunk = list.slice(i, i + TRACK_BATCH_SIZE);
    const done = Math.min(i + chunk.length, list.length);
    if (progEl) progEl.innerHTML = `② 正在更新运单轨迹 ${done} / ${list.length} …`;
    try {
      const res = await orderApi("/api/orders/tracks/refresh", {
        method: "POST",
        body: JSON.stringify({ ids: chunk, with_sagawa: true, task_id: taskId || "",
          include_final: !!includeFinal }),
      });
      const d = res.data || {};
      ok += (d.refreshed || []).length;
      fail += (d.failed || []).length;
    } catch (e) {
      if (e.message === "未登录") return `轨迹更新中断：登录已失效（已完成 ${ok} 单）`;
      fail += chunk.length;
    }
  }
  let msg = `轨迹更新完成：成功 ${ok} 单${fail ? `，失败 ${fail} 单` : ""}`;
  if ((ids || []).length > list.length) msg += `（超过 ${TRACK_MAX_PER_RUN} 单的部分未处理）`;
  return msg;
}

async function startOrderSync() {
  // 已完成状态: 按钮显示「完成」, 点击只关闭弹窗, 不重复同步
  if (syncDone) { closeSyncModal(); return; }
  const statuses = [...document.querySelectorAll("#syncStatusChecks input:checked")].map(x => x.value);
  if (!statuses.length) { showToast("请至少选择一个订单状态", "error"); return; }
  const days = readSyncDays();
  if (days === null) { showToast("请至少选择一个时间范围", "error"); return; }
  // 点击开始更新后立即关闭配置弹窗, 进度看执行日志弹窗
  closeSyncModal();
  const withTrack = !!(document.getElementById("syncWithTrack") || {}).checked;
  const withDomestic = !!(document.getElementById("syncWithDomestic") || {}).checked;
  const withMail = !!(document.getElementById("syncWithMail") || {}).checked;
  const btn = document.getElementById("syncStartBtn");
  const prog = document.getElementById("syncProgress");
  const dayLabel = days > 0 ? `近 ${days} 天` : "不限时间";
  syncRunning = true;
  btn.disabled = true;
  prog.style.display = "block";
  prog.innerHTML = "🔐 正在强制全新登录第一套账号并同步登录态（可能需几十秒）…";
  try {
    await runSyncWorkflow({
      trigger: "custom",
      label: `自定义同步（${dayLabel}）`,
      statuses, days, withTrack, withDomestic, withMail,
      withDxmSync: true,
      btn, prog,
      errorPrefix: "批量更新失败: ",
      onSuccess: async (r) => {
        const finalHtml = r.summary
          + (r.fmMsg ? `<div style="margin-top:4px;">${escapeHtml(r.fmMsg)}</div>` : "")
          + (r.dxmMsg ? `<div style="margin-top:4px;">${escapeHtml(r.dxmMsg)}</div>` : "")
          + (r.trackMsg ? `<div style="margin-top:4px;">${escapeHtml(r.trackMsg)}</div>` : "")
          + (r.regMsg ? `<div style="margin-top:4px;">${escapeHtml(r.regMsg)}</div>` : "")
          + (r.mailMsg ? `<div style="margin-top:4px;">${escapeHtml(r.mailMsg)}</div>` : "");
        prog.innerHTML = finalHtml;
        showToast(r.mailMsg || r.regMsg || r.trackMsg || r.fmMsg || r.bodyMsg,
          (r.d.failed && r.d.failed.length) ? "error" : "success");
        await loadOrderFilters();
        orderState.page = 1;
        await loadOrders();
        syncDone = true;
        btn.innerText = "完成";
      },
      onError: (em) => {
        prog.innerHTML = `❌ 批量更新失败: ${escapeHtml(em)}`;
        btn.innerText = "重试";
      },
    });
  } finally {
    syncRunning = false;
    btn.disabled = false;
  }
}

/* ───────── 列宽可拖动 ───────── */
const COL_WIDTH_KEY = "orderTableColWidths_v4";

/* 列默认宽度 (px, 顺序与表头一致; 0 = 按表头/CSS 自动)
   首次访问用这里初始化, 用户拖动后以 localStorage 为准 */
const DEFAULT_COL_WIDTHS = [
  34,   // 复选框
  140,  // amazon 订单号
  64,   // 商品图
  118,  // 商品标识
  132,  // SKU
  110,  // 订单金额
  132,  // 下单时间
  104,  // 订单状态
  138,  // 运单号
  92,   // 运单状态
  240,  // 国内轨迹
  260,  // 最新轨迹
  132,  // 更新时间
  86,   // 采购价
  86,   // 收益
  86,   // 运费
  58, 58, 58, 58, 58, 58, 58,   // 采购单截图 / 转账凭证 / 采购发票 / 发货单 / 签收单 / 货代发票 / 清关报税
  84,   // 操作
];

function initColumnResize() {
  const table = document.getElementById("orderTable");
  if (!table || table.dataset.resizeReady) return;
  const ths = [...table.querySelectorAll("thead th")];
  if (!ths.length) return;
  table.dataset.resizeReady = "1";

  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(COL_WIDTH_KEY) || "{}") || {}; } catch (e) { saved = {}; }

  // 用当前实测宽度生成 colgroup, 之后表格改为 fixed 布局, 列宽完全可控
  const colgroup = document.createElement("colgroup");
  ths.forEach((th, i) => {
    const col = document.createElement("col");
    const w = Number(saved[i]) || DEFAULT_COL_WIDTHS[i]
      || Math.round(th.getBoundingClientRect().width) || 100;
    col.style.width = `${w}px`;
    colgroup.appendChild(col);
    // 操作列是 sticky(固定右侧), 不能改成 relative, 否则固定失效
    if (getComputedStyle(th).position === "static") th.style.position = "relative";
  });
  table.insertBefore(colgroup, table.firstChild);
  table.style.tableLayout = "fixed";

  const cols = [...colgroup.children];
  // 可复用的拖动手柄绑定 (原表头 + 吸顶副本表头共用)
  function attachGrip(grip, i) {
    let startX = 0;
    let startW = 0;
    const onMove = ev => {
      const w = Math.max(40, Math.round(startW + (ev.clientX - startX)));
      cols[i].style.width = `${w}px`;
      if (window.syncOrderStickyHeader) window.syncOrderStickyHeader();
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      document.body.style.cursor = "";
      grip.classList.remove("dragging");
      const widths = {};
      cols.forEach((c, idx) => { widths[idx] = Math.round(c.getBoundingClientRect().width); });
      try { localStorage.setItem(COL_WIDTH_KEY, JSON.stringify(widths)); } catch (e) { /* 忽略 */ }
      if (window.syncOrderStickyHeader) window.syncOrderStickyHeader();
    };
    grip.addEventListener("mousedown", ev => {
      ev.preventDefault();
      ev.stopPropagation();
      startX = ev.clientX;
      startW = cols[i].getBoundingClientRect().width;
      document.body.style.cursor = "col-resize";
      grip.classList.add("dragging");
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
    // 双击手柄: 自动拉宽到完整展示本列所有内容 (表头 + 每一行)
    grip.addEventListener("dblclick", ev => {
      ev.preventDefault();
      ev.stopPropagation();
      const keepCols = cols.map(c => c.style.width);
      const keepWidth = table.style.width;
      const keepMin = table.style.minWidth;

      // 临时解除固定布局/宽度限制与裁剪, 让该列按内容自然撑开, 精确量宽
      table.classList.add("measuring");
      table.style.tableLayout = "auto";
      table.style.width = "auto";
      table.style.minWidth = "0";
      cols.forEach(c => { c.style.width = ""; });
      const need = Math.ceil(cols[i].getBoundingClientRect().width);

      // 还原
      table.classList.remove("measuring");
      table.style.tableLayout = "fixed";
      table.style.width = keepWidth || "100%";
      table.style.minWidth = keepMin;
      cols.forEach((c, j) => { c.style.width = keepCols[j]; });

      cols[i].style.width = `${Math.max(48, need + 4)}px`;
      const widths = {};
      cols.forEach((c, idx) => { widths[idx] = Math.round(c.getBoundingClientRect().width); });
      try { localStorage.setItem(COL_WIDTH_KEY, JSON.stringify(widths)); } catch (e) { /* 忽略 */ }
      if (window.syncOrderStickyHeader) window.syncOrderStickyHeader();
    });
  }
  // 供吸顶副本表头复用
  window.orderColumnResize = { cols, attachGrip, table };

  ths.forEach((th, i) => {
    const grip = document.createElement("span");
    grip.className = "col-grip";
    grip.title = "拖动调整列宽（双击复位）";
    th.appendChild(grip);
    attachGrip(grip, i);
  });
}

/* ───────────── 初始化 ───────────── */
/* 英文标识逐词翻译浮层: 悬停 .prod-en 时展示每个单词的中文 */
const GLOSSARY_CACHE = {};

function hideEnGlossary() {
  const el = document.getElementById("enGlossaryTip");
  if (el) el.remove();
}

async function showEnGlossary(cell) {
  const text = String(cell.dataset.v || cell.textContent || "").trim();
  if (!text) return;
  let rows = GLOSSARY_CACHE[text];
  if (!rows) {
    try {
      const body = await orderApi(
        `/api/fulfillment/word-glossary?text=${encodeURIComponent(text)}`);
      rows = body.data || [];
      GLOSSARY_CACHE[text] = rows;
    } catch (e) {
      return;
    }
  }
  hideEnGlossary();
  if (!rows.length || !cell.isConnected || !cell.matches(":hover")) return;
  const tip = document.createElement("div");
  tip.id = "enGlossaryTip";
  tip.style.cssText = "position:fixed; z-index:10095; pointer-events:none; background:#0f172a;"
    + "color:#fff; border-radius:6px; padding:6px 9px; font-size:0.68rem; line-height:1.6;"
    + "box-shadow:0 6px 18px rgba(15,23,42,.3); max-width:280px;";
  tip.innerHTML = rows.map(r =>
    `<div><b style="color:#93c5fd;">${escapeHtml(r.word)}</b>`
    + ` <span style="opacity:.85;">${escapeHtml(r.zh || "—")}</span></div>`).join("");
  document.body.appendChild(tip);
  const rect = cell.getBoundingClientRect();
  const h = tip.offsetHeight;
  const w = tip.offsetWidth;
  tip.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - w - 8))}px`;
  tip.style.top = (rect.bottom + 6 + h > window.innerHeight - 8)
    ? `${Math.max(8, rect.top - h - 6)}px` : `${rect.bottom + 6}px`;
}

(async function initOrdersPage() {
  initColumnResize();
  // 商品标识英文行: 悬停显示逐词翻译
  const gbody = document.getElementById("orderTableBody");
  if (gbody) {
    gbody.addEventListener("mouseover", e => {
      const cell = e.target.closest(".prod-en");
      if (cell && !cell.contains(e.relatedTarget)) showEnGlossary(cell);
    });
    gbody.addEventListener("mouseout", e => {
      if (e.target.closest(".prod-en")) hideEnGlossary();
    });
    window.addEventListener("scroll", hideEnGlossary, true);
  }
  // 行选择 (事件委托: 表格重渲染后仍生效)
  document.getElementById("orderTableBody").addEventListener("change", e => {
    const cb = e.target.closest(".order-row-check");
    if (!cb) return;
    const id = Number(cb.value);
    if (cb.checked) orderState.selected.add(id);
    else orderState.selected.delete(id);
    syncOrderSelectionUI();
  });
  // 当前页全选 / 取消
  document.getElementById("orderCheckAll").addEventListener("change", function () {
    const checked = this.checked;
    document.querySelectorAll("#orderTableBody .order-row-check").forEach(cb => {
      cb.checked = checked;
      const id = Number(cb.value);
      if (checked) orderState.selected.add(id);
      else orderState.selected.delete(id);
    });
    syncOrderSelectionUI();
  });

  // 附件弹窗: 勾选 / 全选
  document.getElementById("orderDocBody").addEventListener("change", e => {
    const cb = e.target.closest(".doc-row-check");
    if (!cb) return;
    const id = Number(cb.value);
    if (cb.checked) docState.selected.add(id);
    else docState.selected.delete(id);
    syncDocSelectionUI();
  });
  document.getElementById("orderDocCheckAll").addEventListener("change", function () {
    const checked = this.checked;
    document.querySelectorAll("#orderDocBody .doc-row-check").forEach(cb => {
      cb.checked = checked;
      const id = Number(cb.value);
      if (checked) docState.selected.add(id);
      else docState.selected.delete(id);
    });
    syncDocSelectionUI();
  });

  await loadOrderFilters();
  await loadOrders();
})();
