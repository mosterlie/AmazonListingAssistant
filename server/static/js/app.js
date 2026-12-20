/**
 * Product Management Dashboard - Interactive Frontend Logic
 * 集成产品信息、产品主图/附图图库、Amazon 核心产品属性、EAN-13 智能条码、Calcfee 物流比价与动态售价联动
 */

const state = {
  productMainImage: "",
  productExtraImages: [],
  colorInputs: ["", "", "", "", ""],
  sizeInputs: ["", "", "", "", ""],
  imageDimension: "color", // "color" 或 "size"
  colorImages: {}, // 颜色与图片的映射关系
  sizeImages: {},  // 尺寸与图片的映射关系
  pricingConfig: {
    tax_rate: 0.17,
    exchange_rate: 23.0,
    price_coefficient: 26.0,
    default_profit_coeff: 1.0
  },
  channelRules: null, // 物流渠道计费规则 (来自 /api/settings; null=用 pricing_tool.js 内置默认)
  aiConfig: {
    generate_bullets_enabled: false,
    bullets_source: "public"
  },
  variations: []
};
window.state = state;
let editingProductId = null;
window.editingProductId = null;

// ============================================================================
// Helper Functions & Global Floating Tooltip
// ============================================================================
function showToast(msg, type = "success") {
  const toast = document.createElement("div");
  toast.className = `toast-msg toast-${type}`;
  toast.innerText = msg;
  document.body.appendChild(toast);
  setTimeout(() => toast.remove(), 3500);
}

// ============================================================================
// 商品链接辅助: 1688 / 拼多多平台自动识别与专属图标徽章
// ============================================================================
function detectLinkPlatform(url) {
  const u = (url || "").trim().toLowerCase();
  if (!u) return "";
  if (u.includes("1688.com")) return "p1688";
  if (u.includes("pinduoduo.com") || u.includes("yangkeduo.com") || u.includes("pdd.com") || u.includes("mobilepdd.com")) return "pdd";
  return "";
}

/**
 * 平台专属图标 (仿 App 图标风格紧凑方形 SVG)
 * 1688: 橙色渐变圆角方块 + 白色笑脸 + 1688 字样
 * 拼多多: 红色圆角方块 + 白色「拼」字
 */
function getSourcePlatformIconSvg(platform, size = 18) {
  const s = size || 18;
  if (platform === "p1688") {
    return `<span title="1688 阿里巴巴采购平台" style="display:inline-flex; flex-shrink:0; line-height:0;"><svg width="${s}" height="${s}" viewBox="0 0 48 48" aria-label="1688"><defs><linearGradient id="plfG1688" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#ff8a00"/><stop offset="1" stop-color="#ff4a00"/></linearGradient></defs><rect width="48" height="48" rx="11" fill="url(#plfG1688)"/><path d="M11 20c4.5 7.5 21.5 7.5 26 0" stroke="#fff" stroke-width="4" fill="none" stroke-linecap="round"/><circle cx="15" cy="13.5" r="2.6" fill="#fff"/><circle cx="33" cy="13.5" r="2.6" fill="#fff"/><text x="24" y="40" font-size="13.5" font-weight="800" fill="#fff" text-anchor="middle" font-family="Arial,'PingFang SC',sans-serif">1688</text></svg></span>`;
  }
  if (platform === "pdd") {
    return `<span title="拼多多采购平台" style="display:inline-flex; flex-shrink:0; line-height:0;"><svg width="${s}" height="${s}" viewBox="0 0 48 48" aria-label="拼多多"><defs><linearGradient id="plfGpdd" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#f0412f"/><stop offset="1" stop-color="#d9251d"/></linearGradient></defs><rect width="48" height="48" rx="11" fill="url(#plfGpdd)"/><text x="24" y="34" font-size="26" font-weight="800" fill="#fff" text-anchor="middle" font-family="'PingFang SC','Hiragino Sans GB','Microsoft YaHei',sans-serif">拼</text></svg></span>`;
  }
  return `<span title="其他来源链接" style="display:inline-flex; flex-shrink:0; line-height:0;"><svg width="${s}" height="${s}" viewBox="0 0 48 48" aria-label="链接"><rect width="48" height="48" rx="11" fill="#94a3b8"/><path d="M20 28l8-8M18.5 24.5l-3.2 3.2a4.8 4.8 0 0 0 6.8 6.8l3.2-3.2M29.5 23.5l3.2-3.2a4.8 4.8 0 0 0-6.8-6.8l-3.2 3.2" stroke="#fff" stroke-width="3.2" fill="none" stroke-linecap="round"/></svg></span>`;
}

/**
 * 平台专属图标 HTML (兼容旧接口: 传入 URL 自动识别平台)
 */
function getSourcePlatformBadgeHtml(url, platform, size) {
  return getSourcePlatformIconSvg(platform || detectLinkPlatform(url), size);
}

/**
 * 源链接输入框联动: 实时刷新平台识别徽章与跳转按钮 (录入页)
 */
function updateSourceLinkBadge() {
  const inp = document.getElementById("sourceLinkInput");
  const badge = document.getElementById("sourceLinkPlatformBadge");
  const openBtn = document.getElementById("sourceLinkOpenBtn");
  if (badge && inp) {
    const url = (inp.value || "").trim();
    if (url) {
      badge.innerHTML = getSourcePlatformIconSvg(detectLinkPlatform(url), 20);
      badge.style.display = "inline-flex";
    } else {
      badge.style.display = "none";
    }
  }
  if (openBtn && inp) {
    const url = (inp.value || "").trim();
    const valid = /^https?:\/\//i.test(url);
    openBtn.style.display = valid ? "inline" : "none";
    openBtn.href = valid ? url : "javascript:void(0);";
  }
  updateAmazonLinkBadge();
}

/**
 * Amazon 链接跳转按钮显隐控制 (录入页)
 */
function updateAmazonLinkBadge() {
  const inp = document.getElementById("amazonLinkInput");
  const openBtn = document.getElementById("amazonLinkOpenBtn");
  if (!inp || !openBtn) return;
  const url = (inp.value || "").trim();
  const valid = /^https?:\/\//i.test(url);
  openBtn.style.display = valid ? "inline" : "none";
  openBtn.href = valid ? url : "javascript:void(0);";
}

/**
 * 点击 🔗 按钮打开链接 (校验 http/https 前缀，非法则提示)
 */
function openProductLink(evt, inputId) {
  const inp = document.getElementById(inputId);
  const url = ((inp && inp.value) || "").trim();
  if (!url || !/^https?:\/\//i.test(url)) {
    if (evt) evt.preventDefault();
    showToast("链接无效，请填写以 http:// 或 https:// 开头的完整链接！", "error");
    return false;
  }
  return true;
}

/**
 * 动态加载系统配置（店铺账号下拉列表与 Calcfee 核心参数）
 */
async function loadSystemSettings() {
  try {
    const res = await fetch("/api/settings");
    const result = await res.json();
    if (result.code === 0 && result.data) {
      if (result.data.pricing_config) {
        state.pricingConfig = { ...state.pricingConfig, ...result.data.pricing_config };
        const bulkProfitInp = document.getElementById("bulkProfitCoeffInput");
        if (bulkProfitInp && !bulkProfitInp.value) {
          bulkProfitInp.value = state.pricingConfig.default_profit_coeff || 1.0;
        }
      }
      if (result.data.channel_rules !== undefined) {
        state.channelRules = (Array.isArray(result.data.channel_rules) && result.data.channel_rules.length)
          ? result.data.channel_rules : null;
      }
      if (result.data.ai_config) {
        state.aiConfig = { ...state.aiConfig, ...result.data.ai_config };
      }
      if (result.data.store_accounts && Array.isArray(result.data.store_accounts)) {
        const storeSel = document.getElementById("storeAccountSelect");
        if (storeSel) {
          const defaultStore = result.data.store_accounts.find(st => typeof st === "object" && st.is_default) || result.data.store_accounts[0];
          const defaultStoreName = defaultStore ? (typeof defaultStore === "string" ? defaultStore : (defaultStore.store_name || defaultStore.store)) : "";

          storeSel.innerHTML = result.data.store_accounts.map((st, idx) => {
            const sName = typeof st === "string" ? st : (st.store_name || st.store || "");
            const bName = typeof st === "string" ? st : (st.brand_name || st.brand || sName);
            const isDef = (typeof st === "object" && st.is_default) || (idx === 0 && !result.data.store_accounts.some(x => x.is_default));

            // 新增商品模式：必须严格默认选中设定的默认店铺
            // 编辑商品模式：先保留占位，稍后由 loadProductForEdit() 精准回填
            const isSelected = (!editingProductId && isDef);
            const labelSuffix = isDef ? " ⭐[默认]" : "";
            return `<option value="${sName}" data-brand="${bName}" data-default="${isDef ? 'true' : 'false'}" ${isSelected ? "selected" : ""}>${sName}${labelSuffix}</option>`;
          }).join("");

          // 在新建模式下明确设置 value 确保 select 控件立即处于选中状态
          if (!editingProductId && defaultStoreName) {
            storeSel.value = defaultStoreName;
          }

          // 绑定切换店铺事件监听
          storeSel.onchange = onStoreAccountChanged;
          // 初次加载：若为新建模式触发自动带入品牌、Parent SKU、型号；若为编辑模式则由已有数据回填
          if (!editingProductId) {
            await onStoreAccountChanged();
          }
        }
      }
    }
  } catch (err) {
    console.error("加载系统配置失败:", err);
  }
}

/**
 * 当店铺切换时：
 * 1. 自动带入品牌 (1对1)
 * 2. 自动填入品番・型番 = 品牌
 * 3. 请求接口自动生成 Parent SKU (用户名+第几个品) 和 モデル名 (品牌+该品牌第几个品)
 */
async function onStoreAccountChanged() {
  if (window.isLoadingProductForEdit) return;
  const storeSel = document.getElementById("storeAccountSelect");
  const brandInp = document.getElementById("brandInput");
  const modelNumInp = document.getElementById("modelNumberInput");
  const modelNameInp = document.getElementById("modelNameInput");
  const parentSkuInp = document.getElementById("parentSkuInput");
  if (!storeSel) return;

  const selectedOpt = storeSel.options[storeSel.selectedIndex];
  const brandName = selectedOpt?.getAttribute("data-brand") || selectedOpt?.value || "";

  if (brandInp) brandInp.value = brandName;
  if (modelNumInp) modelNumInp.value = brandName;

  try {
    const res = await fetch(`/api/products/seq-numbers?brand=${encodeURIComponent(brandName)}`);
    const result = await res.json();
    if (result.code === 0 && result.data) {
      const baseSku = result.data.parent_sku || "";
      window.autoParentSkuBase = baseSku;
      if (parentSkuInp) {
        const rawTrans = (document.getElementById("identifierTranslationInput")?.value || "").trim();
        const newP = computeParentSkuWithTranslation(baseSku, rawTrans);
        const oldP = window.lastParentSkuValue || parentSkuInp.value.trim();
        parentSkuInp.value = newP;
        const baseSkuInp = document.getElementById("baseSkuInput");
        if (baseSkuInp) baseSkuInp.value = newP;
        window.lastParentSkuValue = newP;
        if (oldP && oldP !== newP) {
          syncChildSkusWithParent(oldP, newP);
        }
      }
      if (modelNameInp) modelNameInp.value = result.data.model_name || (brandName ? `${brandName}1` : "");
      if (modelNumInp && !modelNumInp.value) modelNumInp.value = result.data.model_number || brandName;
      // 同步类目属性「型号名称(モデル名) / 型号(品番・型番)」默认值 (仅当未被用户手动修改时)
      syncCategoryModelNameDefault();
      syncCategoryModelNumberDefault();
    }
  } catch (e) {
    console.error("获取自动序列号异常:", e);
  }
}

/**
 * 根据商品标识英文翻译计算最新的父 SKU:
 * 规则:
 * 1. 如果父 SKU 存在 "-", 则取第一个 "-" 前部分的内容与 "-英文翻译" 做拼接；
 * 2. 如果父 SKU 不存在 "-", 则直接用父 SKU 与 "-英文翻译" 做拼接。
 *
 * 示例:
 * 1. 父sku: admin, 英文翻译: table -> 拼接结果: admin-table
 * 2. 父sku: admin-hello, 英文翻译: table -> 拼接结果: admin-table
 * 3. 父sku: admin-hello-123, 英文翻译: table -> 拼接结果: admin-table
 * 4. 父sku: admin--hello--123, 英文翻译: table -> 拼接结果: admin-table
 */
function computeParentSkuWithTranslation(currentParentSku, rawTranslation) {
  const trans = (rawTranslation || "").trim().replace(/\s+/g, "");
  const curParent = (currentParentSku || "").trim();

  // 若当前父 SKU 为空，回退全局自动前缀或直接使用翻译
  if (!curParent) {
    const baseFallback = (window.autoParentSkuBase || "").trim();
    if (baseFallback) {
      return trans ? `${baseFallback}-${trans.replace(/^-+/, "")}` : baseFallback;
    }
    return trans ? trans.replace(/^-+/, "") : "";
  }

  // 判断是否存在 "-"
  let prefix = curParent;
  const firstDashIdx = curParent.indexOf("-");
  if (firstDashIdx !== -1) {
    // 存在 -，取第一个 - 前部分的内容
    prefix = curParent.slice(0, firstDashIdx);
  }

  prefix = prefix.trim();

  // 若英文翻译为空，则仅保留前缀部分 (如原 admin-table 清空翻译后回退为 admin)
  if (!trans) {
    return prefix;
  }

  // 确保清洗翻译前导的短横线，避免生成类似 admin--table 的双横线
  const cleanTrans = trans.replace(/^-+/, "");

  if (!prefix) {
    return cleanTrans;
  }

  return `${prefix}-${cleanTrans}`;
}

/**
 * 监听 Parent SKU 与 商品标识翻译联动:
 * 1. 允许自由手动修改父 SKU (卡片 2 或卡片 7 SKU前缀)，修改后实时联动修改所有子 SKU 并双向同步
 * 2. 商品标识英文翻译变更时，根据首个 "-" 截取前缀或直接拼接 "-英文翻译"，并联动修改子 SKU
 */
function bindIdentifierToParentSku() {
  const idTransInp = document.getElementById("identifierTranslationInput");
  const parentSkuInp = document.getElementById("parentSkuInput");
  const baseSkuInp = document.getElementById("baseSkuInput");

  // 记录初始父 SKU 值
  window.lastParentSkuValue = (parentSkuInp?.value || baseSkuInp?.value || "").trim();

  // 1. 商品标识英文翻译变更 -> 联动更新父 SKU -> 联动更新所有子 SKU 与 baseSkuInput
  if (idTransInp) {
    const updateParentSkuFromTranslation = () => {
      if (window.isLoadingProductForEdit) return;

      const rawTrans = idTransInp.value;
      const currentParent = (parentSkuInp?.value || baseSkuInp?.value || window.lastParentSkuValue || "").trim();
      const oldParent = window.lastParentSkuValue || currentParent;

      const newSku = computeParentSkuWithTranslation(currentParent, rawTrans);

      if (newSku !== oldParent) {
        if (parentSkuInp) parentSkuInp.value = newSku;
        if (baseSkuInp) baseSkuInp.value = newSku;
        syncChildSkusWithParent(oldParent, newSku);
        window.lastParentSkuValue = newSku;
      }
    };

    idTransInp.addEventListener("input", updateParentSkuFromTranslation);
    idTransInp.addEventListener("change", updateParentSkuFromTranslation);
  }

  // 2. 卡片 2 父 SKU (Parent SKU) 允许手动修改，修改后实时联动修改所有子 SKU 与 baseSkuInput
  if (parentSkuInp) {
    const handleParentSkuManualChange = () => {
      if (window.isLoadingProductForEdit) return;
      const curVal = parentSkuInp.value.trim();
      const oldVal = window.lastParentSkuValue || "";

      if (curVal !== oldVal) {
        if (baseSkuInp && baseSkuInp.value !== curVal) {
          baseSkuInp.value = curVal;
        }
        syncChildSkusWithParent(oldVal, curVal);
        window.lastParentSkuValue = curVal;
      }
    };

    parentSkuInp.addEventListener("input", handleParentSkuManualChange);
    parentSkuInp.addEventListener("change", handleParentSkuManualChange);
  }

  // 3. 卡片 7 SKU 前缀 (baseSkuInput) 双向实时联动更新父 SKU 与所有子 SKU
  if (baseSkuInp) {
    const handleBaseSkuManualChange = () => {
      if (window.isLoadingProductForEdit) return;
      const curVal = baseSkuInp.value.trim();
      const oldVal = window.lastParentSkuValue || parentSkuInp?.value.trim() || "";

      if (curVal !== oldVal) {
        if (parentSkuInp && parentSkuInp.value !== curVal) {
          parentSkuInp.value = curVal;
        }
        syncChildSkusWithParent(oldVal, curVal);
        window.lastParentSkuValue = curVal;
      }
    };

    baseSkuInp.addEventListener("input", handleBaseSkuManualChange);
    baseSkuInp.addEventListener("change", handleBaseSkuManualChange);
  }
}

/**
 * 父 SKU 变更时, 联动同步刷新所有子 SKU
 * 规则: 子 SKU = 父 SKU + "-" + 序号 (如 admin25-DogToilet-01、admin25-DogToilet-02...)
 * 特性:
 * 1. 自动去除多余横杠，防止出现双横杠 (如 admin--01)
 * 2. 完美支持序号提取或按变体行序号 (01、02...) 重建
 * 3. 同步平滑就地刷新所有变体表格中的 .sku-inp 输入框 (不丢失光标与输入焦点)
 * 4. 同步更新 parentSkuInput 与 baseSkuInput 两处输入框及缓存
 */
function syncChildSkusWithParent(oldParent, newParent) {
  if (!state.variations || state.variations.length === 0) return;
  const rawNewP = (newParent || "").trim();
  const rawOldP = (oldParent || "").trim();
  // 去除尾部多余的横线，便于拼接规范的 -01 序号
  const cleanNewP = rawNewP.replace(/-+$/, "");
  const cleanOldP = rawOldP.replace(/-+$/, "");
  const seqWidth = state.variations.length >= 100 ? 3 : 2;

  let changed = false;
  state.variations.forEach((v, idx) => {
    const curSku = (v.sku || "").trim();
    const defaultSeq = String(idx + 1).padStart(seqWidth, "0");
    let suffix = "";

    // 优先从旧父 SKU 中剥离原有后缀 (如 -01 或 -Red-01)
    if (cleanOldP && curSku.startsWith(cleanOldP)) {
      suffix = curSku.slice(cleanOldP.length).replace(/^-+/, "");
    }
    // 若未能剥离，则尝试正则提取末尾序号 (-01、-001 等)
    if (!suffix) {
      const match = curSku.match(/-(\d{2,})$/);
      if (match) {
        suffix = match[1];
      }
    }
    // 默认回退为当前变体行固有序列号 (01, 02...)
    if (!suffix) {
      suffix = defaultSeq;
    }

    // 拼装全新子 SKU
    const newChildSku = cleanNewP ? `${cleanNewP}-${suffix}` : `-${suffix}`;

    if (v.sku !== newChildSku) {
      v.sku = newChildSku;
      v.sku_manual = false;
      changed = true;
    }
  });

  if (changed) {
    // 平滑就地更新表格中的 .sku-inp 元素与相关属性，保持用户焦点不丢失
    const skuInputs = document.querySelectorAll(".sku-inp");
    if (skuInputs && skuInputs.length === state.variations.length) {
      skuInputs.forEach((inp, idx) => {
        inp.value = state.variations[idx].sku;
        inp.setAttribute("value", state.variations[idx].sku);
        inp.title = state.variations[idx].sku;
      });
    } else {
      renderMatrixTable();
    }
  }

  // 保证两处输入框与全局缓存始终与最新父 SKU 保持完全一致
  const parentSkuInp = document.getElementById("parentSkuInput");
  const baseSkuInp = document.getElementById("baseSkuInput");
  if (parentSkuInp && parentSkuInp.value !== rawNewP) {
    parentSkuInp.value = rawNewP;
  }
  if (baseSkuInp && baseSkuInp.value !== rawNewP) {
    baseSkuInp.value = rawNewP;
  }
  window.lastParentSkuValue = rawNewP;
}

/**
 * 全局浮动 Tooltip 气泡框 (Popper 机制，直接挂载于 body，绝不破坏表格排版)
 */
let globalTooltipEl = null;

function initGlobalTooltip() {
  if (!globalTooltipEl) {
    globalTooltipEl = document.createElement("div");
    globalTooltipEl.id = "globalSkuTooltip";
    globalTooltipEl.style.cssText = `
      position: fixed;
      background: #0f172a;
      color: #ffffff;
      padding: 6px 12px;
      border-radius: 6px;
      font-size: 0.8rem;
      font-family: monospace;
      font-weight: 600;
      white-space: nowrap;
      pointer-events: none;
      z-index: 999999;
      box-shadow: 0 6px 16px rgba(0,0,0,0.35);
      border: 1px solid #334155;
      display: none;
      transition: opacity 0.1s ease;
      transform: translate(-50%, -100%);
    `;
    document.body.appendChild(globalTooltipEl);
  }
}

function showSkuTooltip(e, text) {
  if (!text) return;
  initGlobalTooltip();
  const rect = e.target.getBoundingClientRect();
  globalTooltipEl.innerText = text;
  globalTooltipEl.style.left = `${rect.left + rect.width / 2}px`;
  globalTooltipEl.style.top = `${rect.top - 8}px`;
  globalTooltipEl.style.display = "block";
  globalTooltipEl.style.opacity = "1";
}

function hideSkuTooltip() {
  if (globalTooltipEl) {
    globalTooltipEl.style.display = "none";
  }
}

function showChannelTooltip(e, selectEl) {
  if (!selectEl) return;
  const selectedOption = selectEl.options[selectEl.selectedIndex];
  if (selectedOption && selectedOption.value) {
    showSkuTooltip(e, selectedOption.innerText.trim());
  }
}

/**
 * 将本地绝对路径或相对路径转换为可在浏览器 <img> 中正常显示的静态 URL
 */
function getImagePreviewUrl(path) {
  if (!path) return "";
  if (path.startsWith("http://") || path.startsWith("https://")) {
    return path;
  }
  return `/api/images/preview?path=${encodeURIComponent(path)}`;
}

// ============================================================================
// Product Main & Extra Gallery Images Management (产品主图与 8 张附图)
// ============================================================================
let currentProductImgTargetSlot = null;

function triggerProductImgUpload(slotIdx) {
  currentProductImgTargetSlot = slotIdx;
  currentUploadTargetIdx = null;
  currentAttrUploadKey = null;
  const fileInput = document.getElementById("globalFileInput");
  if (!fileInput) return;
  fileInput.multiple = false;
  fileInput.click();
}

function triggerExtraMultiUpload() {
  const inp = document.getElementById("batchExtraFileInput");
  if (inp) {
    inp.value = "";
    inp.click();
  }
}

function removeExtraImgByIndex(idx) {
  const validExtra = state.productExtraImages.filter(Boolean);
  validExtra.splice(idx, 1);
  state.productExtraImages = validExtra;
  renderProductGallery();
  showToast("已删除附图");
}

function clearAllExtraImages() {
  if (confirm("确定要清空所有已上传的产品附图吗？")) {
    state.productExtraImages = [];
    renderProductGallery();
    showToast("已清空所有产品附图");
  }
}

async function handleBatchExtraFileSelect(e) {
  const files = e.target.files;
  if (!files || files.length === 0) return;

  const validExtra = state.productExtraImages.filter(Boolean);
  const remainingSlots = 8 - validExtra.length;
  if (remainingSlots <= 0) {
    showToast("附图已达到 8 张上限，无法再添加！", "error");
    e.target.value = "";
    return;
  }

  // 图片大小限制: 单张不超过 5MB, 超限自动跳过 (与服务端一致)
  const MAX_IMG_SIZE = 5 * 1024 * 1024;
  const oversizeNames = [];
  const passFiles = [];
  for (let i = 0; i < files.length; i++) {
    if (files[i].size > MAX_IMG_SIZE) oversizeNames.push(files[i].name);
    else passFiles.push(files[i]);
  }
  if (oversizeNames.length) showToast(`以下图片超过 5MB 已跳过: ${oversizeNames.join("、")}`, "error");
  if (!passFiles.length) { e.target.value = ""; return; }

  const formData = new FormData();
  const uploadCount = Math.min(passFiles.length, remainingSlots);
  for (let i = 0; i < uploadCount; i++) {
    formData.append("files", passFiles[i]);
  }

  try {
    showToast(`正在上传 ${uploadCount} 张附图...`);
    const res = await fetch("/api/upload/multiple", { method: "POST", body: formData });
    const data = await res.json();
    if (data.code === 0 && Array.isArray(data.data)) {
      const currentValid = state.productExtraImages.filter(Boolean);
      data.data.forEach(item => {
        if (currentValid.length < 8) {
          currentValid.push(item.absolute_path);
        }
      });
      state.productExtraImages = currentValid;
      renderProductGallery();
      showToast(`🎉 成功上传 ${data.data.length} 张附图！`);
    } else {
      showToast(`上传失败: ${data.detail || data.msg || "接口异常"}`, "error");
    }
  } catch (err) {
    showToast(`上传异常: ${err.message}`, "error");
  }

  e.target.value = "";
}

