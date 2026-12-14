"""The evidence file (manifest `evidence:`): \\dapper{} citations, the review
layer of the HTML page, publication outputs and `check`.

Every name and number here is invented.
"""

from __future__ import annotations

import hashlib
import html as _html
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from document_sanity import check
from document_sanity.cli import main
from document_sanity.evidence import (
    NotTraceable,
    dapper_in_latex,
    drop_dapper,
    drop_dapper_tex,
    embedded_objects,
    load_evidence,
    EvidenceError,
    op_tree,
    script_json,
)
from document_sanity.html_builder import EvidenceHooks, build_html
from document_sanity.manifest import Manifest
from document_sanity.md2html import md_to_html
from document_sanity.variable_processor import VariableProcessor

REPO = Path(__file__).resolve().parent.parent
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="no node")

A = "orchard/yields"
COUNTS_TSV = "fruit\tcount\napples\t1200\npears\t300\n"
OTHER_TSV = "crate\tsize\nsmall\t4\n"
PLOT_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>\n'


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def make_evidence(**override) -> dict:
    objects = {
        A: {"kind": "account", "id": "dapper:ScientificAccount.acc1", "name": "Orchard yields",
            "context": "An invented account for tests.", "account_kind": "REPORT",
            "claims": [f"{A}#claim-apples", f"{A}#claim-pears", f"{A}#claim-note", f"{A}#claim-spare"]},
        f"{A}#claim-apples": {
            "kind": "claim", "id": "dapper:Claim.apples", "account": A,
            "statement": "The orchard gave a defined number of apples.",
            "proposition": "The orchard gave a defined number of apples.",
            "derived_from": [f"{A}#file-counts"],
            "scores": [{"name": "apples_total", "value": 1200, "unit": "apples", "score_kind": "COUNT",
                        "interpretation": "Apples counted in the season.",
                        "located": [{"file": f"{A}#file-counts", "selector": "cell=2,2", "text": "1200",
                                     "byte_start": 19, "byte_length": 4}]}]},
        f"{A}#claim-pears": {
            "kind": "claim", "id": "dapper:Claim.pears", "account": A,
            "statement": "The orchard gave a defined number of pears.",
            "derived_from": [f"{A}#file-counts"],
            "scores": [{"name": "pears_total", "value": 300,
                        "located": [{"file": f"{A}#file-counts", "selector": "cell=3,2", "text": "300"}]}]},
        f"{A}#claim-note": {
            "kind": "claim", "id": "dapper:Claim.note", "account": A,
            "statement": "Apples outnumber pears.", "proposition": "Apples outnumber pears.",
            "derived_from": [f"{A}#file-counts", f"{A}#file-plot"]},
        f"{A}#claim-spare": {
            "kind": "claim", "id": "dapper:Claim.spare", "account": A,
            "statement": "A claim this page does not cite.", "derived_from": [f"{A}#file-spare"]},
        f"{A}#file-counts": {
            "kind": "file", "id": "dapper:File.counts", "name": "counts.tsv", "sha256": sha(COUNTS_TSV),
            "size": len(COUNTS_TSV), "committed": True, "locations": ["repo:shared/tables/counts.tsv"],
            "generated_by": {"run": f"{A}#run", "port": "counts"}},
        f"{A}#file-plot": {
            "kind": "file", "id": "dapper:File.plot", "name": "plot.svg", "sha256": sha(PLOT_SVG),
            "size": len(PLOT_SVG), "committed": True, "locations": ["repo:shared/figures/plot.svg"],
            "generated_by": {"run": f"{A}#run", "port": "plot"}},
        f"{A}#file-input": {
            "kind": "file", "id": "dapper:File.input", "name": "observations.tsv", "sha256": "1" * 64,
            "size": 5000000, "committed": False, "locations": ["local:data/observations.tsv"],
            "used_by": [{"run": f"{A}#run", "port": "observations"}]},
        f"{A}#file-workflow": {
            "kind": "file", "id": "dapper:File.workflow", "name": "workflow.cwl", "sha256": "2" * 64,
            "committed": True, "locations": ["repo:pipelines/harvest/workflow.cwl"]},
        f"{A}#file-spare": {
            "kind": "file", "id": "dapper:File.spare", "name": "spare.csv", "sha256": "3" * 64,
            "committed": True, "locations": ["repo:shared/tables/spare.csv"]},
        f"{A}#run": {
            "kind": "run", "id": "dapper:Activity.run1", "name": "Run harvest/2026-01-01-a",
            "run": "harvest/2026-01-01-a", "pipeline": f"{A}#pipe",
            "record": "pipelines/harvest/runs/2026-01-01-a.yaml", "workflow": "pipelines/harvest/workflow.cwl",
            "command": "cwltool pipelines/harvest/workflow.cwl jobs/season.yml",
            "code_version": "0123456789abcdef0123", "containers": ["python@sha256:" + "4" * 64],
            "runner": {"name": "cwltool", "version": "3.1"}, "parameters": {"season": "spring"},
            "reproduced": {"runs": 2, "identical": True},
            "inputs": [{"port": "observations", "file": f"{A}#file-input"}],
            "outputs": [{"port": "counts", "file": f"{A}#file-counts"}, {"port": "plot", "file": f"{A}#file-plot"}]},
        f"{A}#pipe": {
            "kind": "pipeline", "id": "dapper:Pipeline.pipe1", "name": "Harvest tally", "origin": "AUTHORS",
            "language": "CWL", "language_version": "v1.2", "validated_with": "cwltool --validate",
            "code_version": "0123456789abcdef0123", "definition": f"{A}#file-workflow",
            "graph": {
                "nodes": [
                    {"id": "in:observations", "kind": "input", "label": "observations", "type": "File"},
                    {"id": "in:season", "kind": "input", "label": "season", "type": "string"},
                    {"id": "out:counts", "kind": "output", "label": "counts"},
                    {"id": "out:plot", "kind": "output", "label": "plot"},
                    {"id": "step:tally", "kind": "step", "label": "tally", "run": "tools/tally.cwl"},
                    {"id": "step:draw", "kind": "step", "label": "draw", "run": "tools/draw.cwl"},
                ],
                "edges": [["in:observations", "step:tally"], ["in:season", "step:draw"],
                          ["in:season", "step:tally"], ["step:draw", "out:plot"],
                          ["step:tally", "out:counts"], ["step:tally", "step:draw"]]}},
        f"{A}#prop-note": {"kind": "proposition", "id": "dapper:Proposition.note", "label": "Apples outnumber pears."},
        "meadow/hay": {"kind": "account", "id": "dapper:ScientificAccount.hay", "name": "Meadow hay",
                       "claims": ["meadow/hay#claim-bales"]},
        "meadow/hay#claim-bales": {"kind": "claim", "id": "dapper:Claim.bales", "account": "meadow/hay",
                                   "derived_from": ["meadow/hay#file-bales"]},
        "meadow/hay#file-bales": {"kind": "file", "id": "dapper:File.bales", "name": "bales.csv",
                                  "sha256": "5" * 64, "committed": True},
    }
    data = {
        "evidence": 1, "dapper": "0.0.1", "objects": objects,
        "variables": {"apples_total": f"{A}#claim-apples", "pears_total": f"{A}#claim-pears"},
        "files_by_sha256": {sha(COUNTS_TSV): f"{A}#file-counts", sha(PLOT_SVG): f"{A}#file-plot",
                            "1" * 64: f"{A}#file-input", "2" * 64: f"{A}#file-workflow",
                            "5" * 64: "meadow/hay#file-bales"},
    }
    data.update(override)
    return data


MANIFEST = """\
metadata:
  title: "Harvest"
  authors:
    - name: "Rowan Field"
  year: 2031
sections:
  - docs/harvest.md
  - _bibliography
evidence: ../../shared/evidence.json
variables:
  apples_total:
    value: 1200
    format: ","
  pears_total: 300
  crates:
    value: 64
    provenance:
      description: Crates on the cart.
      data: [notes/cart.txt]
  baskets: 7
figures:
  plot: {}
tables:
  counts:
    source: tables/counts.tsv
    format: tsv
  other:
    source: tables/other.tsv
    format: tsv
"""

DOC = r"""# Harvest

We counted {{apples_total}} apples and {{pears_total}} pears,
{{op: apples_total + pears_total :,}} in all
({{op: 100 * apples_total / (apples_total + pears_total) :.1f}}% apples). Pears
per apple: {{op: 100 * (pears_total / apples_total) :.2f}}%. Twice the apples
is {{op: 2 * apples_total :,}}. The cart holds {{crates}} crates,
{{op: crates / 4 :.0f}} a side, in {{baskets}} baskets. Squared:
{{op: apples_total ** 2}}.
Apples outnumber pears \dapper{orchard/yields#claim-note}.
One run \dapper{orchard/yields#run} of
the tally \dapper{orchard/yields#pipe}; see the proposition \dapper{orchard/yields#prop-note}.

{{tab:counts}}

{{tab:other}}

![Yields by fruit](../figures/plot/plot.svg)

In code, `\dapper{orchard/yields#run}` stays as written.

```text
\dapper{orchard/yields#pipe}
```

The account \dapper{orchard/yields}.
"""


