"""`imports:` in a document's manifest: what the builders do with them.

The contract itself (what resolves, what is refused) is in
test_imports_contract.py; this covers document-sanity's side of it.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
import yaml

from document_sanity.build import ManuscriptBuilder
from document_sanity.cli import main
from document_sanity.html_builder import build_html
from document_sanity.imports import ImportsError
from document_sanity.manifest import Manifest, resolve_figure
from document_sanity.preview import run as run_preview

FIXTURE = Path(__file__).parent / "fixtures" / "imports"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    shutil.copytree(FIXTURE, tmp_path / "t")
    return tmp_path / "t"


@pytest.fixture
def paper(tree: Path) -> Path:
    return tree / "paper"


def manifest_of(paper: Path) -> Manifest:
    return Manifest(paper / "src" / "manuscript" / "manifest.yaml")


def edit(path: Path, change) -> None:
    raw = yaml.safe_load(path.read_text())
    change(raw)
    path.write_text(yaml.safe_dump(raw, sort_keys=False))


def test_imported_entries_sit_next_to_the_local_ones(paper: Path):
    m = manifest_of(paper)
    assert m.get_variable_values() == {
        "LOCAL_N": 42, "cohort_size": 12453, "effect_size": 0.342,
        "study_name": "DECODE", "TALK_COUNT": 3,
    }
    assert m.variables["cohort_size"].origin == "../../../shared/manifest.yaml"
    assert m.variables["LOCAL_N"].origin is None
    assert m.get_variable_formats() == {"cohort_size": ",", "effect_size": ".2f"}
    # Flat provenance (presentation-sanity's shape) reads like the nested one.
    assert m.variables["cohort_size"].provenance.command == "python scripts/qc.py"
    assert m.variables["TALK_COUNT"].provenance.description == "Talks given this year"
    assert set(m.figures) == {"local_fig", "study_design", "pipeline"}
    assert set(m.tables) == {"cohort", "sites"} and m.tables["sites"].format == "tsv"
    assert [p.name for p in m.import_sources] == ["manifest.yaml", "manifest.yaml"]


def test_an_imported_figure_resolves_per_target(paper: Path, tree: Path):
    m = manifest_of(paper)
    figures_dir = paper / "src" / "manuscript" / "figures"
    design = m.figures["study_design"]
    assert design.width == "0.8\\textwidth"
    assert resolve_figure(design, "pdf", figures_dir).name == "study_design.png"
    assert resolve_figure(design, "html", figures_dir).name == "study_design.svg"
    assert resolve_figure(design, "word", figures_dir).name == "study_design.png"
    # Drawn in the presentation project, exported to its public/figures/.
    pipeline = resolve_figure(m.figures["pipeline"], "pdf", figures_dir)
    assert pipeline == (tree / "talks/public/figures/pipeline.png").resolve()
    assert {p.name for p in m.imported_figure_files()} == {
        "study_design.png", "study_design.svg", "pipeline.png"}


def test_a_local_variable_takes_either_shape_and_a_default_format(write):
    root = write({"src/paper/manifest.yaml": """\
variables:
  flat:
    value: 1234567
    format: ","
    description: "flat"
    source: data.csv
  nested:
    value: 0.5
    provenance: {description: "nested"}
  bare: 7
  legacy: {a: 1}