function removeProductImg(e, slotIdx) {
  e.stopPropagation();
  if (slotIdx === 0) {
    state.productMainImage = "";
    showToast("已清除产品主图");
  } else {
    const validExtra = state.productExtraImages.filter(Boolean);
    validExtra.splice(slotIdx - 1, 1);
    state.productExtraImages = validExtra;
    showToast(`已删除附图 ${slotIdx}`);
  }
  renderProductGallery();
}

function renderProductGallery() {
  // 1. 主图
  const mainSlot = document.getElementById("mainProductImgSlot");
  if (mainSlot) {
    if (state.productMainImage) {
      mainSlot.innerHTML = `
        <img src="${getImagePreviewUrl(state.productMainImage)}">
        <span class="img-slot-del" onclick="removeProductImg(event, 0)">&times;</span>
      `;
    } else {
      mainSlot.innerHTML = `
        <span style="font-size:1.4rem;">📷</span>
        <span class="img-slot-label" style="font-size:10px; color:#1d4ed8; font-weight:700;">点击上传主图</span>
      `;
    }
  }

  // 2. 附图列表与唯一的上传附图按钮
  const galleryList = document.getElementById("extraImagesGalleryList");
  const countBadge = document.getElementById("extraImgCountBadge");
  const clearBtn = document.getElementById("clearAllExtraBtn");

  const validExtra = state.productExtraImages.filter(Boolean);
  state.productExtraImages = validExtra;

  if (countBadge) countBadge.innerText = `已上传 ${validExtra.length}/8 张`;
  if (clearBtn) clearBtn.style.display = validExtra.length > 0 ? "inline-block" : "none";

  if (galleryList) {
    let html = "";
    // 已上传附图卡片
    validExtra.forEach((imgPath, idx) => {
      html += `
        <div class="gallery-item-wrapper" style="text-align:center;">
          <div class="img-slot" style="width:78px; height:78px; background:#ffffff;">
            <img src="${getImagePreviewUrl(imgPath)}">
            <span class="img-slot-del" onclick="removeExtraImgByIndex(${idx})">&times;</span>
          </div>
          <div style="font-size:0.75rem; color:var(--text-muted); margin-top:4px;">附图 ${idx + 1}</div>
        </div>
      `;
    });

    // 如果未满 8 张，展示唯一的【➕ 上传附图 (支持多选)】槽位
    if (validExtra.length < 8) {
      html += `
        <div class="gallery-item-wrapper" style="text-align:center;">
          <div class="img-slot" id="extraUploadSlotBtn" onclick="triggerExtraMultiUpload()" style="width:78px; height:78px; border:2px dashed #2563eb; background:#eff6ff; cursor:pointer;" title="点击选择 1 张或多张图片">
            <span style="font-size:1.5rem; color:#2563eb; line-height:1;">➕</span>
            <span class="img-slot-label" style="font-size:9px; color:#1d4ed8; font-weight:700;">上传附图<br>(支持多选)</span>
          </div>
          <div style="font-size:0.75rem; color:#2563eb; font-weight:600; margin-top:4px;">+ 上传附图</div>
        </div>
      `;
    }

    galleryList.innerHTML = html;
  }
}

// ============================================================================
// EAN-13 Barcode Generator (严格遵循 ean13_generator.html 规范)
// ============================================================================
function generateNonAdjacentDigits(length) {
  if (length <= 0) return "";
  const digits = [];
  for (let i = 0; i < length; i++) {
    let candidates = [];
    if (i === 0) {
      candidates = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9];
    } else {
      const prev = digits[i - 1];
      const excluded = new Set([prev, prev - 1, prev + 1]);
      for (let d = 0; d <= 9; d++) {
        if (!excluded.has(d)) {
          candidates.push(d);
        }
      }
    }
    const picked = candidates[Math.floor(Math.random() * candidates.length)];
    digits.push(picked);
  }
  return digits.join("");
}

function calculateEAN13Checksum(s12) {
  const digits = s12.split("").map(Number);
  let evenSum = 0;
  let oddSum = 0;
  for (let i = 0; i < 12; i++) {
    if (i % 2 === 1) {
      evenSum += digits[i];
    } else {
      oddSum += digits[i];
    }
  }
  const total = (evenSum * 3) + oddSum;
  const checkDigit = (10 - (total % 10)) % 10;
  return checkDigit;
}

function generateSingleEAN13(country = "485") {
  const cStr = String(country || Math.floor(450 + Math.random() * 50)).padStart(3, "0").slice(-3);
  const mfg = generateNonAdjacentDigits(4);
  const prod = generateNonAdjacentDigits(5);
  const s12 = cStr + mfg + prod;
  const checkDigit = calculateEAN13Checksum(s12);
  return s12 + checkDigit;
}

// 单个子 SKU 重新生成: 按「父SKU-序号」规则重置编码并生成新 EAN-13 条码 (清除手工修改标记)
function regenerateChildSku(idx) {
  const v = state.variations[idx];
  if (!v) return;
  const baseSku = (document.getElementById("parentSkuInput")?.value || "SKU").trim();
  const seqWidth = state.variations.length >= 100 ? 3 : 2;
  const seq = String(idx + 1).padStart(seqWidth, "0");
  v.sku = baseSku ? `${baseSku}-${seq}` : `-${seq}`;
  v.sku_manual = false;
  v.ean = generateSingleEAN13();
  const tr = document.querySelector(`.sku-inp[data-idx="${idx}"]`)?.closest("tr");
  if (tr) {
    const skuInp = tr.querySelector(".sku-inp");
    const eanInp = tr.querySelector(".ean-inp");
    if (skuInp) skuInp.value = v.sku;
    if (eanInp) eanInp.value = v.ean;
  }
  showToast(`✅ 子SKU #${idx + 1} 已重新生成: ${v.sku} / EAN ${v.ean}`, "success");
}

// ============================================================================
// Calcfee 智能物流比价与日元售价推导引擎 (支持 10 大渠道比价、人工调换与实时联动)
// ============================================================================
function calculateSkuPricingClient(length, width, height, weight, purchasePrice, profitCoeff, chosenChannel = null) {
  // 计费引擎已整理为独立工具模块 static/js/pricing_tool.js (window.PricingToolEngine),
  // 录入页与商品管理页「运费/售价试算工具」弹框共用同一套渠道费率, 避免两处规则分叉;
  // 渠道计费规则来自系统管理页配置 (state.channelRules), 未配置时用引擎内置默认
  return window.PricingToolEngine.calculate(
    length, width, height, weight, purchasePrice, profitCoeff,
    chosenChannel, state.pricingConfig, state.channelRules
  );
}

function recalcRowPricing(idx) {
  const row = state.variations[idx];
  if (!row) return;

  // 默认选择最便宜的渠道，除非用户已手动切换过
  const chosenChannel = row.manually_selected ? row.selected_channel : null;

  const res = calculateSkuPricingClient(
    row.length_cm,
    row.width_cm,
    row.height_cm,
    row.weight,
    row.purchase_price,
    row.profit_coefficient,
    chosenChannel
  );

  row.optimal_channel = res.optimalChannel;
  row.optimal_freight = res.optimalFreight;
  row.selected_channel = res.selectedChannel;
  row.selected_freight = res.selectedFreight;
  row.price_jpy = res.priceJpy;
  row.freights = res.freights;

  // 更新价格输入框
  const priceInp = document.getElementById(`price_inp_${idx}`);
  if (priceInp) priceInp.value = res.priceJpy || "";

  // 更新快递下拉选择框 Options (默认最便宜排第一并高亮显示)
  const channelSelect = document.getElementById(`channel_select_${idx}`);
  if (channelSelect) {
    if (res.freights.length > 0) {
      channelSelect.innerHTML = res.freights.map(f => `
        <option value="${f.channel}" ${f.channel === res.selectedChannel ? "selected" : ""}>
          ¥${f.cost} ${f.channel}${f.channel === res.optimalChannel ? " (最便宜)" : ""}
        </option>
      `).join("");
    } else {
      channelSelect.innerHTML = `<option value="">未核算</option>`;
    }
  }
}

function handleChannelChange(idx, newChannel) {
  const row = state.variations[idx];
  if (!row) return;

  row.manually_selected = true;
  row.selected_channel = newChannel;
  const matched = (row.freights || []).find(f => f.channel === newChannel);
  if (matched) {
    row.selected_freight = matched.cost;
  }

  const cost = parseFloat(row.purchase_price) || 0;
  const coeff = parseFloat(row.profit_coefficient) || 1.0;
  const freight = parseFloat(row.selected_freight) || 0;
  const pCoeff = (state.pricingConfig && state.pricingConfig.price_coefficient) ? parseFloat(state.pricingConfig.price_coefficient) : 26.0;

  const totalCost = cost + freight;
  const plannedProfit = totalCost * coeff;
  const newPriceJpy = Math.round((totalCost + plannedProfit) * pCoeff);

  row.price_jpy = newPriceJpy;
  const priceInp = document.getElementById(`price_inp_${idx}`);
  if (priceInp) priceInp.value = newPriceJpy || "";

  const channelSelect = document.getElementById(`channel_select_${idx}`);
  if (channelSelect && globalTooltipEl && globalTooltipEl.style.display !== "none") {
    const opt = channelSelect.options[channelSelect.selectedIndex];
    if (opt) globalTooltipEl.innerText = opt.innerText.trim();
  }

  showToast(`第 ${idx + 1} 行已切换为【¥${freight} ${newChannel}】，日元售价自动更新为 ¥${newPriceJpy}`);
}

function recalcAllPricing() {
  state.variations.forEach((row, idx) => {
    const chosenChannel = row.manually_selected ? row.selected_channel : null;
    const res = calculateSkuPricingClient(
      row.length_cm,
      row.width_cm,
      row.height_cm,
      row.weight,
      row.purchase_price,
      row.profit_coefficient,
      chosenChannel
    );
    row.optimal_channel = res.optimalChannel;
    row.optimal_freight = res.optimalFreight;
    row.selected_channel = res.selectedChannel;
    row.selected_freight = res.selectedFreight;
    row.price_jpy = res.priceJpy;
    row.freights = res.freights;
  });
  renderMatrixTable();
  showToast("⚡ 已基于最新计价参数为所有变体完成智能比价，默认选用最便宜快递！");
}

// ============================================================================
// Attribute Box Grid Management (5 Default Inputs + Add Button + Hyphen Join)
// ============================================================================
function getValidColors() {
  return state.colorInputs.map(c => (c || "").trim()).filter(Boolean);
}

function getValidSizes() {
  return state.sizeInputs.map(s => (s || "").trim()).filter(Boolean);
}

function updateColorBoxes(skipMatrix = false) {
  const container = document.getElementById("colorBoxesGrid");
  if (!container) return;
  container.innerHTML = "";

  state.colorInputs.forEach((val, idx) => {
    const item = document.createElement("div");
    item.className = "attr-box-item";
    item.innerHTML = `
      <input type="text" class="attr-box-input" placeholder="颜色 ${idx + 1}" value="${val}" data-idx="${idx}">
      ${state.colorInputs.length > 5 ? `<span class="attr-box-remove" title="删除该框" data-idx="${idx}">&times;</span>` : ""}
    `;
    const inp = item.querySelector(".attr-box-input");
    inp.addEventListener("input", (e) => {
      state.colorInputs[idx] = e.target.value;
      updatePreviewsAndMatrix();
    });

    const rem = item.querySelector(".attr-box-remove");
    if (rem) {
      rem.addEventListener("click", () => {
        state.colorInputs.splice(idx, 1);
        updateColorBoxes();
        updatePreviewsAndMatrix();
      });
    }

    container.appendChild(item);
  });

  const validColors = getValidColors();
  const colorPreview = document.getElementById("colorJoinedPreview");
  if (colorPreview) {
    colorPreview.innerText = validColors.length > 0 ? validColors.join("-") : "未输入";
  }

  if (!skipMatrix && !window.isLoadingProductForEdit) {
    updatePreviewsAndMatrix();
  }
}

function updateSizeBoxes(skipMatrix = false) {
  const container = document.getElementById("sizeBoxesGrid");
  if (!container) return;
  container.innerHTML = "";

  state.sizeInputs.forEach((val, idx) => {
    const item = document.createElement("div");
    item.className = "attr-box-item";
    item.innerHTML = `
      <input type="text" class="attr-box-input" placeholder="尺寸 ${idx + 1}" value="${val}" data-idx="${idx}">
      ${state.sizeInputs.length > 5 ? `<span class="attr-box-remove" title="删除该框" data-idx="${idx}">&times;</span>` : ""}
    `;
    const inp = item.querySelector(".attr-box-input");
    inp.addEventListener("input", (e) => {
      state.sizeInputs[idx] = e.target.value;
      updatePreviewsAndMatrix();
    });

    const rem = item.querySelector(".attr-box-remove");
    if (rem) {
      rem.addEventListener("click", () => {
        state.sizeInputs.splice(idx, 1);
        updateSizeBoxes();
        updatePreviewsAndMatrix();
      });
    }

    container.appendChild(item);
  });

  const validSizes = getValidSizes();
  const sizePreview = document.getElementById("sizeJoinedPreview");
  if (sizePreview) {
    sizePreview.innerText = validSizes.length > 0 ? validSizes.join("-") : "未输入";
  }

  if (!skipMatrix && !window.isLoadingProductForEdit) {
    updatePreviewsAndMatrix();
  }
}

function updatePreviewsAndMatrix(skipMatrix = false) {
  const validColors = getValidColors();
  const validSizes = getValidSizes();

  const colorPreview = document.getElementById("colorJoinedPreview");
  if (colorPreview) {
    colorPreview.innerText = validColors.length > 0 ? validColors.join("-") : "未输入";
  }

  const sizePreview = document.getElementById("sizeJoinedPreview");
  if (sizePreview) {
    sizePreview.innerText = validSizes.length > 0 ? validSizes.join("-") : "未输入";
  }

  renderAttrImageCards();
  if (!skipMatrix && !window.isLoadingProductForEdit) {
    autoGenerateMatrix();
  }
}

function initAttributeBoxManagers() {
  const addColorBoxBtn = document.getElementById("addMoreColorBoxBtn");
  if (addColorBoxBtn) {
    addColorBoxBtn.addEventListener("click", () => {
      state.colorInputs.push("");
      updateColorBoxes();
    });
  }

  const addSizeBoxBtn = document.getElementById("addMoreSizeBoxBtn");
  if (addSizeBoxBtn) {
    addSizeBoxBtn.addEventListener("click", () => {
      state.sizeInputs.push("");
      updateSizeBoxes();
    });
  }

  // 监听按颜色/按尺寸单选切换
  document.querySelectorAll("input[name='imageDimensionRadio']").forEach(radio => {
    radio.addEventListener("change", (e) => {
      state.imageDimension = e.target.value;
      // 切换按颜色/按尺寸后，清空已上传的图片（包括维度图片与所有变体 SKU 图片）
      state.colorImages = {};
      state.sizeImages = {};
      state.variations.forEach(v => {
        v.main_image = "";
      });
      renderAttrImageCards();
      renderMatrixTable();
      showToast(`已切换为【${state.imageDimension === "color" ? "按颜色" : "按尺寸"}】录入，并已清空历史变体图片`);
    });
  });

  updateColorBoxes();
  updateSizeBoxes();
}

// ============================================================================
// Attribute Dimension Image Entry Cards (按颜色 / 按尺寸批量配置)
// ============================================================================
function renderAttrImageCards() {
  const grid = document.getElementById("attrImgCardsGrid");
  if (!grid) return;
  grid.innerHTML = "";

  const isColor = (state.imageDimension === "color");
  const items = isColor ? getValidColors() : getValidSizes();

  if (items.length === 0) {
    grid.innerHTML = `
      <div style="grid-column: 1/-1; text-align:center; padding: 24px; color:var(--text-muted); background:var(--bg-card-sub); border-radius:var(--radius-sm);">
        请先在上方【5. 变体属性设定】中输入【${isColor ? "颜色" : "尺寸"}】选项
      </div>
    `;
    return;
  }

  items.forEach(attrVal => {
    const card = document.createElement("div");
    card.className = "attr-img-card";

    const currentImg = isColor ? (state.colorImages[attrVal] || "") : (state.sizeImages[attrVal] || "");
    const matchCount = state.variations.filter(v => isColor ? (v.color === attrVal) : (v.size === attrVal)).length;

    card.innerHTML = `
      <div class="attr-img-card-title">
        <span class="tag-badge" style="font-size:0.9rem; padding: 4px 10px;">
          ${isColor ? `🎨 ${attrVal}` : `📏 ${attrVal}`}
        </span>
      </div>
      <div class="attr-img-slot" onclick="triggerAttrUpload('${attrVal}')">
        ${currentImg ? `<img src="${getImagePreviewUrl(currentImg)}"><span class="img-slot-del" onclick="removeAttrImg(event, '${attrVal}')">&times;</span>` : `<span style="font-size:1.4rem;">📷</span><span class="img-slot-label" style="font-size:0.75rem;">点击上传图片</span>`}
      </div>
      <div class="attr-img-card-hint">
        自动同步至 ${matchCount > 0 ? matchCount : (isColor ? getValidSizes().length : getValidColors().length)} 个变体
      </div>
    `;
    grid.appendChild(card);
  });
}

let currentAttrUploadKey = null;

function triggerAttrUpload(attrKey) {
  currentAttrUploadKey = attrKey;
  currentUploadTargetIdx = null;
  currentProductImgTargetSlot = null;
  const fileInput = document.getElementById("globalFileInput");
  if (!fileInput) return;
  fileInput.multiple = false;
  fileInput.click();
}

function removeAttrImg(e, attrKey) {
  e.stopPropagation();
  const isColor = (state.imageDimension === "color");
  if (isColor) {
    delete state.colorImages[attrKey];
    state.variations.forEach(v => {
      if (v.color === attrKey) v.main_image = "";
    });
  } else {
    delete state.sizeImages[attrKey];
    state.variations.forEach(v => {
      if (v.size === attrKey) v.main_image = "";
    });
  }
  renderAttrImageCards();
  renderMatrixTable();
  showToast(`已清除【${attrKey}】对应的变体图片`);
}

// ============================================================================
// Variation Matrix Auto Calculation & Table Rendering
// ============================================================================
async function autoGenerateMatrix() {
  if (window.isLoadingProductForEdit) return;
  const tbody = document.getElementById("matrixTableBody");
  if (!tbody) return;

  const validColors = getValidColors();
  const validSizes = getValidSizes();

  if (validColors.length === 0 && validSizes.length === 0) {
    state.variations = [];
    renderMatrixTable();
    renderAttrImageCards();
    return;
  }

  // 子 SKU 规则: 父 SKU + 两位序号 (父SKU01、父SKU02...), 优先取父 SKU, 其次批量前缀
  const baseSku = (document.getElementById("parentSkuInput")?.value || "SKU").trim();
  const basePurchasePrice = parseFloat(document.getElementById("bulkPurchasePriceInput")?.value) || 0;
  const baseProfitCoeff = parseFloat(document.getElementById("bulkProfitCoeffInput")?.value) || (state.pricingConfig.default_profit_coeff || 1.0);
  const baseQty = 40;

  try {
    const res = await fetch("/api/products/generate-matrix", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        colors: validColors,
        sizes: validSizes,
        base_sku: baseSku,
        base_purchase_price: basePurchasePrice,
        base_profit_coefficient: baseProfitCoeff,
        base_quantity: baseQty
      })
    });
    const result = await res.json();
    if (result.code === 0) {
      const oldMap = {};
      // 属性重命名迁移: 若旧集合与新建集合恰有 1:1 的删/增差异, 视为改名, 保留该维度所有变体的图片与参数
      const oldColors = [...new Set(state.variations.map(v => (v.color || "").trim()))].filter(Boolean);
      const removedColors = oldColors.filter(c => !validColors.includes(c));
      const addedColors = validColors.filter(c => !oldColors.includes(c));
      const colorRename = (removedColors.length === 1 && addedColors.length === 1)
        ? { from: removedColors[0], to: addedColors[0] } : null;
      const oldSizes = [...new Set(state.variations.map(v => (v.size || "").trim()))].filter(Boolean);
      const removedSizes = oldSizes.filter(s => !validSizes.includes(s));
      const addedSizes = validSizes.filter(s => !oldSizes.includes(s));
      const sizeRename = (removedSizes.length === 1 && addedSizes.length === 1)
        ? { from: removedSizes[0], to: addedSizes[0] } : null;
      state.variations.forEach(v => {
        let color = (v.color || "").trim();
        let size = (v.size || "").trim();
        if (colorRename && color === colorRename.from) color = colorRename.to;
        if (sizeRename && size === sizeRename.from) size = sizeRename.to;
        const key = `${color}-${size}`;
        oldMap[key] = { ...v };
      });
      // 按维度录入的图片映射同步改名, 使图片跟随新属性名
      if (colorRename && state.colorImages[colorRename.from] !== undefined) {
        state.colorImages[colorRename.to] = state.colorImages[colorRename.from];
        delete state.colorImages[colorRename.from];
      }
      if (sizeRename && state.sizeImages[sizeRename.from] !== undefined) {
        state.sizeImages[sizeRename.to] = state.sizeImages[sizeRename.from];
        delete state.sizeImages[sizeRename.from];
      }

      state.variations = result.data.map(item => {
        const key = `${item.color}-${item.size}`;
        const old = oldMap[key];
        if (old) {
          item.main_image = old.main_image || "";
          item.length_cm = old.length_cm || 0;
          item.width_cm = old.width_cm || 0;
          item.height_cm = old.height_cm || 0;
          item.weight = old.weight !== undefined ? old.weight : 0;
          item.purchase_price = old.purchase_price !== undefined ? old.purchase_price : (basePurchasePrice || 0);
          item.profit_coefficient = old.profit_coefficient !== undefined ? old.profit_coefficient : baseProfitCoeff;
          // 手工改过的子 SKU 保留, 自动生成的按父 SKU+序号 规则重新生成
          if (old.sku_manual && old.sku) item.sku = old.sku;
          if (old.ean && old.ean.trim()) item.ean = old.ean.trim();
          if (old.price_jpy) item.price_jpy = old.price_jpy;
          if (old.quantity) item.quantity = old.quantity;
          if (old.optimal_channel) item.optimal_channel = old.optimal_channel;
          if (old.optimal_freight) item.optimal_freight = old.optimal_freight;
          if (old.selected_channel) item.selected_channel = old.selected_channel;
          if (old.selected_freight) item.selected_freight = old.selected_freight;
          if (old.freights) item.freights = old.freights;
        }

        // 确保每个变体均具备有效合规的 EAN-13 条码
        if (!item.ean || item.ean.length !== 13) {
          item.ean = generateSingleEAN13();
        }

        // 实时核算运费比价与日元售价（默认选中最便宜渠道）
        const chosenChannel = (old && old.manually_selected) ? old.selected_channel : null;
        const pricingRes = calculateSkuPricingClient(
          item.length_cm,
          item.width_cm,
          item.height_cm,
          item.weight,
          item.purchase_price,
          item.profit_coefficient,
          chosenChannel
        );
        item.optimal_channel = pricingRes.optimalChannel;
        item.optimal_freight = pricingRes.optimalFreight;
        item.selected_channel = pricingRes.selectedChannel;
        item.selected_freight = pricingRes.selectedFreight;
        item.price_jpy = pricingRes.priceJpy;
        item.freights = pricingRes.freights;

        // 优先使用属性维度映射图片，若无则使用原有图片
        if (state.imageDimension === "color" && state.colorImages[item.color]) {
          item.main_image = state.colorImages[item.color];
        } else if (state.imageDimension === "size" && state.sizeImages[item.size]) {
          item.main_image = state.sizeImages[item.size];
        }

        return item;
      });

      // 保持两个输入框与全局缓存对齐
      const parentSkuInp = document.getElementById("parentSkuInput");
      const baseSkuInp = document.getElementById("baseSkuInput");
      if (baseSkuInp && !baseSkuInp.value && baseSku) baseSkuInp.value = baseSku;
      if (parentSkuInp && !parentSkuInp.value && baseSku) parentSkuInp.value = baseSku;
      window.lastParentSkuValue = (parentSkuInp?.value || baseSkuInp?.value || baseSku).trim();

      renderMatrixTable();
      renderAttrImageCards();
    }
  } catch (err) {
    console.error("生成矩阵失败:", err);
  }
}