@pytest.fixture
def orchard(write) -> Path:
    """A project whose document cites the evidence file, with no \\cite."""
    return write({
        "pyproject.toml": "[project]\nname = 'orchard'\nversion = '0.1.0'\n",
        "shared/evidence.json": json.dumps(make_evidence(), indent=2, sort_keys=True) + "\n",
        "src/paper/manifest.yaml": MANIFEST,
        "src/paper/docs/harvest.md": DOC,
        "src/paper/tables/counts.tsv": COUNTS_TSV,
        "src/paper/tables/other.tsv": OTHER_TSV,
        "src/paper/figures/plot/plot.svg": PLOT_SVG,
    })


def page(root: Path, publication: bool = False) -> str:
    assert build_html(root, "paper", publication=publication)
    return (root / "out/paper" / ("html-publication" if publication else "html") / "index.html").read_text()


def payload(html: str) -> dict:
    m = re.search(r'<script type="application/json" id="dapper-data">\n(.*?)\n  </script>', html, re.S)
    return json.loads(m.group(1))


def spans(html: str) -> list[dict]:
    out = []
    for m in re.finditer(r'<span (class="var[^"]*"[^>]*)>([^<]*)</span>', html):
        attrs = {k: a or b for k, a, b in re.findall(r"""([\w-]+)=(?:"([^"]*)"|'([^']*)')""", m.group(1))}
        out.append({k: _html.unescape(v) for k, v in attrs.items()} | {"text": m.group(2)})
    return out


# ── with no evidence key nothing changes ────────────────────────────────────

RICH = r"""# Title {{N}}

A {{N:,}} and {{op: N * 2 :.1f}} with \cite{smith2020} and \ref{sec:x}.
- item {{N}}
> quote {{N}}

| a | b |
|---|---|
| {{N}} | x |

`code {{N}}` and $x = {{N}}$.
"""


def _resolver():
    m = Manifest(Path("/nonexistent/manifest.yaml"))
    processor = VariableProcessor()
    processor.variables["N"] = 1234
    from document_sanity.html_builder import _build_resolve_variable
    return m, processor, _build_resolve_variable(processor, m)


def test_hooks_without_evidence_change_nothing() -> None:
    m, processor, resolve = _resolver()
    hooks = EvidenceHooks(m, processor, None, review=True, mode="drop")
    assert md_to_html(RICH, resolve, hooks=hooks) == md_to_html(RICH, resolve)
    assert not hooks.review and hooks.states == {k: 0 for k in hooks.states}


def test_no_evidence_page_has_no_review_layer(project: Path) -> None:
    html = page(project)
    for marker in ("dapper", "data-state", "ev-side", "trace-btn", 'data-mode="review"'):
        assert marker not in html
    assert not (project / "out/paper/html-publication").exists()


# ── \dapper{} citations ──────────────────────────────────────────────────────

def test_chips_carry_the_object_kind(orchard: Path) -> None:
    html = page(orchard)
    chips = re.findall(r'<span class="dapper-ref-wrap"> <a class="dapper-chip" href="#" '
                       r'data-handle="([^"]+)" data-kind="([^"]+)" title="([^"]+)">([^<]+)</a></span>', html)
    assert [(h, k) for h, k, _, _ in chips] == [
        (f"{A}#claim-note", "claim"), (f"{A}#run", "run"), (f"{A}#pipe", "pipeline"),
        (f"{A}#prop-note", "proposition"), (A, "account")]
    assert all(t == h and text == k for h, k, t, text in chips)
    # the whitespace before the token went into the chip
    assert 'pears<span class="dapper-ref-wrap"> ' in html
    assert "The account<span" in html
    # code stays as written
    assert "<code>\\dapper{orchard/yields#run}</code>" in html
    assert '<pre><code data-lang="text">\\dapper{orchard/yields#pipe}</code></pre>' in html


def test_drop_dapper_keeps_paragraphs_and_code() -> None:
    text = "One \\dapper{a#b}.\n\n\\dapper{c} Two\nthree\n\\dapper{d}, `\\dapper{e}`\n"
    out, found = drop_dapper(text)
    assert found == ["a#b", "c", "d"]
    # a token that opens a line keeps the line break before it (see below)
    assert out == "One.\n\nTwo\nthree\n, `\\dapper{e}`\n"
    assert drop_dapper("no tokens") == ("no tokens", [])


@pytest.mark.parametrize("drop", [drop_dapper, drop_dapper_tex])
@pytest.mark.parametrize("text, out", [
    # under a heading, a list item and a table row: the block above stays apart
    ("## Results\n\\dapper{a#b} Apples rose.\n", "## Results\nApples rose.\n"),
    ("- one\n\\dapper{a#b} Apples rose.\n", "- one\nApples rose.\n"),
    ("| a | b |\n\\dapper{a#b} Apples rose.\n", "| a | b |\nApples rose.\n"),
    # the indent stays (a list continuation)
    ("- one\n  \\dapper{a#b} \\dapper{c} more\n", "- one\n  more\n"),
    # a line of nothing but tokens goes whole: no blank line, no paragraph break
    ("Text\n\\dapper{a#b}\nmore\n", "Text\nmore\n"),
    ("Text\n  \\dapper{a#b} \\dapper{c}  \n", "Text\n"),
    # mid-line: the token and the spaces before it
    ("Apples \\dapper{a#b} \\dapper{c}.\nNext", "Apples.\nNext"),
    # the cost of never joining lines: punctuation after a wrapped token stays on its line
    ("pears\n\\dapper{a#b}. One", "pears\n. One"),
])
def test_a_dropped_token_never_joins_two_lines(drop, text, out) -> None:
    assert drop(text)[0] == out


# ── states on numbers ────────────────────────────────────────────────────────

def test_every_number_has_its_state(orchard: Path) -> None:
    html = page(orchard)
    got = {(s["data-var"], s.get("data-state"), s.get("data-handle")) for s in spans(html)}
    assert got == {
        ("apples_total", "traced", f"{A}#claim-apples"),
        ("pears_total", "traced", f"{A}#claim-pears"),
        ("op: apples_total + pears_total", "derived", None),
        ("op: 100 * apples_total / (apples_total + pears_total)", "derived", None),
        ("op: 100 * (pears_total / apples_total)", "derived", None),
        ("op: 2 * apples_total", "derived", None),
        ("crates", "described", None),
        ("op: crates / 4", "derived-open", None),
        ("baskets", "asserted", None),
        ("op: apples_total ** 2", "derived", None),
    }
    legend = dict(re.findall(r'data-focus="([\w-]+)" aria-pressed="false"><span class="ev-dot [\w-]+"></span>'
                             r'<span class="n">(\d+)</span>', html))
    assert legend == {"traced": "2", "derived": "5", "derived-open": "1", "described": "1", "asserted": "1"}
    assert "with a provenance note</button>" in html
    assert "1 figure and 1 table traced<br>4 claims, 1 not cited here" in html
    # the described number keeps its provenance note for the panel
    crates = next(s for s in spans(html) if s["data-var"] == "crates")
    assert json.loads(crates["data-provenance"])["description"] == "Crates on the cart."


def test_a_value_that_differs_is_not_traced(orchard: Path, write) -> None:
    write({"src/paper/manifest.yaml": MANIFEST.replace("pears_total: 300", "pears_total: 301")})
    html = page(orchard)
    pears = next(s for s in spans(html) if s["data-var"] == "pears_total")
    assert pears["data-state"] == "asserted" and "data-handle" not in pears
    assert next(s for s in spans(html) if s["data-var"] == "op: apples_total + pears_total")["data-state"] == "derived-open"


# ── doors on traced tables and figures ───────────────────────────────────────

def test_doors_by_sha256(orchard: Path) -> None:
    html = page(orchard)
    assert re.findall(r'class="trace-btn" data-file="([^"]+)" data-what="(\w+)"', html) == [
        (f"{A}#file-counts", "table"), (f"{A}#file-plot", "figure")]
    assert (f'Table: where it came from</button>\n<table class="md-table" data-file="{A}#file-counts">'
            '\n<thead><tr>\n<th>fruit</th>') in html
    assert html.count('<table class="md-table">') == 1           # the untraced table: no door
    assert "\x05" not in html
    assert re.search(r'<figcaption class="caption">Yields by fruit</figcaption><button type="button" '
                     r'class="trace-btn" data-file="orchard/yields#file-plot" data-what="figure">', html)


