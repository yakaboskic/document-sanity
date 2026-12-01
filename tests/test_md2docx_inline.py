"""Inline formatting in Word: what sits inside emphasis becomes its own runs."""

from __future__ import annotations

import re
import xml.dom.minidom

import pytest

from document_sanity.docx_content import ContentBuilder
from document_sanity.docx_styles import default_styles
from document_sanity.docx_xml import escape_xml
from document_sanity.md2docx import _tokenize_inline, render_markdown

NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def runs(text: str) -> list[tuple[str, bool, bool, str | None]]:
    """(text, bold, italic, vert_align) per run."""
    return [(r.text, bool(r.bold), bool(r.italic), r.vert_align) for r in _tokenize_inline(text)]


def body_xml(md: str) -> str:
    builder = ContentBuilder(default_styles())
    render_markdown(md, builder)
    return builder.to_xml()


def test_subscript_inside_italic_is_an_italic_subscript_run():
    assert runs("(*r<sub>g</sub>* = 0.07)") == [
        ("(", False, False, None),
        ("r", False, True, None),
        ("g", False, True, "subscript"),
        (" = 0.07)", False, False, None),
    ]


@pytest.mark.parametrize("source, expected", [
    ("*x<sup>2</sup>*", [("x", False, True, None), ("2", False, True, "superscript")]),
    ("**bold<sub>x</sub>**", [("bold", True, False, None), ("x", True, False, "subscript")]),
    ("***both<sub>x</sub>***", [("both", True, True, None), ("x", True, True, "subscript")]),
    ("_r\\textsubscript{g}_", [("r", False, True, None), ("g", False, True, "subscript")]),
    ("*h\\textsuperscript{2}*", [("h", False, True, None), ("2", False, True, "superscript")]),
    # The other way round, and emphasis nested in emphasis, carry over too.
    ("x<sub>*g*</sub>", [("x", False, False, None), ("g", False, True, "subscript")]),
    ("**a *b* c**", [("a ", True, False, None), ("b", True, True, None), (" c", True, False, None)]),
])
def test_what_is_inside_emphasis_keeps_the_emphasis(source: str, expected):
    assert runs(source) == expected


@pytest.mark.parametrize("md", [
    "The mGWAS were uncorrelated (*r<sub>g</sub>* = 0.07).",
    "**bold<sub>x</sub>** and ***both<sup>2</sup>*** and *h\\textsuperscript{2}*.",
    "A stray opener <sub>never closed, *and <sup>x*</sup> crossing emphasis.",
])
def test_the_document_parses_and_no_sentinel_reaches_it(md: str):
    xml_text = body_xml(md)
    assert "\x01" not in xml_text
    xml.dom.minidom.parseString(f"<w:body {NS}>{xml_text}</w:body>")   # raises on bad XML


def test_the_reported_line_renders_as_written():
    xml_text = body_xml("The mGWAS were uncorrelated (*r<sub>g</sub>* = 0.07).")
    assert "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", xml_text)) == (
        "The mGWAS were uncorrelated (rg = 0.07).")
    sub = re.search(r"<w:r>(?:(?!</w:r>).)*<w:t[^>]*>g</w:t></w:r>", xml_text).group(0)
    assert "<w:i/>" in sub and '<w:vertAlign w:val="subscript"/>' in sub


@pytest.mark.parametrize("source, expected", [
    # '²'.isalnum() is True; a closing * must not care.
    ("(*r*² > 0.8)", [("(", False, False, None), ("r", False, True, None), ("² > 0.8)", False, False, None)]),
    ("*r*2", [("r", False, True, None), ("2", False, False, None)]),
    # _ inside a word is still an identifier, not emphasis.
    ("a snake_case_name here", [("a snake_case_name here", False, False, None)]),
    ("_r_ = 1", [("r", False, True, None), (" = 1", False, False, None)]),
])
def test_italic_closes_before_a_digit_but_snake_case_survives(source: str, expected):
    assert runs(source) == expected


def test_escape_xml_drops_what_xml_cannot_hold():
    assert escape_xml("a\x01b\x00c\x0bd\x1fe") == "abcde"
    assert escape_xml("tab\there\nnew & <ok>") == "tab\there\nnew &amp; &lt;ok&gt;"
