# 店小秘 · 亚马逊类目属性 Schema（必填项）接口识别

> 实测：2026-12-09，编辑页 `https://www.dianxiaomi.com/web/amazon/edit?id=220114595389450532`（店铺 9159582 / 日本站 JP）
> 代码：`core/dxm_category_attr.py`

## 一、结论

能识别。但**必填项不在任何 JSON 接口里**，而是跟「类目 / 产品类型」绑定，以 **JS 包**的形式下发：

```
nodePathId ──getCategoryBySiteNodePath──▶ categoryId + productType + 内部 id
                                        └──getAttrJsUrl──▶ 签名 COS 地址（.umd.js，约 1 小时有效）
                                                              └─下载→Node 执行→getFieldMap() 里带 required
```

`getFieldMap()` 每个字段自带 `required`、`fieldType`、`options/optionLabels`、`maxLength/minLength`，
所以「这个类目有哪些必填属性、什么类型、有哪些枚举值」都能程序化拿到。

## 二、接口

| 步骤 | 接口 | 参数 |
|---|---|---|
| 1. 类目 → 产品类型 | `POST /api/amazonProductSp/getCategoryBySiteNodePath.json` | `site=JP&nodePath=<nodePathId>` |
| 2. 取 schema 地址 | `POST /api/amazonProductSp/getAttrJsUrl.json` | `site=JP&productType=BUCKET&id=<类目内部 id>` |
| 3. 下载 schema | `GET <data>` | 返回的签名 URL，直接 GET，无需 Cookie |

返回的 URL 形如：

```
https://amazon-schema-data-1251220924.cos.ap-guangzhou.myqcloud.com/js/9445779.JP.BUCKET.umd.js
    ?q-sign-algorithm=sha1&q-ak=...&q-sign-time=1796794283;1796797883&...&x-cos-security-token=...
```

`9445779.JP.BUCKET` 是 schema 的版本前缀（账号/站点/产品类型），**不要硬编码**，用接口返回值。

## 三、schema 包的结构

UMD 包，浏览器里挂 `window.FormSchema`，Node 里可直接执行：

```js
const mod = {exports: {}};
new Function('module', 'exports', src)(mod, mod.exports);   // 走 CommonJS 分支
const {getFieldMap, VirtualForm} = mod.exports;
```

导出 13 个成员，关键四个：

| 成员 | 内容 |
|---|---|
| `getFieldMap()` | 字段全路径 → `{name, required, fieldType, maxItems, maxLength, minLength, options, optionLabels}` |
| `VirtualForm.metadata` | 字段全路径 → `{title(日文), tTitle(中文), description, tDescription, editable, examples, default_}` |
| `VirtualForm.affected` | 字段 → 变更后要**联动清空**的字段列表 |
| `VirtualForm.variation` | 该产品类型可用的变体主题（如 `color/size/set_name`…） |

字段示例：

```json
"brand.0.value":         {"name":"brand.0.value","required":true,"maxItems":1,"maxLength":50,"fieldType":"string"}
"batteries_required.0.value": {"name":"...","required":true,"fieldType":"boolean",
                          "options":[false,true],"optionLabels":{"false":"いいえ","true":"はい"}}
"item_package_weight.0.value": {"fieldType":"number", ...}
```

## 四、实测对比（证明随类目变化）

| 类目 | productType | 字段总数 | required 字段 | 页面渲染的必填行 |
|---|---|---|---|---|
| 油漆桶（ペイントバケツ） | `BUCKET` | 298 | 42 | 24 |
| 玩具纸币（おもちゃコイン・紙幣） | `GAMES` | 283 | 47 | — |

两个类目的必填字段集合**只有 29 个相同**，其余各自不同 —— 与页面上「换类目就换必填项」的表现一致。

### 为什么 42 个 required 对 24 行界面

- 一个属性在 schema 里常拆成多个子字段：`brand.0.value` + `brand.0.language_tag`，页面上是**一个输入框**；
- 尺寸/重量这类：`item_package_dimensions.0.length` / `.length.unit` 在页面上是**两行**（数值 + 单位）；
- 顶层 `item_name` / `brand` / `bullet_point` / `product_description` 在页面上归到「产品信息」区，不在「产品属性」区；
- 所以正确用法是**按顶层属性归并**（`attr = name.split('.')[0]`），再按页面的分区取舍。

## 五、用法

```bash
# 直接输出某类目的必填属性
PYTHONPATH=. python3 -m core.dxm_category_attr 2016930051/4117581051/10328995051/10329001051 JP
```

```python
from core.dxm_category_attr import fetch_schema, required_attributes

schema = fetch_schema("2016930051/4117581051/10328995051/10329001051", site="JP")
print(schema["schemaProductType"])          # 9445779.JP.BUCKET
print(schema["category"]["productType"])    # BUCKET ← 建品/属性都要用

for item in required_attributes(schema):
    print(item["attr"], item["title_zh"], item["fields"])

# 取某字段的类型和枚举
f = schema["fields"]["batteries_required.0.value"]
print(f["fieldType"], f["options"], f["optionLabels"])
```