"""})
    m = Manifest(root / "src/paper/manifest.yaml")
    assert m.variables["flat"].provenance.source == "data.csv"
    assert m.variables["flat"].format == ","
    assert m.variables["nested"].provenance.description == "nested"
    assert m.variables["bare"].value == 7 and m.variables["bare"].provenance is None
    assert m.variables["legacy"].value == {"a": 1}   # a mapping without `value` is the value


def test_latex_build_uses_imported_values_figures_and_tables(paper: Path):
    assert ManuscriptBuilder(root_dir=paper, version="manuscript").build()
    latex = paper / "out" / "manuscript" / "latex"
    tex = (latex / "sections" / "intro.tex").read_text()
    assert "DECODE enrolled 12,453 participants (12453 unformatted)" in tex
    assert "effect of 0.34 across 3 talks and 42 local things" in tex
    assert "\\includegraphics[width=0.8\\textwidth]{figures/study_design.png}" in tex
    assert "\\includegraphics[width=\\textwidth]{figures/pipeline.png}" in tex
    assert "Cases & 6021 & 54.2" in tex and "B & DE" in tex
    assert {p.name for p in (latex / "figures").iterdir()} >= {
        "study_design.png", "pipeline.png", "local_fig.png"}
    assert {p.name for p in (latex / "tables").iterdir()} == {"cohort.csv", "sites.tsv"}


def test_html_shows_imported_values_and_where_they_come_from(paper: Path):
    # Like `make html`: the viewer shows figures through their preview blocks.
    assert run_preview(paper, "manuscript") == 0
    assert build_html(paper, "manuscript")
    html_dir = paper / "out" / "manuscript" / "html"
    page = (html_dir / "index.html").read_text()
    spans = dict(re.findall(r'<span class="var[^"]*" data-var="(\w+)"[^>]*>([^<]*)</span>', page))
    # `{{cohort_size}}` takes the variable's `format: ","`; `{{cohort_size:d}}` its own.
    assert ">12,453</span>" in page and ">12453</span>" in page
    assert spans["effect_size"] == "0.34" and spans["study_name"] == "DECODE"
    assert "&quot;origin&quot;: &quot;../../../shared/manifest.yaml&quot;" in page
    assert 'src="figures/study_design.svg"' in page and 'src="figures/pipeline.png"' in page
    assert "6021" in page and "Controls" in page
    assert (html_dir / "figures" / "study_design.svg").is_file()
    assert (html_dir / "figures" / "pipeline.png").is_file()


def test_preview_blocks_point_at_the_imported_file_relatively(paper: Path):
    assert run_preview(paper, "manuscript") == 0
    doc = (paper / "src/manuscript/docs/intro.md").read_text()
    assert "](../../../../shared/figures/study_design/study_design.png)" in doc
    assert "](../../../../talks/public/figures/pipeline.png)" in doc
    assert str(paper) not in doc


def test_changing_the_shared_value_changes_the_document(paper: Path, tree: Path):
    edit(tree / "shared/manifest.yaml", lambda raw: raw["variables"]["cohort_size"].update(value=99001))
    assert ManuscriptBuilder(root_dir=paper, version="manuscript").build()
    tex = (paper / "out/manuscript/latex/sections/intro.tex").read_text()
    assert "enrolled 99,001 participants" in tex


def test_an_imported_file_may_not_replace_a_local_one(paper: Path):
    clash = paper / "src/manuscript/figures/other/study_design.png"
    clash.parent.mkdir(parents=True)
    clash.write_bytes(b"x")
    with pytest.raises(ImportsError, match="study_design.png, and so does"):
        manifest_of(paper)


@pytest.mark.parametrize("command", ["build", "html", "word", "preview", "check", "site"])
def test_a_broken_import_fails_every_command(paper: Path, command: str, capsys):
    edit(paper / "src/manuscript/manifest.yaml",
         lambda raw: raw["imports"][0].update(variables=["nope"]))
    args = [command, "--root", str(paper)]
    assert main(args) != 0
    out = capsys.readouterr()
    assert "no variable `nope` there" in out.out + out.err
    assert not (paper / "out/manuscript/html/index.html").exists()


def test_a_notice_on_the_importer_allows_a_notice_on_the_source(paper: Path, tree: Path):
    target = tree / "shared/manifest.yaml"
    edit(target, lambda raw: raw.update(metadata={"notice": "CUI"}))
    with pytest.raises(ImportsError, match="carries a notice"):
        manifest_of(paper)
    edit(paper / "src/manuscript/manifest.yaml", lambda raw: raw["metadata"].update(notice="CUI"))
    assert manifest_of(paper).variables["cohort_size"].value == 12453


def test_save_keeps_imports_a_pointer(paper: Path, tmp_path: Path):
    m = manifest_of(paper)
    out = tmp_path / "saved.yaml"
    m.save(out)
    saved = yaml.safe_load(out.read_text())
    assert saved["variables"] == {"LOCAL_N": 42}
    assert saved["imports"][0]["from"] == "../../../shared"
    assert set(saved["figures"]) == {"local_fig"} and "tables" not in saved