def test_a_changed_file_has_no_door(orchard: Path, write) -> None:
    write({"src/paper/tables/counts.tsv": COUNTS_TSV + "plums\t1\n"})
    html = page(orchard)
    assert 'data-what="table"' not in html and 'data-what="figure"' in html


# ── the embedded objects ─────────────────────────────────────────────────────

def test_side_block_stays_in_view_under_contents(orchard: Path) -> None:
    html = page(orchard)
    nav = html[html.index('<nav class="toc">'):html.index('</nav>')]
    assert '<div class="ev-side">' in nav             # in the left column, under Contents
    assert ".toc .ev-side {\n    position: sticky; bottom: 0; z-index: 1; background: white;" in html
    assert ".toc .ev-side.ev-compact .ev-side-note { display: none; }" in html
    assert ".toc .ev-side.ev-flow { position: static; }" in html
    assert "function fitSide()" in html and 'tocEl.addEventListener("scroll", markStuck' in html


def test_page_embeds_only_what_it_needs(orchard: Path) -> None:
    html = page(orchard)
    data = payload(html)
    assert set(data["objects"]) == {
        A, f"{A}#claim-apples", f"{A}#claim-pears", f"{A}#claim-note", f"{A}#claim-spare",
        f"{A}#file-counts", f"{A}#file-plot", f"{A}#file-input", f"{A}#file-workflow",
        f"{A}#run", f"{A}#pipe", f"{A}#prop-note"}
    # nothing of the other account, and not what an uncited claim leads to
    assert not any(h.startswith("meadow/") for h in data["objects"])
    assert f"{A}#file-spare" not in data["objects"]
    assert data["author"] == "Rowan Field" and data["year"] == "2031" and data["mode"] == "drop"
    assert data["references"][f"{A}#run"] == {"title": "Run harvest/2026-01-01-a.", "kind": "workflow run",
                                              "id": "dapper:Activity.run1"}
    block = re.search(r'id="dapper-data">\n(.*?)\n  </script>', html, re.S).group(1)
    assert "<" not in block                       # so no `</script>` can end it early
    assert page(orchard) == html                  # deterministic


def test_embedded_objects_follow_handles() -> None:
    objs = make_evidence()["objects"]
    assert set(embedded_objects(objs, [f"{A}#file-input"])) == {
        f"{A}#file-input", f"{A}#run", f"{A}#pipe", f"{A}#file-workflow", f"{A}#file-counts", f"{A}#file-plot"}
    assert set(embedded_objects(objs, ["no/such#thing"])) == set()


# ── {{op:}} operand trees ────────────────────────────────────────────────────

def _leaf(values: dict):
    return lambda n: {"k": "var", "name": n, "value": values[n]} if n in values else None


def test_op_tree_shapes() -> None:
    v = _leaf({"a": 6, "b": 3, "c": 1})
    s = op_tree("a + b + c", v)
    assert s["op"] == "+" and [x["name"] for x in s["args"]] == ["a", "b", "c"] and s["value"] == 10
    for expr in ("100 * a / (a + b)", "100 * (a / (a + b))"):
        t = op_tree(expr, v)
        assert t["op"] == "pct" and t["args"][0]["name"] == "a" and t["args"][1]["op"] == "+"
        assert round(t["value"], 6) == round(100 * 6 / 9, 6)
    k = op_tree("2 * a", v)
    assert k["op"] == "*" and k["args"][0] == {"k": "const", "value": 2} and k["value"] == 12
    for bad in ("a ** 2", "-a + b", "round(a)", "a + d", "a +", "a / (b - 3)"):
        with pytest.raises(NotTraceable):
            op_tree(bad, v)


def test_page_op_trees_give_the_printed_numbers(orchard: Path) -> None:
    html = page(orchard)
    d = payload(html)["derivations"]
    processor = VariableProcessor()
    printed = {s["data-var"]: s for s in spans(html) if s["data-var"].startswith("op:")}
    with_tree = {k for k, x in d.items() if "tree" in x}
    assert with_tree == set(printed) - {"op: apples_total ** 2"}
    for key in with_tree:
        s = printed[key]
        assert processor.format_value(d[key]["tree"]["value"], s.get("data-fmt")) == s["text"], key
    pct = d["op: 100 * apples_total / (apples_total + pears_total)"]
    assert pct["tree"]["op"] == "pct" and pct["dapper"] == "PERCENTAGE(apples_total, SUM(apples_total, pears_total))"
    leaf = pct["tree"]["args"][0]
    assert leaf == {"k": "var", "name": "apples_total", "value": 1200, "state": "traced", "handle": f"{A}#claim-apples"}
    const = d["op: 2 * apples_total"]
    assert const["tree"]["args"][0] == {"k": "const", "value": 2} and const["dapper_why"] == "a constant is an operand"
    open_ = d["op: crates / 4"]
    assert open_["state"] == "derived-open" and open_["tree"]["args"][0]["state"] == "described"
    assert "handle" not in open_["tree"]["args"][0]
    power = d["op: apples_total ** 2"]
    assert "tree" not in power and power["state"] == "derived" and "only + - * /" in power["why"]
    assert next(s for s in spans(html) if s["data-var"] == "op: apples_total ** 2")["text"] == "1440000"


# ── publication outputs ──────────────────────────────────────────────────────

def test_publication_drops_dapper_citations(orchard: Path) -> None:
    html = page(orchard, publication=True)
    for marker in ("dapper-chip", "data-state", "ev-side", "trace-btn", "dapper-data", "ev-legend", "review.css",
                   'data-mode="review"', "dapper-ref", "#claim-note", "#prop-note", 'yields"'):
        assert marker not in html, marker
    assert "Apples outnumber pears. One run of the tally; see the proposition." in html
    assert "The account.</p>" in html
    assert "<code>\\dapper{orchard/yields#run}</code>" in html
    assert 'id="references"' not in html


def test_publication_lists_dapper_citations_after_bibtex(orchard: Path, write) -> None:
    write({
        "src/paper/manifest.yaml": MANIFEST + "dapper_citations: references\n",
        "src/paper/references.bib": "@article{pome2020, title={Pomes}, author={Grove, A.}, year={2020}, journal={J}}\n",
        "src/paper/docs/harvest.md": DOC.replace("Apples outnumber pears \\dapper", "Apples outnumber pears \\cite{pome2020} \\dapper"),
    })
    html = page(orchard, publication=True)
    assert '[<a class="cite" href="#ref-pome2020" title="pome2020">1</a>]' in html
    assert ('pears [<a class="cite" href="#ref-pome2020" title="pome2020">1</a>] '
            f'[<a class="cite" href="#ref-dapper-2" title="{A}#claim-note">2</a>].') in html
    assert f'One run [<a class="cite" href="#ref-dapper-3" title="{A}#run">3</a>] of' in html
    assert f'The account [<a class="cite" href="#ref-dapper-6" title="{A}">6</a>].' in html
    items = re.findall(r'<li class="dapper-ref" id="ref-dapper-(\d+)" value="\d+">(.*?)</li>', html)
    assert [n for n, _ in items] == ["2", "3", "4", "5", "6"]
    assert items[1][1] == ('<span class="bib-number">[3]</span><span class="bib-body"><span class="bib-author">'
                           'Rowan Field</span>. <span class="bib-title">Run harvest/2026-01-01-a.</span> DAPPER '
                           'workflow run, <code>dapper:Activity.run1</code> (2031).</span>')
    assert 'id="ref-pome2020"' in html and html.index('id="ref-pome2020"') < html.index('id="ref-dapper-2"')
    assert "DAPPER claim, <code>dapper:Claim.note</code>" in html


@pytest.mark.parametrize("metadata, year", [
    ("  year: 2031\n  date: 2029-05-01\n", "2031"),     # year first
    ("  date: 2029-05-01\n", "2029"),                  # a YAML date
    ('  date: "May 2028"\n', "2028"),
    ("", ""),                                          # never the build date
])
def test_reference_year_comes_from_metadata(orchard: Path, write, metadata, year) -> None:
    write({"src/paper/manifest.yaml": MANIFEST.replace("  year: 2031\n", metadata)
           + "dapper_citations: references\n"})
    html = page(orchard, publication=True)
    entry = re.search(r'id="ref-dapper-1"[^>]*>(.*?)</li>', html).group(1)
    assert entry.endswith(f"</code> ({year}).</span>" if year else "</code>.</span>"), entry
    assert payload(page(orchard))["year"] == year


