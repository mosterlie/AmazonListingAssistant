"""WPS 嵌入单元格图片 (DISPIMG) — 纯 Python 后处理

在已生成的 xlsx 上追加：
  xl/cellimages.xml (+ .rels)    WPS 单元格图片定义 (cellImageRPr sqref 绑定单元格)
  xl/media/xxx.jpg               图片二进制 (内嵌, 不依赖外链)
  工作表单元格                   公式 _xlfn.DISPIMG("ID_xxx",1)
WPS 打开时显示为「嵌入单元格图片」; 删除该列时图片随单元格一起删除。
"""
import posixpath
import re
import secrets
import xml.etree.ElementTree as ET
import zipfile
from io import BytesIO
from typing import List, Tuple

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_ETC = "http://www.wps.cn/officeDocument/2017/etCustomData"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"

WPS_CELLIMAGE_REL_TYPE = "http://www.wps.cn/officeDocument/2020/cellImage"
WPS_CELLIMAGE_CONTENT_TYPE = "application/vnd.wps-officedocument.cellimage+xml"
IMAGE_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"

_DEFAULT_NS = {"sheet": NS_MAIN, "rels": NS_REL, "ct": NS_CT}


def _register_all():
    ET.register_namespace("", NS_MAIN)
    ET.register_namespace("r", NS_R)
    ET.register_namespace("xdr", NS_XDR)
    ET.register_namespace("a", NS_A)
    ET.register_namespace("etc", NS_ETC)


def _to_xml(root, kind: str) -> bytes:
    """按文件类型切换默认命名空间后序列化, 结束后恢复"""
    _register_all()
    default_ns = _DEFAULT_NS.get(kind)
    if default_ns:
        ET.register_namespace("", default_ns)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _next_rid(rel_root) -> str:
    mx = 0
    for rel in rel_root.findall(f"{{{NS_REL}}}Relationship"):
        m = re.match(r"rId(\d+)$", rel.attrib.get("Id", ""))
        if m:
            mx = max(mx, int(m.group(1)))
    return f"rId{mx + 1}"


def _col_letters(ref: str) -> str:
    return "".join(ch for ch in ref if ch.isalpha()).upper()


def _col_index(ref: str) -> int:
    num = 0
    for ch in _col_letters(ref):
        num = num * 26 + ord(ch) - ord("A") + 1
    return num


def _ensure_content_types(ct_root, exts):
    def has_default(ext):
        return any(n.attrib.get("Extension", "").lower() == ext for n in ct_root.findall(f"{{{NS_CT}}}Default"))
    def add_default(ext, ctype):
        if not has_default(ext):
            ET.SubElement(ct_root, f"{{{NS_CT}}}Default", {"Extension": ext, "ContentType": ctype})
    add_default("rels", "application/vnd.openxmlformats-package.relationships+xml")
    add_default("xml", "application/xml")
    for e in exts:
        e = e.lower().lstrip(".")
        if e == "png":
            add_default("png", "image/png")
        elif e in ("jpg", "jpeg"):
            add_default(e, "image/jpeg")
        elif e == "gif":
            add_default("gif", "image/gif")
        elif e == "webp":
            add_default("webp", "image/webp")
    if not any(n.attrib.get("PartName") == "/xl/cellimages.xml"
               for n in ct_root.findall(f"{{{NS_CT}}}Override")):
        ET.SubElement(ct_root, f"{{{NS_CT}}}Override", {
            "PartName": "/xl/cellimages.xml", "ContentType": WPS_CELLIMAGE_CONTENT_TYPE})


