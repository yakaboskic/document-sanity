"""Rebuild the template's Word template in the Sanitism look.

    uv run python scripts/make_word_template.py [--template PATH]

Rewrites `templates/article.docx` in document-sanity-template (default: a
sibling folder) in place, plus `templates/logo.png` and
`templates/watermark.png`, the two pictures the .docx embeds. It keeps the
.docx's own machinery (numbering, settings, the long tail of built-in styles)
and replaces what carries the look:

- the named styles the build uses: Normal, Title, Heading 1-3, Caption, Code,
  Header, Footer, Hyperlink;
- the theme's fonts and accent color;
- the header (a small wordmark, `page / pages`, a hairline rule), the footer,
  and the faint DRAFT picture behind the text.

The look follows sanitism.dev: ink text, hairline rules, a serif face, and
one stroke of highlighter. Word can only use fonts the reader has, so the
serif is Georgia (in the site's own fallback stack) and the mono is Consolas.
`styles/article.yaml` in the template holds the same values for what the
build sets run by run (tables, lists, notes); keep the two in step.

Running it twice gives the same bytes: entries are written in a fixed order
with a fixed timestamp. It needs Pillow and Georgia (on macOS and Windows; pass
`--font-dir` elsewhere).
"""

from __future__ import annotations

import argparse
import io
import re
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parent.parent

# sanitism.dev's palette (site/index.html :root), without the '#'.
INK = "172033"       # text
MUTED = "566175"     # captions, the running header and footer
RULE = "D6DDE6"      # hairlines
SOURCE = "EEF2F7"    # the tint behind inline code
THREAD = "2563A8"    # links
MARKER = "FFE14D"    # the highlighter: used once, under the title

SERIF = "Georgia"
MONO = "Consolas"

FONT_DIRS = (
    Path("/System/Library/Fonts/Supplemental"),   # macOS
    Path("C:/Windows/Fonts"),
    Path("/usr/share/fonts/truetype/msttcorefonts"),
)
EMU_PER_INCH = 914400