def test_publication_references_without_bibtex(orchard: Path, write) -> None:
    write({"src/paper/manifest.yaml": MANIFEST + "dapper_citations: references\n"})
    html = page(orchard, publication=True)
    assert '<h1 id="references">References</h1><ol class="references"><li class="dapper-ref" id="ref-dapper-1"' in html
    # the review page ticks "List DAPPER citations in the references" to match
    assert 'id="dapper-in-refs" checked>' in page(orchard)


def test_latex_drops_dapper_citations(orchard: Path) -> None:
    from document_sanity.build import ManuscriptBuilder

    assert ManuscriptBuilder(root_dir=orchard, version="paper").build()
    tex = (orchard / "out/paper/latex/sections/harvest.tex").read_text()
    assert "claim-note" not in tex and "prop-note" not in tex and "yields}" not in tex
    assert "Apples outnumber pears. One run of the tally; see the proposition." in tex
    assert "\\texttt{\\textbackslash{}dapper\\{orchard/yields\\#run\\}}" in tex
    assert "\\dapper{orchard/yields#pipe}" in tex     # in the listing, as written
    # only verbatim still holds a token, so main.tex needs no \dapper definition
    assert "\\dapper" not in (orchard / "out/paper/latex/main.tex").read_text()


def test_drop_dapper_tex_leaves_no_space_and_keeps_verbatim() -> None:
    text = ("One \\dapper{a#b}.\nTwo\n  \\dapper{c} three\n\n\\dapper{d} Four % note\n"
            "\\dapper{e} five ``q'' \\dapper{f_g} ``r''\n"
            "\\verb|\\dapper{v}| \\begin{verbatim}\n\\dapper{w}\n\\end{verbatim}\n")
    out, found = drop_dapper_tex(text)
    assert found == ["a#b", "c", "d", "e", "f_g"]
    assert out == ("One.\nTwo\n  three\n\nFour % note\nfive ``q'' ``r''\n"
                   "\\verb|\\dapper{v}| \\begin{verbatim}\n\\dapper{w}\n\\end{verbatim}\n")
    assert drop_dapper_tex("no tokens") == ("no tokens", [])
    assert not dapper_in_latex(out) and dapper_in_latex("x \\dapper{y}") and not dapper_in_latex("\\dapperish")


CART_TEX = r"""\section{Cart}
Crates were counted \dapper{orchard/yields#run}.
The tally
\dapper{orchard/yields#claim-note} agrees.

\dapper{orchard/yields} A paragraph opens with one.
"""

CART_TABLE = r"""\begin{table}[h]
\caption{Crates \dapper{orchard/yields#file-counts}}
\begin{tabular}{ll}a & b\end{tabular}
\end{table}
"""


def test_latex_drops_dapper_in_tex_sections_and_tables(orchard: Path, write, capsys) -> None:
    from document_sanity.build import ManuscriptBuilder

    write({"src/paper/manifest.yaml": MANIFEST.replace("  - docs/harvest.md\n", "  - docs/harvest.md\n  - docs/cart.tex\n"),
           "src/paper/docs/cart.tex": CART_TEX + "\\input{tables/crates.tex}\n",
           "src/paper/tables/crates.tex": CART_TABLE})
    assert ManuscriptBuilder(root_dir=orchard, version="paper").build()
    tex = (orchard / "out/paper/latex/sections/cart.tex").read_text()
    assert tex == ("\\section{Cart}\nCrates were counted.\nThe tally\nagrees.\n\n"
                   "A paragraph opens with one.\n\\input{tables/crates.tex}\n")
    assert "\\caption{Crates}" in (orchard / "out/paper/latex/tables/crates.tex").read_text()
    assert "\\dapper" not in (orchard / "out/paper/latex/main.tex").read_text()
    assert "WARNING" not in capsys.readouterr().out
    # with no evidence key the drop still happens, with the usual warning
    write({"src/paper/manifest.yaml": MANIFEST.replace("evidence: ../../shared/evidence.json\n", "")
           .replace("  - docs/harvest.md\n", "  - docs/cart.tex\n")})
    assert ManuscriptBuilder(root_dir=orchard, version="paper").build()
    out = capsys.readouterr().out
    assert "docs/cart.tex: 3 \\dapper{} citation(s) dropped: the manifest names no `evidence:` file" in out
    assert "tables/crates.tex: 1 \\dapper{} citation(s) dropped" in out


def test_latex_defines_dapper_when_a_token_reaches_latex(orchard: Path, write) -> None:
    from document_sanity.build import ManuscriptBuilder
    from document_sanity.evidence import DAPPER_LATEX_DEF

    # a title is dropped from (\title{} can't take a handle's `#`): no definition
    titled = MANIFEST.replace('title: "Harvest"', 'title: "Harvest \\\\dapper{orchard/yields#run}"')
    write({"src/paper/manifest.yaml": titled})
    assert ManuscriptBuilder(root_dir=orchard, version="paper").build()
    main_tex = (orchard / "out/paper/latex/main.tex").read_text()
    assert "\\title{Harvest}" in main_tex and "\\dapper" not in main_tex
    # a token in the template itself gets the definition, at the PACKAGES marker
    template = "\\documentclass{article}\n%%DOCUMENT_SANITY:PACKAGES\n\\begin{document}\n\\dapper{x}\n%%DOCUMENT_SANITY:CONTENT\n\\end{document}\n"
    write({"templates/article.tex": template})
    assert ManuscriptBuilder(root_dir=orchard, version="paper").build()
    main_tex = (orchard / "out/paper/latex/main.tex").read_text()
    assert DAPPER_LATEX_DEF == "\\providecommand{\\dapper}[1]{\\ifhmode\\unskip\\fi}"
    assert main_tex.startswith(f"\\documentclass{{article}}\n{DAPPER_LATEX_DEF}\n\\begin{{document}}\n\\dapper{{x}}\n")
    # a project template without the marker gets it before \begin{document}
    write({"templates/article.tex": template.replace("%%DOCUMENT_SANITY:PACKAGES\n", "")})
    assert ManuscriptBuilder(root_dir=orchard, version="paper").build()
    main_tex = (orchard / "out/paper/latex/main.tex").read_text()
    assert main_tex.startswith(f"\\documentclass{{article}}\n{DAPPER_LATEX_DEF}\n\n\\begin{{document}}\n")


needs_tex = pytest.mark.skipif(
    shutil.which("pdflatex") is None or shutil.which("bibtex") is None, reason="no TeX (pdflatex + bibtex)")


@needs_tex
def test_pdf_with_dapper_in_a_tex_section_compiles(write) -> None:
    root = write({
        "pyproject.toml": "[project]\nname = 'cart'\nversion = '0.1.0'\n",
        "shared/evidence.json": json.dumps(make_evidence()) + "\n",
        "src/paper/manifest.yaml": ('metadata:\n  title: "Cart \\\\dapper{orchard/yields#run}"\n'
                                    "sections:\n  - docs/cart.tex\nevidence: ../../shared/evidence.json\n"),
        "src/paper/docs/cart.tex": CART_TEX.replace("\\section{Cart}", "\\section{Cart \\dapper{orchard/yields#run}}")
        + "\\input{tables/crates.tex}\n",
        "src/paper/tables/crates.tex": CART_TABLE,
        # no PACKAGES marker; tokens in vertical and horizontal mode, left to the definition
        "templates/article.tex": ("\\documentclass{article}\n\\begin{document}\n\\dapper{orchard/yields}\n"
                                  "Front matter \\dapper{orchard/yields}.\n\n"
                                  "%%DOCUMENT_SANITY:TITLE\n%%DOCUMENT_SANITY:CONTENT\n\\end{document}\n"),
    })
    result = check.build_document(root, "paper")
    assert "\\providecommand{\\dapper}" in (root / "out/paper/latex/main.tex").read_text()
    assert result.step("pdf").status == "ok", result.step("pdf").notes
    log = (root / "out/paper/latex/main.log").read_text(errors="replace")
    for error in ("Undefined control sequence", "You can't use", "Illegal parameter"):
        assert error not in log


def test_word_drops_dapper_citations(orchard: Path, capsys) -> None:
    from document_sanity.docx_builder import WordBuilder

    (orchard / "templates").mkdir()
    shutil.copy(REPO / "src/document_sanity/template/templates/article.docx", orchard / "templates/article.docx")
    assert WordBuilder(root_dir=orchard, version="paper").build()
    xml = zipfile.ZipFile(orchard / "out/paper/word/main.docx").read("word/document.xml").decode()
    text = "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", xml))
    assert "Apples outnumber pears. One run of the tally; see the proposition." in text
    assert "claim-note" not in text and "\\dapper{orchard/yields#run}" in text
    assert "WARNING" not in capsys.readouterr().out


