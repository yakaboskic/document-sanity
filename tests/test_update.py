"""`document-sanity update`: the pin, the lock, the agent skill."""

from __future__ import annotations

from pathlib import Path

import pytest

from document_sanity import __version__
from document_sanity import init_project as ip
from document_sanity import update as up
from document_sanity.cli import main

GIT = '"document-sanity @ git+https://github.com/yakaboskic/document-sanity.git@{}"'


def pyproject(dep: str) -> str:
    return f'[project]\nname = "paper"\nversion = "0.1.0"\ndependencies = [\n    {dep},\n]\n'


@pytest.fixture
def paper(write) -> Path:
    root = write({
        "pyproject.toml": pyproject(GIT.format("v0.1.0")),
        "src/paper/manifest.yaml": "metadata:\n  title: P\n",
        ".claude/skills/document-sanity/SKILL.md": "old skill\n",
        ".agents/skills/document-sanity/SKILL.md": "old skill\n",
    })
    (root / ".git").mkdir()
    return root


def test_the_pin_moves_to_the_running_release():
    text, what, changed = up.move_pin(pyproject(GIT.format("v0.1.0")), "0.3.0")
    assert changed and what == "v0.1.0 → v0.3.0" and "@v0.3.0" in text and "@v0.1.0" not in text
    text, what, changed = up.move_pin(pyproject('"document-sanity==0.1.0"'), "0.3.0")
    assert changed and what == "0.1.0 → 0.3.0" and '"document-sanity==0.3.0"' in text
    same = pyproject(GIT.format("v0.3.0"))
    assert up.move_pin(same, "0.3.0") == (same, "already pinned to v0.3.0", False)
    branch = pyproject(GIT.format("main"))
    assert up.move_pin(branch, "0.3.0")[1:] == ("pinned to `main`, not a release tag: left as it is", False)
    assert "no pinned" in up.move_pin(pyproject('"numpy"'), "0.3.0")[1]


def test_the_pin_never_moves_down():
    with pytest.raises(up.UpdateError, match="newer than the 0.3.0 that is running"):
        up.move_pin(pyproject(GIT.format("v0.9.0")), "0.3.0")


def test_update_moves_the_pin_and_refreshes_the_skill(paper: Path, capsys, monkeypatch):
    monkeypatch.setattr(up, "is_release", lambda version=__version__: True)
    assert main(["update", "--root", str(paper / "src" / "paper"), "--no-lock"]) == 0
    out = capsys.readouterr().out
    assert f"@v{__version__}" in (paper / "pyproject.toml").read_text()
    assert f"v0.1.0 → v{__version__}" in out and "uv sync" in out
    for base in ip.SKILL_DIRS:
        skill = (paper / base / "document-sanity" / "SKILL.md").read_text()
        assert skill != "old skill\n" and f'version: "{__version__}"' in skill
    assert "not run (--no-lock)" in out
    # A second run has nothing to do.
    assert main(["update", "--root", str(paper), "--no-lock"]) == 0
    out = capsys.readouterr().out
    assert "already pinned" in out and "(0 file(s) refreshed)" in out and "next:" not in out


def test_dry_run_writes_nothing(paper: Path, capsys, monkeypatch):
    monkeypatch.setattr(up, "is_release", lambda version=__version__: True)
    before = (paper / "pyproject.toml").read_text()
    assert main(["update", "--root", str(paper), "--dry-run"]) == 0
    assert "dry run" in capsys.readouterr().out
    assert (paper / "pyproject.toml").read_text() == before
    assert (paper / ".claude/skills/document-sanity/SKILL.md").read_text() == "old skill\n"


def test_the_skill_is_refreshed_where_it_lives_in_a_joint_repository(write, monkeypatch):
    monkeypatch.setattr(up, "is_release", lambda version=__version__: True)
    repo = write({
        "docs/pyproject.toml": pyproject(GIT.format("v0.1.0")),
        "docs/src/paper/manifest.yaml": "metadata: {}\n",
        ".claude/skills/document-sanity/SKILL.md": "old skill\n",
    })
    (repo / ".git").mkdir()
    report = up.update_project(repo / "docs", lock=False)
    assert report.skill_dirs == ["../.claude/skills/document-sanity/"]
    assert (repo / ".claude/skills/document-sanity/SKILL.md").read_text() != "old skill\n"
    assert not (repo / "docs/.claude").exists()          # not installed a second time
    assert not (repo / ".agents").exists()               # only where it already was


def test_a_project_without_the_skill_stays_without_it(write, monkeypatch):
    monkeypatch.setattr(up, "is_release", lambda version=__version__: True)
    root = write({"pyproject.toml": pyproject(GIT.format("v0.1.0")), "src/p/manifest.yaml": "{}\n"})
    report = up.update_project(root, lock=False)
    assert report.skill_dirs == [] and not (root / ".claude").exists()
    assert any("no agent skill installed" in n for n in report.notes)


def test_an_older_pages_workflow_is_pointed_out(paper: Path, monkeypatch):
    monkeypatch.setattr(up, "is_release", lambda version=__version__: True)
    wf = paper / ".github/workflows/pages.yml"
    wf.parent.mkdir(parents=True)
    wf.write_text("# Written by `document-sanity pages init` (v0.1.0); rerun it with\n")
    report = up.update_project(paper, lock=False)
    assert any("pages init --force" in n for n in report.notes)
    assert wf.read_text().startswith("# Written by `document-sanity pages init` (v0.1.0)")


def test_a_development_build_leaves_the_pin(paper: Path, monkeypatch):
    monkeypatch.setattr(up, "is_release", lambda version=__version__: False)
    report = up.update_project(paper, lock=False)
    assert "development build" in report.pin and "@v0.1.0" in (paper / "pyproject.toml").read_text()


def test_no_pyproject_is_an_error(tmp_path: Path, capsys):
    assert main(["update", "--root", str(tmp_path)]) == 1
    assert "no pyproject.toml" in capsys.readouterr().err