function renderMatrixTable() {
  const tbody = document.getElementById("matrixTableBody");
  const countBadge = document.getElementById("variationCountBadge");
  if (!tbody) return;

  tbody.innerHTML = "";
  if (countBadge) countBadge.innerText = `${state.variations.length} 个组合`;

  if (state.variations.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td colspan="15" style="text-align:center; padding:36px; color:var(--text-muted);">
          暂无变体组合，请在上方【5. 变体属性设定】中输入颜色或尺寸选项自动生成
        </td>
      </tr>
    `;
    return;
  }

  state.variations.forEach((row, idx) => {
    const tr = document.createElement("tr");

    // 生成渠道下拉菜单 options（最低价在最顶部，默认选中最便宜的渠道，标记 (最便宜)）
    let channelOptionsHtml = `<option value="">未核算</option>`;
    if (row.freights && row.freights.length > 0) {
      const activeChannel = row.selected_channel || row.optimal_channel || row.freights[0].channel;
      const cheapestChannel = row.optimal_channel || row.freights[0].channel;
      channelOptionsHtml = row.freights.map(f => `
        <option value="${f.channel}" ${f.channel === activeChannel ? "selected" : ""}>
          ¥${f.cost} ${f.channel}${f.channel === cheapestChannel ? " (最便宜)" : ""}
        </option>
      `).join("");
    } else if (row.shipping_channel) {
      // 尺寸/重量超出所有渠道限制时无可用渠道，仍保留显示原保存的渠道，避免编辑时信息丢失
      channelOptionsHtml = `<option value="${row.shipping_channel}" selected>${row.shipping_channel} (尺寸/重量超出渠道限制)</option>`;
    }

    tr.innerHTML = `
      <td style="font-weight:600; color:var(--primary); text-align:center;">${idx + 1}</td>
      <td style="text-align:center;">
        <div class="img-slot" id="main_slot_${idx}" onclick="triggerUpload(${idx})" style="width:48px; height:48px; margin:0 auto;">
          ${row.main_image ? `<img src="${getImagePreviewUrl(row.main_image)}"><span class="img-slot-del" onclick="removeImg(event, ${idx})">&times;</span>` : `<span style="font-size:0.95rem;">📷</span><span class="img-slot-label" style="font-size:8px;">上传</span>`}
        </div>
      </td>
      <td style="text-align:center;"><span class="tag-badge" style="padding:2px 5px; font-size:0.78rem;">${row.color || "-"}</span></td>
      <td style="text-align:center;"><span class="tag-badge" style="background:#f3e8ff; color:#7e22ce; border-color:#e9d5ff; padding:2px 5px; font-size:0.78rem;">${row.size || "-"}</span></td>
      <td><input type="text" inputmode="decimal" class="table-input len-inp" placeholder="长" style="width:52px; text-align:center;" value="${row.length_cm || ""}" data-idx="${idx}"></td>
      <td><input type="text" inputmode="decimal" class="table-input width-inp" placeholder="宽" style="width:52px; text-align:center;" value="${row.width_cm || ""}" data-idx="${idx}"></td>
      <td><input type="text" inputmode="decimal" class="table-input height-inp" placeholder="高" style="width:52px; text-align:center;" value="${row.height_cm || ""}" data-idx="${idx}"></td>
      <td><input type="text" inputmode="decimal" class="table-input weight-inp" placeholder="重量" style="width:58px; text-align:center;" value="${row.weight ? row.weight : ""}" data-idx="${idx}"></td>
      <td><input type="text" inputmode="decimal" class="table-input purchase-price-inp ${row.purchase_price ? "" : "is-empty"}" placeholder="进价¥" style="width:68px; text-align:center; font-weight:600; color:#b45309;" value="${row.purchase_price ? row.purchase_price : ""}" data-idx="${idx}"></td>
      <td>
        <div style="display:flex; align-items:center; gap:3px; justify-content:center;">
          <input type="text" inputmode="decimal" class="table-input profit-coeff-inp" placeholder="系数" style="width:46px; text-align:center;" value="${row.profit_coefficient !== undefined ? row.profit_coefficient : 1.0}" data-idx="${idx}">
          <button type="button" class="row-fill-btn" tabindex="-1" onclick="applyBulkToRow(${idx})" title="把标题行的批量值填入本行（标题行为空则清空本行对应字段）">📥</button>
        </div>
      </td>
      <td style="text-align:center;">
        <select class="channel-select" id="channel_select_${idx}" data-idx="${idx}" onchange="handleChannelChange(${idx}, this.value)" onmouseenter="showChannelTooltip(event, this)" onmouseleave="hideSkuTooltip()" onfocus="showChannelTooltip(event, this)" onblur="hideSkuTooltip()">
          ${channelOptionsHtml}
        </select>
      </td>
      <td><input type="text" readonly class="table-input price-inp" id="price_inp_${idx}" style="width:75px; text-align:center; font-weight:700; color:var(--primary);" value="${row.price_jpy || ""}" data-idx="${idx}" title="由尺寸、重量、采购价与所选物流自动推导计算，不可手工修改"></td>
      <td><input type="text" inputmode="numeric" class="table-input qty-inp" style="width:52px; text-align:center;" value="${row.quantity !== undefined ? row.quantity : 40}" data-idx="${idx}"></td>
      <td style="text-align:center;">
        <div style="display:flex; align-items:center; gap:2px; justify-content:center;">
          <input type="text" class="table-input ean-inp" placeholder="EAN条码" value="${row.ean || ""}" style="width:75px; font-size:0.8rem; flex-shrink:1; min-width:0;" data-idx="${idx}" onmouseenter="showSkuTooltip(event, this.value)" onmouseleave="hideSkuTooltip()" onfocus="showSkuTooltip(event, this.value)" onblur="hideSkuTooltip()">
          <button type="button" tabindex="-1" onclick="regenerateChildSku(${idx})" title="重新生成该子SKU: 按「父SKU-序号」规则重置编码并生成新EAN条码" style="flex-shrink:0; width:22px; height:24px; padding:0; border:1px solid #cbd5e1; border-radius:4px; background:#f8fafc; color:#475569; font-size:0.7rem; cursor:pointer; line-height:1;">🔄</button>
        </div>
      </td>
      <td style="text-align:center;">
        <input type="text" class="table-input sku-inp" value="${row.sku || ""}" style="width:75px; font-size:0.8rem;" data-idx="${idx}" onmouseenter="showSkuTooltip(event, this.value)" onmouseleave="hideSkuTooltip()" onfocus="showSkuTooltip(event, this.value)" onblur="hideSkuTooltip()">
      </td>
    `;
    tbody.appendChild(tr);
  });

  // 绑定数据输入与价格实时联动事件
  tbody.querySelectorAll(".len-inp").forEach(inp => {
    inp.addEventListener("input", (e) => {
      const idx = e.target.dataset.idx;
      state.variations[idx].length_cm = parseFloat(e.target.value) || 0;
      recalcRowPricing(idx);
      syncPackageDimFromMaxVolumeSku();
    });
  });
  tbody.querySelectorAll(".width-inp").forEach(inp => {
    inp.addEventListener("input", (e) => {
      const idx = e.target.dataset.idx;
      state.variations[idx].width_cm = parseFloat(e.target.value) || 0;
      recalcRowPricing(idx);
      syncPackageDimFromMaxVolumeSku();
    });
  });
  tbody.querySelectorAll(".height-inp").forEach(inp => {
    inp.addEventListener("input", (e) => {
      const idx = e.target.dataset.idx;
      state.variations[idx].height_cm = parseFloat(e.target.value) || 0;
      recalcRowPricing(idx);
      syncPackageDimFromMaxVolumeSku();
    });
  });
  tbody.querySelectorAll(".weight-inp").forEach(inp => {
    inp.addEventListener("input", (e) => {
      const idx = e.target.dataset.idx;
      state.variations[idx].weight = parseFloat(e.target.value) || 0;
      recalcRowPricing(idx);
      syncPackageDimFromMaxVolumeSku();
    });
  });
  tbody.querySelectorAll(".purchase-price-inp").forEach(inp => {
    inp.addEventListener("input", (e) => {
      const idx = e.target.dataset.idx;
      state.variations[idx].purchase_price = parseFloat(e.target.value) || 0;
      e.target.classList.toggle("is-empty", !e.target.value.trim());
      recalcRowPricing(idx);
    });
  });
  tbody.querySelectorAll(".profit-coeff-inp").forEach(inp => {
    inp.addEventListener("input", (e) => {
      const idx = e.target.dataset.idx;
      state.variations[idx].profit_coefficient = parseFloat(e.target.value) || 1.0;
      recalcRowPricing(idx);
    });
    // 系数默认值为 1：清空后失焦自动恢复为 1
    inp.addEventListener("blur", (e) => {
      if (e.target.value.trim()) return;
      const idx = e.target.dataset.idx;
      e.target.value = "1";
      state.variations[idx].profit_coefficient = 1.0;
      recalcRowPricing(idx);
    });
  });
  tbody.querySelectorAll(".qty-inp").forEach(inp => {
    inp.addEventListener("input", (e) => state.variations[e.target.dataset.idx].quantity = parseInt(e.target.value, 10) || 0);
  });
  tbody.querySelectorAll(".sku-inp").forEach(inp => {
    inp.addEventListener("input", (e) => {
      const idx = e.target.dataset.idx;
      state.variations[idx].sku = e.target.value;
      // 标记为手工修改, 父 SKU 变更与矩阵重生成时不再自动覆盖
      state.variations[idx].sku_manual = true;
      if (globalTooltipEl && globalTooltipEl.style.display !== "none") {
        globalTooltipEl.innerText = e.target.value;
      }
    });
  });
  tbody.querySelectorAll(".ean-inp").forEach(inp => {
    inp.addEventListener("input", (e) => {
      const idx = e.target.dataset.idx;
      state.variations[idx].ean = e.target.value;
      if (globalTooltipEl && globalTooltipEl.style.display !== "none") {
        globalTooltipEl.innerText = e.target.value;
      }
    });
  });

  // 自动将变体SKU中体积最大的参数填入包装尺寸与包装重量
  syncPackageDimFromMaxVolumeSku();
}

/**
 * 自动计算并同步：将变体明细表中体积 (长x宽x高) 最大的 SKU 尺寸与重量填入产品包装属性
 */
function syncPackageDimFromMaxVolumeSku() {
  if (!state.variations || state.variations.length === 0) {
    syncCategoryDimensionDefaults();
    return;
  }

  let maxVol = -1;
  let maxVar = null;

  state.variations.forEach(v => {
    const len = parseFloat(v.length_cm) || 0;
    const wid = parseFloat(v.width_cm) || 0;
    const hgt = parseFloat(v.height_cm) || 0;
    const vol = len * wid * hgt;
    if (vol > maxVol) {
      maxVol = vol;
      maxVar = v;
    }
  });

  if (maxVar) {
    const pkgLenInp = document.getElementById("pkgLengthInput");
    const pkgWidthInp = document.getElementById("pkgWidthInput");
    const pkgHeightInp = document.getElementById("pkgHeightInput");
    const pkgWeightInp = document.getElementById("pkgWeightInput");

    if (pkgLenInp && maxVar.length_cm !== undefined && maxVar.length_cm > 0) {
      pkgLenInp.value = maxVar.length_cm;
    }
    if (pkgWidthInp && maxVar.width_cm !== undefined && maxVar.width_cm > 0) {
      pkgWidthInp.value = maxVar.width_cm;
    }
    if (pkgHeightInp && maxVar.height_cm !== undefined && maxVar.height_cm > 0) {
      pkgHeightInp.value = maxVar.height_cm;
    }
    if (pkgWeightInp && maxVar.weight !== undefined && maxVar.weight > 0) {
      pkgWeightInp.value = maxVar.weight;
    }
  }
  // 商品尺寸区块默认值同步 (多变体取最小尺寸)
  syncCategoryDimensionDefaults();
}

// ============================================================================
// 标题行批量取值：单行填入 / 整列批量填入 (含联动核算)
// ============================================================================
const BULK_FIELD_CONFIG = [
  { field: "length_cm", inputId: "bulkLenInput", label: "长(cm)" },
  { field: "width_cm", inputId: "bulkWidthInput", label: "宽(cm)" },
  { field: "height_cm", inputId: "bulkHeightInput", label: "高(cm)" },
  { field: "weight", inputId: "bulkWeightInput", label: "重量(kg)" },
  { field: "purchase_price", inputId: "bulkPurchasePriceInput", label: "采购价(¥)" },
  // 系数默认值为 1：留空/被清空时自动回退为 1，而不是清空
  { field: "profit_coefficient", inputId: "bulkProfitCoeffInput", label: "系数", defaultValue: 1 },
];

/**
 * 标题行批量输入框：设有默认值的字段（如系数）在清空失焦后自动恢复默认值
 */
function initBulkThInputs() {
  BULK_FIELD_CONFIG.forEach(cfg => {
    if (cfg.defaultValue === undefined) return;
    const inp = document.getElementById(cfg.inputId);
    if (!inp) return;
    inp.addEventListener("blur", () => {
      if (!inp.value.trim()) inp.value = cfg.defaultValue;
    });
  });
}

/**
 * 一键清空标题行所有批量输入框
 */
function clearAllBulkThInputs() {
  BULK_FIELD_CONFIG.forEach(cfg => {
    const inp = document.getElementById(cfg.inputId);
    if (!inp) return;
    // 设有默认值的字段（系数）清空后回退为默认值 1
    inp.value = cfg.defaultValue !== undefined ? cfg.defaultValue : "";
  });
  const firstInp = document.getElementById(BULK_FIELD_CONFIG[0].inputId);
  if (firstInp) firstInp.focus();
  showToast("🧹 已清空标题行全部批量输入框（系数保持默认 1）");
}

/**
 * 打开运费/售价试算：把标题行各批量输入框的值带入试算工具
 */
function openRowTrialCalc() {
  if (typeof PricingTool === "undefined") {
    showToast("试算组件未加载，请刷新页面", "error");
    return;
  }
  const val = (id) => {
    const raw = (document.getElementById(id)?.value ?? "").trim();
    const n = parseFloat(raw);
    return isNaN(n) ? undefined : n;
  };
  PricingTool.open({
    length: val("bulkLenInput"),
    width: val("bulkWidthInput"),
    height: val("bulkHeightInput"),
    weight: val("bulkWeightInput"),
    cost: val("bulkPurchasePriceInput"),
    coeff: val("bulkProfitCoeffInput")
  });
}

/**
 * 标题行利润系数步进：每次 ±0.1，最小 0（与试算页一致；只改批量框，需点 ⬇ 才批量填入）
 */
function stepBulkCoeff(delta) {
  const inp = document.getElementById("bulkProfitCoeffInput");
  if (!inp) return;
  let cur = parseFloat(inp.value);
  if (isNaN(cur)) cur = 1.0;
  inp.value = Math.max(0, Math.round((cur + delta) * 10) / 10);
}

/**
 * 读取标题行各列输入框的值（含空值；空值表示该字段应被清空）
 */
function getBulkThValues() {
  const values = {};
  BULK_FIELD_CONFIG.forEach(cfg => {
    const inp = document.getElementById(cfg.inputId);
    const raw = inp ? inp.value.trim() : "";
    // 空值：设有默认值的字段（系数）回退为默认值，其余字段表示赋空
    const emptyVal = cfg.defaultValue !== undefined ? cfg.defaultValue : "";
    if (raw === "") {
      values[cfg.field] = emptyVal;
      return;
    }
    const num = parseFloat(raw);
    values[cfg.field] = isNaN(num) ? emptyVal : num;
  });
  return values;
}

/**
 * 将 state 中某行的数值同步回该行的输入框（不重建整张表）
 */
function syncRowInputsFromState(idx) {
  const tbody = document.getElementById("matrixTableBody");
  const row = state.variations[idx];
  if (!tbody || !row) return;
  const tr = tbody.children[idx];
  if (!tr) return;

  const setVal = (selector, val) => {
    const el = tr.querySelector(selector);
    if (el) el.value = (val === undefined || val === null) ? "" : val;
  };

  setVal(".len-inp", row.length_cm || "");
  setVal(".width-inp", row.width_cm || "");
  setVal(".height-inp", row.height_cm || "");
  setVal(".weight-inp", row.weight || "");
  setVal(".purchase-price-inp", row.purchase_price || "");
  const ppEl = tr.querySelector(".purchase-price-inp");
  if (ppEl) ppEl.classList.toggle("is-empty", !(parseFloat(row.purchase_price) > 0));
  // 系数默认值为 1，空值一律回退为 1
  const coeffVal = (row.profit_coefficient !== undefined && row.profit_coefficient !== "" && row.profit_coefficient !== null)
    ? row.profit_coefficient : 1.0;
  setVal(".profit-coeff-inp", coeffVal);
}

/**
 * 行内填入：把标题行各列输入框的值写入该子 SKU 行对应字段；
 * 标题行某列输入框为空（或被清空）时，对应字段一并赋空。
 */
function applyBulkToRow(idx) {
  const row = state.variations[idx];
  if (!row) return;

  const values = getBulkThValues();
  const filled = [];
  const cleared = [];

  Object.keys(values).forEach(f => {
    const cfg = BULK_FIELD_CONFIG.find(c => c.field === f);
    if (values[f] === "") {
      row[f] = "";
      cleared.push(cfg.label);
    } else {
      row[f] = values[f];
      filled.push(`${cfg.label}=${values[f]}`);
    }
  });

  // 联动触发后续计算
  recalcRowPricing(idx);
  syncRowInputsFromState(idx);
  syncPackageDimFromMaxVolumeSku();

  const parts = [];
  if (filled.length) parts.push(`填入 ${filled.join(" / ")}`);
  if (cleared.length) parts.push(`清空 ${cleared.join(" / ")}`);
  showToast(`✅ 第 ${idx + 1} 行已更新：${parts.join("；")}`);
}

/**
 * 标题行批量填入：按本列表头输入框的值批量写入该列所有子 SKU；
 * 若表头输入框为空（或被清空），则清空该列所有子 SKU 的对应字段。
 */
function applyBulkColumnToAll(field, inputId) {
  const cfg = BULK_FIELD_CONFIG.find(c => c.field === field);
  if (!cfg) return;

  if (!state.variations || state.variations.length === 0) {
    showToast("暂无变体行，无法批量填入！", "warning");
    return;
  }

  const inp = document.getElementById(inputId);
  const raw = inp ? inp.value.trim() : "";
  const num = parseFloat(raw);
  // 设有默认值的字段（系数）留空时回退为默认值 1，其余字段留空表示清空该列
  const val = (raw === "" || isNaN(num))
    ? (cfg.defaultValue !== undefined ? cfg.defaultValue : "")
    : num;

  state.variations.forEach(v => { v[field] = val; });

  // 联动触发后续计算（逐行重算售价与物流渠道）
  state.variations.forEach((_, i) => recalcRowPricing(i));
  state.variations.forEach((_, i) => syncRowInputsFromState(i));
  syncPackageDimFromMaxVolumeSku();

  if (val === "") {
    showToast(`🧹 标题行【${cfg.label}】为空，已清空全部 ${state.variations.length} 行的该字段`);
  } else {
    showToast(`⚡ 已将【${cfg.label} = ${val}】批量填入全部 ${state.variations.length} 行并完成联动核算`);
  }
}

// ============================================================================
// Single Image Upload Handler per SKU, Attribute or Product Gallery
// ============================================================================
let currentUploadTargetIdx = null;

function triggerUpload(rowIdx) {
  currentUploadTargetIdx = rowIdx;
  currentAttrUploadKey = null;
  currentProductImgTargetSlot = null;
  const fileInput = document.getElementById("globalFileInput");
  if (!fileInput) return;
  fileInput.multiple = false;
  fileInput.click();
}

function removeImg(e, idx) {
  e.stopPropagation();
  state.variations[idx].main_image = "";
  renderMatrixTable();
}

async function handleFileSelect(e) {
  const files = e.target.files;
  if (!files || files.length === 0) return;

  // 图片大小限制: 单张不超过 5MB (与服务端一致)
  if (files[0].size > 5 * 1024 * 1024) {
    showToast(`图片「${files[0].name}」超过 5MB 上限，请压缩后再上传！`, "error");
    e.target.value = "";
    return;
  }

  const formData = new FormData();
  formData.append("file", files[0]);

  try {
    const res = await fetch("/api/upload/single", { method: "POST", body: formData });
    const data = await res.json();
    if (data.code === 0) {
      const savedPath = data.data.absolute_path;

      // 1. 产品主图与附图上传
      if (currentProductImgTargetSlot !== null) {
        const slot = currentProductImgTargetSlot;
        if (slot === 0) {
          state.productMainImage = savedPath;
          showToast("★ 产品主图上传成功！");
        } else {
          state.productExtraImages[slot - 1] = savedPath;
          showToast(`产品附图 ${slot} 上传成功！`);
        }
        renderProductGallery();
      }
      // 2. 按颜色/按尺寸维度图片上传
      else if (currentAttrUploadKey !== null) {
        const attrKey = currentAttrUploadKey;
        const isColor = (state.imageDimension === "color");

        if (isColor) {
          state.colorImages[attrKey] = savedPath;
          let syncCount = 0;
          state.variations.forEach(v => {
            if (v.color === attrKey) {
              v.main_image = savedPath;
              syncCount++;
            }
          });
          showToast(`已成功为【颜色: ${attrKey}】上传图片并同步应用至 ${syncCount} 个变体！`);
        } else {
          state.sizeImages[attrKey] = savedPath;
          let syncCount = 0;
          state.variations.forEach(v => {
            if (v.size === attrKey) {
              v.main_image = savedPath;
              syncCount++;
            }
          });
          showToast(`已成功为【尺寸: ${attrKey}】上传图片并同步应用至 ${syncCount} 个变体！`);
        }
        renderAttrImageCards();
        renderMatrixTable();
      }
      // 3. 单个变体 SKU 行上传
      else if (currentUploadTargetIdx !== null) {
        const rowIdx = currentUploadTargetIdx;
        state.variations[rowIdx].main_image = savedPath;
        showToast("单个变体图片上传成功！");
        renderMatrixTable();
      }
    } else {
      showToast(`上传失败: ${data.detail || data.msg || "接口异常"}`, "error");
    }
  } catch (err) {
    showToast(`上传异常: ${err.message}`, "error");
  }

  e.target.value = "";
}

// ============================================================================
// Save Product & Publish to Dianxiaomi
// ============================================================================
async function saveProduct() {
  // 标题修改后 AI 正在生成并联动改写字段(标题翻译/商品标识/标识英文翻译/父子SKU/五点描述)期间禁止提交
  if (isAiProcessing()) {
    showToast("AI 正在根据标题生成并联动修改内容，请等待处理完成后再保存！", "error");
    refreshSaveButtonLockState();
    return;
  }

  const store_account = document.getElementById("storeAccountSelect")?.value;
  const site = "日本";
  const parent_sku = document.getElementById("parentSkuInput")?.value.trim() || "";
  const manufacturer = document.getElementById("manufacturerInput")?.value.trim() || "";
  const title = document.getElementById("titleInput")?.value.trim();
  const title_translation = document.getElementById("titleTranslationInput")?.value.trim() || "";
  const product_identifier = document.getElementById("productIdentifierInput")?.value.trim() || "";
  const identifier_translation = document.getElementById("identifierTranslationInput")?.value.trim() || "";
  const sale_type = document.querySelector("input[name='saleTypeRadio']:checked")?.value || document.getElementById("saleTypeSelect")?.value || "variation";
  const variation_theme = document.getElementById("variationThemeSelect")?.value || "カラー/サイズ";

  // 产品属性
  const category_name = document.getElementById("categoryNameInput")?.value.trim() || "";
  // 分类已填写但属性还没加载完时，先补一次加载（拿到 node_path 才能带上属性）
  if ((category_name || categoryAttrState.node_path) && !categoryAttrState.groups.length) {
    try { await loadCategoryAttributes(true, categoryAttrState.node_path || ""); } catch (e) { console.warn("类目属性加载失败", e); }
  }
  const model_number = document.getElementById("modelNumberInput")?.value.trim() || "";
  const model_name = document.getElementById("modelNameInput")?.value.trim() || "";
  const item_length = parseFloat(document.getElementById("itemLengthInput")?.value) || 0;
  const item_width = parseFloat(document.getElementById("itemWidthInput")?.value) || 0;
  const item_height = parseFloat(document.getElementById("itemHeightInput")?.value) || 0;
  const item_dimension_unit = document.getElementById("itemDimUnitSelect")?.value || "cm";

  const package_length = parseFloat(document.getElementById("pkgLengthInput")?.value) || 0;
  const package_width = parseFloat(document.getElementById("pkgWidthInput")?.value) || 0;
  const package_height = parseFloat(document.getElementById("pkgHeightInput")?.value) || 0;
  const package_dimension_unit = document.getElementById("pkgDimUnitSelect")?.value || "cm";

  const package_weight = parseFloat(document.getElementById("pkgWeightInput")?.value) || 0;
  const package_weight_unit = document.getElementById("pkgWeightUnitSelect")?.value || "kg";

  const bullet_points = [];
  document.querySelectorAll(".bullet-point-inp").forEach(inp => {
    const v = inp.value.trim();
    if (v) bullet_points.push(v);
  });

  const chinese_translations = [];
  document.querySelectorAll(".bullet-point-cn-hint").forEach(el => {
    let txt = el.textContent.replace(/^🇨🇳\s*中文翻译参考[:：]?\s*/, "").trim();
    if (txt) chinese_translations.push(txt);
  });

  // 商品描述：值为 5 点描述的内容 (带序号, 每点一行)
  let description = document.getElementById("descriptionInput")?.value.trim() || "";
  if (!description && bullet_points.length > 0) {
    description = bullet_points.map((bp, i) => `${i + 1}. ${bp}`).join("\n");
  }

  // 关键词 Search Terms：内容为标题信息
  const search_terms = document.getElementById("searchTermsInput")?.value.trim() || title;
  const fulfillment_channel = document.getElementById("fulfillmentChannelSelect")?.value || "FBM";

  // 商品链接 (Amazon 前台链接 / 采购源链接)
  const amazon_link = document.getElementById("amazonLinkInput")?.value.trim() || "";
  const source_link = document.getElementById("sourceLinkInput")?.value.trim() || "";

  if (!store_account || !title) {
    showToast("请填写必填项：店铺账号与商品标题！", "error");
    return;
  }

  // 必填项校验: 商品标识英文翻译不能为空
  if (!identifier_translation) {
    showToast("请填写商品标识的英文翻译！", "error");
    const idTransInp = document.getElementById("identifierTranslationInput");
    if (idTransInp) {
      idTransInp.focus();
      idTransInp.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    return;
  }

  const validColors = getValidColors();
  const validSizes = getValidSizes();
  const colorJoined = validColors.join("-");
  const sizeJoined = validSizes.join("-");
  const imgDim = document.querySelector("input[name='imageDimensionRadio']:checked")?.value || state.imageDimension || "color";
  // 仅保留当前有效选项的图片映射：编辑时删除/清空属性选项后，避免旧选项的图片配置残留在详情页
  const validAttrKeys = imgDim === "size" ? validSizes : validColors;
  const varDimImages = Object.fromEntries(
    Object.entries(imgDim === "size" ? state.sizeImages : state.colorImages)
      .filter(([k]) => validAttrKeys.includes(k))
  );

  // 同步变体明细表中所有输入框与下拉选择框的最新值
  const tbody = document.getElementById("matrixTableBody");
  if (tbody) {
    const rows = tbody.querySelectorAll("tr");
    rows.forEach((tr, idx) => {
      if (state.variations[idx]) {
        const lenVal = tr.querySelector(".len-inp")?.value;
        const widthVal = tr.querySelector(".width-inp")?.value;
        const heightVal = tr.querySelector(".height-inp")?.value;
        const weightVal = tr.querySelector(".weight-inp")?.value;
        const purchaseVal = tr.querySelector(".purchase-price-inp")?.value;
        const coeffVal = tr.querySelector(".profit-coeff-inp")?.value;
        const channelVal = tr.querySelector(".channel-select")?.value;
        const skuVal = tr.querySelector(".sku-inp")?.value;
        const eanVal = tr.querySelector(".ean-inp")?.value;
        const priceVal = tr.querySelector(".price-inp")?.value;
        const qtyVal = tr.querySelector(".qty-inp")?.value;

        if (lenVal !== undefined) state.variations[idx].length_cm = parseFloat(lenVal) || 0;
        if (widthVal !== undefined) state.variations[idx].width_cm = parseFloat(widthVal) || 0;
        if (heightVal !== undefined) state.variations[idx].height_cm = parseFloat(heightVal) || 0;
        if (weightVal !== undefined) {
          state.variations[idx].weight = parseFloat(weightVal) || 0;
          state.variations[idx].weight_kg = parseFloat(weightVal) || 0;
        }
        if (purchaseVal !== undefined) state.variations[idx].purchase_price = parseFloat(purchaseVal) || 0;
        if (coeffVal !== undefined) state.variations[idx].profit_coefficient = parseFloat(coeffVal) || 1.0;
        if (channelVal) {
          state.variations[idx].selected_channel = channelVal;
          state.variations[idx].shipping_channel = channelVal;
        }
        if (skuVal !== undefined) state.variations[idx].sku = skuVal.trim();
        if (eanVal !== undefined) state.variations[idx].ean = eanVal.trim();
        if (priceVal !== undefined) state.variations[idx].price_jpy = parseFloat(priceVal) || 0;
        if (qtyVal !== undefined) state.variations[idx].quantity = parseInt(qtyVal, 10) || 0;
        state.variations[idx].variant_image = state.variations[idx].main_image || "";
      }
    });
  }

  const payload = {
    store_account,
    site,
    parent_sku,
    manufacturer,
    product_id_type: "EAN",
    product_id_value: "",
    title,
    title_translation,
    product_identifier,
    identifier_translation,
    brand: document.getElementById("brandInput")?.value.trim() || "",
    category_name,
    category_node_path: categoryAttrState.node_path || "",
    category_attrs: collectCategoryAttrs(),
    category_type: categoryAttrState.category?.productType || "LITTER_BOX",
    model_number,
    model_name,
    item_length,
    item_width,
    item_height,
    item_dimension_unit,
    package_length,
    package_width,
    package_height,
    package_dimension_unit,
    package_weight,
    package_weight_unit,
    main_image: state.productMainImage,
    extra_images: state.productExtraImages.filter(Boolean),
    sale_type,
    variation_theme,
    color_options: validColors,
    size_options: validSizes,
    variant_image_dimension: imgDim,
    variant_dimension_images: varDimImages,
    attributes: {
      color: validColors,
      size: validSizes,
      color_joined: colorJoined,
      size_joined: sizeJoined,
      color_images: imgDim === "color" ? varDimImages : {},
      size_images: imgDim === "size" ? varDimImages : {}
    },
    bullet_points,
    chinese_translations,
    description,
    search_terms,
    amazon_link,
    source_link,
    fulfillment_channel,
    variations: state.variations
  };

  try {
    const isEdit = (editingProductId !== null && editingProductId !== undefined);
    const apiUrl = isEdit ? `/api/products/${editingProductId}` : "/api/products";
    const method = isEdit ? "PUT" : "POST";
    const actionDesc = isEdit ? "修改" : "保存";
    const titleChanged = isEdit && (title || "").trim() !== originalEditTitle;

    showToast(`正在${actionDesc}商品数据到本地数据库并自动归档文件...`);
    const res = await fetch(apiUrl, {
      method: method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const result = await res.json();
    if (result.code === 0) {
      const productId = (result.data && result.data.id) ? result.data.id : (editingProductId || 1);
      const renameHint = titleChanged ? "，归档文件夹已按新标题重建并清理原文件夹" : "";
      showToast(`✅ 商品${actionDesc}成功${renameHint}！正在跳转商品管理列表...`);

      // 录入/编辑商品提交成功后，自动跳转到商品列表页面
      setTimeout(() => {
        window.location.href = "/list";
      }, 600);
    } else {
      showToast(`${actionDesc}失败: ${result.msg || result.detail || "请检查填写内容后重试"}`, "error");
    }
  } catch (err) {
    showToast(`系统异常: ${err.message}`, "error");
  }
}

/**
 * 编辑模式下的标题变更提示：标题已放开编辑，保存后系统会按新标题重建归档文件夹并清理原文件夹
 */
let originalEditTitle = "";

function updateTitleChangeBadge() {
  const badge = document.getElementById("titleEditLockBadge");
  if (!badge) return;
  const isEdit = (editingProductId !== null && editingProductId !== undefined);
  if (!isEdit) {
    badge.style.display = "none";
    return;
  }
  const cur = (document.getElementById("titleInput")?.value || "").trim();
  badge.style.display = "inline-block";
  if (cur !== originalEditTitle) {
    badge.textContent = "⚠️ 标题已修改，保存后将重命名归档文件夹并清理原文件夹";
    badge.style.color = "#b45309";
    badge.style.background = "#fffbeb";
    badge.style.borderColor = "#fde68a";
  } else {
    badge.textContent = "✏️ 标题可编辑（标题不可与其他商品重复）";
    badge.style.color = "#1d4ed8";
    badge.style.background = "#eff6ff";
    badge.style.borderColor = "#bfdbfe";
  }
}

/**
 * 编辑模式：加载已有商品的全部数据并自动回填至表单各卡片与状态树
 */
async function loadProductForEdit(productId) {
  window.isLoadingProductForEdit = true;
  try {
    const banner = document.getElementById("editModeBanner");
    const hint = document.getElementById("editModeHintText");
    if (banner) banner.style.display = "inline-flex";
    if (hint) hint.textContent = `正在加载商品 #${productId} 结构化数据...`;

    const res = await fetch(`/api/products/${productId}`);
    const result = await res.json();
    if (result.code !== 0 || !result.data) {
      showToast(`加载商品数据失败: ${result.msg || '商品不存在'}`, "error");
      if (hint) hint.textContent = `❌ 商品 #${productId} 加载失败`;
      return;
    }

    const p = result.data;
    if (hint) {
      hint.textContent = `商品 ID: #${p.id} | Parent SKU: ${p.parent_sku || p.sku || '-'} | 标题: ${p.title || '-'}`;
    }

    // 动态调整保存按钮文案 (编辑与新增统一显示「保存」)
    const saveBtn = document.getElementById("saveProductBtn");
    if (saveBtn) saveBtn.textContent = "保存";

    // 1. 店铺与基础配置
    const storeSel = document.getElementById("storeAccountSelect");
    if (storeSel && p.store_account) {
      storeSel.value = p.store_account;
    }
    const brandInp = document.getElementById("brandInput");
    if (brandInp) brandInp.value = p.brand || "";

    const titleInp = document.getElementById("titleInput");
    if (titleInp) {
      titleInp.value = p.title || "";
      // 编辑模式已放开标题：保存后按新标题重建归档文件夹，并自动清理原标题对应的文件夹
      titleInp.readOnly = false;
      titleInp.style.backgroundColor = "";
      titleInp.style.cursor = "";
      titleInp.title = "标题可自由修改；保存后将按新标题重建归档文件夹，原文件夹自动清理（标题不可与其他商品重复）";
      originalEditTitle = (p.title || "").trim();
      // 已录入内容的标题视为"已翻译过": 未改动标题时不触发自动级联, 避免误覆盖已保存的商品标识/翻译
      lastAutoTranslatedTitle = originalEditTitle;
      updateTitleChangeBadge();
      const transTitleBtn = document.getElementById("translateTitleBtn");
      if (transTitleBtn) {
        transTitleBtn.disabled = false;
        transTitleBtn.style.opacity = "";
        transTitleBtn.title = "重新调用本地 Ollama 翻译标题";
      }
    }

    const prodIdInp = document.getElementById("productIdentifierInput");
    if (prodIdInp) prodIdInp.value = p.product_identifier || "";
    const titleTransInp = document.getElementById("titleTranslationInput");
    if (titleTransInp) titleTransInp.value = p.title_translation || "";
    const idTransInp = document.getElementById("identifierTranslationInput");
    if (idTransInp) idTransInp.value = p.identifier_translation || "";

    const saleType = p.sale_type || "variation";
    const saleRadio = document.querySelector(`input[name='saleTypeRadio'][value='${saleType}']`);
    if (saleRadio) saleRadio.checked = true;

    // 2. 产品信息
    const parentSkuInp = document.getElementById("parentSkuInput");
    if (parentSkuInp) {
      const pSku = p.parent_sku || p.sku || "";
      parentSkuInp.value = pSku;
      parentSkuInp.dataset.baseSku = pSku;
      window.lastParentSkuValue = pSku;
    }
    const baseSkuInp = document.getElementById("baseSkuInput");
    if (baseSkuInp) baseSkuInp.value = p.parent_sku || p.sku || "";

    // 2.1 商品链接回填 (Amazon 链接 / 采购源链接) 并刷新平台识别徽章
    const amazonLinkInp = document.getElementById("amazonLinkInput");
    if (amazonLinkInp) amazonLinkInp.value = p.amazon_link || "";
    const sourceLinkInp = document.getElementById("sourceLinkInput");
    if (sourceLinkInp) sourceLinkInp.value = p.source_link || "";
    updateSourceLinkBadge();

    // 3. 产品属性
    const categoryNameInp = document.getElementById("categoryNameInput");
    if (categoryNameInp) categoryNameInp.value = p.category_name || "";
    // 编辑模式：按库里的类目节点加载属性并回填（比按名称匹配更稳）
    if (p.category_node_path || (p.category_name || "").trim()) {
      loadCategoryAttributes(true, p.category_node_path || "")
        .then(() => setCategoryAttrValues(p.category_attrs || {}));
    }
    const modelNumInp = document.getElementById("modelNumberInput");
    if (modelNumInp) modelNumInp.value = p.model_number || "";
    const modelNameInp = document.getElementById("modelNameInput");
    if (modelNameInp) modelNameInp.value = p.model_name || "";

    const itemLenInp = document.getElementById("itemLengthInput");
    if (itemLenInp) itemLenInp.value = p.item_length || "";
    const itemWidthInp = document.getElementById("itemWidthInput");
    if (itemWidthInp) itemWidthInp.value = p.item_width || "";
    const itemHeightInp = document.getElementById("itemHeightInput");
    if (itemHeightInp) itemHeightInp.value = p.item_height || "";
    const itemDimUnitSel = document.getElementById("itemDimUnitSelect");
    if (itemDimUnitSel && (p.item_dim_unit || p.item_dimension_unit)) {
      itemDimUnitSel.value = p.item_dim_unit || p.item_dimension_unit;
    }

    const pkgLenInp = document.getElementById("pkgLengthInput");
    if (pkgLenInp) pkgLenInp.value = p.package_length || "";
    const pkgWidthInp = document.getElementById("pkgWidthInput");
    if (pkgWidthInp) pkgWidthInp.value = p.package_width || "";
    const pkgHeightInp = document.getElementById("pkgHeightInput");
    if (pkgHeightInp) pkgHeightInp.value = p.package_height || "";
    const pkgDimUnitSel = document.getElementById("pkgDimUnitSelect");
    if (pkgDimUnitSel && (p.package_dim_unit || p.package_dimension_unit)) {
      pkgDimUnitSel.value = p.package_dim_unit || p.package_dimension_unit;
    }

    const pkgWeightInp = document.getElementById("pkgWeightInput");
    if (pkgWeightInp) pkgWeightInp.value = p.package_weight || "";
    const pkgWeightUnitSel = document.getElementById("pkgWeightUnitSelect");
    if (pkgWeightUnitSel && p.package_weight_unit) {
      pkgWeightUnitSel.value = p.package_weight_unit;
    }

    // 4. 图片回填
    state.productMainImage = p.main_image || "";
    state.productExtraImages = Array.isArray(p.extra_images) ? [...p.extra_images] : [];
    renderProductGallery();

    // 5. 变体属性设定 (颜色 & 尺寸)
    const varThemeSel = document.getElementById("variationThemeSelect");
    if (varThemeSel && p.variation_theme) {
      varThemeSel.value = p.variation_theme;
    }

    const colors = Array.isArray(p.color_options) && p.color_options.length > 0 ? p.color_options : (p.attributes?.color || []);
    const sizes = Array.isArray(p.size_options) && p.size_options.length > 0 ? p.size_options : (p.attributes?.size || []);

    state.colorInputs = colors.length > 0 ? [...colors] : ["", "", "", "", ""];
    while (state.colorInputs.length < 5) state.colorInputs.push("");

    state.sizeInputs = sizes.length > 0 ? [...sizes] : ["", "", "", "", ""];
    while (state.sizeInputs.length < 5) state.sizeInputs.push("");

    // 6. 变体图片录入维度与映射
    const hasSizeImgs = p.attributes?.size_images && Object.keys(p.attributes.size_images).length > 0;
    state.imageDimension = p.variant_image_dimension || (hasSizeImgs ? "size" : "color");
    const dimRadio = document.querySelector(`input[name='imageDimensionRadio'][value='${state.imageDimension}']`);
    if (dimRadio) dimRadio.checked = true;

    state.colorImages = {};
    state.sizeImages = {};
    const dimImgs = p.variant_dimension_images || (state.imageDimension === "size" ? (p.attributes?.size_images || {}) : (p.attributes?.color_images || {}));
    if (state.imageDimension === "color") {
      state.colorImages = { ...dimImgs, ...(p.attributes?.color_images || {}) };
    } else {
      state.sizeImages = { ...dimImgs, ...(p.attributes?.size_images || {}) };
    }

    updateColorBoxes(true);
    updateSizeBoxes(true);

    // 7. 变体明细矩阵数据精准回填
    if (Array.isArray(p.variations) && p.variations.length > 0) {
      state.variations = p.variations.map(v => ({
        sku: v.sku || "",
        ean: v.ean || "",
        color: v.color || "",
        size: v.size || "",
        length_cm: v.length_cm || 0,
        width_cm: v.width_cm || 0,
        height_cm: v.height_cm || 0,
        weight: v.weight_kg !== undefined ? v.weight_kg : (v.weight || 0),
        weight_kg: v.weight_kg !== undefined ? v.weight_kg : (v.weight || 0),
        purchase_price: v.purchase_price !== undefined ? v.purchase_price : 50.0,
        profit_coefficient: v.profit_coefficient !== undefined ? v.profit_coefficient : 1.0,
        selected_channel: v.shipping_channel || v.selected_channel || v.optimal_channel || "",
        shipping_channel: v.shipping_channel || v.selected_channel || v.optimal_channel || "",
        optimal_channel: v.optimal_channel || "",
        optimal_freight: v.optimal_freight || 0,
        price_jpy: v.price_jpy || 0,
        quantity: v.quantity !== undefined ? v.quantity : 40,
        main_image: v.variant_image || v.main_image || "",
        variant_image: v.variant_image || v.main_image || "",
        condition: v.condition || "新品",
        description: v.description || "",
        // 标记为"用户已手动选择渠道"，重算时优先沿用原渠道而不是直接切到最便宜
        manually_selected: !!(v.shipping_channel || v.selected_channel)
      }));

      // 基于回填的尺寸/重量/采购价/系数重新核算物流渠道与日元售价：
      // 否则 freights 为空，快递列只会显示「未核算」（调整 SKU 等操作后也一直不显示）
      state.variations.forEach((_, i) => recalcRowPricing(i));
    }

    renderAttrImageCards();
    renderMatrixTable();
    syncPackageDimFromMaxVolumeSku();

    // 8. 描述信息
    const descInp = document.getElementById("descriptionInput");
    if (descInp) descInp.value = p.description || "";

    const bullets = Array.isArray(p.bullet_points) ? p.bullet_points : [];
    const trans = Array.isArray(p.chinese_translations) ? p.chinese_translations : [];
    if (bullets.length > 0) {
      populateBulletPoints(bullets, trans);
    }

    // 9. 运输信息
    const fulfillSel = document.getElementById("fulfillmentChannelSelect");
    if (fulfillSel && p.fulfillment_channel) {
      fulfillSel.value = p.fulfillment_channel;
    }

    // 10. 关键词
    const searchTermsInp = document.getElementById("searchTermsInput");
    if (searchTermsInp) {
      searchTermsInp.value = p.search_terms || "";
    }

    showToast(`✅ 已成功加载商品 #${productId} 的全部数据，可直接修改！`);
  } catch (err) {
    console.error("加载商品编辑数据异常:", err);
    showToast(`加载商品异常: ${err.message}`, "error");
  } finally {
    window.isLoadingProductForEdit = false;
  }
}