def test_references_mode_drops_in_latex_and_word_with_a_warning(orchard: Path, write, capsys) -> None:
    from document_sanity.build import ManuscriptBuilder
    from document_sanity.docx_builder import WordBuilder

    write({"src/paper/manifest.yaml": MANIFEST + "dapper_citations: references\n"})
    assert ManuscriptBuilder(root_dir=orchard, version="paper").build()
    assert "references is not supported in LaTeX; 5 \\dapper{} citation(s) dropped" in capsys.readouterr().out
    (orchard / "templates").mkdir()
    shutil.copy(REPO / "src/document_sanity/template/templates/article.docx", orchard / "templates/article.docx")
    assert WordBuilder(root_dir=orchard, version="paper").build()
    assert "references is not supported in Word; 5 \\dapper{} citation(s) dropped" in capsys.readouterr().out
    xml = zipfile.ZipFile(orchard / "out/paper/word/main.docx").read("word/document.xml").decode()
    assert "claim-note" not in xml and "dapper:" not in xml


def test_publication_reference_in_a_caption(orchard: Path, write) -> None:
    write({"src/paper/manifest.yaml": MANIFEST + "dapper_citations: references\n",
           "src/paper/docs/harvest.md": DOC.replace("![Yields by fruit]", "![Yields by fruit \\dapper{orchard/yields#run}]")})
    html = page(orchard, publication=True)
    assert 'alt="Yields by fruit [2]"' in html
    assert ('<figcaption class="caption">Yields by fruit [<a class="cite" href="#ref-dapper-2" '
            f'title="{A}#run">2</a>]</figcaption>') in html
    assert "\x01" not in html


def test_cli_publication_flag(orchard: Path, write) -> None:
    write({"src/paper/manifest.yaml": MANIFEST + "dapper_citations: references\n"})
    assert main(["html", "--root", str(orchard), "-V", "paper", "--publication"]) == 0
    html = (orchard / "out/paper/html-publication/index.html").read_text()
    assert 'id="ref-dapper-1"' in html and "dapper-chip" not in html
    assert not (orchard / "out/paper/html/index.html").exists()


def test_a_division_by_zero_is_shown_untraced(orchard: Path, write) -> None:
    write({"src/paper/docs/harvest.md": DOC + "\nNone: {{op: apples_total / (pears_total - 300)}}.\n"})
    html = page(orchard)
    d = payload(html)["derivations"]["op: apples_total / (pears_total - 300)"]
    assert "tree" not in d and "can't be computed" in d["why"]
    assert '>error</span>' in html


def test_without_evidence_dapper_is_dropped_with_a_warning(orchard: Path, write, capsys) -> None:
    write({"src/paper/manifest.yaml": MANIFEST.replace("evidence: ../../shared/evidence.json\n", "")})
    html = page(orchard)
    out = capsys.readouterr().out
    assert "WARNING: 5 \\dapper{} citation(s) dropped: the manifest names no `evidence:` file" in out
    assert "dapper-chip" not in html and "data-state" not in html
    assert "Apples outnumber pears. One run of the tally; see the proposition." in html


# ── refusing a bad evidence file ─────────────────────────────────────────────

@pytest.mark.parametrize("content, message", [
    (None, "can't read the evidence file"),
    ("{not json", "is not JSON"),
    (json.dumps(make_evidence(evidence=2)), "is version 2; this document-sanity reads version 1"),
    (json.dumps({"dapper": "x"}), "is version None"),
])
def test_bad_evidence_file_is_refused(orchard: Path, content, message, capsys) -> None:
    ev = orchard / "shared/evidence.json"
    if content is None:
        ev.unlink()
    else:
        ev.write_text(content)
    with pytest.raises(EvidenceError, match=re.escape(message)):
        load_evidence(ev)
    assert main(["html", "--root", str(orchard), "-V", "paper"]) == 1
    assert message in capsys.readouterr().out
    assert not (orchard / "out/paper/html/index.html").exists()


# ── check ────────────────────────────────────────────────────────────────────

def refs_notes(root: Path) -> list[str]:
    result = check.build_document(root, "paper", pdf=False)
    step = result.step("refs")
    return step.notes if step.status == "error" else []


def test_check_passes_a_consistent_document(orchard: Path) -> None:
    result = check.build_document(orchard, "paper", pdf=False)
    assert result.step("refs").status == "ok", result.step("refs").notes
    assert result.step("html").status == "ok"


def test_check_reports_an_unreadable_evidence_file(orchard: Path) -> None:
    (orchard / "shared/evidence.json").unlink()
    notes = refs_notes(orchard)
    assert any(n.startswith("src/paper/manifest.yaml  evidence: can't read the evidence file") for n in notes)


def test_check_reports_a_wrong_version(orchard: Path) -> None:
    (orchard / "shared/evidence.json").write_text(json.dumps(make_evidence(evidence="2")))
    notes = refs_notes(orchard)
    assert any("is version '2'" in n for n in notes)


def test_check_reports_an_unknown_handle(orchard: Path, write) -> None:
    write({"src/paper/docs/harvest.md": DOC + "\nAnd \\dapper{orchard/yields#nothing}.\n"})
    notes = refs_notes(orchard)
    line = len(DOC.splitlines()) + 2
    assert notes == [f"src/paper/docs/harvest.md:{line}  \\dapper{{orchard/yields#nothing}}: not in the evidence file"]


def test_check_reports_a_value_that_differs(orchard: Path, write) -> None:
    write({"src/paper/manifest.yaml": MANIFEST.replace("pears_total: 300", "pears_total: 301")})
    notes = refs_notes(orchard)
    assert notes == [f"src/paper/manifest.yaml  variables.pears_total: 301 here, 300 in the evidence file ({A}#claim-pears)"]


def test_check_reports_dapper_without_evidence(project: Path, write) -> None:
    write({"src/paper/docs/intro.md": "# Intro\n\nA claim \\dapper{x/y#z}. `\\dapper{in-code}`\n"})
    notes = refs_notes(project)
    assert notes == ["src/paper/docs/intro.md:3  \\dapper{x/y#z}: the manifest names no `evidence:` file"]


def test_check_reports_a_bad_citation_mode(orchard: Path, write) -> None:
    write({"src/paper/manifest.yaml": MANIFEST + "dapper_citations: footnotes\n"})
    assert refs_notes(orchard) == ["src/paper/manifest.yaml  dapper_citations: 'footnotes' (expected drop or references)"]


# ── the shared-manifest layout (imports:) ───────────────────────────────────
# tests/fixtures/imports, copied: the manuscript imports variables, a table and
# a figure from ../../../shared, whose folder also holds the evidence file.

IMPORTS = REPO / "tests/fixtures/imports"
Q = "cohort/qc"


def imports_evidence(tree: Path, **scores) -> dict:
    score = {"cohort_size": 12453, **scores}
    claims = {f"{Q}#claim-{name}": {"kind": "claim", "id": f"dapper:Claim.{name}", "account": Q,
                                     "scores": [{"name": name, "value": value}]}
              for name, value in score.items()}
    objects = {Q: {"kind": "account", "id": "dapper:ScientificAccount.qc", "name": "QC",
                   "claims": list(claims)},
               **claims,
               f"{Q}#file-cohort": {"kind": "file", "id": "dapper:File.cohort", "name": "cohort.csv"},
               f"{Q}#file-design": {"kind": "file", "id": "dapper:File.design", "name": "study_design.svg"}}
    shared = tree / "shared"
    return {"evidence": 1, "dapper": "0.0.1", "objects": objects,
            "variables": {name: f"{Q}#claim-{name}" for name in score},
            "files_by_sha256": {sha((shared / "tables/cohort.csv").read_text()): f"{Q}#file-cohort",
                                sha((shared / "figures/study_design/study_design.svg").read_text()): f"{Q}#file-design"}}


@pytest.fixture
def shared_tree(tmp_path: Path) -> Path:
    """The imports fixture with `evidence: ../../../shared/evidence.json` (outside
    the document folder, relative to the manifest), `n_sites` imported too (a
    bare number) and a computed number over it."""
    import yaml

    tree = tmp_path / "t"
    shutil.copytree(IMPORTS, tree)
    manifest = tree / "paper/src/manuscript/manifest.yaml"
    raw = yaml.safe_load(manifest.read_text())
    raw["imports"][0]["variables"].append("n_sites")
    raw["evidence"] = "../../../shared/evidence.json"
    manifest.write_text(yaml.safe_dump(raw, sort_keys=False))
    intro = tree / "paper/src/manuscript/docs/intro.md"
    intro.write_text(intro.read_text() + "\nAcross {{n_sites}} sites, {{op: n_sites * 2}} visits.\n")
    (tree / "shared/evidence.json").write_text(json.dumps(imports_evidence(tree)))
    return tree


