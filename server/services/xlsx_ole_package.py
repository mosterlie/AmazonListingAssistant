"""把文件以「OLE 附件对象 (Package)」形式嵌入 xlsx

生成的 xlsx 在 WPS / Microsoft Excel 中显示为附件图标, 双击可直接打开原文件 (PDF/JPG 等)。
结构:
  xl/embeddings/oleObjectN.bin   CFB 复合文档, 内含 \\x01Ole10Native 流 (POI Ole10Native 格式)
  xl/drawings/vmlDrawing1.vml    VML 图标形状 (shapeId 与 oleObject 对应)
  xl/drawings/_rels/vmlDrawing1.vml.rels → ../media/oleiconN.png
  xl/media/oleiconN.png          附件图标 (按扩展名生成)
  worksheets/sheet1.xml          <legacyDrawing r:id="..."/> + <oleObjects>...</oleObjects>
  worksheets/_rels/sheet1.xml.rels  附加 vmlDrawing / oleObject 关系
  [Content_Types].xml            Default vml/bin/png + 无 Override 需求
"""
import io
import re
import struct
import zipfile
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Tuple

from openpyxl.utils import get_column_letter

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"

REL_OLE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject"
REL_VML = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/vmlDrawing"
REL_IMG = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
CT_VML = "application/vnd.openxmlformats-officedocument.vmlDrawing"
CT_BIN = "application/vnd.openxmlformats-officedocument.oleObject"
NS_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
NS_A14 = "http://schemas.microsoft.com/office/drawing/2010/main"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
REL_DRAW = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing"

ENDOFCHAIN = 0xFFFFFFFE
FREESECT = 0xFFFFFFFF
FATSECT = 0xFFFFFFFD
NOSTREAM = 0xFFFFFFFF


# ─────────────────────────── CFB (复合文档) ───────────────────────────
def _dir_entry(name: str, obj_type: int, start_sector: int, size: int,
               child: int = NOSTREAM, left: int = NOSTREAM, right: int = NOSTREAM,
               color: int = 1) -> bytes:
    raw = (name + "\x00").encode("utf-16-le")
    if len(raw) > 64:
        raw = raw[:62] + b"\x00\x00"
    name_buf = raw + b"\x00" * (64 - len(raw))
    return (name_buf + struct.pack("<H", len(raw)) + bytes([obj_type, color])
            + struct.pack("<III", left, right, child) + b"\x00" * 16
            + struct.pack("<I", 0) + b"\x00" * 16
            + struct.pack("<III", start_sector, size, 0)[:12])