## 六、注意事项

1. **必须用 `nodePath` 换 productType**：`getCategoryBySiteNodePath` 的参数是 `nodePath`（`/` 连接的 nodePathId），传 `categoryId` 会报「站点或者分类路径不能为空」。
2. **签名 URL 约 1 小时有效**（`q-sign-time` 首尾差 3600 秒），每次现取，别缓存地址；schema 包本身可以缓存。
3. **必须在 Node 里执行**：`required` 是函数运行时构造出来的（`validate(B,u)=>u({name:'brand.0.value',required:!0,...})`），正则硬抠容易漏，直接 `new Function` 执行最稳。
4. **`site` 是两位站点码**（`JP`），和 `marketPlaceId` 不是一回事。
5. **`affected` 表示联动清空**：改了 A 要清掉 B，做自动填表时不能只写值，得按这个表清理冲突字段（例如填了 `merchant_suggested_asin` 会清 `externally_assigned_product_identifier`）。
6. **`required` ≠ 一定校验**：部分字段受 `parentage_level`（父/子）等条件影响，前端渲染时还有隐藏/联动逻辑；以「页面红星的字段」为准做兜底。

## 七、与建品的衔接

建品 zip 里的 `productAttr` 就是这些属性的值，键是**顶层属性名**：

```json
"item_package_weight":[{"unit":"kilograms","value":"1","marketplace_id":"A1VC38T7YXB528"}]
```

所以自动建品的属性校验顺序建议：

1. `fetch_schema(nodePath)` 拿 required 属性列表和类型；
2. 对照模板已有的 `productAttr`，缺哪个补哪个；
3. 枚举字段用 `options` 校验，数字字段按 `fieldType=number` 转换；
4. 保存失败时，把服务端 `msg` 和 required 列表对照，快速定位漏填项。

## 九、schema 的 required ≠ 页面必填（字段覆盖表）

**现象**：`merchant_suggested_asin.0.value`（商家建议的 ASIN）在 schema 里 `required: true`，
但在店小秘页面上默认不显示、要点「更多属性」才出现，也不标红星。

**原因**：店小秘前端有一张字段覆盖表（`assets/form-*.js` 里的 `Tr`），在渲染前覆盖 schema 的字段定义：

```js
Tr = {
  [merchant_suggested_asin.0.value]: { field: { name, required: !1 } },   // ← 强改为非必填
  [item_type_keyword.0.value]:       { field: { name, hidden: !0 } },
  [recommended_browse_nodes.0.value]:{ field: { name, hidden: !0 } },
  [parentage_level.0.value]:         { field: { name, forbidden: !0 } },
  ...
}
```

页面属性区有两个模式：`required`（默认，收起）与 `all`（更多属性）。默认只看 `field.required`，
所以 ASIN 被改成 false 后就落到「更多属性」里。

覆盖表（2026-12 抓取，已落到 `core/dxm_category_attr.py` 的 `PAGE_FIELD_OVERRIDES`）：

| 字段 | 页面覆盖 |
|---|---|
| `merchant_suggested_asin.0.value` | `required: false` |
| `item_type_keyword.0.value` | `hidden: true` |
| `recommended_browse_nodes.0.value` | `hidden: true` |
| `parentage_level.0.value` | `forbidden: true` |
| `child_parent_sku_relationship.0.child_relationship_type` | `forbidden: true` |
| `condition_type.0.value` | `required: true`，默认 `new_new` |
| `child_parent_sku_relationship.0.parent_sku` | `required: true`，maxLength 40 |
| `externally_assigned_product_identifier.0.value` | `required: true`，maxLength 20 |
| `fulfillment_availability.0.is_inventory_available` | `required: false` |
| `brand.0.value` | `required: true`，maxLength 50 |
| `supplier_declared_has_product_identifier_exemption.0.value` | `required: true`，默认 `false`（GTIN 豁免） |
| `fulfillment_availability.0.lead_time_to_ship_max_days` | number |
| `product_description.0.value` / `bullet_point.0.value` | `required: true` |
| `variation_theme.0.name` | `editable: false` |

另外有两组只在页面层存在的价格字段（`purchasable_offer.*`、`discounted_price.*`）不走 schema，未纳入。

### 对我们页面的影响

`fetch_schema()` 已自动套用这张表：

- `required` 被覆盖后，`suggested_fields()`（默认渲染集）不再包含 ASIN；
- `hidden` / `forbidden` 的字段在 `form_fields()` 里直接剔除，不会出现在「显示全部字段」；
- `default_` 的覆盖写进 metadata，`build_product_attr()` 会自动补值（如 GTIN 豁免=false、商品状况=new_new），不需要用户填。

实测（烧烤架类目）：默认渲染从 22 项降到 20 项，ASIN 只出现在「显示全部字段」里，不再标星。