def imports_page(tree: Path) -> str:
    from document_sanity.preview import run as run_preview

    paper = tree / "paper"
    assert run_preview(paper, "manuscript") == 0      # figures show through their preview blocks
    assert build_html(paper, "manuscript")
    return (paper / "out/manuscript/html/index.html").read_text()


def test_imported_variables_get_their_state(shared_tree: Path) -> None:
    html = imports_page(shared_tree)
    state = {s["data-var"]: s.get("data-state") for s in spans(html)}
    assert state["cohort_size"] == "traced"        # imported, with a claim
    assert state["study_name"] == "asserted"       # imported, no provenance: where it comes from is not provenance
    assert state["n_sites"] == "asserted"
    assert state["effect_size"] == "described"     # imported, with provenance fields and no claim
    assert state["TALK_COUNT"] == "described"      # imported from the talks project, with a description
    assert state["LOCAL_N"] == "asserted"          # local, with none
    # the span still says where the value is declared, for the panel
    study = next(s for s in spans(html) if s["data-var"] == "study_name")
    assert json.loads(study["data-provenance"]) == {"origin": "../../../shared/manifest.yaml"}
    # a computed number over a hand-typed import: derived-open, its operand typed by hand
    assert state["op: n_sites * 2"] == "derived-open"
    leaf = payload(html)["derivations"]["op: n_sites * 2"]["tree"]["args"][0]
    assert leaf == {"k": "var", "name": "n_sites", "value": 7, "state": "asserted"}


def test_imported_table_and_figure_get_doors_by_sha256(shared_tree: Path) -> None:
    html = imports_page(shared_tree)
    assert f'<button type="button" class="trace-btn" data-file="{Q}#file-cohort" data-what="table">' in html
    assert f'<button type="button" class="trace-btn" data-file="{Q}#file-design" data-what="figure">' in html
    assert "1 figure and 1 table traced" in html


def test_relative_evidence_path_outside_the_document_resolves(shared_tree: Path) -> None:
    m = Manifest(shared_tree / "paper/src/manuscript/manifest.yaml")
    assert m.evidence == "../../../shared/evidence.json"
    assert m.evidence_path.resolve() == (shared_tree / "shared/evidence.json").resolve()


def test_check_reports_a_mismatch_for_an_imported_variable(shared_tree: Path) -> None:
    (shared_tree / "shared/evidence.json").write_text(json.dumps(imports_evidence(shared_tree, effect_size=0.5)))
    result = check.build_document(shared_tree / "paper", "manuscript", pdf=False)
    assert result.step("refs").status == "error"
    assert ("src/manuscript/manifest.yaml  variables.effect_size: 0.342 here, 0.5 in the evidence file "
            f"({Q}#claim-effect_size)") in result.step("refs").notes


@needs_node
def test_panels_say_where_an_imported_number_is_declared(shared_tree: Path, tmp_path: Path) -> None:
    imports_page(shared_tree)
    p = run_harness(shared_tree / "paper/out/manuscript/html/index.html", tmp_path, "", "")["panels"]
    line = '<p class="ev-note ev-declared">Declared in <code>../../../shared/manifest.yaml</code>.</p>'
    assert "○ Typed by hand" in p["var study_name"] and line in p["var study_name"]
    assert f"{Q}#claim-cohort_size" in p["var cohort_size"] and line in p["var cohort_size"]   # the claim panel
    assert "◎ With a provenance note" in p["var effect_size"]   # its provenance note says "imported from"
    assert "○ Typed by hand" in p["var LOCAL_N"] and "Declared in" not in p["var LOCAL_N"]
    assert "typed by hand" in p["var op: n_sites * 2"] and "◐ Computed from a number typed by hand" in p["var op: n_sites * 2"]


# ── the page script ──────────────────────────────────────────────────────────

def _page_script(html: str) -> str:
    start = html.rindex("\n  <script>\n") + len("\n  <script>\n")
    return html[start:html.rindex("  </script>\n</body>")]


@needs_node
def test_page_script_parses(orchard: Path, tmp_path: Path) -> None:
    script = tmp_path / "page.js"
    script.write_text(_page_script(page(orchard)))
    subprocess.run(["node", "--check", str(script)], check=True, capture_output=True)


# A DOM-free run of the review script: a stub document, the page's numbers,
# chips and doors as stub elements, and every panel opened through the click
# handler (and every link in a panel, and both Trace views).
HARNESS = r"""
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf8");
const unesc = (s) => s == null ? s : s.replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
const data = /<script type="application\/json" id="dapper-data">\n([\s\S]*?)\n  <\/script>/.exec(html)[1];
const script = html.slice(html.indexOf("// ---- Review layer"), html.lastIndexOf("  </script>\n</body>"));
function el(kind, dataset, text) {
  return { kind, dataset: Object.assign({}, dataset), textContent: text || "", classList: { add() {}, remove() {} },
           setAttribute() {}, addEventListener() {}, querySelectorAll: () => [], querySelector: () => null };
}
const attrs = (s) => Object.fromEntries([...s.matchAll(/([\w-]+)=(?:"([^"]*)"|'([^']*)')/g)].map((m) => [m[1], unesc(m[2] ?? m[3])]));
const vars = [...html.matchAll(/<span (class="var[^>]*)>([^<]*)<\/span>/g)].map((m) => {
  const a = attrs(m[1]);
  return el("var", { var: a["data-var"], fmt: a["data-fmt"], provenance: a["data-provenance"], state: a["data-state"], handle: a["data-handle"], source: a["data-source"] }, unesc(m[2]));
}).filter((v) => v.dataset.state);
const chips = [...html.matchAll(/<a class="dapper-chip" ([^>]*)>/g)].map((m) => { const a = attrs(m[1]); return el("chip", { handle: a["data-handle"], kind: a["data-kind"] }, a["data-kind"]); });
const doors = [...html.matchAll(/<button type="button" class="trace-btn" ([^>]*)>/g)].map((m) => { const a = attrs(m[1]); return el("door", { file: a["data-file"], what: a["data-what"] }); });
let clickHandler = null;
const prov = { innerHTML: "" };
const titleEl = { textContent: "Provenance" };
const panel = { querySelector: () => titleEl, setAttribute() {}, scrollTop: 0 };
const inRefs = { checked: false, addEventListener() {} };
global.document = {
  body: { dataset: {} },
  getElementById: (id) => ({ "dapper-data": { textContent: data }, "provenance-panel": panel, "prov-body": prov })[id] || null,
  querySelector: (s) => ({ ".layout": { classList: { add() {}, remove() {} } },
                           ".ev-side": { querySelectorAll: () => [], querySelector: (q) => (q === "#dapper-in-refs" ? inRefs : null) } })[s] || null,
  querySelectorAll: (s) => s.startsWith(".var[data-handle]") ? vars.filter((v) => v.dataset.handle).concat(chips.filter((c) => c.dataset.kind === "claim"))
                         : s === ".dapper-chip" ? chips : [],
  addEventListener: (type, fn) => { if (type === "click") clickHandler = fn; },
};
global.renderProvenance = (d, name) => { prov.innerHTML = '<div class="prov-graph">PROVENANCE ' + name + "</div>"; };
(0, eval)(script + "\nglobalThis.__pure = dapperReviewPure;");
const SEL = { var: ".var[data-state]", chip: ".dapper-chip", door: ".trace-btn", link: ".ev-link", seg: "[data-trace]" };
function click(target) {
  clickHandler({ target: { closest: (s) => (SEL[target.kind] === s ? target : null) }, preventDefault() {}, stopPropagation() {} });
  return prov.innerHTML;
}
const panels = {};
function visit(label, target) {
  panels[label] = click(target);
  if (panels[label].includes('data-trace="steps"')) {
    panels[label + " [steps]"] = click(el("seg", { trace: "steps" }));
    click(el("seg", { trace: "run" }));
  }
  for (const m of panels[label].matchAll(/<a class="ev-link[^"]*" data-handle="([^"]+)"(?: data-score="([^"]+)")?/g)) {
    const key = "link " + unesc(m[1]) + (m[2] ? " " + m[2] : "");
    if (!(key in panels)) { panels[key] = click(el("link", { handle: unesc(m[1]), score: m[2] && unesc(m[2]) })); }
  }
}
vars.forEach((v) => visit("var " + v.dataset.var, v));
chips.forEach((c) => visit("chip " + c.dataset.handle, c));
doors.forEach((d) => visit("door " + d.dataset.file, d));
Object.keys(JSON.parse(data).objects).forEach((h) => { if (!(("link " + h) in panels)) visit("link " + h, el("link", { handle: h })); });
const P = globalThis.__pure;
const pipe = JSON.parse(data).objects[process.argv[3]];
const g = pipe ? P.stepGraph(pipe.graph) : { nodes: [], edges: [], layer: {} };
console.log(JSON.stringify({ panels, title: titleEl.textContent, graph: { nodes: g.nodes.map((n) => n.id), edges: g.edges, layer: g.layer },
  reach: [...P.reach(g.edges, process.argv[4], false)].sort(), formula: P.formula({ k: "op", op: "pct", args: [{ k: "var", value: 1200 }, { k: "op", op: "+", args: [{ k: "var", value: 1200 }, { k: "const", value: 300 }] }] }, true),
  refs: ["2031", ""].map((y) => P.refBody({ title: "T", kind: "claim", id: "dapper:Claim.t" }, "Rowan Field", y)) }));
"""


