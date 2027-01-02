/**
 * 履约工作台 · 履约专属能力 (表格/筛选/补录/复制/轨迹等复用 orders.js)
 * - 补录弹窗内嵌「全部素材上传 + 一键提交」
 * - 列表附件列图标点击 → 只读查看素材
 */
(function () {
  const esc = s => String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  const IMG_PDF = [".jpg", ".jpeg", ".png", ".webp", ".pdf"];
  const DOC_ALL = IMG_PDF.concat([".bmp", ".gif", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".7z"]);
  const SECTIONS = [
    { key: "purchase_order_shot", label: "采购单截图", icon: "🧾", exts: IMG_PDF, group: "po" },
    { key: "transfer_voucher", label: "转账凭证", icon: "💳", exts: IMG_PDF, group: "po" },
    { key: "invoice_purchase", label: "采购发票", icon: "📄", exts: IMG_PDF, group: "po" },
    { key: "delivery_note", label: "发货单", icon: "📦", exts: DOC_ALL, group: "pkg" },
    { key: "receipt", label: "签收单", icon: "✍️", exts: DOC_ALL, group: "pkg" },
    { key: "invoice_forwarder", label: "货代发票", icon: "🚚", exts: IMG_PDF, group: "pkg" },
    { key: "tax_cert", label: "清关报税", icon: "🛃", exts: DOC_ALL, group: "order" },
  ];
  const ORDER = ["purchase_order_shot", "transfer_voucher", "invoice_purchase",
    "delivery_note", "receipt", "invoice_forwarder", "tax_cert"];

  const SUP = {
    key: "", miaoshouId: 0, fmId: 0, data: null,
    files: [], seq: 0, busy: false,
    poId: 0, pkgId: 0,
  };

  // orders.js 的 orderApi 固定 JSON 头, 上传 FormData 需要单独封装
  async function fmApi(url, options = {}) {
    const opts = { ...options };
    opts.headers = (opts.body instanceof FormData) ? {} : { "Content-Type": "application/json" };
    const resp = await fetch(url, opts);
    if (resp.status === 401) { window.location.href = "/login"; throw new Error("未登录"); }
    const body = await resp.json().catch(() => ({}));
    if (!resp.ok || body.code !== 0) throw new Error(body.detail || body.msg || "请求失败");
    return body;
  }

  function secMeta(key) {
    return SECTIONS.find(s => s.key === key) || { key, label: key, exts: DOC_ALL, group: "order" };
  }

  function sizeText(n) {
    n = Number(n || 0);
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    return (n / 1048576).toFixed(2) + " MB";
  }

  function extOf(name) {
    const i = String(name || "").lastIndexOf(".");
    return i < 0 ? "" : String(name).slice(i).toLowerCase();
  }

  /* 暂存素材的本地预览地址 (blob), 用完需 revoke */
  function supFileUrl(f) {
    if (!f.url) {
      try { f.url = URL.createObjectURL(f.file); } catch (e) { f.url = ""; }
    }
    return f.url;
  }

  function dropSupFile(id) {
    const n = Number(id);
    const item = SUP.files.find(f => f.id === n);
    if (item && item.url) {
      try { URL.revokeObjectURL(item.url); } catch (e) { /* 忽略 */ }
    }
    SUP.files = SUP.files.filter(f => f.id !== n);
  }

  function clearSupFiles() {
    SUP.files.forEach(f => {
      if (f.url) { try { URL.revokeObjectURL(f.url); } catch (e) { /* 忽略 */ } }
    });
    SUP.files = [];
    SUP.pending = false;
  }

  /* ───────── PDF 首帧快照: 上传前也能看到 PDF 长什么样 ───────── */
  let PDFJS_PROMISE = null;

  function loadPdfJs() {
    if (PDFJS_PROMISE) return PDFJS_PROMISE;
    PDFJS_PROMISE = new Promise((resolve, reject) => {
      if (window.pdfjsLib) { resolve(window.pdfjsLib); return; }
      const s = document.createElement("script");
      s.src = "/static/vendor/pdfjs/pdf.min.js";
      s.onload = () => {
        if (!window.pdfjsLib) { reject(new Error("pdf.js 加载异常")); return; }
        try {
          window.pdfjsLib.GlobalWorkerOptions.workerSrc = "/static/vendor/pdfjs/pdf.worker.min.js";
        } catch (e) { /* 忽略 */ }
        resolve(window.pdfjsLib);
      };
      s.onerror = () => reject(new Error("pdf.js 加载失败"));
      document.head.appendChild(s);
    });
    return PDFJS_PROMISE;
  }

  function isImgFile(f) {
    return String(f.file.type || "").startsWith("image/") ||
      [".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"].includes(extOf(f.file.name));
  }

  function isPdfFile(f) {
    return String(f.file.type || "").toLowerCase() === "application/pdf" || extOf(f.file.name) === ".pdf";
  }

  async function buildPdfThumb(item) {
    if (item.pdfThumb !== undefined) return;
    item.pdfThumb = "";                 // 先占位, 失败时不再重试
    try {
      const lib = await loadPdfJs();
      const buf = await item.file.arrayBuffer();
      const doc = await lib.getDocument({ data: new Uint8Array(buf) }).promise;
      const page = await doc.getPage(1);
      const base = page.getViewport({ scale: 1 });
      const vp = page.getViewport({ scale: Math.max(0.12, 176 / Math.max(base.width, 1)) });
      const canvas = document.createElement("canvas");
      canvas.width = Math.ceil(vp.width);
      canvas.height = Math.ceil(vp.height);
      await page.render({ canvasContext: canvas.getContext("2d"), viewport: vp }).promise;
      item.pdfThumb = canvas.toDataURL("image/jpeg", 0.82);
      try { doc.destroy(); } catch (e) { /* 忽略 */ }
    } catch (e) {
      item.pdfThumb = "";
    }
    drawMaterialPanel();
  }

  // 包裹归属只列未关闭的包裹
  function pkgs() {
    return ((SUP.data && SUP.data.packages) || [])
      .filter(p => (p.package_status || "") !== "cancelled");
  }
  function pos() { return (SUP.data && SUP.data.purchase_orders) || []; }

  /* ───────── 补录弹窗: 素材上传区 ───────── */

  async function renderFmSupplementMaterials(miaoshouId) {
    const box = document.getElementById("fmSupMaterials");
    if (!box) return;
    const key = String(miaoshouId || 0);
    if (SUP.key !== key) {
      SUP.key = key;
      SUP.miaoshouId = Number(miaoshouId) || 0;
      SUP.fmId = 0;
      SUP.data = null;
      clearSupFiles();
      SUP.poId = 0;
      SUP.pkgId = 0;
    }
    box.innerHTML = `<div style="font-size:0.72rem; color:#94a3b8;">⏳ 加载素材信息...</div>`;
    try {
      const sum = await orderApi("/api/fulfillment/materials-summary?order_ids=" +
        encodeURIComponent(String(miaoshouId)));
      let info = (sum.data || {})[String(miaoshouId)] || null;
      if (!info) {
        // 履约列表传入的已是 fm_orders.id, 直接按履约订单取
        info = { fm_order_id: Number(miaoshouId) || 0 };
      }
      SUP.fmId = info ? Number(info.fm_order_id || 0) : 0;
      if (SUP.fmId) {
        const ws = await orderApi("/api/fulfillment/orders/" + SUP.fmId);
        SUP.data = ws.data || null;
      }
    } catch (e) {
      /* 未进入履约体系时仍可展示提示 */
    }
    drawItemsBar();
    drawMaterialPanel();
  }

  /* 商品信息: SKU + 商品小图 (点击放大) */
  function drawItemsBar() {
    const box = document.getElementById("fmSupItems");
    if (!box) return;
    const order = (SUP.data && SUP.data.order) || {};
    const items = order.items || [];
    if (!SUP.fmId || !items.length) {
      box.style.display = "none";
      box.innerHTML = "";
      return;
    }
    box.style.display = "";
    box.innerHTML = `<div class="fm-sup-group-title">🏷️ 商品信息</div>` + items.map(it => {
      const pic = it.picUrl || it.originalPicUrl || "";
      const big = it.originalPicUrl || it.picUrl || "";
      const sku = it.platformOuterSkuId || it.platformItemId || it.platformSkuId || it.sku || "—";
      const title = it.title || it.name || order.product_label || "—";
      const thumb = pic
        ? `<img class="fm-item-thumb" src="${esc(pic)}" alt="" data-big="${esc(big)}"
            title="点击放大" onclick="openOrderImg(this.dataset.big, this.src)"
            onerror="this.style.visibility='hidden'">`
        : `<span class="fm-item-thumb"></span>`;
      return `<div class="fm-item-row">
        ${thumb}
        <div class="meta">
          <div class="nm" title="${esc(title)}">${esc(title)}</div>
          <div class="sku" title="${esc(sku)}">SKU：${esc(sku)}</div>
        </div>
        <div class="qty">× ${esc(it.quantity || 0)}</div>
      </div>`;
    }).join("");
  }

  function drawMaterialPanel() {
    const box = document.getElementById("fmSupMaterials");
    if (!box) return;
    if (!SUP.fmId) {
      box.innerHTML = `<div class="fm-sup-mat-head">📎 素材上传</div>
        <div style="font-size:0.74rem; color:#b91c1c; margin-top:6px; line-height:1.6;">
          该订单尚未进入履约体系（fm_orders 无对应记录），请先在履约侧同步后再上传素材。
        </div>`;
      return;
    }
    // 默认指向最新的采购单 / 包裹 (无则留空, 由后端自动建档)
    // 已选中的 id 若不在当前订单的列表里 (如原采购单已随发票删除) 必须清空, 否则会提交失效归属
    const poList = pos();
    if (SUP.poId && !poList.some(p => Number(p.id) === Number(SUP.poId))) SUP.poId = 0;
    if (!SUP.poId && poList.length) {
      SUP.poId = Number(poList.slice().sort((a, b) => Number(b.id) - Number(a.id))[0].id) || 0;
    }
    const pkgList = pkgs();
    if (SUP.pkgId && !pkgList.some(p => Number(p.id) === Number(SUP.pkgId))) SUP.pkgId = 0;
    if (!SUP.pkgId && pkgList.length) {
      SUP.pkgId = Number(pkgList.slice().sort((a, b) => Number(b.id) - Number(a.id))[0].id) || 0;
    }
    const pkgsHtml = pkgs().length
      ? pkgs().map(p => `<option value="${p.id}" ${Number(SUP.pkgId) === Number(p.id) ? "selected" : ""}>包裹 ${esc(p.app_package_no || p.tracking_no || p.id)}</option>`).join("")
      : `<option value="0">当前订单暂无包裹</option>`;
    const posHtml = pos().length
      ? pos().map(p => `<option value="${p.id}" ${Number(SUP.poId) === Number(p.id) ? "selected" : ""}>采购单 ${esc(p.purchase_no || p.supplier_name || ("#" + p.id))}</option>`).join("")
      : "";

    const counts = {};
    SUP.files.forEach(f => { counts[f.section] = (counts[f.section] || 0) + 1; });

    /* 某个素材槽下方直接展示已暂存快照 (点图放大, 右上角移除) */
    const thumbsOf = key => {
      const list = SUP.files.filter(f => f.section === key);
      if (!list.length) return "";
      return `<div class="fm-sup-thumbs">${list.map(f => {
        const url = supFileUrl(f);
        let inner;
        if (isImgFile(f)) {
          inner = `<img src="${esc(url)}" alt="">`;
        } else if (isPdfFile(f)) {
          // PDF 展示首帧快照; 尚未生成时先占位, 生成后自动重绘
          inner = f.pdfThumb
            ? `<img src="${esc(f.pdfThumb)}" alt="">`
            : `<span class="doc pdf">${f.pdfThumb === undefined ? "PDF…" : "PDF"}</span>`;
        } else {
          inner = `<span class="doc">${esc((extOf(f.file.name) || ".file").replace(".", "").toUpperCase().slice(0, 4))}</span>`;
        }
        return `<span class="fm-sup-thumb" title="${esc(f.file.name)} · ${sizeText(f.file.size)}">
            <span class="box" data-preview="${f.id}">${inner}</span>
            <button type="button" class="x" data-del="${f.id}" title="移除">✕</button>
          </span>`;
      }).join("")}</div>`;
    };

    const PKG_KEYS = ["delivery_note", "receipt", "invoice_forwarder"];
    const cardOf = s => {
      const n = counts[s.key] || 0;
      const disabled = PKG_KEYS.includes(s.key) && !pkgs().length;
      return `<div class="fm-sup-card">
        <button type="button" class="fm-sup-slot ${disabled ? "disabled" : ""}"
          data-slot="${s.key}" title="${esc(s.label)}（${s.exts.join(" ")}）">
          ${s.icon} ${esc(s.label)}${n ? `<span class="n">${n}</span>` : ""}
        </button>
        ${thumbsOf(s.key)}
        ${doneThumbsOf(s.key)}
      </div>`;
    };

    const ownerPo = `<select id="fmSupPo" class="fm-sup-owner-select" title="采购单归属">
        <option value="0">自动建档（默认）</option>${posHtml}
      </select>`;
    const ownerPkg = `<select id="fmSupPkg" class="fm-sup-owner-select" title="包裹归属"
        ${pkgs().length ? "" : "disabled"}>${pkgsHtml}</select>`;

    /* 已上传素材按分类索引: 直接展示在对应按钮下方, 一眼看清每类传了什么 */
    const uploadedMap = (() => {
      const map = {};
      const push = (cat, d) => {
        if (!cat) return;
        (map[cat] = map[cat] || []).push(d);
      };
      const data = SUP.data || {};
      // 只展示当前下拉选中的采购单 / 包裹下的素材, 切归属时同步切换
      const po = (data.purchase_orders || []).find(p => Number(p.id) === Number(SUP.poId));
      const pkg = (data.packages || []).find(p => Number(p.id) === Number(SUP.pkgId));
      (po ? po.documents || [] : []).forEach(d => push(d.category, d));
      (pkg ? pkg.documents || [] : []).forEach(d => push(d.category, d));
      (data.tax_certs || []).forEach(tc =>
        (tc.documents || []).forEach(d => push(d.category, d)));
      const orderId = Number((data.order || {}).id || 0);
      (data.invoices || []).forEach(inv => {
        const links = inv.links || [];
        const onPkg = links.some(l => l.owner_type === "package" && Number(l.owner_id) === Number(SUP.pkgId));
        const onPo = links.some(l => l.owner_type === "purchase_order" && Number(l.owner_id) === Number(SUP.poId));
        // 直接关联到订单的发票 (自动/追加关联 owner_type='order') 同样算采购发票显示
        const onOrder = !!orderId && links.some(l => l.owner_type === "order" && Number(l.owner_id) === orderId);
        if (!onPkg && !onPo && !onOrder) return;
        // 归到哪一类由挂靠对象决定: 挂包裹=货代发票, 挂采购单/订单=采购发票
        const cat = onPkg ? "invoice_forwarder" : "invoice_purchase";
        (inv.documents || []).forEach(d => push(cat, d));
      });
      return map;
    })();

    const doneThumbsOf = key => {
      const list = (uploadedMap[key] || []).slice(0, 6);
      if (!list.length) return "";
      return `<div class="fm-sup-thumbs done">${list.map(d => {
        const url = d.preview_url || d.thumb_url || "";
        const inner = url
          ? `<img src="${esc(encodeURI(url))}" alt="">`
          : `<span class="doc">${esc((extOf(d.file_name) || ".file").replace(".", "").toUpperCase().slice(0, 4))}</span>`;
        return `<span class="fm-sup-thumb done" title="已上传：${esc(d.file_name || "")}">
            <span class="box" onclick="openOrderImg('${esc(encodeURI(url))}')">${inner}</span>
            <b class="ok">✓</b>
            <button type="button" class="x" data-del-doc="${d.id}"
              data-doc-owner="${esc(d.owner_type || "")}" data-doc-owner-id="${d.owner_id || 0}"
              title="删除该素材">✕</button>
          </span>`;
      }).join("")}</div>`;
    };

    /* 采购类与包裹类各自成组: 标题行右侧归属下拉 + 素材槽 + 槽下方快照 + 已上传 */
    const GROUPS = [
      {
        title: "🧮 采购信息",
        owner: ownerPo,
        key: "po",
        keys: ["purchase_order_shot", "transfer_voucher", "invoice_purchase"],
      },
      {
        title: "📦 包裹信息",
        owner: ownerPkg,
        key: "pkg",
        keys: ["delivery_note", "receipt", "invoice_forwarder", "tax_cert"],
      },
    ];
    const groupsHtml = GROUPS.map(g => `<div class="fm-sup-group">
        <div class="fm-sup-group-head">
          <div class="fm-sup-group-title">${g.title}</div>
          ${g.owner}
        </div>
        <div class="fm-sup-mat-grid">${g.keys.map(k => cardOf(secMeta(k))).join("")}</div>
      </div>`).join("");

    box.innerHTML = `
      ${groupsHtml}
      <div class="fm-sup-actions">
        <span class="state">${SUP.files.length
        ? `已暂存 <b>${SUP.files.length}</b> 个文件，尚未上传`
        : "尚未选择素材"}</span>
      </div>
      <div id="fmSupFailList" class="fm-sup-fails" style="display:none;"></div>
      <div id="fmSupProgress" style="display:none; margin-top:8px; font-size:0.8rem; color:#1d4ed8;"></div>`;
  }

  function pickMaterial(section, cb) {
    const meta = secMeta(section);
    const input = document.createElement("input");
    input.type = "file";
    input.multiple = true;
    input.accept = meta.exts.join(",");
    input.onchange = () => cb(Array.from(input.files || []));
    input.click();
  }

  document.addEventListener("DOMContentLoaded", () => {
    const box = document.getElementById("fmSupMaterials");
    if (box) {
      box.addEventListener("click", e => {
        const delDoc = e.target.closest("[data-del-doc]");
        if (delDoc) {
          deleteUploadedDoc(delDoc.dataset.delDoc, delDoc.dataset.docOwner, delDoc.dataset.docOwnerId);
          return;
        }
        const pv = e.target.closest("[data-preview]");
        if (pv) {
          openSupPreview(pv.dataset.preview);
          return;
        }
        const slot = e.target.closest("[data-slot]");
        if (slot) {
          if (slot.classList.contains("disabled")) {
            showToast("当前订单没有包裹，无法上传该类素材", "error");
            return;
          }
          const section = slot.dataset.slot;
          pickMaterial(section, files => {
            let added = 0;
            files.forEach(file => {
              const meta = secMeta(section);
              if (!meta.exts.includes(extOf(file.name))) {
                showToast(`「${file.name}」格式不支持`, "error");
                return;
              }
              if (file.size > 20 * 1048576) {
                showToast(`「${file.name}」超过 20MB`, "error");
                return;
              }
              const item = { id: ++SUP.seq, section, file };
              SUP.files.push(item);
              added += 1;
              if (isPdfFile(item)) buildPdfThumb(item);   // 异步生成 PDF 首帧快照
            });
            if (!added) return;
            // 仅暂存, 等弹窗底部统一提交时再上传
            drawMaterialPanel();
          });
          return;
        }
        const del = e.target.closest("[data-del]");
        if (del) {
          dropSupFile(del.dataset.del);
          drawMaterialPanel();
        }
      });
      // 归属选择记住, 重绘后仍指向同一张采购单 / 同一个包裹
      box.addEventListener("change", e => {
        const id = e.target && e.target.id;
        if (id !== "fmSupPo" && id !== "fmSupPkg") return;
        if (id === "fmSupPo") SUP.poId = Number(e.target.value) || 0;
        if (id === "fmSupPkg") SUP.pkgId = Number(e.target.value) || 0;
        drawMaterialPanel();      // 归属切换后同步刷新该类素材
      });
    }
  });

  function entryFor(file) {
    const meta = secMeta(file.section);
    const entry = { file_index: 0, category: "", target_type: "", target_id: 0 };
    // 归属以下拉框当前显示值为准 (选「自动建档」就是 0, 不再回退到可能已失效的 SUP.poId/pkgId)
    const poEl = document.getElementById("fmSupPo");
    const pkgEl = document.getElementById("fmSupPkg");
    const poSel = poEl ? Number(poEl.value || 0) : (Number(SUP.poId) || 0);
    const pkgSel = pkgEl ? Number(pkgEl.value || 0) : (Number(SUP.pkgId) || 0);
    if (file.section === "purchase_order_shot") {
      entry.category = "purchase_order_shot";
      // 首次提交(无归属)由后端建档; 选了采购单则追加为它的截图
      entry.target_type = "purchase_order";
      entry.target_id = poSel;
    } else if (file.section === "transfer_voucher") {
      entry.category = "transfer_voucher";
      entry.target_type = "purchase_order";
      entry.target_id = poSel;
    } else if (file.section === "invoice_purchase") {
      entry.category = "invoice";
      entry.target_type = "purchase_order";
      entry.target_id = poSel;
      entry.invoice_kind = "采购发票";
    } else if (file.section === "invoice_forwarder") {
      entry.category = "invoice";
      entry.target_type = "package";
      entry.target_id = pkgSel;
      entry.invoice_kind = "物流发票";
    } else if (file.section === "delivery_note" || file.section === "receipt") {
      entry.category = file.section;
      entry.target_type = "package";
      entry.target_id = pkgSel;
    } else {
      entry.category = "tax_cert";
    }
    return entry;
  }

  /* 一次请求提交全部暂存素材, 返回 { ok, failed: [{ name, reason }] }
     必须整批提交: 后端在同一批里才会把多张截图/凭证/发票合并到同一张采购单 */
  async function uploadSupMaterials() {
    const result = { ok: 0, failed: [] };
    if (!SUP.files.length) return result;
    if (!SUP.fmId) {
      result.failed.push({ name: "全部素材", reason: "该订单尚未进入履约体系" });
      return result;
    }
    if (!pkgs().length && SUP.files.some(f => ["delivery_note", "receipt", "invoice_forwarder"].includes(f.section))) {
      result.failed.push({ name: "包裹类素材", reason: "当前订单没有包裹" });
    }

    // 组装清单: file_index 与提交的文件顺序一一对应
    const queue = ORDER.reduce((acc, k) => acc.concat(SUP.files.filter(f => f.section === k)), []);
    const picked = [];
    const manifest = [];
    queue.forEach(item => {
      const entry = entryFor(item);
      // 采购单类缺归属时交给后端自动建档, 只有包裹类必须选包裹
      if (entry.target_type === "package" && !entry.target_id) {
        result.failed.push({ name: item.file.name, reason: "缺少归属包裹" });
        return;
      }
      entry.file_index = picked.length;
      picked.push(item);
      manifest.push(entry);
    });
    if (!picked.length) return result;

    const prog = document.getElementById("fmSupProgress");
    SUP.busy = true;
    if (prog) {
      prog.style.display = "";
      prog.textContent = `正在上传 ${picked.length} 个素材…`;
    }

    try {
      const fd = new FormData();
      picked.forEach(item => fd.append("files", item.file, item.file.name));
      fd.append("manifest", JSON.stringify(manifest));
      const res = await fmApi(`/api/fulfillment/orders/${SUP.fmId}/materials`, {
        method: "POST", body: fd,
      });
      const items = (res.data && res.data.items) || [];
      items.forEach(one => {
        const item = picked[Number(one.index)];
        if (!item) return;
        if (one.status === "success") {
          result.ok += 1;
          if (item.section === "purchase_order_shot" && !SUP.poId && one.target_id) {
            SUP.poId = Number(one.target_id) || 0;
          }
          dropSupFile(item.id);
        } else {
          result.failed.push({
            name: item.file.name,
            reason: one.message || one.msg || "服务端返回失败",
          });
        }
      });
      // 服务端未返回结果的按失败处理, 保留在暂存区
      picked.forEach((item, i) => {
        if (items.some(one => Number(one.index) === i)) return;
        if (result.failed.some(f => f.name === item.file.name)) return;
        result.failed.push({ name: item.file.name, reason: "未返回上传结果" });
      });
    } catch (e) {
      picked.forEach(item => result.failed.push({
        name: item.file.name, reason: e.message || "上传失败",
      }));
    }

    SUP.busy = false;
    if (prog) {
      prog.textContent = result.failed.length
        ? `已上传 ${result.ok} 个，失败 ${result.failed.length} 个`
        : `已上传 ${result.ok} 个素材`;
      prog.style.display = result.ok || result.failed.length ? "" : "none";
    }
    return result;
  }

  function showSupFails(failed, okCount) {
    const box = document.getElementById("fmSupFailList");
    if (!box) return;
    box.style.display = "";
    box.innerHTML =
      `<div class="t">⚠️ ${failed.length} 个素材提交失败${okCount ? `（已有 ${okCount} 个上传成功）` : ""}</div>` +
      failed.map(f => `<div class="item">· ${esc(f.name)}：${esc(f.reason || "未知原因")}</div>`).join("") +
      `<div class="tip">失败项仍保留在上方暂存区，可删除后重新提交。</div>`;
  }

  function hideSupFails() {
    const box = document.getElementById("fmSupFailList");
    if (box) { box.style.display = "none"; box.innerHTML = ""; }
  }

  /* 统一提交: 补录字段 + 暂存素材, 全成功才关闭弹窗 */
  async function saveOrderSupplementUnified(opts = {}) {
    const btn = document.getElementById("suppSaveBtn");
    if (btn && btn.disabled) return false;
    if (typeof collectOrderSupplement !== "function") {
      showToast("页面脚本未就绪，请刷新后重试", "error");
      return false;
    }
    const payload = collectOrderSupplement();
    if (!payload) return false;
    if (opts && opts.syncDoc === false) payload.sync_doc = false;

    hideSupFails();
    const oldText = btn ? btn.textContent : "";
    if (btn) { btn.disabled = true; btn.textContent = "保存中..."; }

    let saved = false;
    try {
      await postOrderSupplement(payload);
      saved = true;
    } catch (e) {
      if (e.message !== "未登录") showToast("补录信息保存失败：" + e.message, "error");
    }

    let result = { ok: 0, failed: [] };
    if (saved && SUP.files.length) result = await uploadSupMaterials();

    if (btn) { btn.disabled = false; btn.textContent = oldText || "保存"; }

    if (!saved) {
      drawMaterialPanel();
      return false;
    }

    if (result.failed.length) {
      drawMaterialPanel();          // 重绘会重建失败清单容器, 之后再渲染
      showSupFails(result.failed, result.ok);
      showToast(`素材成功 ${result.ok} 个，失败 ${result.failed.length} 个`, "error");
      return false;
    }

    closeOrderSupplement();
    await loadOrders();
    showToast(result.ok ? `提交完成，已上传 ${result.ok} 个素材` : "补录信息已保存", "success");
    return true;
  }

  /* ───────── 保存并提交DXM: 串行操作店小秘 + 进度弹框, 成功后保存订单 ───────── */
  const DXM_SUBMIT_STEPS = [
    { idx: 1, title: "审核订单" },
    { idx: 2, title: "填写收货地址（城市）" },
    { idx: 3, title: "填写报关信息（中文名称 / 英文名称 / 申报金额 / 申报重量）" },
    { idx: 4, title: "填写物流信息（自动获取 / CH1日本佐川小包）" },
    { idx: 5, title: "申请运单号（物流信息填写后等待 5 秒）" },
    { idx: 6, title: "移入待打单（申请运单号后等待 3 秒）" },
    { idx: 7, title: "订单检核（城市 / 报关 / 物流 / 运单号 / 状态）" },
    { idx: 8, title: "保存订单" },
    { idx: 9, title: "写入在线文档" },
  ];
  const DXM_SUBMIT_ICON = { pending: "○", running: "⏳", success: "✅", error: "❌" };
  let DXM_SUBMIT_RUNNING = false;
  let DXM_READY_CTX = null;
  let DXM_NEXT_STEP = 0;

  function dxmSubmitRender(states) {
    const box = document.getElementById("dxmSubmitSteps");
    if (!box) return;
    box.innerHTML = DXM_SUBMIT_STEPS.map(s => {
      const st = states[s.idx] || { status: "pending", message: "" };
      const color = st.status === "success" ? "#15803d" : st.status === "error" ? "#b91c1c"
        : st.status === "running" ? "#0369a1" : "#94a3b8";
      const icon = DXM_SUBMIT_ICON[st.status] || "○";
      const border = st.status === "error" ? "#fecaca" : st.status === "success" ? "#bbf7d0" : "#e2e8f0";
      const bg = st.status === "error" ? "#fef2f2" : st.status === "success" ? "#f0fdf4"
        : st.status === "running" ? "#f0f9ff" : "#fff";
      const msg = st.message || (st.status === "pending" ? "等待执行" : "");
      return `<div style="display:flex; gap:10px; padding:8px 10px; margin-bottom:6px; border:1px solid ${border}; border-radius:8px; background:${bg};">
        <div style="flex:0 0 18px; text-align:center; font-size:0.86rem; line-height:1.35;">${icon}</div>
        <div style="min-width:0; flex:1;">
          <div style="font-size:0.8rem; font-weight:700; color:#0f172a;">${s.idx}. ${s.title}</div>
          <div style="font-size:0.74rem; color:${color}; margin-top:2px; word-break:break-word; line-height:1.45;">${esc(msg)}</div>
        </div>
      </div>`;
    }).join("");
    const done = DXM_SUBMIT_STEPS.filter(s => (states[s.idx] || {}).status === "success").length;
    const bar = document.getElementById("dxmSubmitBar");
    if (bar) bar.style.width = Math.round(done / DXM_SUBMIT_STEPS.length * 100) + "%";
  }

  function closeDxmSubmitModal() {
    if (DXM_SUBMIT_RUNNING) return;
    const m = document.getElementById("dxmSubmitModal");
    if (m) m.style.display = "none";
    const dxmBtn = document.getElementById("suppDxmBtn");
    if (dxmBtn) dxmBtn.disabled = false;
    DXM_READY_CTX = null;
  }

  /* 进度弹窗按钮状态: running(执行中) / ready(待选择执行方式) / failed(某步失败) / finished(全部成功) */
  function dxmSetActionButtons(mode, nextStep) {
    const startOverBtn = document.getElementById("dxmSubmitStartOverBtn");
    const resumeBtn = document.getElementById("dxmSubmitResumeBtn");
    const closeBtn = document.getElementById("dxmSubmitCloseBtn");
    const xBtn = document.getElementById("dxmSubmitX");
    if (mode === "running") {
      if (startOverBtn) startOverBtn.style.display = "none";
      if (resumeBtn) resumeBtn.style.display = "none";
      if (closeBtn) { closeBtn.disabled = true; closeBtn.textContent = "执行中..."; }
      if (xBtn) xBtn.disabled = true;
      return;
    }
    if (mode === "ready" || mode === "failed") {
      if (startOverBtn) { startOverBtn.style.display = ""; startOverBtn.disabled = false; }
      const n = Number(nextStep) || 0;
      if (resumeBtn) {
        if (n > 1) {
          resumeBtn.style.display = "";
          resumeBtn.disabled = false;
          resumeBtn.textContent = n >= 8 ? "▶ 从第 8 步开始（保存订单+写入在线文档）" : `▶ 从第 ${n} 步开始`;
        } else {
          resumeBtn.style.display = "none";
        }
      }
      if (closeBtn) { closeBtn.disabled = false; closeBtn.textContent = "关闭"; }
      if (xBtn) xBtn.disabled = false;
      return;
    }
    if (startOverBtn) startOverBtn.style.display = "none";
    if (resumeBtn) resumeBtn.style.display = "none";
    if (closeBtn) { closeBtn.disabled = false; closeBtn.textContent = "完成"; }
    if (xBtn) xBtn.disabled = false;
  }

  function dxmNormalizeLogSteps(raw) {
    const src = (raw && typeof raw === "object") ? raw : {};
    const out = {};
    for (let i = 1; i <= 9; i++) {
      const s = src[String(i)];
      if (s && s.status) {
        const st = s.status === "running" ? "pending" : s.status;
        out[i] = { status: st, message: (st === "pending" && s.status === "running") ? "上次执行中断" : (s.message || "") };
      } else {
        out[i] = { status: "pending", message: "" };
      }
    }
    return out;
  }

  function dxmFirstPendingStep(steps) {
    for (let i = 1; i <= 9; i++) {
      if (!steps[i] || steps[i].status !== "success") return i;
    }
    return 0;  // 全部 9 步已完成
  }

  /* 持久化第 8 步（保存订单）结果, 再次打开弹窗可看到已完成/失败状态 */
  async function recordDxmSaveStep(oid, status, message, step = 8) {
    try {
      await fetch(`/api/fulfillment/orders/${Number(oid)}/dxm-submit-step`, {
        method: "POST", headers: { "Content-Type": "application/json" }, credentials: "include",
        body: JSON.stringify({ step: Number(step) || 8, status, message }),
      });
    } catch (e) { /* 忽略记录失败, 不影响主流程 */ }
  }

  /* 点击「保存并提交DXM」: 只打开流水线弹窗并展示上次记录, 不自动执行; 由用户选择「从头开始」或「从第N步开始」 */
  async function saveAndSubmitDxm() {
    if (DXM_SUBMIT_RUNNING) return;
    const oid = Number(supplementOrderId) || 0;
    if (!oid) return;
    // 校验: 未填写商品重量或报关金额时先提醒, 不进入弹窗
    const weightVal = String((document.getElementById("supProductWeight") || {}).value || "").trim();
    const customsVal = String((document.getElementById("supCustomsAmount") || {}).value || "").trim();
    if (!weightVal || !customsVal) {
      const missing = [];
      if (!weightVal) missing.push("商品重量(g)");
      if (!customsVal) missing.push("报关金额(USD)");
      showToast(`请先填写${missing.join("和")}后再提交DXM`, "error");
      return;
    }
    // 先校验补录表单(不落库); 店小秘流程成功后才保存订单
    const formPayload = collectOrderSupplement();
    if (!formPayload) return;
    const city = String((document.getElementById("supCity") || {}).value || "").trim();
    if (!city) { showToast("城市为空，无法提交店小秘", "error"); return; }
    const modal = document.getElementById("dxmSubmitModal");
    if (!modal) return;
    DXM_READY_CTX = {
      oid, city,
      product_weight_g: formPayload.product_weight_g,
      customs_amount_usd: formPayload.customs_amount_usd,
    };
    const dxmBtn = document.getElementById("suppDxmBtn");
    if (dxmBtn) dxmBtn.disabled = true;
    const sub = document.getElementById("dxmSubmitSub");
    const resEl = document.getElementById("dxmSubmitResult");
    const orderSn = String((document.getElementById("orderSuppSub") || {}).innerText || "").trim();
    const states = {};
    DXM_SUBMIT_STEPS.forEach(s => { states[s.idx] = { status: "pending", message: "" }; });
    if (sub) sub.innerText = `${orderSn || ("#" + oid)} · 读取执行记录…`;
    if (resEl) resEl.innerHTML = "";
    dxmSubmitRender(states);
    const bar = document.getElementById("dxmSubmitBar");
    if (bar) bar.style.width = "0%";
    dxmSetActionButtons("running", 0);
    modal.style.display = "flex";

    let log = null;
    try {
      const r = await fetch(`/api/fulfillment/orders/${oid}/dxm-submit-log`, { cache: "no-store", credentials: "include" });
      if (r.status === 401) { window.location.href = "/login"; return; }
      if (r.ok) {
        const b = await r.json().catch(() => null);
        if (b && b.code === 0) log = b.data || null;
      }
    } catch (e) { /* 无记录按首次处理 */ }
    if (!DXM_READY_CTX || DXM_READY_CTX.oid !== oid) return;

    const normSteps = dxmNormalizeLogSteps(log && log.steps);
    const nextStep = dxmFirstPendingStep(normSteps);
    const allDone = nextStep === 0;
    DXM_NEXT_STEP = nextStep;
    for (let i = 1; i <= 8; i++) states[i] = normSteps[i];
    dxmSubmitRender(states);

    let hint = "暂无执行记录，点击「从头开始」执行完整流程（7 步店小秘 + 保存订单 + 写入在线文档）";
    if (log && allDone) {
      hint = "全部 9 步已完成（含保存订单与写入在线文档）；如需重新执行可点击「从头开始」";
    } else if (log && nextStep > 1) {
      if (nextStep === 8) hint = "店小秘 7 步（含订单检核）已全部成功，可点击「从第 8 步开始（保存订单+写入在线文档）」或从头开始";
      else if (log.status === "failed" || (normSteps[nextStep] && normSteps[nextStep].status === "error"))
        hint = `上次执行到第 ${nextStep} 步失败：${(normSteps[nextStep] && normSteps[nextStep].message) || log.error_message || ""}；可从第 ${nextStep} 步开始，或从头开始`;
      else hint = `上次已完成到第 ${nextStep - 1} 步，可从第 ${nextStep} 步开始，或从头开始`;
    } else if (log && nextStep === 1 && normSteps[1] && normSteps[1].status === "error") {
      hint = `上次执行到第 1 步失败：${normSteps[1].message || log.error_message || ""}；可从第 1 步开始，或从头开始`;
    }
    if (resEl) resEl.innerHTML = `<div style="font-size:0.76rem; color:#64748b; line-height:1.5; word-break:break-word;">${esc(hint)}</div>`;
    if (sub) sub.innerText = `${orderSn || ("#" + oid)} · 店小秘流程（7 步，含订单检核）→ 保存订单 → 写入在线文档`;
    dxmSetActionButtons("ready", allDone ? 0 : (nextStep > 1 ? nextStep : 0));
  }

  /* 开始执行流水线: startStep=1 从头开始; >1 从指定步骤开始(跳过之前已成功步骤) */
  async function startDxmSubmit(startStep) {
    if (DXM_SUBMIT_RUNNING) return;
    const ctx = DXM_READY_CTX;
    if (!ctx || !ctx.oid) return;
    const oid = Number(startStep) || 1;
    const sStep = oid;
    const modal = document.getElementById("dxmSubmitModal");
    if (!modal) return;
    const sub = document.getElementById("dxmSubmitSub");
    const resEl = document.getElementById("dxmSubmitResult");
    const orderSn = String((document.getElementById("orderSuppSub") || {}).innerText || "").trim();
    const states = {};
    let failedStep = 0;
    DXM_SUBMIT_STEPS.forEach(s => { states[s.idx] = { status: "pending", message: "" }; });
    DXM_SUBMIT_RUNNING = true;
    if (resEl) resEl.innerHTML = "";
    if (sub) sub.innerText = `${orderSn || ("#" + ctx.oid)} · ${sStep > 1 ? ("从第 " + sStep + " 步开始执行") : "从头开始执行"}…`;
    dxmSubmitRender(states);
    const bar = document.getElementById("dxmSubmitBar");
    if (bar) bar.style.width = "0%";
    modal.style.display = "flex";
    dxmSetActionButtons("running", 0);
    const setStep = (idx, st, msg) => {
      if (!states[idx]) return;
      states[idx] = { status: st, message: msg || "" };
      if (st === "error") failedStep = idx;
      dxmSubmitRender(states);
    };
    const finish = (ok, text) => {
      if (resEl) resEl.innerHTML = `<div style="padding:8px 10px; border-radius:8px; background:${ok ? "#f0fdf4" : "#fef2f2"}; color:${ok ? "#15803d" : "#b91c1c"}; font-weight:700; word-break:break-word;">${esc(text)}</div>`;
      if (ok) {
        dxmSetActionButtons("finished", 0);
      } else {
        const n = failedStep || DXM_NEXT_STEP || sStep || 1;
        failedStep = n;
        DXM_NEXT_STEP = n;
        dxmSetActionButtons("failed", n);
      }
    };
    try {
      const resp = await fetch(`/api/fulfillment/orders/${ctx.oid}/dxm-submit`, {
        method: "POST", headers: { "Content-Type": "application/json" }, credentials: "include",
        body: JSON.stringify({
          city: ctx.city,
          product_weight_g: ctx.product_weight_g,
          customs_amount_usd: ctx.customs_amount_usd,
          start_step: sStep,
        }),
      });
      if (resp.status === 401) { window.location.href = "/login"; throw new Error("未登录"); }
      if (!resp.ok) {
        const b = await resp.json().catch(() => ({}));
        throw new Error(b.detail || b.msg || ("接口错误 HTTP " + resp.status));
      }
      const reader = resp.body.getReader();
      const dec = new TextDecoder("utf-8");
      let buf = "", doneEvt = null;
      const consume = (line) => {
        const s = String(line || "").trim();
        if (!s) return;
        let evt;
        try { evt = JSON.parse(s); } catch (e) { return; }
        if (evt.type === "init") {
          const prev = evt.steps || {};
          for (let i = 1; i <= 7; i++) {
            const p = prev[String(i)];
            if (p && p.status) states[i] = { status: p.status === "running" ? "pending" : p.status, message: p.message || "" };
          }
          dxmSubmitRender(states);
          if (sub) {
            sub.innerText = evt.resumed && evt.start_step > 1
              ? (evt.start_step >= 8
                  ? `${orderSn || ("#" + ctx.oid)} · 店小秘步骤已全部完成，继续保存订单…`
                  : `${orderSn || ("#" + ctx.oid)} · 检测到执行记录，从第 ${evt.start_step} 步开始执行…`)
              : `${orderSn || ("#" + ctx.oid)} · 从头开始执行…`;
          }
        } else if (evt.type === "step") {
          setStep(Number(evt.index), evt.status, evt.message);
        } else if (evt.type === "done") {
          doneEvt = evt;
          if (!evt.ok && evt.failed_step) failedStep = Number(evt.failed_step) || failedStep;
        }
      };
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let pos;
        while ((pos = buf.indexOf("\n")) >= 0) {
          consume(buf.slice(0, pos));
          buf = buf.slice(pos + 1);
        }
      }
      consume(buf);
      if (!doneEvt) throw new Error("提交连接中断，请先查看店小秘订单状态后重试");
      if (!doneEvt.ok) throw new Error(doneEvt.error || "提交店小秘失败");

      // 店小秘 7 步(含订单检核)全部成功后, 第 8 步保存订单补录信息 (+ 暂存素材)
      setStep(8, "running", "订单检核已完成，正在保存订单…");
      const saveBtn = document.getElementById("suppSaveBtn");
      if (saveBtn) saveBtn.disabled = false;
      const saved = await saveOrderSupplementUnified({ syncDoc: false });
      if (saved) {
        setStep(8, "success", "订单补录信息已保存");
        await recordDxmSaveStep(ctx.oid, "success", "订单补录信息已保存", 8);
        // 第 9 步: 写入在线文档「发货数据」
        setStep(9, "running", "正在写入在线文档「发货数据」…");
        let docMsg = "";
        let docOk = false;
        try {
          const dresp = await fetch(`/api/fulfillment/orders/${ctx.oid}/ship-doc-sync`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            credentials: "include", body: "{}",
          });
          const db = await dresp.json().catch(() => ({}));
          if (!dresp.ok || db.code !== 0) throw new Error(db.detail || db.msg || "写入在线文档失败");
          docMsg = db.msg || "已写入在线文档";
          docOk = true;
        } catch (e) {
          if (e.message === "未登录") throw e;
          docMsg = e.message || "写入在线文档失败";
        }
        if (docOk) {
          setStep(9, "success", docMsg);
          await recordDxmSaveStep(ctx.oid, "success", docMsg, 9);
          finish(true, "提交店小秘成功，订单已保存并写入在线文档");
        } else {
          setStep(9, "error", docMsg || "写入在线文档失败");
          await recordDxmSaveStep(ctx.oid, "error", docMsg || "写入在线文档失败", 9);
          finish(false, "店小秘流程与订单保存已完成，但写入在线文档失败：" + (docMsg || ""));
        }
      } else {
        setStep(8, "error", "订单保存失败，请查看提示后在补录弹窗中重试保存");
        await recordDxmSaveStep(ctx.oid, "error", "订单保存失败，请查看提示后在补录弹窗中重试保存", 8);
        finish(false, "店小秘流程已完成，但保存订单失败");
      }
    } catch (e) {
      const runningStep = Object.keys(states).map(Number)
        .find(i => states[i] && states[i].status === "running");
      if (!failedStep) {
        const idx = runningStep || sStep || 1;
        failedStep = idx;
        setStep(idx, "error", e.message || "执行失败");
      } else if (runningStep && states[runningStep].status !== "error") {
        setStep(runningStep, "error", e.message || "执行失败");
      }
      finish(false, e.message || "提交失败，请查看店小秘订单状态后重试");
    } finally {
      DXM_SUBMIT_RUNNING = false;
    }
  }

  function resumeDxmSubmit() {
    if (DXM_SUBMIT_RUNNING) return;
    const n = Number(DXM_NEXT_STEP) || 0;
    if (!n) return;
    startDxmSubmit(n);
  }

  function startDxmFromHead() {
    if (DXM_SUBMIT_RUNNING) return;
    startDxmSubmit(1);
  }
  window.saveAndSubmitDxm = saveAndSubmitDxm;
  window.resumeDxmSubmit = resumeDxmSubmit;
  window.startDxmFromHead = startDxmFromHead;
  window.closeDxmSubmitModal = closeDxmSubmitModal;

  /* 删除已上传素材: 发票走发票接口, 其它走文档接口; 采购单空则由后端连带删除 */
  async function deleteUploadedDoc(docId, ownerType, ownerId) {
    if (!docId) return;
    if (!window.confirm("确认删除这个已上传的素材？删除后不可恢复")) return;
    try {
      if (ownerType === "invoice") {
        await fmApi(`/api/fulfillment/invoices/${Number(ownerId) || 0}`, { method: "DELETE" });
      } else {
        await fmApi(`/api/fulfillment/documents/${Number(docId)}`, { method: "DELETE" });
      }
      showToast("素材已删除", "success");
      await renderFmSupplementMaterials(SUP.key);
      await loadOrders();
    } catch (e) {
      if (e.message !== "未登录") showToast("删除失败：" + e.message, "error");
    }
  }

  /* ───────── 暂存素材预览 ───────── */

  /* 把 PDF 第一页渲染成高清图片 (用于弹框内放大, 不新开页签) */
  async function renderPdfImage(item, targetWidth = 900) {
    const lib = await loadPdfJs();
    const buf = await item.file.arrayBuffer();
    const doc = await lib.getDocument({ data: new Uint8Array(buf) }).promise;
    const page = await doc.getPage(1);
    const base = page.getViewport({ scale: 1 });
    const vp = page.getViewport({ scale: Math.max(0.3, targetWidth / Math.max(base.width, 1)) });
    const canvas = document.createElement("canvas");
    canvas.width = Math.ceil(vp.width);
    canvas.height = Math.ceil(vp.height);
    await page.render({ canvasContext: canvas.getContext("2d"), viewport: vp }).promise;
    const dataUrl = canvas.toDataURL("image/jpeg", 0.9);
    try { doc.destroy(); } catch (e) { /* 忽略 */ }
    return dataUrl;
  }

  async function openSupPreview(id) {
    const item = SUP.files.find(f => f.id === Number(id));
    if (!item) return;
    const modal = document.getElementById("fmSupPreviewModal");
    const img = document.getElementById("fmSupPreviewImg");
    const cap = document.getElementById("fmSupPreviewCap");
    if (!modal || !img) return;
    if (cap) cap.textContent = `${secMeta(item.section).label} · ${item.file.name}`;

    if (isImgFile(item)) {
      img.src = supFileUrl(item);
      img.style.display = "block";
      modal.style.display = "flex";
      return;
    }
    if (!isPdfFile(item)) {
      // 非图片非 PDF: 仍交回原文件 (浏览器自行处理)
      const url = supFileUrl(item);
      if (url) window.open(url, "_blank", "noopener");
      return;
    }

    // PDF: 弹框内展示首帧, 先给缩略图占位再换成高清
    img.style.display = item.pdfThumb ? "block" : "none";
    if (item.pdfThumb) img.src = item.pdfThumb;
    modal.style.display = "flex";
    if (item.pdfBig) {
      img.src = item.pdfBig;
      img.style.display = "block";
      return;
    }
    try {
      if (cap) cap.textContent = `${secMeta(item.section).label} · ${item.file.name}（渲染中…）`;
      item.pdfBig = await renderPdfImage(item);
      img.src = item.pdfBig;
      img.style.display = "block";
      if (cap) cap.textContent = `${secMeta(item.section).label} · ${item.file.name}`;
    } catch (e) {
      if (cap) cap.textContent = `${secMeta(item.section).label} · ${item.file.name}（预览失败）`;
    }
  }

  function closeSupPreview() {
    const modal = document.getElementById("fmSupPreviewModal");
    if (modal) modal.style.display = "none";
    const img = document.getElementById("fmSupPreviewImg");
    if (img) img.removeAttribute("src");
  }

  /* ───────── 列表图标 → 素材查看 (只读) ───────── */

  let FM_VIEW = { fmId: 0, miaoshouId: 0, orderSn: "" };

  async function openFmMaterials(fmId, miaoshouId, orderSn) {
    const modal = document.getElementById("fmMatModal");
    if (!modal) return;
    FM_VIEW = { fmId: Number(fmId || 0), miaoshouId: Number(miaoshouId || 0), orderSn: orderSn || "" };
    document.getElementById("fmMatSub").textContent = orderSn || "—";
    document.getElementById("fmMatBody").innerHTML =
      `<div style="text-align:center; padding:30px; color:#94a3b8;">⏳ 加载中...</div>`;
    modal.style.display = "flex";

    if (!FM_VIEW.fmId) {
      // 未进入履约体系时尝试按妙手订单号反查
      try {
        const sum = await orderApi("/api/fulfillment/materials-summary?order_ids=" +
          encodeURIComponent(String(FM_VIEW.miaoshouId)) +
          "&order_sns=" + encodeURIComponent(FM_VIEW.orderSn));
        const info = (sum.data || {})[String(FM_VIEW.miaoshouId)] ||
          (sum.data || {})["sn:" + FM_VIEW.orderSn] || null;
        FM_VIEW.fmId = info ? Number(info.fm_order_id || 0) : 0;
      } catch (e) { /* ignore */ }
    }
    if (!FM_VIEW.fmId) {
      document.getElementById("fmMatBody").innerHTML =
        `<div style="text-align:center; padding:30px; color:#94a3b8;">
          该订单尚未进入履约体系，暂无素材<br>
          <span style="font-size:0.74rem;">同步履约数据后可在此查看</span>
        </div>`;
      return;
    }
    try {
      const ws = await orderApi("/api/fulfillment/orders/" + FM_VIEW.fmId);
      renderFmMaterialList(ws.data || {});
    } catch (e) {
      document.getElementById("fmMatBody").innerHTML =
        `<div style="text-align:center; padding:30px; color:#dc2626;">❌ ${esc(e.message)}</div>`;
    }
  }

  function docRow(d) {
    const url = d.relative_url || d.url || "";
    const name = d.file_name || d.name || "文件";
    return `<div style="display:flex; gap:6px; align-items:center; font-size:0.74rem;
      padding:3px 0; border-bottom:1px dashed #f1f5f9;">
      <span>📎</span>
      ${url ? `<a href="${esc(url)}" target="_blank" rel="noopener"
        style="color:#1d4ed8; text-decoration:none; flex:1; min-width:0; overflow:hidden;
        text-overflow:ellipsis; white-space:nowrap;">${esc(name)}</a>`
        : `<span style="flex:1;">${esc(name)}</span>`}
      <span style="color:#94a3b8;">${sizeText(d.size_bytes)}</span>
    </div>`;
  }

  function renderFmMaterialList(data) {
    const groups = {};
    const push = (key, docs) => {
      (docs || []).forEach(d => {
        (groups[key] || (groups[key] = [])).push(d);
      });
    };
    (data.packages || []).forEach(p => {
      push("delivery_note", (p.documents || []).filter(d => d.category === "delivery_note"));
      push("receipt", (p.documents || []).filter(d => d.category === "receipt"));
    });
    (data.purchase_orders || []).forEach(po => {
      push("purchase_order_shot", (po.documents || []).filter(d => d.category === "purchase_order_shot"));
      push("transfer_voucher", (po.documents || []).filter(d => d.category === "transfer_voucher"));
    });
    (data.invoices || []).forEach(inv => {
      const key = (inv.invoice_kind || "") === "物流发票" ? "invoice_forwarder" : "invoice_purchase";
      push(key, inv.documents || []);
    });
    (data.tax_certs || []).forEach(tc => push("tax_cert", tc.documents || []));

    const html = SECTIONS.map(s => {
      const list = groups[s.key] || [];
      if (!list.length) return "";
      return `<div style="margin-bottom:10px;">
        <div style="font-size:0.76rem; font-weight:700; color:#334155; margin-bottom:2px;">
          ${s.icon} ${esc(s.label)} <span style="color:#94a3b8; font-weight:400;">(${list.length})</span>
        </div>
        ${list.map(docRow).join("")}
      </div>`;
    }).join("");

    document.getElementById("fmMatBody").innerHTML = html ||
      `<div style="text-align:center; padding:30px; color:#94a3b8;">
        暂无履约素材，可在「补录 → 素材上传」中一次性提交</div>`;
  }

  function closeFmMaterials() {
    const modal = document.getElementById("fmMatModal");
    if (modal) modal.style.display = "none";
  }

  function openFmSupplementForCurrent() {
    closeFmMaterials();
    if (FM_VIEW.miaoshouId) openOrderSupplement(FM_VIEW.miaoshouId);
  }

  /* ───────── 详情 / 轨迹: 数据全部来自履约模块 ───────── */

  function kv(label, value) {
    return `<div style="padding:5px 0; border-bottom:1px dashed #e2e8f0; display:flex; gap:12px;">
      <span style="color:#64748b; font-size:0.78rem; min-width:82px; flex-shrink:0;">${label}</span>
      <span style="font-size:0.8rem; color:#0f172a; flex:1; text-align:right; word-break:break-all;">${value || "—"}</span>
    </div>`;
  }

  /* 商品件数: items 的 quantity 之和 (实际件数); 多件时醒目展示 */
  function itemQtyHtml(o, items) {
    const list = items || [];
    const sum = list.reduce((s, it) => s + (Number(it.quantity) || 0), 0);
    const qty = sum > 0 ? sum : (Number((o || {}).items_count) || list.length);
    if (!qty) return "—";
    if (qty > 1) {
      return `<span style="display:inline-block; padding:1px 9px; border-radius:9999px;
        background:#fee2e2; color:#b91c1c; font-weight:700; font-size:0.82rem;">${qty} 件</span>`;
    }
    return `${qty} 件`;
  }

  async function openFmDetailModal(id) {
    const modal = document.getElementById("orderDetailModal");
    const bodyEl = document.getElementById("orderDetailBody");
    if (!modal || !bodyEl) return;
    document.getElementById("orderDetailTitle").innerText = "订单详情";
    document.getElementById("orderDetailSub").innerText = "加载中...";
    bodyEl.innerHTML = `<div style="text-align:center; padding:36px; color:#94a3b8;">⏳ 正在加载...</div>`;
    modal.style.display = "flex";
    try {
      const res = await orderApi("/api/fulfillment/orders/" + id);
      const d = res.data || {};
      const o = d.order || {};
      const ps = d.summary || {};
      const items = o.items || [];
      const pkgs = d.packages || [];
      const first = pkgs[0] || {};
      document.getElementById("orderDetailTitle").innerText = o.order_sn || "订单详情";
      document.getElementById("orderDetailSub").innerHTML =
        `${esc(o.shop_name || "—")} · ${esc(o.order_status_text || o.order_status || "—")}
         · 包裹 ${ps.package_count || 0} / 采购单 ${ps.purchase_order_count || 0}
         / 发票 ${ps.invoice_count || 0} / 清关报税 ${ps.tax_cert_count || 0}`;

      const itemCards = items.map(it => {
        const qty = Number(it.quantity) || 0;
        const lineTotal = Number(it.originalPrice) || 0;
        return `
        <div style="display:flex; gap:10px; padding:8px 10px; border:1px solid #e2e8f0;
          border-radius:8px; margin-bottom:6px; background:#fff;">
          <img src="${esc(it.picUrl || it.originalPicUrl || "")}" alt=""
            style="width:56px; height:56px; object-fit:cover; border-radius:6px; background:#f1f5f9; flex-shrink:0;"
            onerror="this.style.visibility='hidden'">
          <div style="flex:1; min-width:0;">
            <div style="font-size:0.8rem; color:#0f172a; line-height:1.45;">${esc(o.product_label || it.title || it.name || "—")}</div>
            ${o.product_label && (it.title || it.name) && o.product_label !== (it.title || it.name)
        ? `<div style="font-size:0.7rem; color:#94a3b8; margin-top:2px; line-height:1.4;">${esc(it.title || it.name)}</div>` : ""}
            <div style="font-size:0.72rem; color:#94a3b8; margin-top:4px;">
              SKU: ${esc(it.platformOuterSkuId || it.platformItemId || it.sku || "—")}
            </div>
          </div>
          <div style="text-align:right; flex-shrink:0; min-width:64px;">
            <div style="font-size:0.7rem; color:#64748b;">× ${esc(qty)} 件</div>
            <div style="font-size:0.78rem; font-weight:700; color:#0f172a; margin-top:2px;">共 ${esc(fmtMoney(lineTotal, o.currency))}</div>
          </div>
        </div>`;
      }).join("");

      bodyEl.innerHTML = `
        <div style="display:grid; grid-template-columns:1fr 1fr; gap:0 24px;">
          <div>
            <div style="font-weight:700; font-size:0.85rem; color:#334155; margin-bottom:6px;">📋 订单信息</div>
            ${kv("平台订单号", esc(o.order_sn))}
            ${kv("妙手包裹号", esc(o.app_package_no || first.app_package_no || ""))}
            ${kv("妙手包裹ID", esc(first.source_package_id || ""))}
            ${kv("店铺", esc(o.shop_name))}
            ${kv("下单时间", esc(o.gmt_order))}
            ${kv("支付时间", esc(o.gmt_pay))}
            ${kv("平台状态", esc(o.order_status_text || o.order_status))}
            ${kv("最迟送达", o.latest_delivery_at
        ? `<span style="color:#ea580c; font-weight:700;">${esc(o.latest_delivery_at)}</span> ${typeof deliveryTagHtml === "function" ? deliveryTagHtml(o) : ""}` : "")}
            ${kv("目的国家", esc(o.dest_country_name || o.dest_country))}
            ${kv("商品件数", itemQtyHtml(o, items))}
          </div>
          <div>
            <div style="font-weight:700; font-size:0.85rem; color:#334155; margin-bottom:6px;">💰 金额 / 物流 / 补录</div>
            ${kv("订单金额", esc(fmtMoney(o.order_amount, o.currency)))}
            ${kv("支付金额", esc(fmtMoney(o.pay_amount, o.currency)))}
            ${Number(o.online_price) > 0
        ? kv("单品定价", `<span style="color:#ea580c; font-weight:700;">${
          esc(fmtMoney(o.online_price, o.currency))}</span>`) : ""}
            ${kv("运单号", esc(first.tracking_no))}
            ${kv("物流公司", esc(first.tracking_company))}
            ${kv("包裹状态", esc(first.package_status_text || first.package_status))}
            ${kv("采购日期", esc(o.purchase_date))}
            ${kv("国内包裹数", esc(o.domestic_package_count || ""))}
            ${kv("国内单号", o.domestic_tracking_no
        ? (typeof cnTrackingCell === "function"
          ? cnTrackingCell(o.domestic_tracking_no) : esc(o.domestic_tracking_no))
        : "")}
            ${kv("采购链接", purchaseLinkCell(o.purchase_link, esc))}
          </div>
        </div>
        <div id="fmReceiverPanel" style="margin-top:16px;"></div>
        <div style="margin-top:16px;">
          <div style="font-weight:700; font-size:0.85rem; color:#334155; margin-bottom:8px;">📦 商品明细（${items.length}）</div>
          ${itemCards || `<div style="color:#94a3b8; font-size:0.8rem;">无商品明细</div>`}
        </div>
        <div id="fmMailPanel" style="margin-top:16px;"></div>
        <div id="fmBillPanel" style="margin-top:16px;"></div>`;
      loadFmReceiverPanel(o.id);
      loadOrderMailPanel(o.order_sn);
      loadOrderBillPanel(first.tracking_no);
    } catch (e) {
      document.getElementById("orderDetailSub").innerText = "加载失败";
      bodyEl.innerHTML = `<div style="text-align:center; padding:36px; color:#dc2626;">❌ ${esc(e.message)}</div>`;
    }
  }

  /* 关闭补录弹窗时释放暂存的预览 blob, 避免内存泄漏 */
  const baseCloseOrderSupplement = window.closeOrderSupplement;
  window.closeOrderSupplement = function () {
    clearSupFiles();
    // 下次打开重新指向最新的采购单 / 包裹
    SUP.poId = 0;
    SUP.pkgId = 0;
    if (typeof baseCloseOrderSupplement === "function") baseCloseOrderSupplement();
  };

  /* 暴露给 orders.js / 模板 */
  window.renderFmSupplementMaterials = renderFmSupplementMaterials;
  window.saveOrderSupplementUnified = saveOrderSupplementUnified;
  window.openSupPreview = openSupPreview;
  window.closeSupPreview = closeSupPreview;
  window.openFmMaterials = openFmMaterials;
  window.closeFmMaterials = closeFmMaterials;
  window.openFmSupplementForCurrent = openFmSupplementForCurrent;
  window.openFmDetailModal = openFmDetailModal;

  /* 订单详情联动: 按订单号加载「邮件订单」里解析出的邮件参数 */
  async function loadOrderMailPanel(orderSn) {
    const box = document.getElementById("fmMailPanel");
    if (!box) return;
    if (!orderSn) { box.innerHTML = ""; return; }
    box.innerHTML = `<div style="color:#94a3b8; font-size:0.78rem;">⏳ 正在关联邮件信息…</div>`;
    const money = v => (v === "" || v == null) ? "—" : "¥" + v;
    const cell = (label, val) => `<div>
      <div style="font-size:0.68rem; color:#94a3b8;">${label}</div>
      <div style="font-size:0.8rem; color:#0f172a; word-break:break-all;">${val || "—"}</div>
    </div>`;
    try {
      const res = await fetch(`/api/mail/by-order/${encodeURIComponent(orderSn)}`);
      const d = (await res.json()).data || {};
      const list = d.items || [];
      if (!list.length) { box.innerHTML = ""; return; }   // 没有关联邮件就不占位
      box.innerHTML = `
        <div style="font-weight:700; font-size:0.85rem; color:#334155; margin-bottom:8px;">
          📬 邮件信息（${list.length}）</div>
        ${list.map(m => `
          <div style="border:1px solid #e2e8f0; border-radius:8px; padding:10px; margin-bottom:8px; background:#fff;">
            <div style="display:flex; justify-content:space-between; gap:8px; font-size:0.72rem; color:#64748b;">
              <span>${esc(m.received_at || "")} · ${esc(m.sender_email || "")}</span>
              <span>${m.source === "local" ? "本地缓存" : "服务器 IMAP"}</span>
            </div>
            <div style="display:grid; grid-template-columns:repeat(4, 1fr); gap:8px 14px; margin-top:8px;">
              ${cell("商品状况", esc(m.item_condition))}
              ${cell("数量", esc(m.qty))}
              ${cell("价格", money(m.amount))}
              ${cell("税费", money(m.tax))}
              ${cell("积分", esc(m.points))}
              ${cell("佣金", money(m.amazon_fee))}
              ${cell("收益", m.net_profit ? `<b style="color:#16a34a;">${money(m.net_profit)}</b>` : "")}
              ${cell("SKU", esc(m.sku))}
            </div>
          </div>`).join("")}`;
    } catch (e) {
      box.innerHTML = "";
    }
  }


  /* 导入客户账单 Excel (初岛物流结算清单): 按「转单号码」关联订单运单号 */
  async function importCustomerBill(input) {
    const file = input && input.files && input.files[0];
    if (!file) return;
    const btn = document.getElementById("orderBillImportBtn");
    const old = btn ? btn.innerText : "";
    if (btn) { btn.disabled = true; btn.innerText = "⏳ 导入中..."; }
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await fetch("/api/customer-bills/import", { method: "POST", body: fd });
      const body = await res.json();
      if (body.code !== 0) { alert(body.msg || body.detail || "导入失败"); return; }
      const d = body.data || {};
      alert(`✅ 账单导入完成\n文件：${d.filename}\n客户：${d.customer_name || "—"}　结算：${d.settle_date || "—"}\n` +
        `共 ${d.rows} 行：新增 ${d.inserted} / 更新 ${d.updated}\n已关联订单：${d.linked_orders} 单`);
    } catch (e) {
      alert("导入失败: " + e.message);
    } finally {
      if (btn) { btn.disabled = false; btn.innerText = old || "📥 导入账单"; }
      if (input) input.value = "";
    }
  }

  window.importCustomerBill = importCustomerBill;   // 供模板内联 onchange 调用

  /* 订单详情联动: 按运单号加载客户账单信息 */
  async function loadOrderBillPanel(trackingNo) {
    const box = document.getElementById("fmBillPanel");
    if (!box) return;
    if (!trackingNo) { box.innerHTML = ""; return; }
    box.innerHTML = `<div style="color:#94a3b8; font-size:0.78rem;">⏳ 正在关联客户账单…</div>`;
    const cell = (label, val) => `<div>
      <div style="font-size:0.68rem; color:#94a3b8;">${label}</div>
      <div style="font-size:0.8rem; color:#0f172a; word-break:break-all;">${val || "—"}</div></div>`;
    try {
      const res = await fetch(`/api/customer-bills/by-tracking/${encodeURIComponent(trackingNo)}`);
      const d = (await res.json()).data || {};
      const list = d.items || [];
      if (!list.length) { box.innerHTML = ""; return; }
      box.innerHTML = `
        <div style="font-weight:700; font-size:0.85rem; color:#334155; margin-bottom:8px;">
          🧾 客户账单（${list.length}）</div>
        ${list.map(b => `
          <div style="border:1px solid #e2e8f0; border-radius:8px; padding:10px; margin-bottom:8px; background:#fff;">
            <div style="display:flex; justify-content:space-between; gap:8px; font-size:0.72rem; color:#64748b;">
              <span>${esc(b.customer_name || "")} · ${esc(b.settle_date || "")}</span>
              <span>转单号 ${esc(b.transfer_no || "")}</span>
            </div>
            <div style="display:grid; grid-template-columns:repeat(4, 1fr); gap:8px 14px; margin-top:8px;">
              ${cell("业务日期", esc(b.biz_date))}
              ${cell("客户单号", esc(b.customer_no))}
              ${cell("收件人", esc(b.receiver))}
              ${cell("中文品名", esc(b.product_name))}
              ${cell("件数", esc(b.pieces))}
              ${cell("件实重", esc(b.actual_weight))}
              ${cell("尺寸", esc(b.size || [b.length, b.width, b.height].filter(Boolean).join("*")))}
              ${cell("三边和", esc(b.girth))}
              ${cell("计费重", esc(b.billing_weight))}
              ${cell("运费", b.freight ? "¥" + esc(b.freight) : "")}
              ${cell("偏远/其他附加", b.remote_fee ? "¥" + esc(b.remote_fee) : "")}
              ${cell("总应收", b.total_receivable ? `<b style="color:#dc2626;">¥${esc(b.total_receivable)}</b>` : "")}
              ${cell("销售产品", esc(b.sale_product))}
              ${cell("备注", esc(b.remark))}
            </div>
            <div style="margin-top:6px; font-size:0.74rem; color:#475569;">
              <span style="color:#94a3b8;">收件地址：</span>${esc(b.address || "—")}</div>
          </div>`).join("")}`;
    } catch (e) {
      box.innerHTML = "";
    }
  }

  /* 订单详情联动: 从店小秘实时获取收货人信息 (商品明细上方独立区域) */
  function fmReceiverField(label, value, span) {
    const style = span ? "grid-column:1 / -1;" : "";
    return `<div style="min-width:0; ${style}">
      <div style="font-size:0.68rem; color:#94a3b8; margin-bottom:2px;">${label}</div>
      <div style="font-size:0.8rem; color:#0f172a; word-break:break-all; line-height:1.45;">${value || "—"}</div>
    </div>`;
  }

  async function loadFmReceiverPanel(orderId, force) {
    const box = document.getElementById("fmReceiverPanel");
    if (!box) return;
    const oid = Number(orderId) || 0;
    if (!oid) { box.innerHTML = ""; return; }
    const refreshBtn = `<button type="button" class="btn btn-outline btn-sm"
        style="padding:2px 10px; font-size:0.72rem;"
        onclick="loadFmReceiverPanel(${oid}, true)">🔄 获取收货人信息</button>`;
    const wrap = (head, body) => `<div style="border:1px solid #e2e8f0; border-radius:8px; padding:12px; background:#f8fafc;">
        <div style="display:flex; align-items:center; justify-content:space-between; gap:10px; margin-bottom:8px; flex-wrap:wrap;">
          <div style="font-weight:700; font-size:0.85rem; color:#334155;">👤 收货人信息</div>
          <div style="display:flex; align-items:center; gap:8px;">${head || ""}${refreshBtn}</div>
        </div>${body}</div>`;
    box.innerHTML = wrap("", `<div style="color:#94a3b8; font-size:0.78rem;">⏳ 正在从店小秘获取收货人信息…</div>`);
    try {
      const url = `/api/fulfillment/orders/${oid}/receiver${force ? "?refresh=1&_=" + Date.now() : ""}`;
      const resp = await fetch(url, { cache: "no-store" });
      if (resp.status === 401) { window.location.href = "/login"; throw new Error("未登录"); }
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok || body.code !== 0) throw new Error(body.msg || body.detail || "获取收货人信息失败");
      const d = body.data || {};
      const bothCountry = d.country_name && d.country;
      const countryText = [d.country_name, d.country].filter(Boolean).join("（") + (bothCountry ? "）" : "");
      const stamp = new Date().toLocaleTimeString("zh-CN", { hour12: false });
      const mainFields = [
        ["收件人", esc(d.contact_name)],
        ["电话", esc(d.phone)],
        ["手机", esc(d.mobile)],
        ["邮箱", esc(d.email)],
        ["国家/地区", esc(countryText)],
        ["州/省", esc(d.province)],
        ["城市", esc(d.city)],
        ["区/县", esc(d.district)],
        ["邮编", esc(d.zip)],
        ["门牌号", esc(d.apartment_number)],
        ["公司", esc(d.company_name)],
        ["税号", esc(d.tax_number)],
        ["买家姓名", esc(d.buyer_name)],
        ["买家账号", esc(d.buyer_account)],
        ["小秘包裹号", esc(d.package_no)],
      ].map(x => fmReceiverField(x[0], x[1])).join("");
      const addrBody = `<div style="display:grid; grid-template-columns:repeat(3, minmax(0,1fr)); gap:9px 16px;">${mainFields}</div>
        <div style="margin-top:10px; padding-top:8px; border-top:1px dashed #e2e8f0; display:grid; grid-template-columns:1fr 1fr; gap:9px 16px;">
          ${fmReceiverField("地址1", esc(d.address1), true)}
          ${fmReceiverField("地址2", esc(d.address2), true)}
        </div>
        ${d.address_full ? `<div style="margin-top:9px; font-size:0.76rem; color:#475569; line-height:1.5;">
          <span style="color:#94a3b8;">完整地址：</span>${esc(d.address_full)}</div>` : ""}
        ${d.is_address_exception ? `<div style="margin-top:6px; font-size:0.72rem; color:#b45309;">⚠️ 店小秘标记该订单地址异常</div>` : ""}`;
      box.innerHTML = wrap(`<span style="font-size:0.68rem; color:#94a3b8;">来源 店小秘 · ${stamp}</span>`, addrBody);
    } catch (e) {
      box.innerHTML = wrap("", `<div style="color:#b45309; font-size:0.78rem;">⚠️ ${esc(e.message || "获取失败")}，可点击右侧按钮重试</div>`);
    }
  }
  window.loadFmReceiverPanel = loadFmReceiverPanel;


  /* 导出核算: 选择月份 (默认本月), 按《已sold》口径导出 Excel */
  function openAccountingModal() {
    const inp = document.getElementById("accountingMonth");
    if (inp && !inp.value) {
      const d = new Date();
      inp.value = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    }
    const m = document.getElementById("accountingModal");
    if (m) m.style.display = "flex";
    const hint = document.getElementById("accountingHint");
    if (hint) hint.innerHTML = "";
    // 打开弹窗即展示并复制该月在线链接
    refreshAccountingLink(true);
  }

  /* 展示 + 复制该月子表在线链接 (doCopy=true 时一并写入剪贴板) */
  async function refreshAccountingLink(doCopy) {
    const box = document.getElementById("accountingLink");
    if (!box) return;
    const month = (document.getElementById("accountingMonth").value || "").trim()
      || new Date().toISOString().slice(0, 7);
    box.innerHTML = `<div style="font-size:0.72rem; color:#94a3b8;">获取在线链接…</div>`;
    let url = "";
    try {
      const r = await fetch(`/api/fulfillment/accounting/tencent-url?month=${encodeURIComponent(month)}`);
      const b = await r.json();
      url = (b && b.data && b.data.url) || "";
    } catch (e) {}
    if (!url) {
      box.innerHTML = `<div style="font-size:0.72rem; color:#94a3b8;">该月暂无在线链接</div>`;
      return;
    }
    const copied = doCopy ? (copyTextSync(url) || false) : false;
    box.innerHTML = `<div class="feishu-link-chip" title="点击复制链接"
        data-url="${url}" onclick="copyFeishuUrl(this.dataset.url)">${url}</div>
      <div style="font-size:0.7rem; color:#94a3b8; margin-top:5px;">
        ${copied ? "链接已复制" : "点击地址复制"}</div>`;
  }

  window.refreshAccountingLink = refreshAccountingLink;
  window.copyFeishuUrl = window.copyFeishuUrl || function () {};

  function closeAccountingModal() {
    const m = document.getElementById("accountingModal");
    if (m) m.style.display = "none";
  }

  function doExportAccounting() {
    const inp = document.getElementById("accountingMonth");
    const month = (inp && inp.value) || new Date().toISOString().slice(0, 7);
    closeAccountingModal();
    window.location.href = `/api/fulfillment/accounting/export?month=${encodeURIComponent(month)}`;
  }

  /* ───────── 核算统计 (按在线表格模板口径从本地库汇总) ───────── */
  function escHtml(v) {
    return String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function money(v) {
    return Number(v || 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function zeroWarnMoney(v) {
    const txt = money(v);
    if (Number(v || 0) === 0) {
      return `<span style="display:inline-block; min-width:46px; padding:1px 6px; border-radius:4px; background:#fef9c3; color:#b45309; font-weight:700;">${txt}</span>`;
    }
    return txt;
  }

  function currentMonthStr() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  }

  function recentMonths(count = 6) {
    const out = [];
    const d = new Date();
    d.setDate(1);
    for (let i = 0; i < count; i++) {
      out.push(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`);
      d.setMonth(d.getMonth() - 1);
    }
    return out;
  }

  function monthChipsHtml(selected, radioName, fnName) {
    const cur = currentMonthStr();
    return `<span style="font-size:0.76rem; color:#64748b; margin-right:2px;">查询月份</span>` +
      recentMonths(6).map(ym => `<label class="ac-month-chip${ym === selected ? " on" : ""}">
        <input type="radio" name="${radioName}" value="${ym}"${ym === selected ? " checked" : ""}
          onchange="${fnName}(this.value)">
        <span>${ym}</span>${ym === cur ? `<span class="tag">本月</span>` : ""}
      </label>`).join("");
  }

  function statsMonthChipsHtml(selected) {
    return monthChipsHtml(selected, "acStatsMonth", "loadAccountingStats");
  }

  async function openAccountingStats() {
    const modal = document.getElementById("accountingStatsModal");
    if (!modal) return;
    modal.style.display = "flex";
    await loadAccountingStats(currentMonthStr());
  }
  window.openAccountingStats = openAccountingStats;

  function closeAccountingStats() {
    const modal = document.getElementById("accountingStatsModal");
    if (modal) modal.style.display = "none";
  }
  window.closeAccountingStats = closeAccountingStats;

  let acStatsMonth = "";
  let acStatsAdFeeSaved = 0;

  async function loadAccountingStats(month) {
    acStatsMonth = month;
    const body = document.getElementById("accountingStatsBody");
    const sub = document.getElementById("accountingStatsSub");
    if (sub) sub.innerText = `${month} · 按在线表格模板汇总…`;
    body.innerHTML = `<div style="text-align:center; padding:40px; color:#94a3b8;">⏳ 正在汇总…</div>`;
    try {
      const r = await fetch(`/api/fulfillment/accounting/tencent-stats?month=${encodeURIComponent(month)}`);
      const b = await r.json();
      if (!r.ok || b.code !== 0) throw new Error(b.detail || b.msg || "统计失败");
      const d = b.data || {};
      const t = d.totals || {};
      acStatsAdFeeSaved = Number(d.ad_fee || 0);
      if (sub) sub.innerText = `${d.month} · 子表「${d.sheet_title || ""}」口径 · ${d.count} 单`;
      const cards = [
        ["订单数", `${d.count} 单`, "#0f172a"],
        ["订单金额", `¥${money(t.amount)}`, "#0f172a"],
        ["订单收益", `¥${money(t.income)}`, "#16a34a"],
        ["采购成本", `¥${zeroWarnMoney(t.cost)}`, "#334155"],
        ["运费", `¥${zeroWarnMoney(t.freight)}`, "#334155"],
        ["其他扣费", `¥${money(t.other)}`, "#334155"],
        ["广告费", `¥${money(t.ad)}`, "#334155"],
        ["利润", `¥${money(t.profit)}`, Number(t.profit) < 0 ? "#dc2626" : "#2563eb"],
      ].map(([k, v, c]) => `<div title="${k}：${String(v).replace(/<[^>]+>/g, "")}"
          style="border:1px solid var(--border); border-radius:7px; padding:4px 8px; background:#fff; min-width:0;">
          <div style="font-size:0.66rem; color:#94a3b8; line-height:1.3; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${k}</div>
          <div style="font-size:0.86rem; font-weight:800; color:${c}; line-height:1.3; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${v}</div>
        </div>`).join("");
      const rows = (d.rows || []).map(x => `<tr>
          <td style="padding:6px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap; text-align:center;">${escHtml(x.date)}</td>
          <td style="padding:6px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap; text-align:center;">${escHtml(x.order_sn)}</td>
          <td style="padding:4px 6px; border-bottom:1px solid #f1f5f9; text-align:center;">${
            x.pic ? `<img src="${escHtml(x.pic)}" loading="lazy" referrerpolicy="no-referrer"
              style="width:36px; height:36px; object-fit:cover; border-radius:4px; border:1px solid #e2e8f0;"
              onerror="this.style.visibility='hidden'">` : ""}</td>
          <td title="${escHtml(x.sku)}" style="padding:6px 8px; border-bottom:1px solid #f1f5f9; vertical-align:middle; text-align:center;">
            <div style="max-height:2.7em; overflow:hidden; white-space:normal; word-break:break-word;
              overflow-wrap:anywhere; line-height:1.35; text-align:center;">${escHtml(x.sku)}</div></td>
          <td style="padding:6px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.amount)}</td>
          <td style="padding:6px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.income)}</td>
          <td style="padding:6px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${zeroWarnMoney(x.cost)}</td>
          <td style="padding:6px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${zeroWarnMoney(x.freight)}</td>
          <td style="padding:6px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.other)}</td>
          <td style="padding:6px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.ad)}</td>
          <td style="padding:6px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;
             font-weight:700; color:${Number(x.profit) < 0 ? "#dc2626" : "#0f172a"};">${money(x.profit)}</td>
        </tr>`).join("");
      const th = (t) => `<th style="padding:7px 8px; white-space:nowrap; text-align:center;">${t}</th>`;
      const th2 = (t) => `<th rowspan="2" style="padding:7px 8px; white-space:nowrap; text-align:center; vertical-align:middle;">${t}</th>`;
      body.innerHTML = `
        <div class="ac-month-chips" style="margin-bottom:10px;">
          ${statsMonthChipsHtml(d.month)}
          <input type="month" value="${escHtml(d.month)}" id="acStatsMonthInput" class="form-input"
            title="选择其他月份"
            style="margin-left:auto; padding:3px 8px; font-size:0.76rem; width:126px; height:28px;"
            onchange="loadAccountingStats(this.value)">
        </div>
        <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(116px, 1fr)); gap:6px;">${cards}</div>
        <div style="margin-top:12px; overflow:auto; max-height:46vh; border:1px solid var(--border); border-radius:8px;">
          <table style="width:100%; min-width:1060px; border-collapse:collapse; font-size:0.76rem; color:#334155; table-layout:fixed;">
            <colgroup>
              <col style="width:96px;"><col style="width:150px;"><col style="width:56px;">
              <col style="width:210px;"><col style="width:96px;"><col style="width:96px;">
              <col style="width:92px;"><col style="width:92px;"><col style="width:92px;">
              <col style="width:88px;"><col style="width:96px;">
            </colgroup>
            <thead>
              <tr style="background:#deebf7; color:#1e3a5f; font-weight:700;">
                ${th2("下单日期")}${th2("订单号")}${th2("图片")}${th2("sku")}
                ${th("订单金额")}${th("订单收益")}${th("采购成本")}${th("运费")}
                ${th("其他扣费")}${th("广告费")}${th("利润")}
              </tr>
              <tr style="background:#deebf7; color:#1e3a5f; font-weight:800;">
                <td style="padding:6px 8px; text-align:center; white-space:nowrap;">${money(t.amount)}</td>
                <td style="padding:6px 8px; text-align:center; white-space:nowrap;">${money(t.income)}</td>
                <td style="padding:6px 8px; text-align:center; white-space:nowrap;">${zeroWarnMoney(t.cost)}</td>
                <td style="padding:6px 8px; text-align:center; white-space:nowrap;">${zeroWarnMoney(t.freight)}</td>
                <td style="padding:6px 8px; text-align:center; white-space:nowrap;">${money(t.other)}</td>
                <td style="padding:4px 6px; text-align:center; white-space:nowrap;">
                  <input type="number" id="acStatsAdFee" min="0" step="0.01" class="form-input"
                    value="${escHtml(String(Number(d.ad_fee || 0)))}"
                    title="本月广告费(CNY)，输入后按回车或失焦保存"
                    style="width:74px; height:24px; padding:1px 4px; box-sizing:border-box; font-size:0.74rem; text-align:center;"
                    onfocus="if(Number(this.value)===0){this.value='';}"
                    onblur="commitStatsAdFeeFromInput()"
                    onkeydown="if(event.key==='Enter'){event.preventDefault();this.blur();}">
                </td>
                <td style="padding:6px 8px; text-align:center; white-space:nowrap; color:${Number(t.profit) < 0 ? "#dc2626" : "#1e3a5f"};">${money(t.profit)}</td>
              </tr>
            </thead>
            <tbody>${rows || `<tr><td colspan="11" style="text-align:center; padding:24px; color:#94a3b8;">暂无数据</td></tr>`}</tbody>
          </table>
        </div>`;
    } catch (e) {
      if (sub) sub.innerText = "";
      body.innerHTML = `<div style="text-align:center; padding:40px; color:#dc2626;">❌ ${escHtml(e.message)}</div>`;
    }
  }
  window.loadAccountingStats = loadAccountingStats;

  async function commitStatsAdFeeFromInput() {
    const inp = document.getElementById("acStatsAdFee");
    if (!inp || inp.disabled) return;
    const month = acStatsMonth || currentMonthStr();
    let raw = String(inp.value ?? "").trim();
    if (raw === "") { raw = "0"; inp.value = "0"; }
    if (!/^\d{1,9}(\.\d{1,2})?$/.test(raw)) {
      showToast("请输入正确的广告费金额（非负，最多两位小数）", "error");
      inp.value = String(acStatsAdFeeSaved);
      return;
    }
    const amount = Number(raw);
    if (!isFinite(amount) || amount < 0) {
      showToast("广告费不能为负数", "error");
      inp.value = String(acStatsAdFeeSaved);
      return;
    }
    if (Math.abs(amount - acStatsAdFeeSaved) < 0.0001) {
      inp.value = String(acStatsAdFeeSaved);
      return;
    }
    inp.disabled = true;
    try {
      const r = await fetch("/api/fulfillment/accounting/ad-fee", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ month, amount }),
      });
      const b = await r.json().catch(() => ({}));
      if (!r.ok || b.code !== 0) throw new Error(b.detail || b.msg || "保存失败");
      acStatsAdFeeSaved = amount;
      showToast(b.msg || "广告费已保存");
      await loadAccountingStats(month);
    } catch (e) {
      inp.disabled = false;
      inp.value = String(acStatsAdFeeSaved);
      showToast("广告费保存失败: " + (e.message || "未知错误"), "error");
    }
  }
  window.commitStatsAdFeeFromInput = commitStatsAdFeeFromInput;

  /* 核算统计页内导出当前选中月份 */
  function exportAccountingStatsExcel() {
    const month = acStatsMonth || currentMonthStr();
    showToast(`正在导出 ${month} 核算统计…`, "info");
    window.location.href = `/api/fulfillment/accounting/export?month=${encodeURIComponent(month)}`;
  }
  window.exportAccountingStatsExcel = exportAccountingStatsExcel;

  async function exportAccountingStatsFeishu() {
    const btn = document.getElementById("acStatsFeishuBtn");
    const month = acStatsMonth || currentMonthStr();
    if (btn) { btn.disabled = true; btn.innerText = "⏳ 导出中..."; }
    let newTab = null;
    try { newTab = window.open("about:blank", "_blank"); } catch (e) {}
    try {
      let preUrl = "";
      try {
        const u = await fetch(`/api/fulfillment/accounting/tencent-url?month=${encodeURIComponent(month)}`);
        const ub = await u.json();
        preUrl = (ub && ub.data && ub.data.url) || "";
      } catch (e) {}
      if (preUrl && newTab && !newTab.closed) {
        try { newTab.location.href = preUrl; } catch (e) {}
      }
      const res = await fetch("/api/fulfillment/accounting/tencent-export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ month }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok || body.code !== 0) throw new Error(body.detail || body.msg || "导出失败");
      const d = body.data || {};
      showToast(body.msg || `已将 ${month} 导出到腾讯文档`, "success");
      if (d.url && (!newTab || newTab.closed)) {
        try { window.open(d.url, "_blank"); } catch (e) {}
      }
    } catch (e) {
      if (newTab && !newTab.closed) { try { newTab.close(); } catch (err) {} }
      if (e.message !== "未登录") showToast("导出到腾讯文档失败: " + e.message, "error");
    } finally {
      if (btn) { btn.disabled = false; btn.innerText = "☁️ 导出到腾讯文档"; }
    }
  }
  window.exportAccountingStatsFeishu = exportAccountingStatsFeishu;

  /* ───────── 核算明细 (按月份展示当月送达订单) ───────── */
  /* 导出列: 可勾选; 未勾选的列导出后隐藏该列 (数据仍保留在 Excel 中) */
  const AC_DETAIL_EXPORT_COLUMNS = [
    { key: "seq", label: "序号" },
    { key: "order_sn", label: "amazon订单号" },
    { key: "pic", label: "商品图" },
    { key: "label", label: "商品标识" },
    { key: "sku", label: "SKU" },
    { key: "order_amount", label: "订单金额(JPY)" },
    { key: "gmt_order", label: "下单时间" },
    { key: "order_status", label: "订单状态" },
    { key: "tracking_no", label: "运单号" },
    { key: "track_status", label: "运单状态" },
    { key: "track_desc", label: "最新轨迹" },
    { key: "track_time", label: "配达时间" },
    { key: "tax", label: "税费(JPY)" },
    { key: "commission", label: "佣金(JPY)" },
    { key: "points", label: "积分(JPY)" },
    { key: "income_jpy", label: "订单收益(JPY)" },
    { key: "income", label: "订单收益(CNY)" },
    { key: "purchase_price", label: "采购价(CNY)" },
    { key: "bill_freight", label: "运费(CNY)" },
    { key: "other_fee", label: "其他扣费(CNY)" },
    { key: "invoice", label: "发票附件" },
    { key: "remark", label: "备注" },
  ];
  const AC_DETAIL_DEFAULT_HIDDEN = ["sku", "order_status", "tracking_no", "track_status",
    "tax", "commission", "points", "income"];
  let acDetailSelectedCols = null;
  function acDetailDefaultSelected() {
    return new Set(AC_DETAIL_EXPORT_COLUMNS
      .map(c => c.key)
      .filter(k => !AC_DETAIL_DEFAULT_HIDDEN.includes(k)));
  }
  function ensureAcDetailCols() {
    if (!acDetailSelectedCols) acDetailSelectedCols = acDetailDefaultSelected();
    return acDetailSelectedCols;
  }
  function refreshAcDetailColCount() {
    const cnt = document.getElementById("acExportColCount");
    if (cnt) cnt.innerText = String(ensureAcDetailCols().size);
  }
  function toggleAcDetailCol(input) {
    const set = ensureAcDetailCols();
    const key = String((input && input.dataset.key) || "");
    if (!key) return;
    if (input.checked) set.add(key); else set.delete(key);
    refreshAcDetailColCount();
  }
  window.toggleAcDetailCol = toggleAcDetailCol;
  function toggleAcExportColsPanel() {
    const panel = document.getElementById("acExportColPanel");
    if (!panel) return;
    const shown = panel.style.display && panel.style.display !== "none";
    panel.style.display = shown ? "none" : "flex";
  }
  window.toggleAcExportColsPanel = toggleAcExportColsPanel;
  function acDetailSelectAllCols(checked) {
    const set = ensureAcDetailCols();
    set.clear();
    if (checked) AC_DETAIL_EXPORT_COLUMNS.forEach(c => set.add(c.key));
    document.querySelectorAll("#acExportColPanel input[data-key]").forEach(inp => {
      inp.checked = !!checked;
    });
    refreshAcDetailColCount();
  }
  window.acDetailSelectAllCols = acDetailSelectAllCols;
  function acDetailResetCols() {
    acDetailSelectedCols = acDetailDefaultSelected();
    document.querySelectorAll("#acExportColPanel input[data-key]").forEach(inp => {
      inp.checked = acDetailSelectedCols.has(inp.dataset.key);
    });
    refreshAcDetailColCount();
  }
  window.acDetailResetCols = acDetailResetCols;

  /* 核算明细弹框: 各列可拖动调整宽度, 双击手柄或复位按钮恢复默认 */
  const AC_DETAIL_COL_WIDTH_KEY = "ac_detail_col_widths_v4";
  const AC_DETAIL_TRACK_DESC_COL = 10;
  const AC_DETAIL_DEFAULT_WIDTHS = [
    42, 100, 48, 64, 68, 88, 88, 64, 56, 66, 0,
    88, 70, 70, 58, 102, 84, 84, 78, 94, 82, 0,
  ];
  let _acDetailMeasureCanvas = null;

  function acDetailTextWidth(text, font) {
    try {
      if (!_acDetailMeasureCanvas) _acDetailMeasureCanvas = document.createElement("canvas");
      const ctx = _acDetailMeasureCanvas.getContext("2d");
      ctx.font = font;
      return ctx.measureText(String(text || "")).width;
    } catch (e) {
      return String(text || "").length * 8;
    }
  }

  /* 默认列宽: 最新轨迹按内容自适应, 其余列固定, 剩余宽度全部给「备注」填满弹框 */
  function acDetailCalcDefaultWidths(table) {
    const widths = AC_DETAIL_DEFAULT_WIDTHS.slice();
    const ths = [...table.querySelectorAll("thead th")];
    const trs = [...table.querySelectorAll("tbody tr")].filter(tr => tr.children.length > 1);
    const headTh = ths[AC_DETAIL_TRACK_DESC_COL];
    if (headTh) {
      const headFont = getComputedStyle(headTh).font || "bold 11px sans-serif";
      let maxW = acDetailTextWidth((headTh.textContent || "").trim(), headFont);
      trs.forEach(tr => {
        const td = tr.children[AC_DETAIL_TRACK_DESC_COL];
        if (!td) return;
        const font = getComputedStyle(td).font || "11px sans-serif";
        maxW = Math.max(maxW, acDetailTextWidth(String(td.textContent || "").trim(), font));
      });
      widths[AC_DETAIL_TRACK_DESC_COL] = Math.max(56, Math.ceil(maxW) + 18);
    }
    const parent = table.parentElement;
    const containerW = parent ? Math.max(0, parent.clientWidth - 1) : 0;
    const otherSum = widths.slice(0, widths.length - 1).reduce((sum, w) => sum + w, 0);
    widths[widths.length - 1] = Math.max(120, containerW ? containerW - otherSum : 120);
    return widths;
  }

  function acDetailSaveColWidths(cols) {
    const widths = {};
    cols.forEach((c, idx) => { widths[idx] = Math.round(parseFloat(c.style.width) || 0); });
    try { localStorage.setItem(AC_DETAIL_COL_WIDTH_KEY, JSON.stringify(widths)); } catch (e) { /* 忽略 */ }
  }

  function initAcDetailResize() {
    const table = document.getElementById("acDetailTable");
    if (!table) return;
    const ths = [...table.querySelectorAll("thead th")];
    if (!ths.length) return;
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(AC_DETAIL_COL_WIDTH_KEY) || "{}") || {}; } catch (e) { saved = {}; }
    const defaultWidths = acDetailCalcDefaultWidths(table);

    const colgroup = document.createElement("colgroup");
    const cols = [];
    ths.forEach((th, i) => {
      const col = document.createElement("col");
      const w = Math.max(40, Number(saved[i]) || defaultWidths[i]
        || Math.round(th.getBoundingClientRect().width) || 80);
      col.style.width = `${w}px`;
      colgroup.appendChild(col);
      cols.push(col);
      th.style.width = "";
      th.style.minWidth = "";
      th.style.maxWidth = "";
      if (getComputedStyle(th).position === "static") th.style.position = "relative";
    });
    table.querySelectorAll("colgroup").forEach(g => g.remove());
    table.insertBefore(colgroup, table.firstChild);
    table.style.tableLayout = "fixed";
    table.style.minWidth = "0";
    const syncTableWidth = () => {
      const total = cols.reduce((sum, c) => sum + (parseFloat(c.style.width) || 0), 0);
      table.style.width = `${Math.round(total)}px`;
    };
    syncTableWidth();

    ths.forEach((th, i) => {
      const grip = document.createElement("span");
      grip.className = "col-grip";
      grip.title = "拖动调整列宽（双击复位）";
      th.appendChild(grip);

      let startX = 0;
      let startW = 0;
      const onMove = ev => {
        const w = Math.max(40, Math.round(startW + (ev.clientX - startX)));
        cols[i].style.width = `${w}px`;
        syncTableWidth();
      };
      const onUp = () => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        document.body.style.cursor = "";
        grip.classList.remove("dragging");
        acDetailSaveColWidths(cols);
      };
      grip.addEventListener("click", ev => ev.stopPropagation());
      grip.addEventListener("mousedown", ev => {
        ev.preventDefault();
        ev.stopPropagation();
        startX = ev.clientX;
        startW = parseFloat(cols[i].style.width) || defaultWidths[i] || 80;
        document.body.style.cursor = "col-resize";
        grip.classList.add("dragging");
        document.addEventListener("mousemove", onMove);
        document.addEventListener("mouseup", onUp);
      });
      grip.addEventListener("dblclick", ev => {
        ev.preventDefault();
        ev.stopPropagation();
        cols[i].style.width = `${defaultWidths[i] || 80}px`;
        syncTableWidth();
        acDetailSaveColWidths(cols);
      });
    });
  }
  window.initAcDetailResize = initAcDetailResize;

  function resetAcDetailColWidths() {
    try { localStorage.removeItem(AC_DETAIL_COL_WIDTH_KEY); } catch (e) { /* 忽略 */ }
    const table = document.getElementById("acDetailTable");
    if (!table) return;
    const defaultWidths = acDetailCalcDefaultWidths(table);
    const cols = [...table.querySelectorAll("colgroup col")];
    cols.forEach((c, idx) => { c.style.width = `${defaultWidths[idx] || 80}px`; });
    const total = cols.reduce((sum, c) => sum + (parseFloat(c.style.width) || 0), 0);
    table.style.width = `${Math.round(total)}px`;
  }
  window.resetAcDetailColWidths = resetAcDetailColWidths;

  let acDetailSortBy = "track_time";
  let acDetailSortDir = "asc";
  let acDetailLoadSeq = 0;
  let acDetailMonth = "";
  function sortAcDetail(field) {
    const key = field === "gmt_order" ? "gmt_order" : "track_time";
    if (acDetailSortBy === key) acDetailSortDir = acDetailSortDir === "asc" ? "desc" : "asc";
    else { acDetailSortBy = key; acDetailSortDir = "asc"; }
    const month = acDetailMonth || currentMonthStr();
    loadAccountingDetail(month, { tableOnly: true });
  }
  window.sortAcDetail = sortAcDetail;

  function openAccountingDetail() {
    const modal = document.getElementById("accountingDetailModal");
    if (!modal) return;
    modal.style.display = "flex";
    acDetailSortBy = "track_time";
    acDetailSortDir = "asc";
    const month = currentMonthStr();
    acDetailMonth = month;
    loadAccountingDetail(month);
  }
  window.openAccountingDetail = openAccountingDetail;

  function closeAccountingDetail() {
    const modal = document.getElementById("accountingDetailModal");
    if (modal) modal.style.display = "none";
  }
  window.closeAccountingDetail = closeAccountingDetail;

  function acDetailHeaderLabel(label) {
    return escHtml(label).replace(/\((JPY|CNY)\)/g, (m, cur) => {
      const color = cur === "JPY" ? "#dc2626" : "#ea580c";
      return `<span style="color:${color};">${m}</span>`;
    });
  }

  function acDetailInvoiceCell(x) {
    const key = "invoice_purchase";
    const n = Number((x.fm_docs && x.fm_docs[key]) || 0);
    if (!n) return `<span class="fm-doc-none" title="采购发票：暂无">-</span>`;
    const previews = ((x.fm_doc_previews || {})[key]) || [];
    const thumbs = previews.map(p => {
      const url = String(p.url || "");
      const enc = encodeURI(url);
      return `<img class="fm-doc-thumb" src="${escHtml(enc)}" alt=""
        title="${escHtml(p.file_name || "采购发票")}（点击放大）"
        data-full="${escHtml(enc)}" onclick="openOrderImg(this.dataset.full)"
        onerror="this.style.display='none'">`;
    }).join("");
    const oid = Number(x.order_id || 0);
    const snJs = JSON.stringify(String(x.order_sn || ""));
    return `<span class="order-doc-cell">${thumbs}<button type="button" class="fm-doc-icon"
      title="采购发票 · ${n} 个文件（点击查看全部）"
      onclick="openFmMaterials(${oid}, ${oid}, ${escHtml(snJs)})">📄<b>${n}</b></button></span>`;
  }

  function acDetailTableHtml(d) {
    const t = d.totals || {};
    const rows = (d.rows || []).map((x, rowIdx) => {
      const label = x.label_zh || x.label_en || "";
      const remark = String(x.remark || "");
      const gmtDate = String(x.gmt_order || "").slice(0, 10);
      const trackDate = String(x.track_time || "").slice(0, 10);
      return `<tr>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${escHtml(x.seq != null ? x.seq : rowIdx + 1)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap;"><span class="ac-ellipsis" title="${escHtml(x.order_sn)}">${escHtml(x.order_sn)}</span></td>
          <td style="padding:4px 6px; border-bottom:1px solid #f1f5f9; text-align:center;">${
            x.pic ? `<img src="${escHtml(x.pic)}" loading="lazy" referrerpolicy="no-referrer"
              style="width:36px; height:36px; object-fit:cover; border-radius:4px; border:1px solid #e2e8f0;"
              onerror="this.style.visibility='hidden'">` : ""}</td>
          <td style="padding:5px 6px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;"><span class="ac-ellipsis" style="text-align:center;" title="${escHtml(label)}">${escHtml(label)}</span></td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap;"><span class="ac-ellipsis" title="${escHtml(x.sku)}">${escHtml(x.sku)}</span></td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.order_amount)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap;" title="${escHtml(x.gmt_order)}">${escHtml(gmtDate)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap;"><span class="ac-ellipsis" title="${escHtml(x.order_status_text)}">${escHtml(x.order_status_text)}</span></td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap;"><span class="ac-ellipsis" title="${escHtml(x.tracking_no)}">${escHtml(x.tracking_no)}</span></td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap;">${escHtml(x.track_status_name)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap;" title="${escHtml(x.track_desc)}">${escHtml(x.track_desc)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap;" title="${escHtml(x.track_time)}">${escHtml(trackDate)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.tax)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.commission)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${escHtml(x.points)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.income_jpy)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.income)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.purchase_price)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.bill_freight)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${money(x.other_fee)}</td>
          <td style="padding:4px 4px; border-bottom:1px solid #f1f5f9; text-align:center; white-space:nowrap;">${acDetailInvoiceCell(x)}</td>
          <td style="padding:5px 8px; border-bottom:1px solid #f1f5f9; white-space:nowrap;"><span class="ac-ellipsis" title="${escHtml(remark)}">${escHtml(remark)}</span></td>
        </tr>`;
    }).join("");
    const th = (t2, cny, sumVal, hasSum, widthPx) => {
      const sumHtml = hasSum
        ? `<div style="margin-top:2px; font-size:0.66rem; font-weight:700; color:#2563eb; white-space:nowrap;">${money(sumVal)}</div>`
        : "";
      const widthStyle = widthPx
        ? ` width:${widthPx}px; min-width:${widthPx}px; max-width:${widthPx}px;` : "";
      return `<th style="padding:7px 8px;${widthStyle} white-space:nowrap; word-break:keep-all; text-align:center; vertical-align:middle; color:#000000;">${acDetailHeaderLabel(t2)}${sumHtml}</th>`;
    };
    const thSort = (label, key, widthPx) => {
      const active = acDetailSortBy === key;
      const arrow = active ? (acDetailSortDir === "asc" ? "▲" : "▼") : "⇅";
      const nextTip = active && acDetailSortDir === "asc" ? "降序" : "升序";
      return `<th onclick="sortAcDetail('${key}')" title="点击按${label}${nextTip}排序"
          style="padding:7px 8px; width:${widthPx}px; min-width:${widthPx}px; max-width:${widthPx}px;
          white-space:nowrap; word-break:keep-all; text-align:center; vertical-align:middle;
          cursor:pointer; color:#000000;">
          ${acDetailHeaderLabel(label)}<span style="font-size:0.62rem; margin-left:2px;">${arrow}</span></th>`;
    };
    return `<table id="acDetailTable" style="width:100%; min-width:1620px; border-collapse:collapse; font-size:0.72rem; color:#334155;">
            <thead>
              <tr style="background:#deebf7; color:#000000; font-weight:700; position:sticky; top:0;">
                ${th("序号", 0, null, 0, 42)}${th("amazon订单号", 0, null, 0, 100)}${th("商品图")}${th("商品标识", 0, null, 0, 64)}${th("SKU", 0, null, 0, 45)}
                ${th("订单金额(JPY)")}${thSort("下单时间", "gmt_order", 88)}${th("订单状态", 0, null, 0, 64)}${th("运单号", 0, null, 0, 56)}
                ${th("运单状态")}${th("最新轨迹")}${thSort("配达时间", "track_time", 88)}
                ${th("税费(JPY)")}${th("佣金(JPY)")}${th("积分(JPY)")}
                ${th("订单收益(JPY)", 0, t.income_jpy, 1)}${th("订单收益(CNY)", 1, t.income, 1)}
                ${th("采购价(CNY)", 1, t.purchase_price, 1)}${th("运费(CNY)", 1, t.bill_freight, 1)}${th("其他扣费(CNY)", 1, t.other_fee, 1)}
                ${th("采购发票", 0, null, 0, 82)}${th("备注")}
              </tr>
            </thead>
            <tbody>${rows || `<tr><td colspan="22" style="text-align:center; padding:24px; color:#94a3b8;">该月暂无送达订单</td></tr>`}</tbody>
          </table>`;
  }

  async function loadAccountingDetail(month, opts = {}) {
    const tableOnly = !!(opts && opts.tableOnly);
    const body = document.getElementById("accountingDetailBody");
    const sub = document.getElementById("accountingDetailSub");
    const wrap = document.getElementById("acDetailTableWrap");
    const loadSeq = ++acDetailLoadSeq;
    acDetailMonth = month;
    if (!tableOnly) {
      sub.innerText = `${month} · 正在统计当月送达订单…`;
      body.innerHTML = `<div style="text-align:center; padding:40px; color:#94a3b8;">⏳ 正在加载…</div>`;
    } else if (wrap) {
      wrap.style.opacity = "0.55";
      wrap.style.pointerEvents = "none";
    }
    try {
      const qs = new URLSearchParams({ month, sort_by: acDetailSortBy, sort_dir: acDetailSortDir });
      const r = await fetch(`/api/fulfillment/accounting/delivery-detail?${qs.toString()}`);
      const b = await r.json();
      if (loadSeq !== acDetailLoadSeq) return;
      if (!r.ok || b.code !== 0) throw new Error(b.detail || b.msg || "加载失败");
      const d = b.data || {};
      const t = d.totals || {};
      sub.innerText = `${d.month} · 当月送达 ${d.count} 单 · 金额 ¥${money(t.order_amount)} · 收益 ¥${money(t.income)} · 利润 ¥${money(t.profit)}`;

      // 排序时仅刷新表格数据区域, 不重建工具栏/导出列面板/整页
      if (tableOnly && wrap && document.body.contains(wrap)) {
        wrap.innerHTML = acDetailTableHtml(d);
        wrap.style.opacity = "";
        wrap.style.pointerEvents = "";
        initAcDetailResize();
        return;
      }

      const selectedCols = ensureAcDetailCols();
      const colChecks = AC_DETAIL_EXPORT_COLUMNS.map(c => `<label style="display:inline-flex; align-items:center; gap:4px; cursor:pointer; white-space:nowrap;">
          <input type="checkbox" data-key="${c.key}" ${selectedCols.has(c.key) ? "checked" : ""}
            onchange="toggleAcDetailCol(this)" style="width:13px; height:13px; cursor:pointer;">
          ${escHtml(c.label)}
        </label>`).join("");
      body.innerHTML = `
        <div class="ac-month-chips" style="margin-bottom:8px;">
          ${monthChipsHtml(d.month, "acDetailMonthRadio", "loadAccountingDetail")}
          <input type="month" value="${escHtml(d.month)}" id="acDetailMonth" class="form-input"
            title="选择其他月份"
            style="margin-left:auto; padding:3px 8px; font-size:0.76rem; width:126px; height:28px;"
            onchange="loadAccountingDetail(this.value)">
        </div>
        <div style="display:flex; align-items:center; gap:8px; margin-bottom:8px; flex-wrap:wrap;">
          <span style="font-size:0.72rem; color:#94a3b8;">送达口径：运单状态为派送妥投（配達日期）或标记送达（登记日期）· 默认按配达时间升序，点击「配达时间 / 下单时间」表头切换排序</span>
          <button type="button" class="btn btn-outline btn-sm"
            style="margin-left:auto; padding:3px 10px; font-size:0.74rem;"
            onclick="toggleAcExportColsPanel()">⚙️ 导出列 (<span id="acExportColCount">${selectedCols.size}</span>/${AC_DETAIL_EXPORT_COLUMNS.length})</button>
          <button type="button" class="btn btn-outline btn-sm"
            style="padding:3px 10px; font-size:0.74rem;"
            title="恢复各列默认宽度" onclick="resetAcDetailColWidths()">↺ 复位列宽</button>
        </div>
        <div id="acExportColPanel" style="display:none; flex-wrap:wrap; gap:5px 12px; align-items:center;
          margin-bottom:8px; padding:7px 10px; border:1px solid #e2e8f0; border-radius:8px;
          background:#f8fafc; font-size:0.72rem; color:#334155;">
          ${colChecks}
          <span style="display:inline-flex; gap:6px; margin-left:auto;">
            <button type="button" class="btn btn-outline btn-sm" style="padding:1px 8px; font-size:0.68rem;" onclick="acDetailSelectAllCols(true)">全选</button>
            <button type="button" class="btn btn-outline btn-sm" style="padding:1px 8px; font-size:0.68rem;" onclick="acDetailSelectAllCols(false)">全不选</button>
            <button type="button" class="btn btn-outline btn-sm" style="padding:1px 8px; font-size:0.68rem;" onclick="acDetailResetCols()">恢复默认</button>
          </span>
          <div style="width:100%; color:#94a3b8; font-size:0.68rem;">未勾选的列导出后隐藏该列（数据仍保留在 Excel 中）</div>
        </div>
        <div id="acDetailTableWrap" style="overflow:auto; max-height:58vh; border:1px solid var(--border); border-radius:8px;">
          ${acDetailTableHtml(d)}
        </div>`;
      initAcDetailResize();
    } catch (e) {
      if (loadSeq !== acDetailLoadSeq) return;
      if (tableOnly) {
        if (wrap) { wrap.style.opacity = ""; wrap.style.pointerEvents = ""; }
        showToast("加载失败: " + e.message, "error");
        return;
      }
      sub.innerText = "";
      body.innerHTML = `<div style="text-align:center; padding:40px; color:#dc2626;">❌ ${escHtml(e.message)}</div>`;
    }
  }
  window.loadAccountingDetail = loadAccountingDetail;

  /* 核算明细导出 Excel */
  async function exportAccountingDetail() {
    const btn = document.getElementById("acDetailExportBtn");
    const month = acDetailMonth || currentMonthStr();
    const selected = AC_DETAIL_EXPORT_COLUMNS
      .filter(c => ensureAcDetailCols().has(c.key))
      .map(c => c.key);
    const qs = new URLSearchParams({
      month, cols: selected.join(","), sort_by: acDetailSortBy, sort_dir: acDetailSortDir,
    });
    if (btn) { btn.disabled = true; btn.innerText = "⏳ 导出中..."; }
    try {
      const res = await fetch(`/api/fulfillment/accounting/delivery-detail/export?${qs.toString()}`);
      if (!res.ok) {
        let msg = "导出失败";
        try { const j = await res.json(); msg = j.detail || msg; } catch (e) {}
        throw new Error(msg);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `核算明细_${month.replace("-", "")}.xlsx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      showToast("已导出 Excel", "success");
    } catch (e) {
      showToast("导出失败: " + e.message, "error");
    } finally {
      if (btn) { btn.disabled = false; btn.innerText = "⬇️ 导出 Excel"; }
    }
  }
  window.exportAccountingDetail = exportAccountingDetail;

  window.openAccountingModal = openAccountingModal;
  window.closeAccountingModal = closeAccountingModal;
  window.doExportAccounting = doExportAccounting;


  /* 同步到腾讯文档在线表格 (按订单号 upsert) */
  function openFeishuSyncModal() {
    const inp = document.getElementById("feishuSyncMonth");
    if (inp && !inp.value) {
      const d = new Date();
      inp.value = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
    }
    document.getElementById("feishuSyncModal").style.display = "flex";
  }

  function closeFeishuSyncModal() {
    document.getElementById("feishuSyncModal").style.display = "none";
  }

  async function doFeishuSync() {
    const btn = document.getElementById("feishuSyncStartBtn");
    const hint = document.getElementById("feishuSyncHint");
    const month = (document.getElementById("feishuSyncMonth").value || "").trim();
    btn.disabled = true;
    btn.innerText = "⏳ 同步中...";
    hint.innerText = "正在写入腾讯文档表格…";
    try {
      const res = await fetch("/api/fulfillment/tencent-sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ month }),
      });
      const body = await res.json();
      if (!res.ok || body.code !== 0) throw new Error(body.detail || body.msg || "同步失败");
      hint.innerText = body.msg;
      showToast(body.msg, "success");
    } catch (e) {
      hint.innerText = "同步失败: " + e.message;
      if (e.message !== "未登录") showToast("同步失败: " + e.message, "error");
    } finally {
      btn.disabled = false;
      btn.innerText = "☁️ 开始同步";
    }
  }

  window.openFeishuSyncModal = openFeishuSyncModal;
  window.closeFeishuSyncModal = closeFeishuSyncModal;
  window.doFeishuSync = doFeishuSync;


  /* 导出核算到腾讯文档 (按月分子表, 只追加新订单), 成功后自动复制链接 */
  async function doFeishuExportAccounting() {
    const btn = document.getElementById("accountingFeishuBtn");
    const hint = document.getElementById("accountingHint");
    const month = (document.getElementById("accountingMonth").value || "").trim()
      || new Date().toISOString().slice(0, 7);
    btn.disabled = true;
    btn.innerText = "⏳ 导出中...";
    hint.innerText = "正在写入腾讯文档表格…";
    // 点击瞬间就开新页签 (同步执行, 否则会被浏览器拦截弹窗)
    let newTab = null;
    try { newTab = window.open("about:blank", "_blank"); } catch (e) {}
    try {
      // 先在用户手势有效期内拿到链接并复制 (导出耗时较长, 事后复制易被浏览器拦截)
      let preUrl = "";
      try {
        const u = await fetch(`/api/fulfillment/accounting/tencent-url?month=${encodeURIComponent(month)}`);
        const ub = await u.json();
        preUrl = (ub && ub.data && ub.data.url) || "";
      } catch (e) {}
      // 页签直接跳到该月在线文档
      if (preUrl && newTab && !newTab.closed) {
        try { newTab.location.href = preUrl; } catch (e) {}
      }

      const res = await fetch("/api/fulfillment/accounting/tencent-export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ month }),
      });
      const body = await res.json();
      if (!res.ok || body.code !== 0) throw new Error(body.detail || body.msg || "导出失败");
      const d = body.data || {};
      hint.innerHTML = `<div style="font-size:0.78rem; color:#0f172a; font-weight:600;">
          ✅ ${d.month}「${d.sheet}」新增 ${d.appended} / 更新 ${d.updated || 0}</div>`;
      if (d.url) refreshAccountingLink(false);
      // 兜底: 页签被拦截或早期链接为空时, 用最终链接再开一次
      if (d.url && (!newTab || newTab.closed)) {
        try { window.open(d.url, "_blank"); } catch (e) {}
      }
      showToast(body.msg, "success");
    } catch (e) {
      hint.innerText = "导出失败: " + e.message;
      if (newTab && !newTab.closed) { try { newTab.close(); } catch (err) {} }
      if (e.message !== "未登录") showToast("导出失败: " + e.message, "error");
    } finally {
      btn.disabled = false;
      btn.innerText = "☁️ 导出到腾讯文档";
    }
  }

  window.doFeishuExportAccounting = doFeishuExportAccounting;


  /* 同步复制 (execCommand), 不依赖异步权限, 保留用户手势 */
  function copyTextSync(text) {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      ta.style.top = "0";
      document.body.appendChild(ta);
      ta.select();
      ta.setSelectionRange(0, ta.value.length);
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return ok;
    } catch (e) {
      return false;
    }
  }

  function copyFeishuUrl(url) {
    const ok = copyTextSync(url) || false;
    showToast(ok ? "链接已复制" : "复制失败，请手动复制", ok ? "success" : "error");
  }

  window.copyFeishuUrl = copyFeishuUrl;

  /* 复制文本: 优先 Clipboard API, 失败回退 execCommand */
  async function copyToClipboard(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (e) { /* 继续回退 */ }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return ok;
    } catch (e) { return false; }
  }

  /* ───────── 订单管理: 滚动时表头(列标题)吸顶固定在查询区下方 ───────── */
  const orderStickyState = { el: null, viewport: null, table: null, clone: null, raf: 0 };

  function orderStickyBuildClone() {
    const table = document.getElementById("orderTable");
    if (!table || !table.tHead) return null;
    const wrapp = orderStickyState.el || (() => {
      const box = document.createElement("div");
      box.id = "orderStickyHead";
      const vp = document.createElement("div");
      vp.className = "order-sticky-viewport";
      box.appendChild(vp);
      document.body.appendChild(box);
      orderStickyState.el = box;
      orderStickyState.viewport = vp;
      return box;
    })();
    const vp = orderStickyState.viewport;
    const old = vp.querySelector("table");
    if (old) old.remove();
    const clone = document.createElement("table");
    clone.className = "matrix-table order-sticky-table";
    const cg = table.querySelector("colgroup");
    if (cg) clone.appendChild(cg.cloneNode(true));
    const thead = table.tHead.cloneNode(true);
    thead.querySelectorAll(".col-grip").forEach(el => el.remove());
    thead.querySelectorAll("[id]").forEach(el => el.removeAttribute("id"));
    thead.querySelectorAll("[onclick],[onchange],[onkeydown]").forEach(el => {
      el.removeAttribute("onclick");
      el.removeAttribute("onchange");
      el.removeAttribute("onkeydown");
    });
    clone.appendChild(thead);
    vp.appendChild(clone);
    // 吸顶副本表头同样挂载列宽拖动手柄 (滚动后也能调整列宽)
    const cloneThs = [...thead.querySelectorAll("th")];
    cloneThs.forEach((th, i) => {
      const grip = document.createElement("span");
      grip.className = "col-grip";
      grip.title = "拖动调整列宽（双击复位）";
      th.appendChild(grip);
      if (window.orderColumnResize && window.orderColumnResize.attachGrip) {
        window.orderColumnResize.attachGrip(grip, i);
      }
    });
    orderStickyState.table = table;
    orderStickyState.clone = clone;
    return clone;
  }

  function syncOrderStickyHeader() {
    const table = document.getElementById("orderTable");
    if (!table || !table.tHead) return;
    let clone = orderStickyState.clone;
    if (!clone || !orderStickyState.el || !orderStickyState.el.isConnected) {
      clone = orderStickyBuildClone();
    }
    if (!clone) return;
    const box = orderStickyState.el;
    const vp = orderStickyState.viewport;
    const wrap = table.closest(".table-wrapper");
    if (!wrap) return;
    const cardHeader = document.querySelector(".order-list-card > .card-header");
    const theadRect = table.tHead.getBoundingClientRect();
    const tableRect = table.getBoundingClientRect();
    const stickyTop = cardHeader ? Math.max(0, cardHeader.getBoundingClientRect().bottom) : 64;
    const show = theadRect.top < stickyTop - 0.5 && tableRect.bottom > stickyTop + 8;
    if (!show) {
      box.style.display = "none";
      return;
    }
    const wr = wrap.getBoundingClientRect();
    box.style.display = "block";
    box.style.left = `${Math.round(wr.left + wrap.clientLeft)}px`;
    box.style.top = `${stickyTop}px`;
    box.style.width = `${Math.round(wrap.clientWidth)}px`;
    box.style.height = `${Math.ceil(theadRect.height)}px`;

    const srcCols = table.querySelectorAll("colgroup col");
    const dstCols = clone.querySelectorAll("colgroup col");
    srcCols.forEach((col, i) => {
      if (dstCols[i]) dstCols[i].style.width = col.style.width;
    });
    clone.style.width = `${tableRect.width}px`;
    vp.scrollLeft = wrap.scrollLeft;

    const srcCb = table.querySelector("#orderCheckAll");
    const dstCb = clone.querySelector('thead input[type="checkbox"]');
    if (srcCb && dstCb) dstCb.checked = !!srcCb.checked;
  }
  window.syncOrderStickyHeader = syncOrderStickyHeader;

  function scheduleOrderStickySync() {
    if (orderStickyState.raf) return;
    orderStickyState.raf = requestAnimationFrame(() => {
      orderStickyState.raf = 0;
      syncOrderStickyHeader();
    });
  }

  function initOrderStickyHeader() {
    const table = document.getElementById("orderTable");
    if (!table || !table.tHead) return;
    if (!orderStickyState.el) {
      const box = document.createElement("div");
      box.id = "orderStickyHead";
      const vp = document.createElement("div");
      vp.className = "order-sticky-viewport";
      box.appendChild(vp);
      document.body.appendChild(box);
      orderStickyState.el = box;
      orderStickyState.viewport = vp;
    }
    if (!orderStickyState.clone || !orderStickyState.clone.isConnected) orderStickyBuildClone();
    window.addEventListener("scroll", scheduleOrderStickySync, { passive: true });
    window.addEventListener("resize", scheduleOrderStickySync);
    const wrap = table.closest(".table-wrapper");
    if (wrap) wrap.addEventListener("scroll", scheduleOrderStickySync, { passive: true });
    const cg = table.querySelector("colgroup");
    if (cg && window.MutationObserver) {
      new MutationObserver(scheduleOrderStickySync)
        .observe(cg, { attributes: true, attributeFilter: ["style"], subtree: true });
    }
    scheduleOrderStickySync();
  }
  window.initOrderStickyHeader = initOrderStickyHeader;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => setTimeout(initOrderStickyHeader, 0));
  } else {
    setTimeout(initOrderStickyHeader, 0);
  }

})();