def _find_sheet_xml(files) -> str:
    wb_root = ET.fromstring(files["xl/workbook.xml"])
    rel_root = ET.fromstring(files["xl/_rels/workbook.xml.rels"])
    sheet_el = wb_root.find(f".//{{{NS_MAIN}}}sheet")
    rid = sheet_el.attrib.get(f"{{{NS_R}}}id")
    target = ""
    for rel in rel_root.findall(f"{{{NS_REL}}}Relationship"):
        if rel.attrib.get("Id") == rid:
            target = rel.attrib.get("Target", "")
            break
    target = target.replace("\\", "/").strip()
    if target.startswith("/"):
        path = target.lstrip("/")
    else:
        path = posixpath.normpath(posixpath.join("xl", target))
    if path not in files:
        # 兜底: 取第一个 worksheet
        cands = [n for n in files if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
        if not cands:
            raise RuntimeError("找不到工作表 XML")
        return sorted(cands)[0]
    return path


def _write_dispimg(sheet_root, cell_ref: str, img_id: str):
    """把 B2 这样的单元格改为 DISPIMG 公式 (保留原 s 样式)"""
    letter = _col_letters(cell_ref)
    row_num = int("".join(ch for ch in cell_ref if ch.isdigit()))
    sheet_data = sheet_root.find(f"{{{NS_MAIN}}}sheetData")
    if sheet_data is None:
        sheet_data = ET.SubElement(sheet_root, f"{{{NS_MAIN}}}sheetData")
    row = None
    for r in sheet_data.findall(f"{{{NS_MAIN}}}row"):
        if int(r.attrib.get("r", "0")) == row_num:
            row = r
            break
    if row is None:
        row = ET.Element(f"{{{NS_MAIN}}}row", {"r": str(row_num)})
        rows = sheet_data.findall(f"{{{NS_MAIN}}}row")
        inserted = False
        for i, rr in enumerate(rows):
            if int(rr.attrib.get("r", "0")) > row_num:
                sheet_data.insert(i, row)
                inserted = True
                break
        if not inserted:
            sheet_data.append(row)
    cell = None
    for c in row.findall(f"{{{NS_MAIN}}}c"):
        if c.attrib.get("r", "").upper() == cell_ref.upper():
            cell = c
            break
    if cell is None:
        cell = ET.Element(f"{{{NS_MAIN}}}c", {"r": cell_ref.upper()})
        for i, c in enumerate(row.findall(f"{{{NS_MAIN}}}c")):
            if _col_index(c.attrib.get("r", "")) > _col_index(cell_ref):
                row.insert(i, cell)
                cell = None
                break
        if cell is not None:
            row.append(cell)
        cell = row.find(f"{{{NS_MAIN}}}c[@r='{cell_ref.upper()}']")
    for ch in list(cell):
        cell.remove(ch)
    cell.attrib["t"] = "str"
    ET.SubElement(cell, f"{{{NS_MAIN}}}f").text = f'_xlfn.DISPIMG("{img_id}",1)'
    ET.SubElement(cell, f"{{{NS_MAIN}}}v").text = f'=DISPIMG("{img_id}",1)'


def _append_cellimage(cell_root, rel_root, img_bytes: bytes, media_name: str,
                      img_id: str, cell_ref: str, width: int = 32, height: int = 32):
    rid = _next_rid(rel_root)
    ET.SubElement(rel_root, f"{{{NS_REL}}}Relationship", {
        "Id": rid, "Type": IMAGE_REL_TYPE, "Target": f"media/{media_name}"})
    cell_image = ET.SubElement(cell_root, f"{{{NS_ETC}}}cellImage")
    ET.SubElement(cell_image, f"{{{NS_ETC}}}cellImageRPr", {"sqref": cell_ref.upper()})
    pic = ET.SubElement(cell_image, f"{{{NS_XDR}}}pic")
    nv = ET.SubElement(pic, f"{{{NS_XDR}}}nvPicPr")
    ET.SubElement(nv, f"{{{NS_XDR}}}cNvPr", {
        "id": str(1000 + len(list(cell_root))), "name": img_id, "descr": img_id})
    ET.SubElement(nv, f"{{{NS_XDR}}}cNvPicPr")
    blip_fill = ET.SubElement(pic, f"{{{NS_XDR}}}blipFill")
    ET.SubElement(blip_fill, f"{{{NS_A}}}blip", {f"{{{NS_R}}}embed": rid, "cstate": "print"})
    stretch = ET.SubElement(blip_fill, f"{{{NS_A}}}stretch")
    ET.SubElement(stretch, f"{{{NS_A}}}fillRect")
    sp_pr = ET.SubElement(pic, f"{{{NS_XDR}}}spPr")
    xfrm = ET.SubElement(sp_pr, f"{{{NS_A}}}xfrm")
    ET.SubElement(xfrm, f"{{{NS_A}}}off", {"x": "0", "y": "0"})
    ET.SubElement(xfrm, f"{{{NS_A}}}ext", {"cx": str(int(width * 9525)), "cy": str(int(height * 9525))})
    geom = ET.SubElement(sp_pr, f"{{{NS_A}}}prstGeom", {"prst": "rect"})
    ET.SubElement(geom, f"{{{NS_A}}}avLst")


def insert_cell_images(xlsx_bytes: bytes, images: List[Tuple[str, bytes, str]]) -> bytes:
    """images = [(cell_ref, image_bytes, ext), ...]  (ext 如 '.jpg')"""
    images = [(c, b, (e or ".png").lower()) for c, b, e in images if b]
    if not images:
        return xlsx_bytes
    zin = zipfile.ZipFile(BytesIO(xlsx_bytes), "r")
    files = {n: zin.read(n) for n in zin.namelist() if not n.endswith("/")}
    zin.close()

    ct_root = ET.fromstring(files["[Content_Types].xml"])
    _ensure_content_types(ct_root, [e for _, _, e in images])

    cellimages_xml = "xl/cellimages.xml"
    rels_xml = "xl/_rels/cellimages.xml.rels"
    cell_root = ET.fromstring(files[cellimages_xml]) if cellimages_xml in files \
        else ET.Element(f"{{{NS_ETC}}}cellImages")
    rel_root = ET.fromstring(files[rels_xml]) if rels_xml in files \
        else ET.Element(f"{{{NS_REL}}}Relationships")

    wb_rels = ET.fromstring(files["xl/_rels/workbook.xml.rels"])
    has_rel = any(r.attrib.get("Target", "").endswith("cellimages.xml")
                  for r in wb_rels.findall(f"{{{NS_REL}}}Relationship"))
    if not has_rel:
        ET.SubElement(wb_rels, f"{{{NS_REL}}}Relationship", {
            "Id": _next_rid(wb_rels), "Type": WPS_CELLIMAGE_REL_TYPE, "Target": "cellimages.xml"})

    sheet_xml = _find_sheet_xml(files)
    sheet_root = ET.fromstring(files[sheet_xml])

    for cell_ref, img_bytes, ext in images:
        img_id = "ID_" + secrets.token_hex(16).upper()
        media_name = f"cellimage_{secrets.token_hex(6)}{ext}"
        files[f"xl/media/{media_name}"] = img_bytes
        _append_cellimage(cell_root, rel_root, img_bytes, media_name, img_id, cell_ref)
        _write_dispimg(sheet_root, cell_ref, img_id)

    _register_all()
    files["[Content_Types].xml"] = _to_xml(ct_root, "ct")
    files[cellimages_xml] = _serialize_cellimages(cell_root)
    files[rels_xml] = _to_xml(rel_root, "rels")
    files["xl/_rels/workbook.xml.rels"] = _to_xml(wb_rels, "rels")
    files[sheet_xml] = _to_xml(sheet_root, "sheet")

    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, data in files.items():
            zout.writestr(name, data)
    return out.getvalue()


def _serialize_cellimages(cell_root) -> bytes:
    """cellimages.xml 使用 etc: 前缀 (不切换默认命名空间)"""
    ET.register_namespace("r", NS_R)
    ET.register_namespace("xdr", NS_XDR)
    ET.register_namespace("a", NS_A)
    ET.register_namespace("etc", NS_ETC)
    return ET.tostring(cell_root, encoding="utf-8", xml_declaration=True)