def run_harness(html_path: Path, tmp_path: Path, pipeline: str, output_node: str) -> dict:
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS)
    done = subprocess.run(["node", str(harness), str(html_path), pipeline, output_node],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_page_script_draws_every_panel(orchard: Path, tmp_path: Path) -> None:
    page(orchard)
    out = run_harness(orchard / "out/paper/html/index.html", tmp_path, f"{A}#pipe", "out:plot")
    p = out["panels"]
    assert out["title"] == "Evidence"
    # traced number: claim, cell, run, record
    apples = p["var apples_total"]
    assert "Claim" in apples and "● Traced: read from a recorded file" in apples
    assert "counts.tsv, row 2, column 2" in apples and "port counts" in apples
    assert "byte-identical" in apples and "pointer only" in apples and "in the repo" in apples
    assert "Steps are read from the workflow file" in p["var apples_total [steps]"]
    assert "<svg" in p["var apples_total [steps]"]
    # computed numbers
    pct = p["var op: 100 * apples_total / (apples_total + pears_total)"]
    assert "percentage" in pct and "100 × 1,200 ÷ (1,200 + 300)" in pct and "PERCENTAGE(apples_total" in pct
    assert "Computed from traced numbers" in pct
    assert "with a provenance note" in p["var op: crates / 4"]
    assert "Its operands are not shown" in p["var op: apples_total ** 2"]
    assert "constant" in p["var op: 2 * apples_total"]
    # described, asserted
    assert "With a provenance note" in p["var crates"] and "PROVENANCE crates" in p["var crates"]
    assert "Typed by hand" in p["var baskets"]
    # chips: claim without scores, run, pipeline, other kind, account
    assert "Rests on recorded files; no number of its own" in p[f"chip {A}#claim-note"]
    assert "Run harvest/2026-01-01-a" in p[f"chip {A}#run"] and "2 runs, byte-identical outputs" in p[f"chip {A}#run"]
    assert "2 steps: tally, draw" in p[f"chip {A}#pipe"] and "the authors" in p[f"chip {A}#pipe"]
    assert "proposition" in p[f"chip {A}#prop-note"] and "dapper:Proposition.note" in p[f"chip {A}#prop-note"]
    acct = p[f"chip {A}"]
    assert "Scientific account" in acct and acct.count("cited on this page") == 3 and "not cited" in acct
    # doors
    assert "Table" in p[f"door {A}#file-counts"] and "3 claims rest on this file" in p[f"door {A}#file-counts"]
    assert "Figure" in p[f"door {A}#file-plot"] and "1 claim rests" in p[f"door {A}#file-plot"]
    # following links reaches the input file and the uncited claim
    inp = p[f"link {A}#file-input"]
    assert "Input file" in inp and "Input: no recorded run produced it" in inp
    assert "It is the input of a run whose outputs carry 3 claims." in inp and "No recorded run produced this file." in inp
    assert "this file · port observations" in inp and "local:data/observations.tsv" in inp
    assert "No recorded run wrote or read it" in p[f"link {A}#file-workflow"]
    assert "A claim this page does not cite." in p[f"link {A}#claim-spare"]
    # the steps graph: File inputs only, the non-File input's edges gone, layers computed
    g = out["graph"]
    assert "in:season" not in g["nodes"] and not any("in:season" in e for e in g["edges"])
    assert g["layer"] == {"in:observations": 0, "step:tally": 1, "out:counts": 2, "step:draw": 2, "out:plot": 3}
    assert out["reach"] == ["in:observations", "out:plot", "step:draw", "step:tally"]
    assert out["formula"] == "100 × 1,200 ÷ (1,200 + 300)"
    # the page's own reference entry: the year only when the build has one
    assert [r.split("<code>dapper:Claim.t</code>")[1] for r in out["refs"]] == [" (2031).", "."]



# ── pre-release review: hostile, wrong-typed and non-finite evidence ────────

def _evil(field: str) -> str:
    return f'<img src=x onerror=alert("{field}")><script>alert("{field}")</script>'


def hostile_objects(objects: dict) -> dict:
    """Every display field of every object made hostile, each with its own
    marker. Handles that link objects stay, so every panel still opens; a
    graph keeps its node ids and edges so the steps still draw."""
    handles = set(objects)

    def bad(v, key):
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return _evil(key)
        if isinstance(v, str):
            return v if v in handles else v + _evil(key)
        if isinstance(v, list):
            return [bad(x, key) for x in v]
        if isinstance(v, dict):
            if key == "parameters":
                return {k + _evil("param-key"): bad(x, "param-value") for k, x in v.items()}
            if key == "graph":
                return {"nodes": [{k: (x if k in ("id", "kind") else bad(x, "node-" + k)) for k, x in n.items()}
                                  for n in v.get("nodes", [])], "edges": v.get("edges", [])}
            return {k: (x if k == "kind" else bad(x, k)) for k, x in v.items()}
        return v

    out = {h: bad(o, "object") for h, o in objects.items()}
    out[f"{A}#file-counts"]["description"] = "Counts" + _evil("description")
    out["evil/" + _evil("handle")] = {"kind": "claim" + _evil("kind"), "id": "x" + _evil("id"),
                                       "derived_from": [f"{A}#file-counts"]}
    return out


@needs_node
def test_hostile_evidence_text_is_never_markup(orchard: Path, tmp_path: Path) -> None:
    html = page(orchard)
    data = payload(html)
    data["objects"] = hostile_objects(data["objects"])
    m = re.search(r'(<script type="application/json" id="dapper-data">\n)(.*?)(\n  </script>)', html, re.S)
    bad_page = tmp_path / "hostile.html"
    bad_page.write_text(html[:m.start(2)] + script_json(data) + html[m.end(2):])
    panels = run_harness(bad_page, tmp_path, f"{A}#pipe", "out:plot")["panels"]
    assert len(panels) > 30
    for label, body in panels.items():
        assert "<img" not in body and "<script" not in body, label
    shown = "\n".join(panels.values())
    # not vacuous: each of these reached a panel, escaped
    for field in ("name", "statement", "proposition", "unit", "value", "interpretation", "label", "selector",
                  "locations", "command", "workflow", "param-key", "param-value", "containers", "description",
                  "handle", "kind", "node-label", "node-type", "node-run", "port", "text"):
        assert f'&lt;img src=x onerror=alert(&quot;{field}&quot;)&gt;' in shown, field
    # a size that is not a number is not shown at all
    assert "alert(&quot;size&quot;)" not in shown


def test_page_script_helpers_on_non_numbers() -> None:
    js = (REPO / "src/document_sanity/review.js").read_text()
    script = "globalThis.document = { getElementById: () => null };\n" + js + ("\nconst P = dapperReviewPure;\nconsole.log(JSON.stringify("
                   "[P.fmtBytes('<img>'), P.fmtBytes(NaN), P.fmtBytes(2048), P.num(1234.5), P.num('<b>')]));")
    if shutil.which("node") is None:
        pytest.skip("no node")
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    # helpers return text; every caller escapes it
    assert json.loads(done.stdout) == ["", "", "2.0 kB", "1,234.5", "<b>"]


def evidence_with(change) -> str:
    data = make_evidence()
    change(data)
    return json.dumps(data)      # Python writes NaN as is


def _set(path, value):
    def change(data):
        node = data
        for k in path[:-1]:
            node = node[k]
        node[path[-1]] = value
    return change


@pytest.mark.parametrize("change, message", [
    (_set(["objects", f"{A}#file-counts", "generated_by"], f"{A}#run"),
     f'objects["{A}#file-counts"].generated_by is text, expected an object'),
    (_set(["objects", f"{A}#claim-apples", "scores"], {"name": "apples_total"}),
     f'objects["{A}#claim-apples"].scores is an object, expected a list of objects'),
    (_set(["objects", f"{A}#run", "id"], None),
     f'objects["{A}#run"].id is null, expected text'),
    (_set(["variables", "apples_total"], [f"{A}#claim-apples"]),
     'variables["apples_total"] is a list, expected a handle (text)'),
    (_set(["objects", f"{A}#claim-note", "account"], [A]),
     f'objects["{A}#claim-note"].account is a list, expected text'),
    (lambda d: d["objects"][f"{A}#claim-apples"]["scores"][0].update(value=float("nan")),
     f'objects["{A}#claim-apples"]["scores"][0]["value"] is nan, which is not a number JSON allows'),
    (lambda d: d["objects"][f"{A}#file-counts"].update(size=float("inf")),
     f'objects["{A}#file-counts"]["size"] is inf, which is not a number JSON allows'),
])
def test_a_malformed_evidence_file_is_an_error_not_a_traceback(orchard: Path, change, message, capsys) -> None:
    (orchard / "shared/evidence.json").write_text(evidence_with(change))
    with pytest.raises(EvidenceError, match=re.escape(message)):
        load_evidence(orchard / "shared/evidence.json")
    for args in (["html"], ["html", "--publication"]):
        assert main([*args, "--root", str(orchard), "-V", "paper"]) == 1
        out = capsys.readouterr()
        assert message in out.out + out.err and "Traceback" not in out.out + out.err
    assert main(["check", "--root", str(orchard), "--no-pdf", "paper"]) == 1
    out = capsys.readouterr()
    assert message in out.out + out.err and "Traceback" not in out.out + out.err


@pytest.mark.parametrize("change", [
    # a variable naming a file that has a field called scores: not a claim's scores
    lambda d: (d["variables"].update(apples_total=f"{A}#file-counts"), d["objects"][f"{A}#file-counts"].update(scores=7)),
    # a claim whose account is a file that has a field called claims
    lambda d: (d["objects"][f"{A}#claim-note"].update(account=f"{A}#file-counts"), d["objects"][f"{A}#file-counts"].update(claims=7)),
])
def test_fields_of_another_kind_are_not_read(orchard: Path, change, capsys) -> None:
    (orchard / "shared/evidence.json").write_text(evidence_with(change))
    for args in (["html"], ["html", "--publication"]):
        assert main([*args, "--root", str(orchard), "-V", "paper"]) == 0
    main(["check", "--root", str(orchard), "--no-pdf", "paper"])
    assert "Traceback" not in capsys.readouterr().out


def test_extra_fields_and_other_kinds_stay_allowed(orchard: Path) -> None:
    data = make_evidence()
    data["objects"][f"{A}#run"]["anything"] = {"nested": [1, None]}
    data["objects"]["x/y#z"] = {"kind": "value-locator", "id": "dapper:X.1", "account": 3}
    (orchard / "shared/evidence.json").write_text(json.dumps(data))
    assert load_evidence(orchard / "shared/evidence.json").objects["x/y#z"]["account"] == 3


def _strict(text: str):
    def no(c):
        raise ValueError(c)
    return json.loads(text, parse_constant=no)


def test_a_non_finite_variable_drops_its_tree(orchard: Path, write) -> None:
    write({"src/paper/manifest.yaml": MANIFEST.replace("  baskets: 7\n", "  baskets: 7\n  huge: .inf\n  odd: .nan\n"),
           "src/paper/docs/harvest.md": DOC + "\nBig: {{op: huge * 2}}, {{op: odd + 1}}, {{op: apples_total * 1e308 * 10}}.\n"})
    html = page(orchard)
    m = re.search(r'<script type="application/json" id="dapper-data">\n(.*?)\n  </script>', html, re.S)
    derivations = _strict(m.group(1))["derivations"]      # what the browser's JSON.parse accepts
    for key in ("op: huge * 2", "op: odd + 1", "op: apples_total * 1e308 * 10"):
        assert "tree" not in derivations[key] and derivations[key]["why"] == "it is not a finite number", key


def test_a_dropped_token_keeps_the_block_above_in_latex_and_word(orchard: Path, write) -> None:
    from document_sanity.build import ManuscriptBuilder
    from document_sanity.docx_builder import WordBuilder

    write({"src/paper/docs/harvest.md": DOC + "\n## Results\n\\dapper{orchard/yields#run} Apples rose.\n\n"
           "- picked\n\\dapper{orchard/yields#run} Pears fell.\n"})
    assert ManuscriptBuilder(root_dir=orchard, version="paper").build()
    tex = (orchard / "out/paper/latex/sections/harvest.tex").read_text()
    assert re.search(r"\\subsection\*?\{Results\}\n", tex) and "Results Apples" not in tex
    assert "Apples rose." in tex and "picked Pears" not in tex
    (orchard / "templates").mkdir()
    shutil.copy(REPO / "src/document_sanity/template/templates/article.docx", orchard / "templates/article.docx")
    assert WordBuilder(root_dir=orchard, version="paper").build()
    xml = zipfile.ZipFile(orchard / "out/paper/word/main.docx").read("word/document.xml").decode()
    paras = ["".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)) for p in re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)]
    assert "Results" in paras and "Apples rose." in paras