def rgb(hex_color: str) -> tuple[int, int, int]:
    return tuple(int(hex_color[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def font(name: str, size: int, font_dir: Path | None) -> ImageFont.FreeTypeFont:
    for folder in ((font_dir,) if font_dir else FONT_DIRS):
        for candidate in (folder / name, folder / name.lower().replace(" ", "")):
            if candidate.is_file():
                return ImageFont.truetype(str(candidate), size)
    raise SystemExit(f"make_word_template: {name} not found; pass --font-dir")


# ── pictures ─────────────────────────────────────────────────────────────────

def make_logo(font_dir: Path | None) -> tuple[bytes, tuple[int, int]]:
    """The wordmark: the tool's name with a stroke of highlighter behind it."""
    scale = 8                                     # px per pt: crisp at 8pt in print
    size = 9 * scale
    face = font("Georgia Bold.ttf", size, font_dir)
    text = "document-sanity"
    left, top, right, bottom = face.getbbox(text)
    pad_x = round(0.16 * size)
    ascent, descent = face.getmetrics()
    line = ascent + descent
    width, height = (right - left) + 2 * pad_x, line
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    # The site's brand mark: highlighter from 8% to 94% of the line.
    draw.rounded_rectangle(
        [0, round(0.08 * line), width - 1, round(0.94 * line)],
        radius=round(0.03 * size), fill=(*rgb(MARKER), 255),
    )
    draw.text((pad_x - left, 0), text, font=face, fill=(*rgb(INK), 255))
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue(), (width, height)


def make_watermark(font_dir: Path | None) -> bytes:
    """DRAFT, diagonal and faint: readable on screen, out of the way in print."""
    side = 1600
    face = font("Georgia.ttf", 300, font_dir)
    text = "DRAFT"
    tracking = 18
    widths = [face.getbbox(ch)[2] for ch in text]
    total = sum(widths) + tracking * (len(text) - 1)
    layer = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    ascent, descent = face.getmetrics()
    x, y = (side - total) // 2, (side - (ascent + descent)) // 2
    for ch, w in zip(text, widths):
        draw.text((x, y), ch, font=face, fill=(*rgb(INK), 20))    # 8% ink
        x += w + tracking
    layer = layer.rotate(45, resample=Image.BICUBIC)
    out = io.BytesIO()
    layer.save(out, format="PNG", optimize=True)
    return out.getvalue()


# ── styles ───────────────────────────────────────────────────────────────────

def _fonts(name: str = SERIF) -> str:
    return f'<w:rFonts w:ascii="{name}" w:hAnsi="{name}" w:cs="{name}"/>'


STYLES = {
    "Normal": (
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
        '<w:qFormat/><w:pPr><w:spacing w:after="120" w:line="288" w:lineRule="auto"/></w:pPr>'
        f'<w:rPr>{_fonts()}<w:color w:val="{INK}"/><w:sz w:val="21"/><w:szCs w:val="21"/></w:rPr></w:style>'
    ),
    # One stroke of highlighter in the whole document: the rule under the title.
    "Title": (
        '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/>'
        '<w:next w:val="Normal"/><w:link w:val="TitleChar"/><w:uiPriority w:val="10"/><w:qFormat/>'
        f'<w:pPr><w:pBdr><w:bottom w:val="single" w:sz="12" w:space="8" w:color="{MARKER}"/></w:pBdr>'
        '<w:spacing w:before="120" w:after="280" w:line="240" w:lineRule="auto"/><w:contextualSpacing/></w:pPr>'
        f'<w:rPr>{_fonts()}<w:b/><w:bCs/><w:color w:val="{INK}"/><w:kern w:val="28"/>'
        '<w:sz w:val="44"/><w:szCs w:val="44"/></w:rPr></w:style>'
    ),
    "Heading1": (
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
        '<w:next w:val="Normal"/><w:link w:val="Heading1Char"/><w:uiPriority w:val="9"/><w:qFormat/>'
        '<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="360" w:after="120" w:line="240" w:lineRule="auto"/>'
        '<w:outlineLvl w:val="0"/></w:pPr>'
        f'<w:rPr>{_fonts()}<w:b/><w:bCs/><w:color w:val="{INK}"/><w:sz w:val="30"/><w:szCs w:val="30"/></w:rPr></w:style>'
    ),
    "Heading2": (
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/>'
        '<w:next w:val="Normal"/><w:link w:val="Heading2Char"/><w:uiPriority w:val="9"/><w:unhideWhenUsed/><w:qFormat/>'
        '<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="260" w:after="80" w:line="240" w:lineRule="auto"/>'
        '<w:outlineLvl w:val="1"/></w:pPr>'
        f'<w:rPr>{_fonts()}<w:b/><w:bCs/><w:color w:val="{INK}"/><w:sz w:val="25"/><w:szCs w:val="25"/></w:rPr></w:style>'
    ),
    "Heading3": (
        '<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/>'
        '<w:next w:val="Normal"/><w:link w:val="Heading3Char"/><w:uiPriority w:val="9"/><w:unhideWhenUsed/><w:qFormat/>'
        '<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="200" w:after="60" w:line="240" w:lineRule="auto"/>'
        '<w:outlineLvl w:val="2"/></w:pPr>'
        f'<w:rPr>{_fonts()}<w:b/><w:bCs/><w:color w:val="{MUTED}"/><w:sz w:val="21"/><w:szCs w:val="21"/></w:rPr></w:style>'
    ),
    "Caption": (
        '<w:style w:type="paragraph" w:styleId="Caption"><w:name w:val="caption"/><w:basedOn w:val="Normal"/>'
        '<w:next w:val="Normal"/><w:uiPriority w:val="35"/><w:unhideWhenUsed/><w:qFormat/>'
        '<w:pPr><w:spacing w:after="200" w:line="240" w:lineRule="auto"/><w:jc w:val="center"/></w:pPr>'
        f'<w:rPr>{_fonts()}<w:i/><w:iCs/><w:color w:val="{MUTED}"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr></w:style>'
    ),
    # Inline code the way the site sets it: mono, ink, on the source tint.
    "Code": (
        '<w:style w:type="character" w:customStyle="1" w:styleId="Code"><w:name w:val="Code"/>'
        f'<w:rPr>{_fonts(MONO)}<w:color w:val="{INK}"/><w:sz w:val="19"/><w:szCs w:val="19"/>'
        f'<w:shd w:val="clear" w:color="auto" w:fill="{SOURCE}"/></w:rPr></w:style>'
    ),
    "Header": (
        '<w:style w:type="paragraph" w:styleId="Header"><w:name w:val="header"/><w:basedOn w:val="Normal"/>'
        '<w:link w:val="HeaderChar"/><w:uiPriority w:val="99"/><w:unhideWhenUsed/>'
        '<w:pPr><w:tabs><w:tab w:val="center" w:pos="4680"/><w:tab w:val="right" w:pos="9360"/></w:tabs>'
        '<w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr>'
        f'<w:rPr><w:color w:val="{MUTED}"/><w:sz w:val="16"/><w:szCs w:val="16"/></w:rPr></w:style>'
    ),
    "Footer": (
        '<w:style w:type="paragraph" w:styleId="Footer"><w:name w:val="footer"/><w:basedOn w:val="Normal"/>'
        '<w:link w:val="FooterChar"/><w:uiPriority w:val="99"/><w:unhideWhenUsed/>'
        '<w:pPr><w:tabs><w:tab w:val="center" w:pos="4680"/><w:tab w:val="right" w:pos="9360"/></w:tabs>'
        '<w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr>'
        f'<w:rPr><w:color w:val="{MUTED}"/><w:sz w:val="16"/><w:szCs w:val="16"/></w:rPr></w:style>'
    ),
    "Hyperlink": (
        '<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/>'
        '<w:uiPriority w:val="99"/><w:unhideWhenUsed/>'
        f'<w:rPr><w:color w:val="{THREAD}"/><w:u w:val="single"/></w:rPr></w:style>'
    ),
}


def restyle(styles_xml: str) -> str:
    """`styles_xml` with each style in STYLES replaced (or added)."""
    for style_id, block in STYLES.items():
        pattern = re.compile(
            rf'<w:style\b[^>]*w:styleId="{style_id}"[^>]*>.*?</w:style>', re.S)
        if pattern.search(styles_xml):
            styles_xml = pattern.sub(lambda _m, b=block: b, styles_xml, count=1)
        else:
            styles_xml = styles_xml.replace("</w:styles>", block + "</w:styles>")
    return styles_xml


def retheme(theme_xml: str) -> str:
    """Serif for both theme fonts; links and the first accent in ballpoint blue."""
    theme_xml = re.sub(
        r"(<a:(?:majorFont|minorFont)>\s*<a:latin typeface=\")[^\"]*", rf"\g<1>{SERIF}", theme_xml)
    for name, color in (("accent1", THREAD), ("hlink", THREAD), ("dk2", INK)):
        theme_xml = re.sub(
            rf"(<a:{name}>\s*<a:srgbClr val=\")[0-9A-Fa-f]{{6}}", rf"\g<1>{color}", theme_xml)
    return theme_xml


# ── header and footer ────────────────────────────────────────────────────────

NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
)
XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def _picture(rel: str, name: str, cx: int, cy: int) -> str:
    return (
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="{name}"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{rel}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic>'
    )


def _field(instruction: str) -> str:
    props = f'<w:rPr><w:color w:val="{MUTED}"/><w:sz w:val="16"/><w:szCs w:val="16"/></w:rPr>'
    return (f'<w:fldSimple w:instr=" {instruction} "><w:r>{props}<w:t>1</w:t></w:r></w:fldSimple>')


def header_xml(logo_px: tuple[int, int]) -> str:
    # The wordmark sits at 8pt text height: 0.16in tall, as wide as it comes.
    cy = round(0.16 * EMU_PER_INCH)
    cx = round(cy * logo_px[0] / logo_px[1])
    side = 6 * EMU_PER_INCH
    props = f'<w:rPr><w:color w:val="{MUTED}"/><w:sz w:val="16"/><w:szCs w:val="16"/></w:rPr>'
    return (
        f'{XML}<w:hdr {NS}>'
        '<w:p><w:pPr><w:pStyle w:val="Header"/><w:tabs><w:tab w:val="clear" w:pos="4680"/>'
        '<w:tab w:val="right" w:pos="9360"/></w:tabs>'
        f'<w:pBdr><w:bottom w:val="single" w:sz="4" w:space="6" w:color="{RULE}"/></w:pBdr></w:pPr>'
        f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/>'
        '<wp:docPr id="1" name="Logo" descr="document-sanity"/>'
        '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
        f'{_picture("rId1", "logo.png", cx, cy)}</wp:inline></w:drawing></w:r>'
        f'<w:r><w:tab/></w:r>{_field("PAGE")}'
        f'<w:r>{props}<w:t xml:space="preserve"> / </w:t></w:r>{_field("NUMPAGES")}</w:p>'
        # The watermark: a picture behind the text, centered on the page. (A
        # VML watermark hangs Word's Edit Watermark dialog; a picture doesn't.)
        '<w:p><w:pPr><w:pStyle w:val="Header"/></w:pPr><w:r><w:drawing>'
        '<wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="251659264" '
        'behindDoc="1" locked="0" layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/>'
        '<wp:positionH relativeFrom="page"><wp:align>center</wp:align></wp:positionH>'
        '<wp:positionV relativeFrom="page"><wp:align>center</wp:align></wp:positionV>'
        f'<wp:extent cx="{side}" cy="{side}"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>'
        '<wp:docPr id="999" name="Watermark" descr="DRAFT"/>'
        '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
        f'{_picture("rId2", "watermark.png", side, side)}</wp:anchor></w:drawing></w:r></w:p>'
        '</w:hdr>'
    )


def footer_xml() -> str:
    props = f'<w:rPr><w:color w:val="{MUTED}"/><w:sz w:val="15"/><w:szCs w:val="15"/></w:rPr>'
    return (
        f'{XML}<w:ftr {NS}><w:p><w:pPr><w:pStyle w:val="Footer"/><w:jc w:val="center"/></w:pPr>'
        f'<w:r>{props}<w:t>Built with document-sanity</w:t></w:r></w:p></w:ftr>'
    )


PLACEHOLDER = (
    "Body content here is a placeholder: document-sanity replaces it on `make word`. "
    "The header (wordmark, page / pages), the footer, the watermark and the styles are kept."
)


# ── the package ──────────────────────────────────────────────────────────────

def rebuild(docx: Path, font_dir: Path | None) -> dict[str, bytes]:
    with zipfile.ZipFile(docx) as z:
        members = {name: z.read(name) for name in z.namelist()}

    logo, logo_px = make_logo(font_dir)
    watermark = make_watermark(font_dir)
    members["word/media/image1.png"] = logo
    members["word/media/image2.png"] = watermark
    members["word/header1.xml"] = header_xml(logo_px).encode()
    members["word/footer1.xml"] = footer_xml().encode()
    for name in ("word/styles.xml", "word/stylesWithEffects.xml"):
        if name in members:
            members[name] = restyle(members[name].decode()).encode()
    members["word/theme/theme1.xml"] = retheme(members["word/theme/theme1.xml"].decode()).encode()

    body = members["word/document.xml"].decode()
    body = re.sub(r"Body content here is a placeholder[^<]*", PLACEHOLDER, body)
    members["word/document.xml"] = body.encode()

    # The old thumbnail shows the old look in Finder and Explorer previews.
    if members.pop("docProps/thumbnail.jpeg", None) is not None:
        rels = members["_rels/.rels"].decode()
        rels = re.sub(r'<Relationship\b[^>]*Target="docProps/thumbnail\.jpeg"[^>]*/>', "", rels)
        members["_rels/.rels"] = rels.encode()
    return members


def write(docx: Path, members: dict[str, bytes]) -> None:
    # [Content_Types].xml first, as Word writes it; a fixed date, so the same
    # input always gives the same file.
    order = sorted(members, key=lambda n: (n != "[Content_Types].xml", n))
    with zipfile.ZipFile(docx, "w", zipfile.ZIP_DEFLATED) as z:
        for name in order:
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, members[name])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--template", type=Path, default=REPO.parent / "document-sanity-template",
        help="document-sanity-template checkout (default: a sibling folder)",
    )
    parser.add_argument("--font-dir", type=Path, default=None, help="Folder holding Georgia's .ttf files")
    args = parser.parse_args()

    templates = args.template.resolve() / "templates"
    docx = templates / "article.docx"
    members = rebuild(docx, args.font_dir)
    write(docx, members)
    (templates / "logo.png").write_bytes(members["word/media/image1.png"])
    (templates / "watermark.png").write_bytes(members["word/media/image2.png"])
    print(f"  {docx}: {len(members)} parts, {docx.stat().st_size // 1024} KB")
    print(f"  {templates / 'logo.png'}, {templates / 'watermark.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