/**
 * 通用提取器：从文本中提取任意数量 & 构成的分隔区间 (如 &&&&&&&&& 或 &&&&&&&&&&&&&&&&&&&)
 * 并提取对应的中文翻译段落
 */
function extractAmpersandSection(text) {
  if (!text) return { extractedText: "", bullets: [], chineseTranslations: [] };

  let bullets = [];
  let chineseTranslations = [];

  // 提取中文翻译
  if (text.includes("中文翻译") || text.includes("二、") || text.includes("翻訳")) {
    const parts = text.split(/二[、.·\s]*中文翻译|中文翻译|二、|翻訳/);
    if (parts.length > 1) {
      const cnPart = parts[1];
      const cnLines = cnPart.split(/\r?\n/).map(l => l.trim()).filter(l => l && !l.startsWith("&") && !l.startsWith("-") && !l.startsWith("="));
      chineseTranslations = cnLines.map(l => l.replace(/^\d+[\.、\s\-]+/, "").trim()).filter(Boolean);
    }
  }

  // 1. 如果包含 & 标记
  if (text.includes("&")) {
    const rawLines = text.split(/\r?\n/).map(l => l.trim());
    const extracted = [];
    let insideAmp = false;
    let foundAmp = false;

    for (const line of rawLines) {
      // 只要包含 2 个及以上连续/夹带空格的 & 即视作分隔行
      const stripped = line.replace(/\s+/g, '');
      if (/^&{2,}$/.test(stripped)) {
        if (!insideAmp) {
          insideAmp = true;
          foundAmp = true;
          continue;
        } else {
          insideAmp = false;
          break; // 遇到闭合标记，提取结束
        }
      }

      if (insideAmp && line) {
        extracted.push(line);
      }
    }

    if (foundAmp && extracted.length > 0) {
      bullets = extracted.map(l => l.replace(/^\d+[\.、\s\-]+/, "").trim()).filter(Boolean);
      const numberedText = bullets.map((b, idx) => `${idx + 1}. ${b}`).join("\n");
      return {
        extractedText: numberedText,
        bullets: bullets,
        chineseTranslations: chineseTranslations
      };
    }
  }

  // 2. 备选：若未找到 & 标记，根据 "一、日文版" 和 "二、中文翻译" 截取
  if (text.includes("日文版") || text.includes("日本語版")) {
    const rawLines = text.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
    const extracted = [];
    let inJpSection = false;

    for (const rLine of rawLines) {
      if (rLine.includes("日文版") || rLine.includes("日本語版")) {
        inJpSection = true;
        continue;
      }
      if (rLine.includes("中文翻译") || rLine.includes("二、") || rLine.includes("翻訳")) {
        inJpSection = false;
        break;
      }
      if (inJpSection) {
        if (rLine.startsWith("&") || rLine.startsWith("-") || rLine.startsWith("=") || rLine.startsWith("*")) continue;
        extracted.push(rLine);
      }
    }

    if (extracted.length > 0) {
      bullets = extracted.map(l => l.replace(/^\d+[\.、\s\-]+/, "").trim()).filter(Boolean);
      const numberedText = bullets.map((b, idx) => `${idx + 1}. ${b}`).join("\n");
      return {
        extractedText: numberedText,
        bullets: bullets,
        chineseTranslations: chineseTranslations
      };
    }
  }

  // 3. 备选：普通多行文本
  const cleanLines = text.split(/\r?\n/).map(l => l.trim()).filter(l => l && !l.startsWith("&") && !l.startsWith("-"));
  bullets = cleanLines.map(l => l.replace(/^\d+[\.、\s\-]+/, "").trim()).filter(Boolean);
  const numberedText = bullets.map((b, idx) => `${idx + 1}. ${b}`).join("\n");
  return {
    extractedText: numberedText,
    bullets: bullets,
    chineseTranslations: chineseTranslations
  };
}

function syncBulletPointsFromDescription() {
  const descInp = document.getElementById("descriptionInput");
  const container = document.getElementById("bulletPointsContainer");
  if (!descInp || !container) return;

  const rawText = descInp.value || "";

  // 1. 若商品描述内容为空，立刻清空下方全部五点描述！
  if (!rawText.trim()) {
    populateBulletPoints([]);
    return;
  }

  const parsed = extractAmpersandSection(rawText);

  // 如果粘贴进来的内容包含外层包装结构，则净化商品描述框只保留核心 5 点日文 (带 1.2.3. 序号)
  if (rawText.includes("&") || rawText.includes("日文版") || rawText.includes("中文翻译")) {
    if (parsed.extractedText && parsed.extractedText !== rawText) {
      descInp.value = parsed.extractedText;
    }
  }

  populateBulletPoints(parsed.bullets, parsed.chineseTranslations || []);
}

function reindexBulletPoints() {
  const container = document.getElementById("bulletPointsContainer");
  if (!container) return;
  const items = container.querySelectorAll(".bullet-point-item");
  items.forEach((item, idx) => {
    const numSpan = item.querySelector(".bullet-point-row span:first-child");
    const inp = item.querySelector(".bullet-point-inp");
    if (numSpan) numSpan.textContent = `${idx + 1}.`;
    if (inp) inp.placeholder = `Bullet Point ${idx + 1}`;
  });
}

