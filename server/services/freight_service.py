"""日本佐川小包运费试算 — FreightService

数据来源: 初岛国际日本专线价格表 →「日本佐川小包报价」工作表
  首重/续重 (按 0.5KG 档) + 计泡规则 (6000) + 附加费

计费规则 (摘自报价表备注):
  1. 实重与材重(长*宽*高/6000) 取大者
  2. 三边和 ≤140cm 免计泡; 141~160cm 记半泡; >160cm 全泡 (另加 80 元/票)
  3. 单边 >1m 加收 35 元超长派送费
  4. 冲绳县偏远附加费 85 元/票
  5. 单件实重 >20kg 或三边和 >260cm: 需单独确认国际运费
"""
import math
import os
import re
from typing import Any, Dict, List

from server.database import get_setting

DEFAULT_FILE = "/Users/gx/Desktop/amazon/货代报价/2026.5.16初岛国际日本最新报价.xlsx"
DEFAULT_TIERS = [
    {"max": 2.0, "first": 34, "cont": 6, "label": "0.1–2KG"},
    {"max": 5.0, "first": 35, "cont": 7, "label": "2.1–5KG"},
    {"max": 10.0, "first": 36, "cont": 8, "label": "5.1–10KG"},
    {"max": 20.0, "first": 36, "cont": 8, "label": "10.1–20KG"},
]
VOL_DIVISOR = 6000
SURCHARGE_LONG = 35          # 单边 >100cm 超长派送费
SURCHARGE_FULL_VOL = 80      # 三边和 >160cm 全泡附加费
SURCHARGE_OKINAWA = 85       # 冲绳偏远


def _parse_tiers() -> List[Dict[str, Any]]:
    """从报价表解析首重/续重档位, 失败则用内置默认值"""
    switch = str(get_setting("japan_price_parse") or "1") != "0"
    if not switch:
        return DEFAULT_TIERS
    path = get_setting("japan_price_file") or DEFAULT_FILE
    if not os.path.exists(path):
        return DEFAULT_TIERS
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        ws = wb["日本佐川小包报价"]
        tiers: List[Dict[str, Any]] = []
        for row in ws.iter_rows(min_row=5, max_row=8, max_col=5, values_only=True):
            label, _blank, first, cont, vol_rule = row[0], row[1], row[2], row[3], row[4]
            if not isinstance(first, (int, float)) or not isinstance(cont, (int, float)):
                continue
            # 从「（0.1--2Kg）长*宽*高/6000」里取上限
            upper = 0.0
            text = str(vol_rule or "")
            nums = []
            for chunk in text.replace("（", "(").replace("）", ")").split(")"):
                if "--" in chunk or "~" in chunk:
                    part = chunk.replace("(", "").replace("Kg", "").replace("KG", "")
                    for v in part.replace("~", "--").split("--"):
                        try:
                            nums.append(float(v.strip()))
                        except Exception:
                            pass
            if nums:
                upper = max(nums)
            if upper:
                label = f"{upper:.1f}KG 以内"
                m = re.search(r"([\d.]+)\s*--\s*([\d.]+)\s*[Kk][Gg]", text)
                if m:
                    label = f"{float(m.group(1)):g}–{float(m.group(2)):g}KG"
                tiers.append({"max": upper, "first": float(first),
                              "cont": float(cont), "label": label})
        wb.close()
        return tiers or DEFAULT_TIERS
    except Exception:
        return DEFAULT_TIERS


def _round_half_up_to_half(w: float) -> float:
    """向上取整到 0.5KG, 最低 0.5"""
    if w <= 0:
        return 0.0
    return max(0.5, math.ceil(round(w * 2, 6)) / 2)


class FreightService:

    @staticmethod
    def tiers() -> List[Dict[str, Any]]:
        return _parse_tiers()

    @staticmethod
    def calc(length: float, width: float, height: float, weight: float,
             okinawa: bool = False) -> Dict[str, Any]:
        L, W, H = float(length or 0), float(width or 0), float(height or 0)
        actual = float(weight or 0)
        if min(L, W, H) <= 0 or actual <= 0:
            raise ValueError("长/宽/高/重量都必须大于 0")

        vol = L * W * H / VOL_DIVISOR
        sum3 = L + W + H
        longest = max(L, W, H)

        # 计泡规则
        if sum3 <= 140:
            mode, charge = "免计泡（三边和 ≤140cm）", actual
        elif sum3 <= 160:
            mode = "半泡（141~160cm）"
            charge = max(actual, (actual + vol) / 2)
        else:
            mode = "全泡（>160cm）"
            charge = max(actual, vol)

        billed = _round_half_up_to_half(charge)
        tiers = FreightService.tiers()
        tier = next((t for t in tiers if billed <= t["max"]), None)

        items: List[Dict[str, Any]] = []
        warn: List[str] = []
        base = 0.0
        if tier:
            steps = int(round(billed / 0.5))
            base = float(tier["first"]) + max(0, steps - 1) * float(tier["cont"])
            items.append({"name": f"运费（{tier['label']}档  首重{int(tier['first'])} + 续重{int(tier['cont'])}/0.5KG ×{max(0, steps - 1)}）",
                          "amount": round(base, 2)})
        else:
            warn.append("计费重超过 20KG，国际运费需单独确认")

        if longest > 100:
            items.append({"name": "超长派送费（单边 >100cm）", "amount": SURCHARGE_LONG})
        if sum3 > 160:
            items.append({"name": "全泡附加费（三边和 >160cm）", "amount": SURCHARGE_FULL_VOL})
        if okinawa:
            items.append({"name": "冲绳偏远附加费", "amount": SURCHARGE_OKINAWA})
        if actual > 20 or sum3 > 260:
            warn.append("单件实重 >20KG 或三边和 >260cm，需单独确认国际运费")

        total = round(sum(i["amount"] for i in items), 2) if tier else None
        return {
            "input": {"length": L, "width": W, "height": H, "weight": actual,
                      "okinawa": bool(okinawa)},
            "volume_weight": round(vol, 2),
            "sum3": round(sum3, 1),
            "longest": round(longest, 1),
            "bubble_mode": mode,
            "chargeable": round(charge, 2),
            "billed_weight": billed,
            "tier": tier["label"] if tier else "",
            "items": items,
            "total": total,
            "warnings": warn,
            "tiers": tiers,
        }
