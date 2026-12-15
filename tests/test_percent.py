"""A % in the text is a percent sign. LaTeX reads a bare one as the start of a
comment and drops the rest of the line from the PDF without an error."""

import shutil
import subprocess

import pytest

from document_sanity.build import ManuscriptBuilder
from document_sanity.md2latex import md_to_latex
from document_sanity.variable_processor import VariableProcessor


def latex(md: str, escape_text: bool = False) -> str:
    return md_to_latex(md, escape_text=escape_text)[1]


def fill(text: str, **values) -> str:
    p = VariableProcessor()
    p.variables.update(values)
    return p.replace_variables(text)


@pytest.mark.parametrize("escape_text", [True, False])
@pytest.mark.parametrize("md, tex", [
    ("About 40% of them.", r"About 40\% of them."),
    ("A **5% rise** and *2%*.", r"A \textbf{5\% rise} and \textit{2\%}."),
    ("# A 5% rise", r"\section{A 5\% rise}"),
    ("- 5% more", r"  \item 5\% more"),
    ("1. 5% more", r"  \item 5\% more"),
    ("> 5% more", r"5\% more"),
    ("Run `a % b` now.", r"Run \texttt{a \% b} now."),
    ("A share of $40%$ here.", r"A share of $40\%$ here."),
    ("See [it](https://x.org/a%20b) now.", r"\href{https://x.org/a\%20b}{it} now."),
])
def test_a_percent_sign_in_the_text_is_escaped(md, tex, escape_text):
    assert tex in latex(md, escape_text)


def test_a_percent_sign_in_a_table_is_escaped_once():
    table = "| Group | Rate (%) | Rate (\\%) |\n|---|---|---|\n| a | 5% | 6\\% |"
    out = latex(table)
    assert r"\textbf{Rate (\%)} & \textbf{Rate (\%)} \\" in out
    assert r"a & 5\% & 6\% \\" in out


def test_an_escaped_percent_sign_stays_as_it_is():
    assert r"About 40\% of them." in latex(r"About 40\% of them.")
    # After a line break (\\) the % is bare.
    assert latex(r"one \\% two") == r"one \\\% two"


def test_a_format_in_a_token_is_not_touched():
    assert "{{X:.1%}} and {{op:a / b:.0%}}" in latex("{{X:.1%}} and {{op:a / b:.0%}}")


def test_comments_stay_comments():
    assert latex("% a note to myself") == "% a note to myself"
    assert latex("<!-- 5% of what? -->") == "% 5% of what?"
    assert latex("```latex\nx % why\n```") == "x % why"
    assert latex("## A 5% rise <!-- \\label{sec:rise} -->") == "\\subsection{A 5\\% rise}\n\\label{sec:rise}"
    assert latex("## Rise <!-- check this -->") == "\\subsection{Rise}"


def test_a_wrapped_line_that_starts_with_a_percent_sign_is_text():
    assert latex("About 40\n% of them.") == r"About 40 \% of them."
    assert r"\% of them" in latex("- About 40\n  % of them.")


def test_values_are_escaped_for_the_pdf():
    assert fill("({{X:.1%}} of all)", X=0.573) == r"(57.3\% of all)"
    assert fill("({{op: X / 2 :.1%}} of all)", X=0.5) == r"(25.0\% of all)"
    assert fill("{{A}} and {{B}}", A="5%", B=r"6\%") == r"5\% and 6\%"
    assert fill(r"{{X:.1f}}\% of all", X=57.3) == r"57.3\% of all"


def test_values_keep_a_plain_percent_sign_in_word_and_in_listings():
    p = VariableProcessor(target="word")
    p.variables["X"] = 0.5
    assert p.replace_variables("{{X:.0%}} of all") == "50% of all"
    listing = "\\begin{lstlisting}\n{{X:.0%}}\n\\end{lstlisting}\n{{X:.0%}}"
    assert fill(listing, X=0.5) == "\\begin{lstlisting}\n50%\n\\end{lstlisting}\n50\\%"


MANIFEST = """metadata:
  title: "A 5% rise"
  notice: "About 6% done."
  abstract: |
    % a note in the raw LaTeX
    We saw 7% more\\textbf{!}%
    in {{X:.1%}} of all plants.
sections:
  - docs/results.md
variables:
  X: 0.573
"""
RESULTS = """# Results

More pairs (57.3% versus {{X:.1%}} of all pairs): the end is here.

| Group | Share | Last |
|---|---|---|
| a | {{X:.1%}} | lastcell |
"""


@pytest.fixture
def paper(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='t'\nversion='0'\n")
    docs = tmp_path / "src/v1/docs"
    docs.mkdir(parents=True)
    (docs.parent / "manifest.yaml").write_text(MANIFEST)
    (docs / "results.md").write_text(RESULTS)
    return tmp_path


def test_the_title_notice_and_abstract(paper):
    builder = ManuscriptBuilder(root_dir=paper, version="v1")
    assert builder.build()
    tex = (builder.out_latex_dir / "main.tex").read_text()
    assert r"\title{A 5\% rise}" in tex
    assert r"About 6\% done." in tex
    assert "% a note in the raw LaTeX\nWe saw 7\\% more\\textbf{!}%\nin 57.3\\% of all plants." in tex


@pytest.mark.skipif(
    not all(map(shutil.which, ("pdflatex", "bibtex", "pdftotext"))), reason="no TeX (pdflatex, bibtex, pdftotext)")
def test_no_text_is_missing_from_the_pdf(paper):
    builder = ManuscriptBuilder(root_dir=paper, version="v1", compile_pdf=True)
    assert builder.build()
    pdf = next(builder.out_dir.rglob("main.pdf"))
    text = " ".join(subprocess.run(["pdftotext", str(pdf), "-"], capture_output=True, text=True).stdout.split())
    for part in ("A 5% rise", "About 6% done.", "We saw 7% more!in 57.3% of all plants.",
                 "More pairs (57.3% versus 57.3% of all pairs): the end is here.", "lastcell"):
        assert part in text, part