function initBulletPointsManager() {
  const descInp = document.getElementById("descriptionInput");
  const addBtn = document.getElementById("addBulletPointBtn");
  const container = document.getElementById("bulletPointsContainer");

  // 输入或粘贴商品描述后，实时自动提取填入下方五点描述；清空时同步清空
  if (descInp) {
    descInp.addEventListener("input", syncBulletPointsFromDescription);
    descInp.addEventListener("change", syncBulletPointsFromDescription);
    descInp.addEventListener("paste", () => {
      setTimeout(syncBulletPointsFromDescription, 60);
    });
  }

  if (addBtn && container) {
    addBtn.addEventListener("click", () => {
      const currentCount = container.querySelectorAll(".bullet-point-item").length;
      if (currentCount >= 10) {
        showToast("最多添加 10 条 Bullet Point！", "error");
        return;
      }
      const item = document.createElement("div");
      item.className = "bullet-point-item";
      item.style.cssText = "display:flex; flex-direction:column; gap:4px;";
      item.innerHTML = `
        <div class="bullet-point-row" style="display:flex; gap:8px; align-items:center;">
          <span style="font-size:0.8rem; font-weight:600; color:var(--text-muted); width:20px;">${currentCount + 1}.</span>
          <input type="text" class="form-input bullet-point-inp" placeholder="Bullet Point ${currentCount + 1}">
          <span style="cursor:pointer; color:var(--danger); font-size:1.1rem; font-weight:bold;" title="删除" onclick="this.closest('.bullet-point-item').remove(); reindexBulletPoints();">&times;</span>
        </div>
        <div class="bullet-point-cn-hint" style="margin-left:28px; font-size:0.78rem; color:#475569; background:#f8fafc; border:1px dashed #cbd5e1; border-radius:4px; padding:3px 8px; display:flex; align-items:center; gap:6px;">
          <span style="color:#6366f1; font-weight:600; font-size:0.75rem; flex-shrink:0;">🇨🇳 中文翻译参考:</span>
          <span class="cn-text" style="color:var(--text-muted); line-height:1.4;">(暂无翻译)</span>
        </div>
      `;
      container.appendChild(item);
      reindexBulletPoints();
    });
  }

  // 页面初始根据商品描述自动拆分联动一次
  syncBulletPointsFromDescription();
}

function initKeywordsManager() {
  const titleInp = document.getElementById("titleInput");
  const termsInp = document.getElementById("searchTermsInput");
  if (titleInp && termsInp) {
    termsInp.value = titleInp.value;
    titleInp.addEventListener("input", () => {
      termsInp.value = titleInp.value;
    });
  }
  // 标题自动级联: 输入停顿 1.2s 自动触发, 失焦时若标题已变化则立即触发
  // 新增/编辑模式一致生效: 标题变更后自动重新翻译并联动改写商品标识、标识英文翻译与父子 SKU
  if (titleInp) {
    titleInp.addEventListener("input", scheduleAutoTranslateTitle);
    titleInp.addEventListener("blur", () => {
      const title = titleInp.value.trim();
      if (title && title !== lastAutoTranslatedTitle) {
        clearTimeout(autoTranslateTimer);
        runTitleAiCascade(title);
      }
    });
  }
}

/**
 * 本地 Ollama AI 级联处理: 标题翻译 -> 商品标识提炼 -> 商品标识英文翻译
 * @param {string} mode   title_translation | identifier | identifier_translation
 * @param {string} btnId  触发按钮 id
 * @param {string} inpId  结果回填输入框 id
 * @param {string} source 源文本 (title_translation 用产品标题, 其余用上游字段内容)
 * @param {string} emptyHint 源文本为空时的提示
 */
// 同一按钮同时只允许一个 AI 请求, 防止并发覆盖按钮文案导致卡在"处理中"
const aiBusyButtons = new Set();

// ============================================================================
// AI 联动处理状态: 标题 AI 级联(含等待中的防抖定时器)与任意 AI 调用进行期间,
// 禁止提交保存, 避免把"字段仍被模型改写中"的半成品数据写入数据库
// ============================================================================
let aiPendingCount = 0;         // 进行中的 AI 调用数量
let autoCascadePending = false; // 标题自动级联的防抖等待期 (已输入但尚未发起调用)

function isAiProcessing() {
  return aiPendingCount > 0 || autoCascadePending;
}

/** 依据 AI 处理状态锁定/解锁保存按钮 */
function refreshSaveButtonLockState() {
  const saveBtn = document.getElementById("saveProductBtn");
  if (!saveBtn) return;
  if (isAiProcessing()) {
    if (!saveBtn.disabled) {
      saveBtn.disabled = true;
      saveBtn.textContent = "⏳ AI 联动处理中...";
      saveBtn.style.opacity = "0.6";
      saveBtn.style.cursor = "not-allowed";
      saveBtn.title = "AI 正在根据标题生成并联动修改内容，处理完成后才能保存";
    }
  } else if (saveBtn.disabled) {
    saveBtn.disabled = false;
    saveBtn.textContent = "保存";
    saveBtn.style.opacity = "";
    saveBtn.style.cursor = "";
    saveBtn.title = "";
  }
}

async function runAiTextProcess(mode, btnId, inpId, source, emptyHint) {
  if (!source || !source.trim()) {
    showToast(emptyHint, "error");
    return false;
  }
  const btn = document.getElementById(btnId);
  const inp = document.getElementById(inpId);
  if (!btn || !inp) return false;
  if (aiBusyButtons.has(btnId)) return false;

  aiBusyButtons.add(btnId);
  aiPendingCount += 1;
  refreshSaveButtonLockState();
  const originalText = btn.textContent;
  btn.disabled = true;
  btn.textContent = "⏳ 处理中...";
  try {
    const res = await fetch("/api/products/extract-identifier", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode, title: source, content: source })
    });
    const result = await res.json();
    if (result.code === 0 && result.data?.result) {
      inp.value = result.data.result;
      // 程序赋值不触发 input 事件, 手动派发以驱动 Parent SKU 等下游联动
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      showToast(`🤖 AI 处理完成: ${result.data.result}`);
      return true;
    }
    showToast(`AI 处理失败: ${result.detail || result.msg || "未知错误"}`, "error");
    return false;
  } catch (err) {
    showToast(`AI 处理异常: ${err.message}`, "error");
    return false;
  } finally {
    aiBusyButtons.delete(btnId);
    aiPendingCount = Math.max(0, aiPendingCount - 1);
    refreshSaveButtonLockState();
    btn.disabled = false;
    btn.textContent = originalText;
  }
}

// 标题自动翻译: 输入停顿或失焦后自动触发 (标题变化时才重新翻译)
let autoTranslateTimer = null;
let lastAutoTranslatedTitle = "";

/**
 * 输入标题后全自动级联: 标题翻译 -> 商品标识提炼 -> 商品标识英文翻译
 */
async function runTitleAiCascade(title) {
  // 整个级联 (含五点描述生成) 期间保持"AI 处理中", 全程禁止提交保存
  autoCascadePending = false;
  aiPendingCount += 1;
  refreshSaveButtonLockState();
  try {
    const ok1 = await runAiTextProcess(
      "title_translation", "translateTitleBtn", "titleTranslationInput",
      title, "请先填写产品标题，再进行 AI 翻译！"
    );
    if (!ok1) return;
    lastAutoTranslatedTitle = title;

    const translation = document.getElementById("titleTranslationInput")?.value.trim() || "";
    const ok2 = await runAiTextProcess(
      "identifier", "extractIdentifierBtn", "productIdentifierInput",
      translation, "请先完成标题翻译，再提炼商品标识！"
    );
    if (!ok2) return;

    const identifier = document.getElementById("productIdentifierInput")?.value.trim() || "";
    await runAiTextProcess(
      "identifier_translation", "translateIdentifierBtn", "identifierTranslationInput",
      identifier, "请先填写商品标识，再翻译成英文！"
    );

    // 标题级联完成后, 仅当系统管理配置中开启了「是否5点描述通过大模型生成」时, 才自动调用大模型生成五点描述
    // 必须 await: 五点描述生成同样会改写表单字段, 完成前不允许提交
    if (state.aiConfig?.generate_bullets_enabled) {
      await autoGenerateBullets(title);
    } else {
      console.log("五点描述大模型生成未开启 (系统管理中配置为否)，跳过生成");
    }
  } finally {
    aiPendingCount = Math.max(0, aiPendingCount - 1);
    refreshSaveButtonLockState();
  }
}

/**
 * 输入标题后自动调用大模型生成日文五点描述并回填 (提示词同 DeepSeek 助手)
 * 仅在系统管理开启「是否5点描述通过大模型生成」时调用
 * 生成来源 (本地 Ollama / 公共 API) 由管理台「AI 大模型配置」决定
 */
async function autoGenerateBullets(title) {
  if (!title || !title.trim()) return;
  // 校验配置: 只有系统管理中开启「是否5点描述通过大模型生成」时才执行
  if (!state.aiConfig?.generate_bullets_enabled) {
    return;
  }
  try {
    // 调用后端: 后端按管理台配置的来源 (local/public) 生成
    const res = await fetch("/api/products/generate-bullets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title })
    });
    const result = await res.json();
    if (result.code !== 0 || !result.data?.raw) {
      showToast(`五点描述生成失败: ${result.detail || result.msg || "未知错误"}`, "error");
      return;
    }

    // 3. 解析并回填 (复用 DeepSeek 回答的解析逻辑)
    const parsed = extractAmpersandSection(result.data.raw);
    if (parsed.extractedText && parsed.bullets.length >= 2) {
      const descInp = document.getElementById("descriptionInput");
      if (descInp) descInp.value = parsed.extractedText;
      populateBulletPoints(parsed.bullets, parsed.chineseTranslations || []);
      showToast(`🎉 AI 已自动生成 ${parsed.bullets.length} 条五点描述！`);
    } else {
      showToast("AI 生成结果解析失败，请检查五点描述区域或手动生成", "error");
    }
  } catch (err) {
    showToast(`五点描述自动生成异常: ${err.message}`, "error");
  }
}

/**
 * 描述信息「⚡ 自动生成」按钮:
 * 1. 复用「✨ 生成提示词」按钮同一份提示词 (fetchBulletsPrompt → /api/products/ai-prompt)
 * 2. 后端用该提示词调用 WorkBuddy 大模型生成 5 条日文五点描述，并逐条翻译成中文
 * 3. 回填商品描述、五点描述输入框与中文翻译参考栏；生成期间禁止保存
 */
async function autoGenerateBulletsWorkBuddy() {
  const title = (document.getElementById("titleInput")?.value || "").trim();
  if (!title) {
    showToast("请先填写产品标题，再使用自动生成！", "error");
    return;
  }
  const btn = document.getElementById("autoGenerateBulletsBtn");
  if (btn && btn.disabled) return;

  // 使用「生成提示词」按钮同款提示词
  const promptText = await fetchBulletsPrompt();
  if (!promptText) return;

  const originalText = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⏳ 生成中...";
  }
  aiPendingCount += 1;
  refreshSaveButtonLockState();
  try {
    const res = await fetch("/api/products/generate-bullets-auto", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title, prompt: promptText })
    });
    const result = await res.json();
    const bullets = Array.isArray(result.data?.bullets) ? result.data.bullets : [];
    if (result.code !== 0 || bullets.length === 0) {
      showToast(`自动生成失败: ${result.detail || result.msg || "未知错误"}`, "error");
      return;
    }
    const chinese = Array.isArray(result.data?.chinese_translations) ? result.data.chinese_translations : [];

    const descInp = document.getElementById("descriptionInput");
    if (descInp) descInp.value = bullets.map((b, i) => `${i + 1}. ${b}`).join("\n");
    populateBulletPoints(bullets, chinese);
    showToast(`🎉 已自动生成 ${bullets.length} 条五点描述，并逐条翻译成中文！`);
  } catch (err) {
    showToast(`自动生成异常: ${err.message}`, "error");
  } finally {
    aiPendingCount = Math.max(0, aiPendingCount - 1);
    refreshSaveButtonLockState();
    if (btn) {
      btn.disabled = false;
      btn.textContent = originalText;
    }
  }
}

function scheduleAutoTranslateTitle() {
  const title = document.getElementById("titleInput")?.value.trim() || "";
  if (!title || title === lastAutoTranslatedTitle) return;
  clearTimeout(autoTranslateTimer);
  // 防抖等待期同样视为"AI 处理中", 避免在等待期内抢先提交(提交后紧跟着被模型改写)
  autoCascadePending = true;
  refreshSaveButtonLockState();
  autoTranslateTimer = setTimeout(() => {
    const t = document.getElementById("titleInput")?.value.trim() || "";
    if (!t || t === lastAutoTranslatedTitle) {
      autoCascadePending = false;
      refreshSaveButtonLockState();
      return;
    }
    runTitleAiCascade(t);
  }, 1200);
}

function translateTitle() {
  const title = document.getElementById("titleInput")?.value.trim() || "";
  runTitleAiCascade(title);
}

function extractProductIdentifier() {
  const translation = document.getElementById("titleTranslationInput")?.value.trim() || "";
  runAiTextProcess("identifier", "extractIdentifierBtn", "productIdentifierInput", translation, "请先完成标题翻译，再提炼商品标识！");
}

function translateIdentifier() {
  const identifier = document.getElementById("productIdentifierInput")?.value.trim() || "";
  runAiTextProcess("identifier_translation", "translateIdentifierBtn", "identifierTranslationInput", identifier, "请先填写商品标识，再翻译成英文！");
}

/**
 * 从后端获取五点描述提示词 (与「📝 查看提示词」及自动生成共用同一模板, 后端为唯一来源)
 */
async function fetchBulletsPrompt() {
  const title = (document.getElementById("titleInput")?.value || "").trim();
  if (!title) {
    showToast("请先填写产品标题，再使用提示词功能！", "error");
    return null;
  }
  try {
    const res = await fetch("/api/products/ai-prompt", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: "bullets", title })
    });
    const result = await res.json();
    if (result.code === 0 && result.data?.prompt) return result.data.prompt;
    showToast(result.detail || result.msg || "获取提示词失败", "error");
  } catch (e) {
    showToast("获取提示词失败: " + e.message, "error");
  }
  return null;
}

/**
 * 将提取出来的多条 Bullet Points 及中文翻译直接整齐填入下方 5 点描述各输入框与参考栏
 */
function populateBulletPoints(bullets, chineseTranslations = []) {
  const container = document.getElementById("bulletPointsContainer");
  if (!container) return;

  const validBullets = Array.isArray(bullets) ? bullets : [];
  const validCn = Array.isArray(chineseTranslations) ? chineseTranslations : [];

  // 若为空列表，立刻清空所有五点描述输入框与中文参考
  if (validBullets.length === 0) {
    container.querySelectorAll(".bullet-point-inp").forEach(inp => {
      inp.value = "";
    });
    container.querySelectorAll(".cn-text").forEach(el => {
      el.textContent = "(暂无翻译)";
      el.style.color = "var(--text-muted)";
    });
    return;
  }

  const neededRows = Math.max(5, Math.min(validBullets.length, 10));
  let currentItems = container.querySelectorAll(".bullet-point-item");

  while (currentItems.length < neededRows) {
    const nextIdx = currentItems.length + 1;
    const item = document.createElement("div");
    item.className = "bullet-point-item";
    item.style.cssText = "display:flex; flex-direction:column; gap:4px;";
    item.innerHTML = `
      <div class="bullet-point-row" style="display:flex; gap:8px; align-items:center;">
        <span style="font-size:0.8rem; font-weight:600; color:var(--text-muted); width:20px;">${nextIdx}.</span>
        <input type="text" class="form-input bullet-point-inp" placeholder="Bullet Point ${nextIdx}">
        <span style="cursor:pointer; color:var(--danger); font-size:1.1rem; font-weight:bold;" title="删除" onclick="this.closest('.bullet-point-item').remove(); reindexBulletPoints();">&times;</span>
      </div>
      <div class="bullet-point-cn-hint" style="margin-left:28px; font-size:0.78rem; color:#475569; background:#f8fafc; border:1px dashed #cbd5e1; border-radius:4px; padding:3px 8px; display:flex; align-items:center; gap:6px;">
        <span style="color:#6366f1; font-weight:600; font-size:0.75rem; flex-shrink:0;">🇨🇳 中文翻译参考:</span>
        <span class="cn-text" style="color:var(--text-muted); line-height:1.4;">(暂无翻译)</span>
      </div>
    `;
    container.appendChild(item);
    currentItems = container.querySelectorAll(".bullet-point-item");
  }

  currentItems.forEach((item, idx) => {
    const inp = item.querySelector(".bullet-point-inp");
    const cnEl = item.querySelector(".cn-text");

    if (inp) {
      inp.value = (idx < validBullets.length) ? validBullets[idx] : "";
    }
    if (cnEl) {
      if (idx < validCn.length && validCn[idx]) {
        cnEl.textContent = validCn[idx];
        cnEl.style.color = "#0f172a";
      } else {
        cnEl.textContent = "(暂无翻译)";
        cnEl.style.color = "var(--text-muted)";
      }
    }
  });

  reindexBulletPoints();
}

function initAiPromptAssistant() {
  const genBtn = document.getElementById("generatePromptBtn");
  if (genBtn) {
    genBtn.addEventListener("click", async () => {
      const promptText = await fetchBulletsPrompt();
      if (!promptText) return;
      copyTextToClipboard(promptText, true);
    });
  }

  // ⚡ 自动生成按钮: 用同一份提示词调用 WorkBuddy 生成 5 点描述并逐条翻译中文
  const autoGenBtn = document.getElementById("autoGenerateBulletsBtn");
  if (autoGenBtn) {
    autoGenBtn.addEventListener("click", autoGenerateBulletsWorkBuddy);
  }

  // 跳转 DeepSeek 按钮 (仅复制提示词 + 打开 DeepSeek 页面, 不做自动回填)
  const jumpOnlyBtn = document.getElementById("jumpDeepSeekOnlyBtn");
  if (jumpOnlyBtn) {
    jumpOnlyBtn.addEventListener("click", async () => {
      const promptText = await fetchBulletsPrompt();
      if (!promptText) return;

      // 自动复制提示词到剪贴板
      copyTextToClipboard(promptText, false);

      // 在当前浏览器打开 DeepSeek 页面
      window.open(DEEPSEEK_TARGET_URL, "_blank");

      showToast("🚀 提示词已复制，DeepSeek 页面已打开（直接按 Ctrl+V 粘贴发送即可）！");
    });
  }
}

// DeepSeek 会话页面地址
const DEEPSEEK_TARGET_URL = "https://chat.deepseek.com/a/chat/s/7d257fd5-a7f7-482f-bec5-ba53f94f6725";

function copyTextToClipboard(text, notify = true) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(() => {
      if (notify) showToast("✨ 提示词已成功生成并自动复制到剪贴板！请前往 DeepSeek 直接粘贴使用。");
    }).catch(() => {
      fallbackCopyText(text, notify);
    });
  } else {
    fallbackCopyText(text, notify);
  }
}

function fallbackCopyText(text, notify = true) {
  const textArea = document.createElement("textarea");
  textArea.value = text;
  textArea.style.position = "fixed";
  textArea.style.opacity = "0";
  document.body.appendChild(textArea);
  textArea.focus();
  textArea.select();
  try {
    const successful = document.execCommand("copy");
    if (successful && notify) {
      showToast("✨ 提示词已成功生成并自动复制到剪贴板！请前往 DeepSeek 直接粘贴使用。");
    }
  } catch (err) {
    if (notify) showToast("复制异常: " + err.message, "error");
  }
  document.body.removeChild(textArea);
}

// ══════════════════════════════════════════════════════════════════════
// 变体明细表格区域「智能解析 SKU 尺寸」弹框
// 输入聊天记录文本 / 图片 → WorkBuddy 解析各 SKU 商品尺寸与打包后尺寸
// ══════════════════════════════════════════════════════════════════════
const skuSpecParseState = {
  files: [],          // [{ id, file, url }]
  parsing: false,
  lastResult: null
};
let skuSpecParseSeq = 0;

function setSkuSpecParseStatus(text, color, bg) {
  const el = document.getElementById("skuSpecParseStatus");
  if (!el) return;
  if (!text) {
    el.style.display = "none";
    el.textContent = "";
    return;
  }
  el.style.display = "block";
  el.textContent = text;
  el.style.color = color || "#475569";
  el.style.background = bg || "#f8fafc";
  el.style.border = "1px solid " + (bg === "#fef2f2" ? "#fecaca" : (bg === "#ecfdf5" ? "#a7f3d0" : "#e2e8f0"));
}

function addSkuSpecParseFiles(fileList) {
  const incoming = Array.from(fileList || []);
  const MAX_COUNT = 6;
  const MAX_SIZE = 8 * 1024 * 1024;
  for (const file of incoming) {
    if (!file) continue;
    if (!String(file.type || "").startsWith("image/")) {
      showToast(`「${file.name || "文件"}」不是图片，已跳过`, "error");
      continue;
    }
    if (file.size > MAX_SIZE) {
      showToast(`图片「${file.name || "image"}」超过 8MB 上限，已跳过`, "error");
      continue;
    }
    if (skuSpecParseState.files.length >= MAX_COUNT) {
      showToast(`最多上传 ${MAX_COUNT} 张图片，已跳过「${file.name || "image"}」`, "error");
      break;
    }
    let url = "";
    try { url = URL.createObjectURL(file); } catch (e) { url = ""; }
    skuSpecParseState.files.push({ id: ++skuSpecParseSeq, file, url });
  }
  renderSkuSpecParseFiles();
}

function removeSkuSpecParseFile(id) {
  const idx = skuSpecParseState.files.findIndex(x => x.id === id);
  if (idx < 0) return;
  const [removed] = skuSpecParseState.files.splice(idx, 1);
  if (removed && removed.url) {
    try { URL.revokeObjectURL(removed.url); } catch (e) {}
  }
  renderSkuSpecParseFiles();
}

function renderSkuSpecParseFiles() {
  const wrap = document.getElementById("skuSpecParseFileList");
  if (!wrap) return;
  wrap.innerHTML = "";
  skuSpecParseState.files.forEach(item => {
    const chip = document.createElement("div");
    chip.style.cssText = "display:inline-flex; align-items:center; gap:6px; padding:4px 8px; border:1px solid #e2e8f0; border-radius:6px; background:#f8fafc; font-size:0.75rem; color:#334155;";
    if (item.url) {
      const img = document.createElement("img");
      img.src = item.url;
      img.alt = item.file.name || "image";
      img.style.cssText = "width:34px; height:34px; object-fit:cover; border-radius:4px; border:1px solid #e2e8f0;";
      chip.appendChild(img);
    }
    const name = document.createElement("span");
    name.textContent = `${item.file.name || "截图"}（${(item.file.size / 1024).toFixed(0)}KB）`;
    name.style.cssText = "max-width:170px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;";
    chip.appendChild(name);
    const rm = document.createElement("button");
    rm.type = "button";
    rm.textContent = "✕";
    rm.title = "移除该图片";
    rm.style.cssText = "border:none; background:none; color:#ef4444; cursor:pointer; font-size:0.85rem; padding:0 2px;";
    rm.addEventListener("click", () => removeSkuSpecParseFile(item.id));
    chip.appendChild(rm);
    wrap.appendChild(chip);
  });
}

function resetSkuSpecParseResult() {
  skuSpecParseState.lastResult = null;
  const resultEl = document.getElementById("skuSpecParseResult");
  if (resultEl) {
    resultEl.style.display = "none";
    resultEl.innerHTML = "";
  }
  const copyBtn = document.getElementById("skuSpecParseCopyBtn");
  if (copyBtn) copyBtn.style.display = "none";
  setSkuSpecParseStatus("");
}

function openSkuSpecParseModal() {
  const modal = document.getElementById("skuSpecParseModal");
  if (!modal) return;
  resetSkuSpecParseResult();
  modal.style.display = "flex";
  setTimeout(() => document.getElementById("skuSpecParseText")?.focus(), 50);
}

function closeSkuSpecParseModal() {
  const modal = document.getElementById("skuSpecParseModal");
  if (modal) modal.style.display = "none";
}

function skuSpecFmtNum(v, unit) {
  if (v === null || v === undefined || v === "") return "-";
  const num = Number(v);
  if (!isFinite(num)) return "-";
  const text = Number.isInteger(num) ? String(num) : String(Number(num.toFixed(3)));
  return unit ? `${text} ${unit}` : text;
}

function skuSpecDimsText(dims) {
  if (!dims) return "-";
  const parts = [
    skuSpecFmtNum(dims.length_cm),
    skuSpecFmtNum(dims.width_cm),
    skuSpecFmtNum(dims.height_cm)
  ];
  return parts.every(p => p === "-") ? "-" : `${parts.join(" × ")} cm`;
}