def build_cfb(stream_name: str, stream_data: bytes) -> bytes:
    """最小 CFB: 单流 (任意大小, 用常规 sector 链; 极小文件也按常规扇区存)"""
    data = stream_data
    data_len = len(data)
    data_sectors = max(1, (data_len + 511) // 512)
    padded_len = data_sectors * 512
    padded = data + b"\x00" * (padded_len - data_len)

    # 扇区布局: [FAT 扇区 * nfat] [directory 1] [stream data * data_sectors]
    # nfat 需满足 nfat*128(FAT 表项总数) >= nfat(自身占位) + 1(directory) + data_sectors
    # 即 127*nfat >= data_sectors + 1; 旧公式 (data_sectors+2)//128 在 nth 边界会少算 nfat
    nfat = max(1, (data_sectors + 1 + 126) // 127)
    if nfat > 109:
        raise ValueError("附件过大, 暂不支持 >7MB 的 OLE 嵌入")
    fat_entries = [FREESECT] * (nfat * 128)
    for i in range(nfat):
        fat_entries[i] = FATSECT
    dir_sec = nfat
    fat_entries[dir_sec] = ENDOFCHAIN
    data_start = nfat + 1
    for i in range(data_sectors):
        sec = data_start + i
        fat_entries[sec] = ENDOFCHAIN if i == data_sectors - 1 else sec + 1
    fat_bytes = struct.pack(f"<{nfat * 128}I", *fat_entries)

    root = _dir_entry("Root Entry", 5, ENDOFCHAIN, 0, child=1)
    stream = _dir_entry(stream_name, 2, data_start, data_len)
    empty = b"\x00" * 68 + struct.pack("<III", NOSTREAM, NOSTREAM, NOSTREAM) + b"\x00" * (128 - 80)
    dir_sector = root + stream + empty + empty

    header = bytearray(512)
    header[0:8] = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
    struct.pack_into("<HHHH", header, 24, 0x003E, 0x0003, 0xFFFE, 0x0009)
    struct.pack_into("<H", header, 32, 0x0006)
    struct.pack_into("<I", header, 40, 0)
    struct.pack_into("<I", header, 44, nfat)            # num FAT sectors
    struct.pack_into("<I", header, 48, dir_sec)         # first directory sector
    struct.pack_into("<I", header, 52, 0)
    struct.pack_into("<I", header, 56, 4096)
    struct.pack_into("<I", header, 60, ENDOFCHAIN)
    struct.pack_into("<I", header, 64, 0)
    struct.pack_into("<I", header, 68, ENDOFCHAIN)
    struct.pack_into("<I", header, 72, 0)
    for i in range(109):
        val = i if i < nfat else FREESECT     # DIFAT: 前 nfat 个 FAT 扇区号
        struct.pack_into("<I", header, 76 + i * 4, val)

    return bytes(header) + fat_bytes + dir_sector + padded


# ─────────────────────────── Ole10Native 记录 ───────────────────────────
def build_ole10native(label: str, file_name: str, data: bytes) -> bytes:
    """POI Ole10Native 的 parsed 布局, 小端"""
    def z(s: str) -> bytes:
        return s.encode("utf-8", "replace") + b"\x00"

    command = file_name
    body = bytearray()
    body += struct.pack("<H", 0x0002)                 # flags1
    body += z(label)                                  # label
    body += z(file_name)                              # fileName
    body += struct.pack("<H", 0x0000)                 # flags2
    body += struct.pack("<H", 0x0003)                 # unknown1
    cmd = z(command)
    body += struct.pack("<I", len(cmd))               # command 长度 (含结尾0)
    body += cmd
    body += struct.pack("<I", len(data))
    body += data
    body += struct.pack("<H", 0)                      # 无 UTF-16 扩展
    total = len(body)
    return struct.pack("<I", total) + bytes(body)


# ─────────────────────────── 图标 PNG ───────────────────────────
def make_icon_png(ext: str, label: str = "") -> bytes:
    try:
        from PIL import Image, ImageDraw
        W = H = 96
        img = Image.new("RGBA", (W, H), (255, 255, 255, 0))
        d = ImageDraw.Draw(img)
        # 纸张
        d.rounded_rectangle([16, 6, 80, 90], radius=6, fill="#ffffff", outline="#64748b", width=3)
        d.polygon([(62, 6), (80, 24), (62, 24)], fill="#e2e8f0", outline="#64748b")
        # 颜色条
        colors = {"pdf": "#dc2626", "jpg": "#2563eb", "jpeg": "#2563eb", "png": "#0d9488"}
        c = colors.get(ext.lower().lstrip("."), "#475569")
        d.rectangle([16, 52, 80, 74], fill=c)
        try:
            d.text((30, 56), (ext or "FILE").upper().lstrip(".")[:4], fill="#ffffff")
        except Exception:
            pass
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        # 1x1 透明 PNG 兜底
        return (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
                b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00\x02\x00\x01"
                b"\xe5\x27\xde\xfc\x00\x00\x00\x00IEND\xaeB`\x82")


# ─────────────────────────── 主入口 ───────────────────────────
def add_ole_attachments(xlsx_bytes: bytes, attachments: List[Dict[str, Any]],
                        col_widths: List[float], row_height_pt: float = 36,
                        row1_pt: float = 26, row2_pt: float = 15) -> bytes:
    """在 xlsx 中给指定单元格附加 OLE 附件对象 (匹配 Excel/WPS 真实结构)

    attachments: [{row: 1-based 行号, col: 1-based 列号, filename, data, ext}]
    每个附件生成: CFB oleObjectN.bin + 图标 png + drawing1.xml 隐藏锚点
                + vmlDrawing1.vml 形状 + sheet mc:AlternateContent 版 oleObject
    """
    if not attachments:
        return xlsx_bytes
    zin = zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r")
    files = {n: zin.read(n) for n in zin.namelist() if not n.endswith("/")}
    zin.close()

    sheet_name = next((n for n in files if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")), None)
    if not sheet_name:
        return xlsx_bytes
    sheet_rels_name = "xl/worksheets/_rels/" + sheet_name.split("/")[-1] + ".rels"

    sheet_xml = files[sheet_name].decode("utf-8")
    add_ns = ""
    head = sheet_xml[:sheet_xml.find(">") + 1]
    if "xmlns:xdr=" not in head:
        add_ns += f' xmlns:xdr="{NS_XDR}"'
    if "xmlns:r=" not in head:
        add_ns += f' xmlns:r="{NS_R}"'
    if add_ns:
        sheet_xml = sheet_xml.replace("<worksheet ", "<worksheet" + add_ns + " ", 1)

    if sheet_rels_name in files:
        rels_xml = files[sheet_rels_name].decode("utf-8")
    else:
        rels_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    f'<Relationships xmlns="{NS_REL}"></Relationships>')
    rels_xml = rels_xml.replace("<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">",
                                f'<Relationships xmlns="{NS_REL}">')
    if rels_xml.startswith("<?xml") and "<Relationships xmlns=" not in rels_xml:
        rels_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    f'<Relationships xmlns="{NS_REL}"></Relationships>')

    ct_xml = files["[Content_Types].xml"].decode("utf-8")
    for ext, ctype in (("bin", CT_BIN), ("vml", CT_VML), ("png", "image/png")):
        if f'Extension="{ext}"' not in ct_xml:
            ct_xml = ct_xml.replace("</Types>", f'<Default Extension="{ext}" ContentType="{ctype}"/></Types>')
    if "/xl/drawings/drawing1.xml" not in ct_xml:
        ct_xml = ct_xml.replace("</Types>",
            '<Override PartName="/xl/drawings/drawing1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/></Types>')
    files["[Content_Types].xml"] = ct_xml.encode("utf-8")

    rid_seen = [0]

    def next_rid(rels: str) -> str:
        mx = rid_seen[0]
        for m in re.finditer(r'Id="rId(\d+)"', rels):
            mx = max(mx, int(m.group(1)))
        rid_seen[0] = mx + 1
        return f"rId{mx + 1}"

    new_rels = []
    # 关系: drawing + vmlDrawing (固定)
    r_drawing = next_rid(rels_xml + "".join(new_rels))
    new_rels.append(f'<Relationship Id="{r_drawing}" Type="{REL_DRAW}" Target="../drawings/drawing1.xml"/>')
    r_vml = next_rid(rels_xml + "".join(new_rels))
    new_rels.append(f'<Relationship Id="{r_vml}" Type="{REL_VML}" Target="../drawings/vmlDrawing1.vml"/>')

    oles = []
    anchors = []
    vml_shapes = []
    vml_rels = []
    img_idx = 0
    row_counts: Dict[int, int] = {}
    for idx, att in enumerate(attachments, start=1):
        row = int(att.get("row") or 3)
        col = int(att.get("col") or 1)
        inline = row_counts.get(row, 0)
        row_counts[row] = inline + 1
        c_from = col + inline
        fname = str(att.get("filename") or f"file{idx}")
        data = att.get("data") or b""
        ext = str(att.get("ext") or ".bin").lower().lstrip(".")

        # OLE 包
        ole10 = build_ole10native(fname, fname, data)
        files[f"xl/embeddings/oleObject{idx}.bin"] = build_cfb("\x01Ole10Native", ole10)
        # 图标
        icon = make_icon_png(ext, fname)
        icon_name = f"oleicon{idx}.png"
        files[f"xl/media/{icon_name}"] = icon
        img_idx += 1

        # sheet 关系: oleObject / icon image
        r_ole = next_rid(rels_xml + "".join(new_rels))
        new_rels.append(f'<Relationship Id="{r_ole}" Type="{REL_OLE}" Target="../embeddings/oleObject{idx}.bin"/>')
        r_img = next_rid(rels_xml + "".join(new_rels))
        new_rels.append(f'<Relationship Id="{r_img}" Type="{REL_IMG}" Target="../media/{icon_name}"/>')

        sid = 2048 + idx
        fr, fc = row - 1, c_from - 1          # 0-based
        to_r, to_c = fr + 1, fc + 1
        # sheet oleObject (mc:AlternateContent, 与 Excel/WPS 生成一致)
        oles.append(
            f'<mc:AlternateContent xmlns:mc="{NS_MC}">'
            f'<mc:Choice Requires="x14"><oleObject shapeId="{sid}" progId="Package" r:id="{r_ole}">'
            f'<objectPr defaultSize="0" r:id="{r_img}"><anchor moveWithCells="1">'
            f'<from><xdr:col>{fc}</xdr:col><xdr:colOff>635</xdr:colOff>'
            f'<xdr:row>{fr}</xdr:row><xdr:rowOff>635</xdr:rowOff></from>'
            f'<to><xdr:col>{to_c}</xdr:col><xdr:colOff>17145</xdr:colOff>'
            f'<xdr:row>{to_r}</xdr:row><xdr:rowOff>135255</xdr:rowOff></to>'
            f'</anchor></objectPr></oleObject></mc:Choice>'
            f'<mc:Fallback><oleObject shapeId="{sid}" progId="Package" r:id="{r_ole}"/></mc:Fallback>'
            f'</mc:AlternateContent>')

        # drawing1.xml 隐藏占位形状 (compatExt spid 关联 VML)
        anchors.append(
            f'<mc:AlternateContent xmlns:mc="{NS_MC}"><mc:Choice xmlns:a14="{NS_A14}" Requires="a14">'
            f'<xdr:twoCellAnchor editAs="oneCell">'
            f'<xdr:from><xdr:col>{fc}</xdr:col><xdr:colOff>635</xdr:colOff>'
            f'<xdr:row>{fr}</xdr:row><xdr:rowOff>635</xdr:rowOff></xdr:from>'
            f'<xdr:to><xdr:col>{to_c}</xdr:col><xdr:colOff>17145</xdr:colOff>'
            f'<xdr:row>{to_r}</xdr:row><xdr:rowOff>135255</xdr:rowOff></xdr:to>'
            f'<xdr:sp><xdr:nvSpPr><xdr:cNvPr id="{sid}" name="Object {idx}" hidden="1">'
            f'<a:extLst><a:ext uri="{{63B3BB69-23CF-44E3-9099-C40C66FF867C}}">'
            f'<a14:compatExt spid="_x0000_s{sid}"/></a:ext></a:extLst></xdr:cNvPr>'
            f'<xdr:cNvSpPr/></xdr:nvSpPr>'
            f'<xdr:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{int(46*12700)}" cy="{int(46*12700)}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr></xdr:sp>'
            f'<xdr:clientData/></xdr:twoCellAnchor></mc:Choice><mc:Fallback/></mc:AlternateContent>')

        # VML 形状 (imagedata 用 o:relid, 与真实文件一致)
        vml_img_rid = f"vmlImg{idx}"
        vml_rels.append(f'<Relationship Id="{vml_img_rid}" Type="{REL_IMG}" Target="../media/{icon_name}"/>')
        anchor_str = f"{fc},0,{fr},0,{to_c},1,{to_r},10"
        vml_shapes.append(
            f'<v:shape id="_x0000_s{sid}" o:spt="75" type="#_x0000_t75" '
            f'style="position:absolute;left:0pt;top:0pt;margin-left:0.05pt;margin-top:0.05pt;'
            f'height:34pt;width:34pt;" o:ole="t" fillcolor="window [65]" filled="t" '
            f'o:preferrelative="t" stroked="t" coordsize="21600,21600">'
            f'<v:path/><v:fill on="t" color2="window [65]" focussize="0,0"/>'
            f'<v:stroke color="windowText [64]" miterlimit="8" joinstyle="miter"/>'
            f'<v:imagedata o:relid="{vml_img_rid}" o:title="{_xml_escape(fname)}"/>'
            f'<o:lock v:ext="edit" aspectratio="t"/>'
            f'<x:ClientData ObjectType="Pict"><x:SizeWithCells/>'
            f'<x:Anchor>{anchor_str}</x:Anchor></x:ClientData></v:shape>')

    rels_xml = rels_xml.replace("</Relationships>", "".join(new_rels) + "</Relationships>")
    files[sheet_rels_name] = rels_xml.encode("utf-8")

    # sheet: <drawing/> + <legacyDrawing/> + <oleObjects>
    block = (f'<drawing r:id="{r_drawing}"/><legacyDrawing r:id="{r_vml}"/>'
             f'<oleObjects>{"".join(oles)}</oleObjects>')
    if "</worksheet>" in sheet_xml:
        sheet_xml = sheet_xml.replace("</worksheet>", block + "</worksheet>", 1)
    files[sheet_name] = sheet_xml.encode("utf-8")

    # drawing1.xml
    drawing = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               f'<xdr:wsDr xmlns:xdr="{NS_XDR}" xmlns:r="{NS_R}" xmlns:a="{NS_A}">'
               + "".join(anchors) + "</xdr:wsDr>")
    files["xl/drawings/drawing1.xml"] = drawing.encode("utf-8")

    # vmlDrawing1.vml + rels
    vml = ('<xml xmlns:v="urn:schemas-microsoft-com:vml" '
           'xmlns:o="urn:schemas-microsoft-com:office:office" '
           'xmlns:x="urn:schemas-microsoft-com:office:excel" '
           'xmlns:oa="urn:schemas-microsoft-com:office:activation">'
           '<o:shapelayout v:ext="edit"><o:idmap v:ext="edit" data="1"/></o:shapelayout>'
           '<v:shapetype id="_x0000_t75" coordsize="21600,21600" o:spt="75" o:preferrelative="t" '
           'path="m@4@5l@4@11@9@11@9@5xe" filled="f" stroked="f">'
           '<v:stroke joinstyle="miter"/><v:formulas>'
           '<v:f eqn="if lineDrawn pixelLineWidth 0"/><v:f eqn="sum @0 1 0"/>'
           '<v:f eqn="sum 0 0 @1"/><v:f eqn="prod @2 1 2"/>'
           '<v:f eqn="prod @3 21600 pixelWidth"/><v:f eqn="prod @3 21600 pixelHeight"/>'
           '<v:f eqn="sum @0 0 1"/><v:f eqn="prod @6 1 2"/>'
           '<v:f eqn="prod @7 21600 pixelWidth"/><v:f eqn="sum @8 21600 0"/>'
           '<v:f eqn="prod @7 21600 pixelHeight"/><v:f eqn="sum @10 21600 0"/>'
           '</v:formulas><v:path o:extrusionok="f" gradientshapeok="t" o:connecttype="rect"/>'
           '<o:lock v:ext="edit" aspectratio="t"/></v:shapetype>'
           + "".join(vml_shapes) + "</xml>")
    files["xl/drawings/vmlDrawing1.vml"] = vml.encode("utf-8")
    files["xl/drawings/_rels/vmlDrawing1.vml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{NS_REL}">' + "".join(vml_rels) + "</Relationships>").encode("utf-8")

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, data in files.items():
            zout.writestr(name, data)
    return out.getvalue()


def _xml_escape(s: str) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))