@pytest.mark.parametrize("publication", [False, True])
def test_a_heading_citation_is_not_in_its_id_or_the_contents(orchard: Path, write, publication) -> None:
    write({"src/paper/manifest.yaml": MANIFEST + "dapper_citations: references\n",
           "src/paper/docs/harvest.md": DOC + "\n## Yields \\dapper{orchard/yields#run}\n\nText.\n"})
    html = page(orchard, publication=publication)
    assert '<h2 id="yields">' in html and "dapperorchard" not in html
    nav = html[html.index('<nav class="toc">'):html.index('</nav>')]
    assert '<a href="#yields">Yields</a>' in nav
    if publication:
        assert '<h2 id="yields">Yields [<a class="cite" href="#ref-dapper-' in html
    else:
        assert '<h2 id="yields">Yields<span class="dapper-ref-wrap"> <a class="dapper-chip"' in html


def test_a_heading_bibtex_citation_stays_in_the_contents(orchard: Path, write) -> None:
    write({"src/paper/references.bib": "@article{pome2020, title={Pomes}, author={Grove, A.}, year={2020}, journal={J}}\n",
           "src/paper/docs/harvest.md": DOC + "\n## Pomes \\cite{pome2020}\n\nText.\n"})
    nav = page(orchard)
    nav = nav[nav.index('<nav class="toc">'):nav.index('</nav>')]
    assert ">Pomes [1]</a>" in nav


def test_a_percentage_in_its_own_order_keeps_its_tree(orchard: Path, write) -> None:
    write({"src/paper/manifest.yaml": MANIFEST.replace("  baskets: 7\n", "  baskets: 7\n  one: 1\n  three: 3\n"),
           "src/paper/docs/harvest.md": DOC + "\nA third: {{op: 100 * (one / three)}}.\n"})
    html = page(orchard)
    d = payload(html)["derivations"]["op: 100 * (one / three)"]
    assert d["tree"]["op"] == "pct" and "why" not in d
    printed = next(s["text"] for s in spans(html) if s["data-var"] == "op: 100 * (one / three)")
    assert str(d["tree"]["value"]) == printed      # the exact value is the printed one


@needs_node
def test_an_external_data_number_has_its_own_state(orchard: Path, write, tmp_path: Path) -> None:
    write({"src/paper/manifest.yaml": MANIFEST + "external_data:\n  - source: data/plums.csv\n"
                                                 "    name_columns: [name]\n    value_column: value\n",
           "src/paper/data/plums.csv": "name,value\nplums_total,90\n",
           "src/paper/docs/harvest.md": DOC + "\nPlums: {{plums_total}}, doubled {{op: plums_total * 2}}.\n"})
    html = page(orchard)
    plum = next(s for s in spans(html) if s["data-var"] == "plums_total")
    assert plum["data-state"] == "described" and plum["data-source"] == "external_data"
    leaf = payload(html)["derivations"]["op: plums_total * 2"]["tree"]["args"][0]
    assert leaf["source"] == "external_data" and leaf["state"] == "described"
    panels = run_harness(orchard / "out/paper/html/index.html", tmp_path, f"{A}#pipe", "out:plot")["panels"]
    assert "Read from a data file listed under external_data; no claim is recorded for it." in panels["var plums_total"]
    assert "Typed by hand" not in panels["var plums_total"]
    assert "from a data file" in panels["var op: plums_total * 2"]


@pytest.mark.parametrize("publication", [False, True])
def test_hostile_evidence_text_is_escaped_by_the_builder(orchard: Path, write, publication) -> None:
    data = make_evidence()
    data["objects"] = hostile_objects(data["objects"])
    write({"shared/evidence.json": json.dumps(data),
           "src/paper/manifest.yaml": MANIFEST + "dapper_citations: references\n"})
    html = page(orchard, publication=publication)
    assert "<img src=x" not in html and "<script>alert" not in html
    if publication:
        assert "alert(&quot;proposition&quot;)" in html      # the reference list shows it, escaped