function renderSkuSpecParseResult(data) {
  const resultEl = document.getElementById("skuSpecParseResult");
  if (!resultEl) return;
  resultEl.innerHTML = "";
  resultEl.style.display = "block";
  const items = Array.isArray(data?.items) ? data.items : [];
  const notes = Array.isArray(data?.notes) ? data.notes : [];

  const summary = document.createElement("div");
  summary.style.cssText = "font-size:0.82rem; font-weight:700; color:#0f766e; margin-bottom:8px;";
  summary.textContent = `解析成功：共识别 ${items.length} 个 SKU`;
  resultEl.appendChild(summary);

  const tableWrap = document.createElement("div");
  tableWrap.style.cssText = "overflow-x:auto; border:1px solid #e2e8f0; border-radius:8px;";
  const table = document.createElement("table");
  table.className = "matrix-table matrix-center";
  table.style.cssText = "width:100%; min-width:760px; font-size:0.78rem;";
  const thead = document.createElement("thead");
  thead.innerHTML = `<tr>
    <th style="text-align:left; min-width:110px;">SKU</th>
    <th>商品尺寸<br><span style="font-weight:400; color:#64748b;">长 × 宽 × 高 (cm)</span></th>
    <th>商品重量<br><span style="font-weight:400; color:#64748b;">(kg)</span></th>
    <th>打包后尺寸<br><span style="font-weight:400; color:#64748b;">长 × 宽 × 高 (cm)</span></th>
    <th>打包后重量<br><span style="font-weight:400; color:#64748b;">(kg)</span></th>
  </tr>`;
  table.appendChild(thead);
  const tbody = document.createElement("tbody");
  items.forEach(it => {
    const prod = it.product || {};
    const pack = it.package || {};
    const tr = document.createElement("tr");
    const cells = [
      { text: it.sku || "-", css: "text-align:left; font-family:monospace; font-weight:600; color:#0f172a;" },
      { text: skuSpecDimsText(prod) },
      { text: skuSpecFmtNum(prod.weight_kg, "kg") },
      { text: skuSpecDimsText(pack) },
      { text: skuSpecFmtNum(pack.weight_kg, "kg") }
    ];
    cells.forEach(c => {
      const td = document.createElement("td");
      td.textContent = c.text;
      if (c.css) td.style.cssText = c.css;
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  tableWrap.appendChild(table);
  resultEl.appendChild(tableWrap);

  if (notes.length) {
    const noteBox = document.createElement("div");
    noteBox.style.cssText = "margin-top:10px; padding:8px 10px; background:#fffbeb; border:1px solid #fde68a; border-radius:6px; font-size:0.78rem; color:#92400e;";
    const noteTitle = document.createElement("div");
    noteTitle.style.fontWeight = "700";
    noteTitle.textContent = "补充说明";
    noteBox.appendChild(noteTitle);
    const ul = document.createElement("ul");
    ul.style.cssText = "margin:4px 0 0 18px; padding:0;";
    notes.forEach(n => {
      const li = document.createElement("li");
      li.textContent = n;
      ul.appendChild(li);
    });
    noteBox.appendChild(ul);
    resultEl.appendChild(noteBox);
  }
  const copyBtn = document.getElementById("skuSpecParseCopyBtn");
  if (copyBtn) copyBtn.style.display = "inline-block";
}

async function runSkuSpecParse() {
  if (skuSpecParseState.parsing) return;
  const textEl = document.getElementById("skuSpecParseText");
  const text = (textEl?.value || "").trim();
  const files = skuSpecParseState.files.slice();
  if (!text && !files.length) {
    showToast("请粘贴聊天记录文本或上传图片后再解析！", "error");
    return;
  }
  const runBtn = document.getElementById("skuSpecParseRunBtn");
  const origText = runBtn ? runBtn.textContent : "";
  skuSpecParseState.parsing = true;
  if (runBtn) {
    runBtn.disabled = true;
    runBtn.textContent = "⏳ 解析中...";
  }
  const resultEl = document.getElementById("skuSpecParseResult");
  if (resultEl) {
    resultEl.style.display = "none";
    resultEl.innerHTML = "";
  }
  const copyBtn = document.getElementById("skuSpecParseCopyBtn");
  if (copyBtn) copyBtn.style.display = "none";
  const sourceDesc = [
    files.length ? `图片 ${files.length} 张` : "",
    text ? "文本" : ""
  ].filter(Boolean).join(" + ");
  setSkuSpecParseStatus(`🤖 正在调用 WorkBuddy 解析（${sourceDesc}）…`, "#1d4ed8", "#eff6ff");

  try {
    const formData = new FormData();
    if (text) formData.append("text", text);
    files.forEach((item, idx) => {
      formData.append("images", item.file, item.file.name || `image_${idx + 1}.png`);
    });
    const res = await fetch("/api/products/parse-sku-specs", { method: "POST", body: formData });
    const result = await res.json().catch(() => ({}));
    if (!res.ok || result.code !== 0 || !result.data) {
      const detail = result.detail || result.msg || `HTTP ${res.status}`;
      setSkuSpecParseStatus(`❌ 解析失败：${detail}`, "#b91c1c", "#fef2f2");
      showToast(`解析失败: ${detail}`, "error");
      return;
    }
    skuSpecParseState.lastResult = result.data;
    renderSkuSpecParseResult(result.data);
    setSkuSpecParseStatus(`✅ 解析完成，共识别 ${(result.data.items || []).length} 个 SKU`, "#15803d", "#ecfdf5");
  } catch (err) {
    setSkuSpecParseStatus(`❌ 解析异常：${err.message}`, "#b91c1c", "#fef2f2");
    showToast(`解析异常: ${err.message}`, "error");
  } finally {
    skuSpecParseState.parsing = false;
    if (runBtn) {
      runBtn.disabled = false;
      runBtn.textContent = origText;
    }
  }
}

/** 捕获弹框内 Ctrl+V / ⌘+V 粘贴的剪贴板图片（无需点击上传） */
function handleSkuSpecParsePaste(e) {
  const modal = document.getElementById("skuSpecParseModal");
  if (!modal || modal.style.display === "none") return;
  const cd = e.clipboardData;
  const items = cd?.items || [];
  const pastedFiles = [];
  for (const item of items) {
    if (item && item.kind === "file" && String(item.type || "").startsWith("image/")) {
      const f = item.getAsFile();
      if (f) pastedFiles.push(f);
    }
  }
  if (!pastedFiles.length) return;
  addSkuSpecParseFiles(pastedFiles);
  let hasText = "";
  try { hasText = (cd?.getData("text/plain") || "").trim(); } catch (err) { hasText = ""; }
  // 纯图片粘贴阻止默认行为；若同时带文字且在文本框中则允许文字正常粘贴
  if (!hasText) e.preventDefault();
  showToast(`已粘贴 ${pastedFiles.length} 张图片到待解析列表`);
}

function initSkuSpecParseModal() {
  const modal = document.getElementById("skuSpecParseModal");
  if (!modal) return;
  modal.addEventListener("click", e => { if (e.target === modal) closeSkuSpecParseModal(); });
  document.getElementById("skuSpecParseCloseBtn")?.addEventListener("click", closeSkuSpecParseModal);

  // 直接粘贴图片：在弹框任意位置（文本框 / 图片粘贴区）按 Ctrl+V / ⌘+V 均可粘贴
  document.addEventListener("paste", handleSkuSpecParsePaste);

  // 图片粘贴区：点击聚焦，聚焦时高亮边框提示可直接粘贴
  const pasteZone = document.getElementById("skuSpecParsePasteZone");
  if (pasteZone) {
    pasteZone.addEventListener("click", e => {
      if (e.target && e.target.closest && e.target.closest("button")) return;
      pasteZone.focus();
    });
    pasteZone.addEventListener("focus", () => {
      pasteZone.style.borderColor = "#2563eb";
      pasteZone.style.backgroundColor = "#eff6ff";
    });
    pasteZone.addEventListener("blur", () => {
      pasteZone.style.borderColor = "#cbd5e1";
      pasteZone.style.backgroundColor = "#f8fafc";
    });
  }

  document.getElementById("skuSpecParseRunBtn")?.addEventListener("click", runSkuSpecParse);
  document.getElementById("skuSpecParseCopyBtn")?.addEventListener("click", () => {
    const data = skuSpecParseState.lastResult;
    if (!data) return;
    const payload = { items: data.items || [], notes: data.notes || [] };
    copyTextToClipboard(JSON.stringify(payload, null, 2), true);
  });
}


// ============================================================================
// Initialization
// ============================================================================
document.addEventListener("DOMContentLoaded", async () => {
  const urlParams = new URLSearchParams(window.location.search);
  const editId = urlParams.get("id");
  if (editId) {
    editingProductId = parseInt(editId, 10);
  }

  await loadSystemSettings();
  initGlobalTooltip();
  renderProductGallery();
  initAttributeBoxManagers();
  initBulkThInputs();
  initBulletPointsManager();
  initKeywordsManager();
  bindIdentifierToParentSku();
  initAiPromptAssistant();
  initSkuSpecParseModal();

  if (editingProductId) {
    await loadProductForEdit(editingProductId);
  }

  const fileInput = document.getElementById("globalFileInput");
  if (fileInput) fileInput.addEventListener("change", handleFileSelect);

  const batchExtraFileInput = document.getElementById("batchExtraFileInput");
  if (batchExtraFileInput) batchExtraFileInput.addEventListener("change", handleBatchExtraFileSelect);

  const clearAllExtraBtn = document.getElementById("clearAllExtraBtn");
  if (clearAllExtraBtn) clearAllExtraBtn.addEventListener("click", clearAllExtraImages);

  const extractIdentifierBtn = document.getElementById("extractIdentifierBtn");
  if (extractIdentifierBtn) extractIdentifierBtn.addEventListener("click", extractProductIdentifier);

  const translateTitleBtn = document.getElementById("translateTitleBtn");
  if (translateTitleBtn) translateTitleBtn.addEventListener("click", translateTitle);

  // 编辑模式: 标题输入即时刷新"标题已修改"提示
  const titleInputEl = document.getElementById("titleInput");
  if (titleInputEl) titleInputEl.addEventListener("input", updateTitleChangeBadge);

  const translateIdentifierBtn = document.getElementById("translateIdentifierBtn");
  if (translateIdentifierBtn) translateIdentifierBtn.addEventListener("click", translateIdentifier);

  // 📝 按钮: 查看各 AI 字段当前使用的 Ollama 提示词
  document.querySelectorAll(".js-view-prompt").forEach(btn => {
    btn.addEventListener("click", () => viewOllamaPrompt(btn.dataset.mode));
  });

  const saveBtn = document.getElementById("saveProductBtn");
  if (saveBtn) saveBtn.addEventListener("click", () => saveProduct());

  // 商品链接输入联动: Amazon 链接跳转按钮显隐 (源链接由模板 oninput 直接绑定)
  const amazonLinkInp = document.getElementById("amazonLinkInput");
  if (amazonLinkInp) amazonLinkInp.addEventListener("input", updateAmazonLinkBadge);

  // 类目属性：分类输入变化后自动加载该类目的属性定义
  const catInputEl = document.getElementById("categoryNameInput");
  if (catInputEl) {
    catInputEl.addEventListener("change", scheduleCategoryAttrLoad);
    catInputEl.addEventListener("blur", scheduleCategoryAttrLoad);
  }

  // 产品属性「モデル名(型号名称)」变化时同步类目属性「型号名称」默认值
  const modelNameInpEl = document.getElementById("modelNameInput");
  if (modelNameInpEl) {
    modelNameInpEl.addEventListener("input", syncCategoryModelNameDefault);
    modelNameInpEl.addEventListener("change", syncCategoryModelNameDefault);
  }
  // 产品属性「品番・型番(型号)」变化时同步类目属性「型号」默认值
  const modelNumInpEl = document.getElementById("modelNumberInput");
  if (modelNumInpEl) {
    modelNumInpEl.addEventListener("input", syncCategoryModelNumberDefault);
    modelNumInpEl.addEventListener("change", syncCategoryModelNumberDefault);
  }

  // 标题变化(停顿 1.3s): 重新分析「材料/素材」默认材质 (仅字段为空或此前为自动填充时)
  const titleInputForMaterial = document.getElementById("titleInput");
  if (titleInputForMaterial) {
    titleInputForMaterial.addEventListener("input", scheduleCategoryMaterialAutoFill);
    titleInputForMaterial.addEventListener("change", scheduleCategoryMaterialAutoFill);
  }

  // 产品属性「品目寸法」(长宽高/单位) 变化时同步类目属性商品尺寸区块默认值
  ["itemLengthInput", "itemWidthInput", "itemHeightInput", "itemDimUnitSelect"].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("input", syncCategoryDimensionDefaults);
    el.addEventListener("change", syncCategoryDimensionDefaults);
  });

  // 类目属性输入/选择/勾选变化时即时刷新「未录入必填项」红框标识
  const catAttrBodyForRequired = document.getElementById("categoryAttrBody");
  if (catAttrBodyForRequired) {
    catAttrBodyForRequired.addEventListener("input", refreshCategoryRequiredHighlights);
    catAttrBodyForRequired.addEventListener("change", refreshCategoryRequiredHighlights);
    catAttrBodyForRequired.addEventListener("click", e => {
      const t = e.target;
      if (!t || !t.closest) return;
      if (t.closest(".cat-multi-add-btn") || t.closest(".cat-multi-option-item")) {
        setTimeout(refreshCategoryRequiredHighlights, 0);
      }
    });
  }
});

/**
 * 查看指定模式当前实际使用的 Ollama 提示词 (取当前输入框内容)
 */
async function viewOllamaPrompt(mode) {
  const title = (document.getElementById("titleInput")?.value || "").trim();
  const contentMap = {
    title_translation: null,
    identifier: (document.getElementById("titleTranslationInput")?.value || "").trim(),
    identifier_translation: (document.getElementById("productIdentifierInput")?.value || "").trim()
  };
  const content = contentMap[mode];
  try {
    const res = await fetch("/api/products/ai-prompt", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode, title, content })
    });
    const result = await res.json();
    if (result.code !== 0 || !result.data?.prompt) {
      showToast(result.detail || result.msg || "获取提示词失败", "error");
      return;
    }
    showPromptModal(mode, result.data.prompt);
  } catch (e) {
    showToast("获取提示词失败: " + e.message, "error");
  }
}

/**
 * 提示词查看弹窗
 */
function showPromptModal(mode, promptText) {
  const modeNames = {
    title_translation: "标题翻译",
    identifier: "商品标识提炼",
    identifier_translation: "商品标识英文翻译",
    bullets: "五点描述生成"
  };
  let modal = document.getElementById("promptViewModal");
  if (!modal) {
    modal = document.createElement("div");
    modal.id = "promptViewModal";
    modal.style.cssText = "position:fixed; inset:0; background:rgba(15,23,42,0.55); z-index:9999; display:flex; align-items:center; justify-content:center; padding:24px;";
    modal.innerHTML = `
      <div style="background:#fff; border-radius:12px; max-width:680px; width:100%; max-height:80vh; display:flex; flex-direction:column; box-shadow:0 20px 50px rgba(0,0,0,0.3);">
        <div style="display:flex; justify-content:space-between; align-items:center; padding:14px 18px; border-bottom:1px solid #e2e8f0;">
          <strong style="font-size:0.95rem;">📝 大模型提示词 (五点描述生成)</strong>
          <button id="promptModalCloseBtn" type="button" style="border:none; background:none; font-size:1.1rem; cursor:pointer; color:#64748b;">✕</button>
        </div>
        <pre id="promptModalText" style="margin:0; padding:16px 18px; overflow:auto; white-space:pre-wrap; word-break:break-all; font-size:0.82rem; line-height:1.6; color:#334155; background:#f8fafc; flex:1;"></pre>
        <div style="padding:10px 18px; border-top:1px solid #e2e8f0; text-align:right;">
          <button id="promptModalOkBtn" type="button" class="btn btn-primary btn-sm">关闭</button>
        </div>
      </div>`;
    document.body.appendChild(modal);
    // 点击遮罩或关闭按钮关闭
    modal.addEventListener("click", e => { if (e.target === modal) modal.style.display = "none"; });
    modal.querySelector("#promptModalCloseBtn").addEventListener("click", () => { modal.style.display = "none"; });
    modal.querySelector("#promptModalOkBtn").addEventListener("click", () => { modal.style.display = "none"; });
  }
  modal.querySelector("strong").textContent = `📝 大模型提示词 (${modeNames[mode] || mode})`;
  modal.querySelector("#promptModalText").textContent = promptText;
  modal.style.display = "flex";
}

/* ====================================================================
 * 全局 fetch 拦截: 会话过期静默跳转登录页
 * 旧页面停留后 session 过期, 接口返回 401 时不弹"请先登录"提示,
 * 直接跳转 /login?next=<当前页>, 登录成功后由 login 页回跳原页面。
 * 说明: 登录页不加载本文件; /api/auth/login 失败返回 HTTP 200 + code 401,
 * 不会误触发本拦截。
 * ==================================================================== */
(function () {
  if (window.__authRedirectInstalled) return;
  window.__authRedirectInstalled = true;
  const _origFetch = window.fetch.bind(window);
  window.fetch = async function (...args) {
    const res = await _origFetch(...args);
    if (res && res.status === 401 && !window.__redirectingToLogin) {
      window.__redirectingToLogin = true;
      const next = encodeURIComponent(location.pathname + location.search);
      window.location.href = "/login?next=" + next;
    }
    return res;
  };
})();

/* ====================================================================
 * 全局悬浮提示 (快速版)
 * 原生 title 提示延迟约 1 秒, 统一改为 150ms 立即展示, 位置跟随鼠标。
 * 事件委托实现, 动态渲染的元素 (表格行/徽标等) 同样生效。
 * ==================================================================== */
(function () {
  if (window.__fastTooltipInstalled) return;
  window.__fastTooltipInstalled = true;

  const DELAY = 350;
  let box = null;
  let timer = null;
  let current = null;
  let lastX = 0;
  let lastY = 0;

  function ensureBox() {
    if (box) return box;
    box = document.createElement("div");
    box.style.cssText =
      "position:fixed;z-index:99999;max-width:340px;padding:6px 9px;border-radius:6px;" +
      "background:rgba(15,23,42,.94);color:#f8fafc;font-size:.74rem;line-height:1.45;" +
      "box-shadow:0 6px 18px rgba(15,23,42,.25);pointer-events:none;display:none;" +
      "white-space:pre-line;word-break:break-word;";
    document.body.appendChild(box);
    return box;
  }

  function place(x, y) {
    if (!box || !current) return;
    box.style.display = "block";
    const rect = current.getBoundingClientRect();
    let left = x + 14;
    let top = y + 18;
    if (left + box.offsetWidth > window.innerWidth - 8) {
      left = Math.max(8, window.innerWidth - box.offsetWidth - 8);
    }
    if (top + box.offsetHeight > window.innerHeight - 8) {
      top = Math.max(8, rect.top - box.offsetHeight - 8);
    }
    box.style.left = left + "px";
    box.style.top = top + "px";
  }

  function hide() {
    if (timer) { clearTimeout(timer); timer = null; }
    if (current) {
      if (current.dataset && current.dataset.fastTip !== undefined) {
        current.setAttribute("title", current.dataset.fastTip);
        delete current.dataset.fastTip;
      }
      current = null;
    }
    if (box) box.style.display = "none";
  }

  document.addEventListener("mousemove", e => {
    lastX = e.clientX;
    lastY = e.clientY;
    if (current && !document.contains(current)) { hide(); return; }
    if (box && box.style.display === "block") place(lastX, lastY);
  }, true);

  document.addEventListener("mouseover", e => {
    const el = e.target && e.target.closest ? e.target.closest("[title]") : null;
    if (!el || el === current) return;
    const text = (el.getAttribute("title") || "").trim();
    if (!text) return;
    hide();
    current = el;
    el.dataset.fastTip = text;      // 暂存, 移除原生 title 避免浏览器再弹一次
    el.removeAttribute("title");
    timer = setTimeout(() => {
      timer = null;
      if (!current) return;
      ensureBox().textContent = text;
      place(lastX, lastY);
    }, DELAY);
  }, true);

  document.addEventListener("mouseout", e => {
    if (!current) return;
    if (e.relatedTarget && current.contains(e.relatedTarget)) return;
    hide();
  }, true);

  document.addEventListener("mousedown", hide, true);
  document.addEventListener("scroll", hide, true);
  window.addEventListener("blur", hide);
})();

/* ═══════════════ 类目属性：按「产品分类」自动加载店小秘类目 schema ═══════════════ */
window.categoryAttrState = {
  loading: false,
  lastQuery: "",
  lastNode: "",
  node_path: "",
  category: null,
  groups: [],
  suggested: new Set(),
  values: {},
  original: {},
  optionZh: {},              // 下拉选项日文标签 → 中文译文 (同一标签全局复用)
  optionTranslating: false,
  optionPendingRetry: false
};
let categoryAttrTimer = null;

function catAttrEsc(v) {
  return String(v == null ? "" : v).replace(/[&<>"']/g, ch => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
  ));
}

// 类目属性下拉选项: 含日文(假名/汉字)的标签才翻译，纯英文/代码保持原样
const CAT_ATTR_JA_RE = /[\u3040-\u30ff\u4e00-\u9fff]/;

/** 下拉选项展示文案: 日文标签存在中文译文时展示「日文（中文翻译）」，否则原文 */
function getCategoryOptionDisplayText(rawLabel) {
  const raw = rawLabel || "";
  const zh = (categoryAttrState.optionZh || {})[raw] || "";
  return (zh && zh !== raw) ? `${raw}（${zh}）` : raw;
}

/** 译文到达后就地刷新已渲染下拉框的 option 文案与 title (不重建 DOM、不丢焦点/选中值) */
function refreshCategoryOptionLabels() {
  // 下拉选项 option 与多选复选框文案 span 都带 data-raw-label，统一刷新为「日文（中文）」
  document.querySelectorAll("#categoryAttrBody [data-raw-label]").forEach(el => {
    el.textContent = getCategoryOptionDisplayText(el.dataset.rawLabel || "");
  });
  document.querySelectorAll("#categoryAttrBody select[data-path]").forEach(sel => {
    const opt = sel.options[sel.selectedIndex];
    if (opt && opt.dataset.rawLabel) sel.title = getCategoryOptionDisplayText(opt.dataset.rawLabel);
  });
}

/** 收集当前已渲染下拉选项/多选复选框中尚未翻译的日文标签 */
function collectPendingCategoryOptionLabels() {
  const pending = new Set();
  document.querySelectorAll("#categoryAttrBody [data-raw-label]").forEach(el => {
    const raw = (el.dataset.rawLabel || "").trim();
    if (!raw || !CAT_ATTR_JA_RE.test(raw)) return;
    if ((categoryAttrState.optionZh || {})[raw] !== undefined) return;
    pending.add(raw);
  });
  return Array.from(pending);
}

/** 请求后端批量翻译日文选项标签 (WorkBuddy + 持久缓存)，返回后即时刷新展示 */
async function requestCategoryOptionTranslations() {
  const pending = collectPendingCategoryOptionLabels();
  if (!pending.length) return;
  if (categoryAttrState.optionTranslating) {
    categoryAttrState.optionPendingRetry = true;
    return;
  }
  categoryAttrState.optionTranslating = true;
  try {
    const res = await fetch("/api/products/translate-option-labels", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ texts: pending })
    });
    const result = await res.json();
    if (result.code === 0 && result.data && typeof result.data === "object") {
      categoryAttrState.optionZh = { ...(categoryAttrState.optionZh || {}), ...result.data };
      refreshCategoryOptionLabels();
    }
  } catch (err) {
    console.warn("下拉选项中文翻译加载失败:", err);
  } finally {
    categoryAttrState.optionTranslating = false;
    if (categoryAttrState.optionPendingRetry) {
      categoryAttrState.optionPendingRetry = false;
      requestCategoryOptionTranslations();
    }
  }
}

// 类目属性默认填充（加载类目属性后自动带入，编辑时已保存的值优先覆盖默认值）
// 对应字段: 输入规则(正規品) / 是独家产品(いいえ) / 配送渠道代码(DEFAULT) /
//          原产国(中国) / 危险商品规管(該当なし) / 包装尺寸单位(厘米) / 包装重量单位(千克)
const CAT_ATTR_DEFAULT_RULES = [
  { path: "distribution_designation.0.value", value: "default" },
  { path: "is_exclusive_product.0.value", value: false },
  { path: "fulfillment_availability.0.fulfillment_channel_code", value: "DEFAULT" },
  { path: "country_of_origin.0.value", labelIncludes: "中国" },
  { path: "supplier_declared_dg_hz_regulation.0.value", value: "not_applicable" },
  { path: "item_package_dimensions.0.length.unit", value: "centimeters" },
  { path: "item_package_dimensions.0.width.unit", value: "centimeters" },
  { path: "item_package_dimensions.0.height.unit", value: "centimeters" },
  { path: "item_package_weight.0.unit", value: "kilograms" }
];

function getCategoryAttrDefaultValues() {
  const defaults = {};
  const fieldByPath = {};
  (categoryAttrState.groups || []).forEach(group => {
    (group.fields || []).forEach(f => { if (f && f.path) fieldByPath[f.path] = f; });
  });
  CAT_ATTR_DEFAULT_RULES.forEach(rule => {
    const field = fieldByPath[rule.path];
    if (!field) return;
    const opts = field.options || [];
    let picked = "";
    if (rule.value !== undefined) {
      const want = String(rule.value);
      if (opts.some(o => String(o) === want)) picked = want;
      else if (!opts.length && (want === "true" || want === "false")) picked = want;
    }
    if (!picked && rule.labelIncludes) {
      const labels = field.option_labels || {};
      const hit = opts.find(o => String(labels[String(o)] || "").includes(rule.labelIncludes));
      if (hit !== undefined) picked = String(hit);
    }
    if (picked !== "") defaults[field.path] = picked;
  });
  // 型号名称(モデル名)：默认同步「产品属性 → モデル名(型号名称)」输入框当前值
  if (fieldByPath["model_name.0.value"]) {
    const modelNameVal = (document.getElementById("modelNameInput")?.value || "").trim();
    if (modelNameVal) defaults["model_name.0.value"] = modelNameVal;
  }
  // 型号(品番・型番)：默认同步「产品属性 → 品番・型番(型号)」输入框当前值 (自动填入品牌)
  if (fieldByPath["model_number.0.value"]) {
    const modelNumberVal = (document.getElementById("modelNumberInput")?.value || "").trim();
    if (modelNumberVal) defaults["model_number.0.value"] = modelNumberVal;
  }
  // 商品尺寸（品目寸法）：默认取多变体中的最小尺寸；无变体时回退产品属性「品目寸法」；单位默认厘米
  const dims = getSmallestVariantDims();
  (categoryAttrState.groups || []).forEach(group => {
    if (!isCategoryProductDimensionGroup(group)) return;
    (group.fields || []).forEach(f => {
      const opts = (f.options || []).map(String);
      if (f.kind === "unit") {
        if (opts.includes("centimeters")) defaults[f.path] = "centimeters";
        return;
      }
      if (!dims) return;
      const val = getDimensionValueForPath(f.path, dims);
      if (val > 0) defaults[f.path] = String(Number(val.toFixed(2)));
    });
  });
  return defaults;
}

/** 取多变体中最小的商品尺寸（按体积最小；体积不可比时按三边之和）；无变体回退产品属性「品目寸法」 */
function getSmallestVariantDims() {
  const vars = Array.isArray(state.variations) ? state.variations : [];
  const dims = vars.map(v => ({
    l: parseFloat(v.length_cm) || 0,
    w: parseFloat(v.width_cm) || 0,
    h: parseFloat(v.height_cm) || 0
  })).filter(d => d.l > 0 || d.w > 0 || d.h > 0);
  if (dims.length) {
    const score = d => {
      const vol = d.l * d.w * d.h;
      return vol > 0 ? vol : (d.l + d.w + d.h);
    };
    return dims.reduce((best, cur) => (score(cur) < score(best) ? cur : best), dims[0]);
  }
  const l = parseFloat(document.getElementById("itemLengthInput")?.value) || 0;
  const w = parseFloat(document.getElementById("itemWidthInput")?.value) || 0;
  const h = parseFloat(document.getElementById("itemHeightInput")?.value) || 0;
  if (l > 0 || w > 0 || h > 0) return { l, w, h };
  return null;
}

/** 按商品尺寸字段路径取对应边长（长/深→L，宽→W，高/厚→H） */
function getDimensionValueForPath(path, dims) {
  if (!dims) return 0;
  const p = String(path || "");
  if (/\.length\.value$/.test(p) || /\.depth\.value$/.test(p)) return dims.l || 0;
  if (/\.width\.value$/.test(p)) return dims.w || 0;
  if (/\.(thickness|height)\.value$/.test(p)) return dims.h || 0;
  return 0;
}

/** 产品属性「モデル名(型号名称)」变化时同步类目属性「型号名称」默认值 (仅未被用户手动修改时) */
function syncCategoryModelNameDefault() {
  const src = (document.getElementById("modelNameInput")?.value || "").trim();
  const inp = document.querySelector('#categoryAttrBody input[data-path="model_name.0.value"]');
  if (!inp || !src) return;
  if (inp.dataset.autoModelName === "1" || !inp.value.trim()) {
    inp.value = src;
    inp.dataset.autoModelName = "1";
    if (categoryAttrState.values) categoryAttrState.values["model_name.0.value"] = src;
    refreshCategoryRequiredHighlights();
  }
}

/** 产品属性「品番・型番(型号)」变化时同步类目属性「型号」默认值 (仅未被用户手动修改时) */
function syncCategoryModelNumberDefault() {
  const src = (document.getElementById("modelNumberInput")?.value || "").trim();
  const inp = document.querySelector('#categoryAttrBody input[data-path="model_number.0.value"]');
  if (!inp || !src) return;
  if (inp.dataset.autoModelNumber === "1" || !inp.value.trim()) {
    inp.value = src;
    inp.dataset.autoModelNumber = "1";
    if (categoryAttrState.values) categoryAttrState.values["model_number.0.value"] = src;
    refreshCategoryRequiredHighlights();
  }
}

// ══════════════════════════════════════════════════════════════════════
// 类目属性「材料/素材」：大模型基于标题分析主要材质（日文默认值 + 中文解释）
// ══════════════════════════════════════════════════════════════════════
const CAT_MATERIAL_PATH = "material.0.value";
window.categoryMaterialCache = window.categoryMaterialCache || {};     // {标题: {material_ja, material_zh}}
window.categoryMaterialPending = window.categoryMaterialPending || {}; // {标题: true} 防重复请求

function getCategoryMaterialField() {
  let found = null;
  (categoryAttrState.groups || []).forEach(group => {
    (group.fields || []).forEach(f => { if (!found && f.path === CAT_MATERIAL_PATH) found = f; });
  });
  return found;
}

function getCategoryMaterialCandidates(field) {
  if (!field) return [];
  const opts = (field.options && field.options.length)
    ? field.options
    : Object.keys(field.option_labels || {});
  return opts.map(x => String(x)).filter(Boolean).slice(0, 100);
}

function setCategoryMaterialHint(text, color) {
  document.querySelectorAll("#categoryAttrBody [data-material-zh]").forEach(el => {
    el.textContent = text || "";
    el.style.color = color || "#64748b";
  });
}

function getMaterialControlElement() {
  return document.querySelector(`#categoryAttrBody [data-path="${CAT_MATERIAL_PATH}"]`);
}

function getMaterialControlValues(el) {
  if (!el) return [];
  if (el.dataset && el.dataset.type === "multi-options" && typeof el._getSelectedValues === "function") {
    return el._getSelectedValues();
  }
  const v = (el.value || "").trim();
  return v ? [v] : [];
}

function setMaterialControlValues(el, vals) {
  if (!el) return;
  const list = Array.isArray(vals) ? vals.map(v => String(v || "").trim()).filter(Boolean) : [];
  if (el.dataset && el.dataset.type === "multi-options" && typeof el._setSelectedValues === "function") {
    el._setSelectedValues(list);
    return;
  }
  el.value = list[0] || "";
  if (categoryAttrState.values) {
    if (el.value) categoryAttrState.values[CAT_MATERIAL_PATH] = el.value;
    else delete categoryAttrState.values[CAT_MATERIAL_PATH];
  }
}

function applyCategoryMaterialResult(result, inputEl) {
  if (!result || !result.material_ja) return;
  const el = inputEl || getMaterialControlElement();
  if (!el) return;
  const curVals = getMaterialControlValues(el);
  if (!curVals.length || el.dataset.autoMaterial === "1") {
    setMaterialControlValues(el, [result.material_ja]);
    el.dataset.autoMaterial = "1";
  }
  const nowVals = getMaterialControlValues(el);
  if (nowVals.length === 1 && nowVals[0] === result.material_ja) {
    const zh = result.material_zh || "";
    setCategoryMaterialHint(zh ? `🇨🇳 中文解释：${zh}` : "", "#475569");
  }
  refreshCategoryRequiredHighlights();
}

async function translateCategoryMaterialExisting(values) {
  const list = (Array.isArray(values) ? values : [values])
    .map(v => String(v || "").trim()).filter(Boolean);
  if (!list.length) return;
  try {
    const res = await fetch("/api/products/translate-option-labels", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ texts: list })
    });
    const result = await res.json();
    const data = (result && result.code === 0 && result.data) ? result.data : {};
    const zh = list.map(v => data[v] || "").filter(Boolean).join("；");
    const el = getMaterialControlElement();
    const nowVals = getMaterialControlValues(el);
    if (zh && nowVals.length === list.length && nowVals.every((v, i) => v === list[i])) {
      setCategoryMaterialHint(`🇨🇳 中文解释：${zh}`, "#475569");
    }
  } catch (err) {
    console.warn("材料中文解释加载失败:", err);
  }
}

async function requestCategoryMaterialAutoFill() {
  const el = getMaterialControlElement();
  if (!el) return;
  const curVals = getMaterialControlValues(el);
  const title = (document.getElementById("titleInput")?.value || "").trim();
  const cached = title ? window.categoryMaterialCache[title] : null;

  // 已有保存/用户手填的材质：不覆盖，只用翻译结果补充中文解释
  if (curVals.length && el.dataset.autoMaterial !== "1") {
    if (cached && curVals.length === 1 && curVals[0] === cached.material_ja) {
      setCategoryMaterialHint(`🇨🇳 中文解释：${cached.material_zh || curVals[0]}`, "#475569");
    } else {
      translateCategoryMaterialExisting(curVals);
    }
    return;
  }
  if (!title) {
    setCategoryMaterialHint("请先填写产品标题，系统将自动分析主要材质", "#94a3b8");
    return;
  }
  if (cached) {
    applyCategoryMaterialResult(cached, el);
    return;
  }
  if (window.categoryMaterialPending[title]) return;
  window.categoryMaterialPending[title] = true;

  const field = getCategoryMaterialField();
  const candidates = getCategoryMaterialCandidates(field);
  setCategoryMaterialHint("🤖 正在根据标题分析主要材质…", "#2563eb");
  try {
    const res = await fetch("/api/products/analyze-material", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title, candidates })
    });
    const result = await res.json();
    const data = result && result.code === 0 ? result.data : null;
    if (!data || !data.material_ja) {
      setCategoryMaterialHint(`材质分析失败: ${result?.detail || result?.msg || "未知错误"}`, "#b91c1c");
      return;
    }
    window.categoryMaterialCache[title] = data;
    // 仅当标题仍一致、材质控件仍为空/仍为自动填充时才写入，避免覆盖用户手填/勾选
    const curTitle = (document.getElementById("titleInput")?.value || "").trim();
    const curEl = getMaterialControlElement();
    if (curTitle === title && curEl) applyCategoryMaterialResult(data, curEl);
  } catch (err) {
    setCategoryMaterialHint(`材质分析异常: ${err.message}`, "#b91c1c");
  } finally {
    delete window.categoryMaterialPending[title];
  }
}

let categoryMaterialTimer = null;
function scheduleCategoryMaterialAutoFill() {
  clearTimeout(categoryMaterialTimer);
  categoryMaterialTimer = setTimeout(() => {
    const el = getMaterialControlElement();
    if (!el) return;
    // 标题变化：之前由大模型自动填入的材质清空后重新分析；用户手填/手选的材质保持不变
    if (el.dataset.autoMaterial === "1") {
      if (el.dataset.type === "multi-options" && typeof el._setSelectedValues === "function") {
        el._setSelectedValues([]);
      } else {
        el.value = "";
      }
      for (let i = 0; i < 40; i++) {
        if (categoryAttrState.values) delete categoryAttrState.values[expandMultiValuePath(CAT_MATERIAL_PATH, i)];
      }
      if (categoryAttrState.values) delete categoryAttrState.values[CAT_MATERIAL_PATH];
      el.dataset.autoMaterial = "";
      refreshCategoryRequiredHighlights();
    }
    requestCategoryMaterialAutoFill();
  }, 1300);
}

function setCategoryAttrHint(text, color) {
  const hint = document.getElementById("categoryAttrHint");
  if (!hint) return;
  hint.textContent = text;
  hint.style.color = color || "var(--text-muted)";
}

function hideCategoryAttrCard() {
  // 分类卡片常驻，只折叠下面的属性区域
  const section = document.getElementById("categoryAttrSection");
  if (section) section.style.display = "none";
}

/** 类目属性加载成功后显示「展示详情」按钮；清空/失败时隐藏 */
function setCategoryAttrDetailBtnVisible(visible) {
  const btn = document.getElementById("categoryAttrDetailBtn");
  if (btn) btn.style.display = visible ? "inline-flex" : "none";
}

/** 弹框展示当前类目加载返回的 groups 原始内容 (格式化 JSON，可复制) */
function openCategoryAttrGroupsModal() {
  const groups = categoryAttrState.groups || [];
  const meta = categoryAttrState.category || {};
  let modal = document.getElementById("categoryAttrGroupsModal");
  if (!modal) {
    modal = document.createElement("div");
    modal.id = "categoryAttrGroupsModal";
    modal.style.cssText = "position:fixed; inset:0; background:rgba(15,23,42,0.55); z-index:100001; display:flex; align-items:center; justify-content:center; padding:24px;";
    modal.innerHTML = `
      <div style="background:#fff; border-radius:12px; max-width:960px; width:100%; max-height:86vh; display:flex; flex-direction:column; box-shadow:0 20px 50px rgba(0,0,0,0.3);">
        <div style="display:flex; justify-content:space-between; align-items:center; padding:14px 18px; border-bottom:1px solid #e2e8f0; gap:12px;">
          <strong id="catGroupsModalTitle" style="font-size:0.95rem;">类目属性 groups 详情</strong>
          <div style="display:flex; gap:8px; align-items:center;">
            <button id="catGroupsCopyBtn" type="button" class="btn btn-outline btn-sm" style="font-size:0.75rem;">📋 复制 JSON</button>
            <button id="catGroupsCloseBtn" type="button" style="border:none; background:none; font-size:1.1rem; cursor:pointer; color:#64748b;">✕</button>
          </div>
        </div>
        <div id="catGroupsMeta" style="padding:8px 18px; font-size:0.78rem; color:#64748b; border-bottom:1px dashed #e2e8f0; word-break:break-all;"></div>
        <pre id="catGroupsModalText" style="margin:0; padding:14px 18px; overflow:auto; white-space:pre-wrap; word-break:break-word; font-size:0.78rem; line-height:1.55; color:#334155; background:#f8fafc; flex:1;"></pre>
      </div>`;
    document.body.appendChild(modal);
    modal.addEventListener("click", e => { if (e.target === modal) modal.style.display = "none"; });
    modal.querySelector("#catGroupsCloseBtn").addEventListener("click", () => { modal.style.display = "none"; });
    modal.querySelector("#catGroupsCopyBtn").addEventListener("click", () => {
      const text = modal.querySelector("#catGroupsModalText")?.textContent || "";
      if (text) copyTextToClipboard(text, true);
    });
  }
  const fieldCount = groups.reduce((sum, g) => sum + ((g.fields || []).length), 0);
  const titleEl = modal.querySelector("#catGroupsModalTitle");
  if (titleEl) titleEl.textContent = `类目属性 groups 详情（${groups.length} 组 / ${fieldCount} 字段）`;
  const metaEl = modal.querySelector("#catGroupsMeta");
  if (metaEl) {
    const showName = meta.name || (document.getElementById("categoryNameInput")?.value || "").trim();
    metaEl.textContent = `类目: ${showName || "-"} ｜ node_path: ${categoryAttrState.node_path || "-"} ｜ groups: ${groups.length} 组 / ${fieldCount} 字段`;
  }
  const pre = modal.querySelector("#catGroupsModalText");
  if (pre) pre.textContent = JSON.stringify(groups, null, 2);
  modal.style.display = "flex";
}

function scheduleCategoryAttrLoad() {
  clearTimeout(categoryAttrTimer);
  categoryAttrTimer = setTimeout(() => loadCategoryAttributes(), 900);
}

async function loadCategoryAttributes(force = false, nodePath = "") {
  const name = (document.getElementById("categoryNameInput")?.value || "").trim();
  const node = (nodePath || "").trim();
  if (!name && !node) {
    categoryAttrState.node_path = "";
    categoryAttrState.category = null;
    categoryAttrState.groups = [];
    categoryAttrState.suggested = new Set();
    categoryAttrState.lastQuery = "";
    categoryAttrState.lastNode = "";
    categoryAttrState.values = {};
    categoryAttrState.original = {};
    hideCategoryAttrCard();
    setCategoryAttrDetailBtnVisible(false);
    setCategoryAttrHint("填写/修改分类后会自动加载该类目的必填属性。");
    return;
  }
  if (categoryAttrState.loading) return;
  if (!force && name === categoryAttrState.lastQuery && node === categoryAttrState.lastNode) return;

  categoryAttrState.loading = true;
  setCategoryAttrHint("正在加载类目属性…", "#2563eb");
  try {
    const res = await fetch("/api/products/category-attributes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ category_name: name, node_path: node, site: "JP" })
    });
    const result = await res.json();
    if (result.code !== 0 || !result.data) {
      setCategoryAttrHint(result.msg || result.detail || "类目属性加载失败", "#b91c1c");
      hideCategoryAttrCard();
      setCategoryAttrDetailBtnVisible(false);
      return;
    }
    const data = result.data;
    const prevNode = categoryAttrState.node_path;
    categoryAttrState.node_path = data.node_path || "";
    categoryAttrState.category = data.category || null;
    categoryAttrState.groups = data.groups || [];
    categoryAttrState.suggested = new Set(data.suggested || []);
    // 每次加载属性成功后展示「展示详情」按钮 (弹框查看本次返回的 groups)
    setCategoryAttrDetailBtnVisible(true);
    categoryAttrState.lastQuery = name;
    categoryAttrState.lastNode = node;
    if (prevNode !== categoryAttrState.node_path) categoryAttrState.values = {};
    // 加载出新类目后按约定填入默认值（已存在/已保存的值不被覆盖）
    categoryAttrState.values = { ...getCategoryAttrDefaultValues(), ...(categoryAttrState.values || {}) };
    renderCategoryAttrs();
    const reqCount = categoryAttrState.suggested.size;
    const leafWarn = data.category && data.category.leaf === false ? "（该分类仍有子类，请确认）" : "";
    setCategoryAttrHint(
      `已识别类目「${data.category?.name || ""}」，该类目必填属性 ${reqCount} 项${leafWarn}`,
      "#15803d"
    );
  } catch (e) {
    setCategoryAttrHint("类目属性加载失败: " + e.message, "#b91c1c");
    setCategoryAttrDetailBtnVisible(false);
  } finally {
    categoryAttrState.loading = false;
  }
}

function collectCategoryAttrs() {
  const out = {};
  const rendered = new Set();
  document.querySelectorAll("#categoryAttrBody [data-path]").forEach(el => {
    const path = el.dataset.path;
    // 多选复选框组 (options 为空、option_labels 提供可选值): 多个值展开为 path.0 / path.1 ...
    if (el.dataset.type === "multi-options") {
      const checked = [];
      el.querySelectorAll('input[type="checkbox"][data-multi-option]').forEach(cb => {
        if (cb.checked) checked.push(cb.value);
      });
      for (let i = 0; i < 40; i++) rendered.add(expandMultiValuePath(path, i));
      checked.forEach((v, i) => { out[expandMultiValuePath(path, i)] = v; });
      return;
    }
    rendered.add(path);
    const val = (el.value ?? "").toString();
    if (val === "") return;
    // 单位字段：对应的数值没填就不提交单位（避免只存一个孤立的 centimeters）
    if (path.endsWith(".unit")) {
      const pairPath = path.replace(/\.unit$/, ".value");
      const pairEl = document.querySelector(`#categoryAttrBody [data-path="${pairPath}"]`);
      if (!pairEl || (pairEl.value || "") === "") return;
    }
    out[path] = el.dataset.type === "boolean" ? (val === "true") : val;
  });
  // 未渲染出来的历史属性（例如之前保存过、但当前模式看不到的可选项）原样保留，避免编辑保存时丢字段
  Object.entries(categoryAttrState.original || {}).forEach(([key, value]) => {
    if (!rendered.has(key) && out[key] === undefined) out[key] = value;
  });
  return out;
}

function setCategoryAttrValues(attrs) {
  const saved = { ...(attrs || {}) };
  categoryAttrState.original = saved;
  // 已保存属性优先，未保存的字段使用约定默认值 (如隐藏到「更多属性」里的字段保持默认)
  categoryAttrState.values = { ...getCategoryAttrDefaultValues(), ...saved };

  // 已存属性里只要有一项不在默认必填集里，就自动勾选「显示全部字段」，保证都能看到并修改
  const suggested = categoryAttrState.suggested || new Set();
  const extra = Object.keys(saved).filter(path =>
    !suggested.has(path) && !path.endsWith(".unit") &&
    !path.endsWith(".marketplace_id") && !path.endsWith(".language_tag")
  );
  if (extra.length) {
    const box = document.getElementById("categoryAttrShowAll");
    if (box) box.checked = true;
  }
  renderCategoryAttrs();
}

/** options 为空但 option_labels 有选项清单的字段: 渲染为多选复选框 + 自定义输入 */
function isCategoryMultiOptionField(field) {
  if (!field || field.type === "boolean") return false;
  const opts = field.options || [];
  const labels = field.option_labels || {};
  return opts.length === 0 && Object.keys(labels).length > 0;
}

function expandMultiValuePath(basePath, idx) {
  if (idx === 0) return basePath;
  return String(basePath || "").replace(/\.0\./, `.${idx}.`);
}

/** 读取多选字段当前已选值 (来自 categoryAttrState.values 展开路径 .0/.1/...) */
function getMultiOptionSelectedValues(basePath) {
  const vals = (categoryAttrState && categoryAttrState.values) || {};
  const out = [];
  for (let i = 0; i < 40; i++) {
    const v = vals[expandMultiValuePath(basePath, i)];
    if (v === undefined || v === null) continue;
    if (Array.isArray(v)) {
      v.forEach(x => { const s = String(x || "").trim(); if (s) out.push(s); });
    } else {
      const s = String(v).trim();
      if (s) out.push(s);
    }
  }
  return out;
}

/** 写入多选字段值到 state (清掉旧索引，按顺序展开为 .0/.1/...) */
function setMultiOptionFieldValues(basePath, values) {
  if (!categoryAttrState.values) categoryAttrState.values = {};
  for (let i = 0; i < 40; i++) delete categoryAttrState.values[expandMultiValuePath(basePath, i)];
  (values || []).forEach((v, i) => {
    const s = String(v || "").trim();
    if (s) categoryAttrState.values[expandMultiValuePath(basePath, i)] = s;
  });
}

function buildCategoryMultiOptionControl(field, current) {
  const labelMap = field.option_labels || {};
  const optionKeys = Object.keys(labelMap);
  const wrap = document.createElement("div");
  wrap.className = "cat-attr-multi-options";
  wrap.setAttribute("data-path", field.path);
  wrap.dataset.type = "multi-options";
  wrap.style.cssText = "display:flex; flex-direction:column; gap:8px; width:100%; min-width:0;";

  const listEl = document.createElement("div");
  listEl.className = "cat-multi-option-list";
  listEl.style.cssText = "display:flex; flex-wrap:wrap; gap:6px 12px; align-items:center;";
  wrap.appendChild(listEl);

  const selected = getMultiOptionSelectedValues(field.path);
  if (!selected.length && current !== undefined && current !== null && String(current).trim()) {
    selected.push(String(current).trim());
  }

  function createItem(value, displayRaw, checked) {
    const item = document.createElement("label");
    item.className = "cat-multi-option-item";
    item.style.cssText = "display:inline-flex; align-items:center; gap:5px; font-size:0.8rem; color:#334155; cursor:pointer; padding:3px 7px; border:1px solid #e2e8f0; border-radius:5px; background:#fff; line-height:1.4;";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.value = value;
    cb.dataset.multiOption = "1";
    cb.checked = !!checked;
    cb.style.cssText = "width:14px; height:14px; accent-color:#2563eb; cursor:pointer; flex-shrink:0;";
    const text = document.createElement("span");
    text.className = "cat-multi-option-text";
    text.dataset.rawLabel = displayRaw || value;
    text.textContent = getCategoryOptionDisplayText(displayRaw || value);
    item.appendChild(cb);
    item.appendChild(text);
    return item;
  }

  optionKeys.forEach(key => {
    listEl.appendChild(createItem(key, labelMap[key] || key, selected.includes(key)));
  });
  // 已选但不在标准选项内的自定义值 (编辑回显)
  selected.filter(v => !optionKeys.includes(v)).forEach(v => {
    listEl.appendChild(createItem(v, v, true));
  });

  const customRow = document.createElement("div");
  customRow.style.cssText = "display:flex; flex-wrap:wrap; gap:6px; align-items:center;";
  const otherLabel = document.createElement("span");
  otherLabel.textContent = "其它：";
  otherLabel.style.cssText = "font-size:0.78rem; color:#64748b; flex-shrink:0;";
  const customInp = document.createElement("input");
  customInp.type = "text";
  customInp.className = "form-input cat-multi-custom-input";
  customInp.placeholder = "输入后点「添加」";
  customInp.style.cssText = "flex:1; min-width:110px; padding:4px 8px; font-size:0.78rem; height:auto; width:auto;";
  const addBtn = document.createElement("button");
  addBtn.type = "button";
  addBtn.className = "btn btn-primary btn-sm cat-multi-add-btn";
  addBtn.textContent = "添加";
  addBtn.style.cssText = "font-size:0.75rem; padding:4px 10px; flex-shrink:0;";
  customRow.appendChild(otherLabel);
  customRow.appendChild(customInp);
  customRow.appendChild(addBtn);
  wrap.appendChild(customRow);

  function readSelected() {
    const vals = [];
    listEl.querySelectorAll('input[type="checkbox"][data-multi-option]').forEach(cb => {
      if (cb.checked) vals.push(cb.value);
    });
    return vals;
  }
  function syncSelected() {
    setMultiOptionFieldValues(field.path, readSelected());
  }
  function addCustom(rawValue) {
    const raw = String(rawValue || "").trim();
    if (!raw) {
      showToast("请先输入要添加的选项内容", "error");
      return false;
    }
    const allCbs = Array.from(listEl.querySelectorAll('input[type="checkbox"][data-multi-option]'));
    const matched = allCbs.find(cb => cb.value === raw || (labelMap[cb.value] || cb.value) === raw);
    if (matched) {
      matched.checked = true;
    } else {
      listEl.appendChild(createItem(raw, raw, true));
      requestCategoryOptionTranslations();
    }
    syncSelected();
    return true;
  }

  listEl.addEventListener("change", e => {
    const t = e.target;
    if (!t || !t.dataset || !t.dataset.multiOption) return;
    wrap.dataset.autoMaterial = "";
    syncSelected();
  });
  addBtn.addEventListener("click", () => {
    if (addCustom(customInp.value)) customInp.value = "";
  });
  customInp.addEventListener("keydown", e => {
    if (e.key === "Enter") {
      e.preventDefault();
      if (addCustom(customInp.value)) customInp.value = "";
    }
  });

  wrap._getSelectedValues = readSelected;
  wrap._setSelectedValues = function (vals) {
    const want = Array.isArray(vals) ? vals.map(v => String(v || "").trim()).filter(Boolean) : [];
    want.forEach(v => {
      const exists = Array.from(listEl.querySelectorAll('input[type="checkbox"][data-multi-option]'))
        .some(cb => cb.value === v || (labelMap[cb.value] || cb.value) === v);
      if (!exists) listEl.appendChild(createItem(v, v, false));
    });
    listEl.querySelectorAll('input[type="checkbox"][data-multi-option]').forEach(cb => {
      cb.checked = want.includes(cb.value) || want.includes(labelMap[cb.value] || cb.value);
    });
    syncSelected();
  };
  return wrap;
}

function buildCategoryAttrControl(field, value, isUnit) {
  const current = value == null ? "" : String(value);
  const opts = field.options || [];
  if (field.type === "boolean" || (opts.length && typeof opts[0] === "boolean")) {
    const list = opts.length ? opts : [false, true];
    const sel = document.createElement("select");
    sel.className = "form-select";
    sel.style.cssText = isUnit ? "flex:0 0 auto; width:auto; min-width:132px; max-width:100%;" : "flex:1; min-width:0; width:auto";
    sel.setAttribute("data-path", field.path);
    sel.dataset.type = "boolean";
    sel.innerHTML = '<option value="">请选择</option>' + list.map(o => {
      const s = String(o);
      const text = (field.option_labels || {})[s] || s;
      return `<option value="${catAttrEsc(s)}" data-raw-label="${catAttrEsc(text)}"${s === current ? " selected" : ""}>${catAttrEsc(getCategoryOptionDisplayText(text))}</option>`;
    }).join("");
    return sel;
  }
  if (isCategoryMultiOptionField(field)) {
    return buildCategoryMultiOptionControl(field, current);
  }
  if (opts.length) {
    const sel = document.createElement("select");
    sel.className = "form-select";
    sel.style.cssText = isUnit ? "flex:0 0 auto; width:auto; min-width:132px; max-width:100%;" : "flex:1; min-width:0; width:auto";
    sel.setAttribute("data-path", field.path);
    sel.dataset.type = field.type || "string";
    // 只有「单位」在单选项时才自动选中（如日本站长宽高的 centimeters）；普通枚举不代选
    const only = (isUnit && opts.length === 1) ? String(opts[0]) : "";
    const picked = current || only;
    sel.title = getCategoryOptionDisplayText((field.option_labels || {})[picked] || picked || "");
    sel.innerHTML = '<option value="">请选择</option>' + opts.map(o => {
      const s = String(o);
      const text = (field.option_labels || {})[s] || s;
      return `<option value="${catAttrEsc(s)}" data-raw-label="${catAttrEsc(text)}"${s === picked ? " selected" : ""}>${catAttrEsc(getCategoryOptionDisplayText(text))}</option>`;
    }).join("");
    return sel;
  }
  const inp = document.createElement("input");
  inp.className = "form-input";
  inp.type = (field.type === "number" || field.type === "integer") ? "number" : "text";
  inp.style.cssText = isUnit ? "flex:0 0 auto; width:auto; min-width:132px; max-width:100%;" : "flex:1; min-width:0; width:auto";
  inp.setAttribute("data-path", field.path);
  inp.dataset.type = field.type || "string";
  inp.value = current;
  if (field.max_length) inp.maxLength = field.max_length;
  if (field.path === "model_number.0.value") {
    const curModelNumber = (document.getElementById("modelNumberInput")?.value || "").trim();
    inp.dataset.autoModelNumber = (!current || current === curModelNumber) ? "1" : "0";
    inp.addEventListener("input", () => { inp.dataset.autoModelNumber = "0"; });
  }
  if (field.path === "model_name.0.value") {
    const curModelName = (document.getElementById("modelNameInput")?.value || "").trim();
    inp.dataset.autoModelName = (!current || current === curModelName) ? "1" : "0";
    inp.addEventListener("input", () => { inp.dataset.autoModelName = "0"; });
  }
  if (isCategoryDimensionField(field)) {
    const dims = getSmallestVariantDims();
    const defVal = dims ? getDimensionValueForPath(field.path, dims) : 0;
    const defStr = defVal > 0 ? String(Number(defVal.toFixed(2))) : "";
    if (!current || (defStr && String(current) === defStr)) inp.dataset.autoDim = "1";
    inp.addEventListener("input", () => { inp.dataset.autoDim = ""; });
  }
  if (field.path === CAT_MATERIAL_PATH) {
    const curTitle = (document.getElementById("titleInput")?.value || "").trim();
    const cached = curTitle ? window.categoryMaterialCache[curTitle] : null;
    if (cached && cached.material_ja === current) inp.dataset.autoMaterial = "1";
    inp.addEventListener("input", () => { inp.dataset.autoMaterial = ""; });
  }
  return inp;
}

function buildCategoryAttrField(field, unitField, values) {
  const box = document.createElement("div");
  box.className = "cat-attr-field";
  box.dataset.valuePath = field.path || "";
  box.dataset.required = field.required ? "1" : "0";
  if (unitField) {
    box.dataset.unitPath = unitField.path || "";
    box.dataset.unitRequired = unitField.required ? "1" : "0";
  }
  box.style.cssText = "border:2px solid transparent; border-radius:8px; padding:6px 8px; transition:border-color .15s, background-color .15s, box-shadow .15s;";

  const label = document.createElement("label");
  label.className = "form-label";
  label.style.cssText = "font-size:0.8rem; margin-bottom:4px; display:block;";

  const title = document.createElement("span");
  title.textContent = field.label_zh || field.label || field.path;
  label.appendChild(title);
  if (field.required) {
    const star = document.createElement("span");
    star.textContent = " *";
    star.style.color = "#ef4444";
    label.appendChild(star);
  }
  if (field.label && field.label_zh) {
    const jp = document.createElement("span");
    jp.textContent = field.label;
    jp.style.cssText = "font-weight:400; color:var(--text-muted); font-size:0.72rem; margin-left:6px;";
    label.appendChild(jp);
  }
  if (field.required || (unitField && unitField.required)) {
    const missingBadge = document.createElement("span");
    missingBadge.className = "cat-required-missing-badge";
    missingBadge.textContent = "未填写";
    missingBadge.style.cssText = "display:none; margin-left:6px; font-size:0.68rem; font-weight:700; color:#b91c1c; background:#fee2e2; border:1px solid #fca5a5; border-radius:4px; padding:1px 6px; vertical-align:middle;";
    label.appendChild(missingBadge);
  }
  box.appendChild(label);

  const row = document.createElement("div");
  row.style.cssText = "display:flex; flex-wrap:wrap; gap:6px; align-items:center;";
  row.appendChild(buildCategoryAttrControl(field, values[field.path], false));
  if (unitField) row.appendChild(buildCategoryAttrControl(unitField, values[unitField.path], true));
  box.appendChild(row);
  // 「材料/素材」字段：输入框旁附带中文解释 (大模型标题材质分析结果 / 已有材质译文)
  if (field.path === CAT_MATERIAL_PATH) {
    const zhHint = document.createElement("div");
    zhHint.className = "cat-attr-material-zh";
    zhHint.setAttribute("data-material-zh", "1");
    zhHint.style.cssText = "margin-top:5px; font-size:0.76rem; line-height:1.45; color:#64748b; word-break:break-word;";
    box.appendChild(zhHint);
  }
  return box;
}

/** 判断单个控件是否已有值（多选复选框组有勾选即算有值） */
function isCategoryControlFilled(el) {
  if (!el) return false;
  if (el.dataset && el.dataset.type === "multi-options") {
    return !!el.querySelector('input[type="checkbox"][data-multi-option]:checked');
  }
  return String(el.value ?? "").trim() !== "";
}

/** 刷新「未录入必填项」红框标识：必填且为空 → 红色边框 + 浅红底 + 「未填写」角标 */
function refreshCategoryRequiredHighlights() {
  document.querySelectorAll("#categoryAttrBody .cat-attr-field").forEach(box => {
    const mainPath = box.dataset.valuePath || "";
    const unitPath = box.dataset.unitPath || "";
    const required = box.dataset.required === "1";
    const unitRequired = box.dataset.unitRequired === "1";

    const controls = Array.from(box.querySelectorAll("[data-path]"));
    const mainEl = mainPath ? controls.find(el => (el.dataset.path || "") === mainPath) : null;
    const unitEl = unitPath ? controls.find(el => (el.dataset.path || "") === unitPath) : null;

    const mainMissing = required && !isCategoryControlFilled(mainEl);
    const unitMissing = unitRequired && !!unitPath && !isCategoryControlFilled(unitEl);
    const missing = mainMissing || unitMissing;

    if (missing) {
      box.style.borderColor = "#ef4444";
      box.style.backgroundColor = "#fff5f5";
      box.style.boxShadow = "0 0 0 3px rgba(239,68,68,0.12)";
    } else {
      box.style.borderColor = "transparent";
      box.style.backgroundColor = "";
      box.style.boxShadow = "";
    }
    const badge = box.querySelector(".cat-required-missing-badge");
    if (badge) badge.style.display = missing ? "inline-block" : "none";
    const label = box.querySelector(".form-label");
    if (label) label.style.color = missing ? "#b91c1c" : "";
  });
}

// 商品包装字段（长 / 宽 / 高 / 重量）：归拢到同一个高亮区块展示
function isCategoryPackagingField(field) {
  const path = field?.path || "";
  return path.startsWith("item_package_dimensions.") || path.startsWith("item_package_weight.");
}

function getCategoryPackagingRank(path) {
  if (/\.length\.value$/.test(path)) return 0;
  if (/\.width\.value$/.test(path)) return 1;
  if (/\.height\.value$/.test(path)) return 2;
  if (path.startsWith("item_package_weight.")) return 3;
  return 9;
}

function buildCategoryPackagingBlock(fields, unitsMap, values) {
  const wrap = document.createElement("div");
  wrap.className = "cat-attr-pkg-block";
  wrap.style.cssText = "grid-column:1 / -1; border:1px solid #dbeafe; background:#f8fbff; border-radius:8px; padding:12px 14px;";
  const title = document.createElement("div");
  title.style.cssText = "font-size:0.82rem; font-weight:700; color:#1d4ed8; margin-bottom:10px;";
  title.textContent = "📦 商品包装（长 · 宽 · 高 · 重量）";
  wrap.appendChild(title);
  const grid = document.createElement("div");
  grid.style.cssText = "display:grid; grid-template-columns:repeat(auto-fit, minmax(320px, 1fr)); gap:12px 16px; align-items:start;";
  fields.forEach(field => {
    grid.appendChild(buildCategoryAttrField(field, unitsMap[field.path], values));
  });
  wrap.appendChild(grid);
  return wrap;
}

// 商品尺寸（品目の寸法 / 商品尺寸 / 商品本体サイズ 等）：按分组独立归拢到单独高亮区块
function isCategoryProductDimensionGroup(group) {
  if (!group) return false;
  const key = String(group.group || "").toLowerCase();
  if (key === "item_package_dimensions" || key === "item_package_weight") return false;
  const blob = `${group.group || ""} ${group.title || ""} ${group.title_en || ""}`;
  if (/パッケージ|包装|包裹/.test(blob)) return false;
  if (/(品目|商品).*(寸法|サイズ|尺寸)/.test(blob)) return true;
  return /商品尺寸|产品尺寸|商品本体サイズ|品目の寸法|品目寸法/.test(blob);
}

function isCategoryDimensionField(field) {
  if (!field || !field.path) return false;
  const groups = categoryAttrState.groups || [];
  for (let i = 0; i < groups.length; i++) {
    const group = groups[i];
    if (!isCategoryProductDimensionGroup(group)) continue;
    if ((group.fields || []).some(f => f.path === field.path)) return true;
  }
  return false;
}

function getCategoryDimensionRank(path) {
  const p = String(path || "");
  if (/\.(length|depth)\.value$/.test(p)) return 0;
  if (/\.width\.value$/.test(p)) return 1;
  if (/\.(thickness|height)\.value$/.test(p)) return 2;
  return 9;
}

/** 多变体/产品尺寸变化时同步商品尺寸区块的自动填充字段（仅未被用户手动修改的字段） */
function syncCategoryDimensionDefaults() {
  const dims = getSmallestVariantDims();
  if (!dims) return;
  document.querySelectorAll("#categoryAttrBody input[data-path]").forEach(inp => {
    const box = inp.closest ? inp.closest(".cat-attr-dim-block") : null;
    if (!box) return;
    const path = inp.dataset.path || "";
    const val = getDimensionValueForPath(path, dims);
    if (!(val > 0)) return;
    if ((inp.value || "").trim() && inp.dataset.autoDim !== "1") return;
    const text = String(Number(val.toFixed(2)));
    inp.value = text;
    inp.dataset.autoDim = "1";
    if (categoryAttrState.values) categoryAttrState.values[path] = text;
  });
  refreshCategoryRequiredHighlights();
}

function buildCategoryDimensionBlock(group, fields, unitsMap, values) {
  const wrap = document.createElement("div");
  wrap.className = "cat-attr-dim-block";
  wrap.style.cssText = "grid-column:1 / -1; border:1px solid #dbeafe; background:#f8fbff; border-radius:8px; padding:12px 14px;";
  const title = document.createElement("div");
  title.style.cssText = "font-size:0.82rem; font-weight:700; color:#1d4ed8; margin-bottom:10px; display:flex; align-items:baseline; gap:8px; flex-wrap:wrap;";
  const mainTitle = document.createElement("span");
  mainTitle.textContent = `📐 ${group.title || group.title_en || group.group || "商品尺寸"}`;
  title.appendChild(mainTitle);
  if (group.title_en && group.title_en !== group.title) {
    const sub = document.createElement("span");
    sub.style.cssText = "font-size:0.74rem; font-weight:400; color:#64748b;";
    sub.textContent = group.title_en;
    title.appendChild(sub);
  }
  wrap.appendChild(title);
  const grid = document.createElement("div");
  grid.style.cssText = "display:grid; grid-template-columns:repeat(auto-fit, minmax(320px, 1fr)); gap:12px 16px; align-items:start;";
  fields.forEach(field => {
    grid.appendChild(buildCategoryAttrField(field, unitsMap[field.path], values));
  });
  wrap.appendChild(grid);
  return wrap;
}

// 普通属性组：同一 group 下的所有字段放进同一区域卡片展示
function buildCategoryGroupBlock(group, fields, unitsMap, values) {
  const wrap = document.createElement("div");
  wrap.className = "cat-attr-group-block";
  const hasWide = fields.length >= 3 || fields.some(isCategoryMultiOptionField);
  wrap.style.cssText = "background:#ffffff; border:1px solid #e2e8f0; border-radius:8px; padding:10px 12px; min-width:0;" + (hasWide ? " grid-column:1 / -1;" : "");

  const groupTitle = group.title || group.title_en || group.group || "属性组";
  const singleLabel = fields.length === 1 ? (fields[0].label_zh || fields[0].label || "") : "";
  const showHeader = fields.length > 1 || !singleLabel || !(groupTitle.includes(singleLabel) || singleLabel.includes(groupTitle));
  if (showHeader) {
    const header = document.createElement("div");
    header.style.cssText = "display:flex; align-items:baseline; gap:6px; flex-wrap:wrap; margin-bottom:8px; padding-bottom:6px; border-bottom:1px dashed #e2e8f0;";
    const title = document.createElement("span");
    title.style.cssText = "font-size:0.78rem; font-weight:700; color:#334155;";
    title.textContent = groupTitle;
    header.appendChild(title);
    if (group.title_en && group.title_en !== groupTitle) {
      const sub = document.createElement("span");
      sub.style.cssText = "font-size:0.72rem; color:var(--text-muted);";
      sub.textContent = group.title_en;
      header.appendChild(sub);
    }
    wrap.appendChild(header);
  }

  const fieldWrap = document.createElement("div");
  fieldWrap.style.cssText = (hasWide && fields.length > 1)
    ? "display:grid; grid-template-columns:repeat(auto-fit, minmax(280px, 1fr)); gap:12px 16px; align-items:start;"
    : "display:flex; flex-direction:column; gap:10px;";
  fields.forEach(field => {
    fieldWrap.appendChild(buildCategoryAttrField(field, unitsMap[field.path], values));
  });
  wrap.appendChild(fieldWrap);
  return wrap;
}

// 判断字段当前是否已有值（含默认/自动填充/已保存/用户已填）
function isCategoryFieldFilled(field) {
  if (!field || !field.path) return false;
  if (isCategoryMultiOptionField(field)) {
    if (getMultiOptionSelectedValues(field.path).length > 0) return true;
    // 材料字段会由大模型根据标题自动填充，视为默认已填，排序时归入已填写组
    if (field.path === CAT_MATERIAL_PATH && (document.getElementById("titleInput")?.value || "").trim()) return true;
    return false;
  }
  const v = (categoryAttrState.values || {})[field.path];
  return !(v === undefined || v === null || String(v).trim() === "");
}

/** 分组填充度: 0=没有任何已填内容(最靠前) → 1=全部已填/默认已填(最靠后) */
function getCategoryGroupFillRatio(fields) {
  const valueFields = (fields || []).filter(f => f && f.kind !== "unit");
  if (!valueFields.length) return 1;
  const filled = valueFields.filter(isCategoryFieldFilled).length;
  return filled / valueFields.length;
}

function renderCategoryAttrs() {
  const section = document.getElementById("categoryAttrSection");
  const body = document.getElementById("categoryAttrBody");
  const emptyEl = document.getElementById("categoryAttrEmpty");
  const badge = document.getElementById("categoryAttrBadge");
  if (!section || !body) return;

  // 重渲染前先收回当前已填的值（勾选「显示全部字段」会触发重渲染）
  if (body.children.length) {
    categoryAttrState.values = { ...categoryAttrState.values, ...collectCategoryAttrs() };
  }

  const groups = categoryAttrState.groups || [];
  if (!groups.length) { section.style.display = "none"; return; }

  const showAll = !!document.getElementById("categoryAttrShowAll")?.checked;
  const values = categoryAttrState.values || {};
  body.innerHTML = "";

  // 同一 group 的字段统一放进一个区域卡片；商品包装、商品尺寸单独使用高亮区块
  const allUnits = {};
  groups.forEach(group => {
    (group.fields || []).forEach(f => { if (f.kind === "unit" && f.unit_of) allUnits[f.unit_of] = f; });
  });
  const packagingFields = [];
  groups.forEach(group => {
    (group.fields || []).forEach(field => {
      if (field.kind === "unit" || !isCategoryPackagingField(field)) return;
      if (!showAll && !categoryAttrState.suggested.has(field.path)) return;
      packagingFields.push(field);
    });
  });
  packagingFields.sort((a, b) => getCategoryPackagingRank(a.path) - getCategoryPackagingRank(b.path));

  // 归拢渲染条目：包装区块、商品尺寸区块、普通 group 卡片
  const entries = [];
  let order = 0;
  let packagingQueued = false;
  groups.forEach(group => {
    // 商品尺寸整组归入专属区块
    if (isCategoryProductDimensionGroup(group)) {
      const dimFields = (group.fields || []).filter(field =>
        field.kind !== "unit" && !isCategoryPackagingField(field) &&
        (showAll || categoryAttrState.suggested.has(field.path))
      );
      if (dimFields.length) {
        dimFields.sort((a, b) => getCategoryDimensionRank(a.path) - getCategoryDimensionRank(b.path));
        entries.push({ kind: "dim", order: order++, group, fields: dimFields });
      }
      return;
    }

    const groupFields = [];
    let hasPackaging = false;
    (group.fields || []).forEach(field => {
      if (field.kind === "unit") return;
      if (isCategoryPackagingField(field)) {
        if (showAll || categoryAttrState.suggested.has(field.path)) hasPackaging = true;
        return;
      }
      if (!showAll && !categoryAttrState.suggested.has(field.path)) return;
      groupFields.push(field);
    });
    if (hasPackaging && !packagingQueued && packagingFields.length) {
      packagingQueued = true;
      entries.push({ kind: "pkg", order: order++, fields: packagingFields });
    }
    if (groupFields.length) {
      entries.push({ kind: "group", order: order++, group, fields: groupFields });
    }
  });
  if (!packagingQueued && packagingFields.length) {
    entries.push({ kind: "pkg", order: order++, fields: packagingFields });
  }

  // 排序规则：没有填写内容的 group 优先往前放；已经默认填写/填完的 group 往后放（同分保持原顺序）
  entries.forEach(entry => { entry.fillRatio = getCategoryGroupFillRatio(entry.fields); });
  entries.sort((a, b) => (a.fillRatio - b.fillRatio) || (a.order - b.order));

  let rendered = 0;
  entries.forEach(entry => {
    if (entry.kind === "pkg") {
      body.appendChild(buildCategoryPackagingBlock(entry.fields, allUnits, values));
    } else if (entry.kind === "dim") {
      body.appendChild(buildCategoryDimensionBlock(entry.group, entry.fields, allUnits, values));
    } else {
      body.appendChild(buildCategoryGroupBlock(entry.group, entry.fields, allUnits, values));
    }
    rendered += entry.fields.length;
  });

  section.style.display = "";
  if (!rendered) {
    if (emptyEl) {
      emptyEl.style.display = "block";
      emptyEl.textContent = "该类目没有额外必填属性，可勾选右上角「显示全部字段」查看可选项。";
    }
    if (badge) badge.textContent = "无必填项";
  } else {
    if (emptyEl) emptyEl.style.display = "none";
    if (badge) badge.textContent = `属性 ${rendered} 项`;
  }
  // 商品尺寸区块默认值覆盖 (多变体最小尺寸/产品品目寸法)
  syncCategoryDimensionDefaults();
  // 型号名称 / 型号 默认同步产品属性中的モデル名 / 品番・型番(型号)
  syncCategoryModelNameDefault();
  syncCategoryModelNumberDefault();
  // 「材料/素材」基于标题异步分析主要材质 (默认填入日文 + 旁注中文解释)
  requestCategoryMaterialAutoFill();
  // 下拉选项若为日文，异步批量翻译中文并刷新展示为「日文（中文翻译）」
  requestCategoryOptionTranslations();
  // 未录入的必填项红框标识
  refreshCategoryRequiredHighlights();
}
