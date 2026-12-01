"""`document-sanity update`: bring a project up to the release that is running.

    uvx document-sanity@latest update          # from anywhere inside the project

What "up to date" means for a project, and so what this does:

1. **The pin.** `pyproject.toml` pins the tool to a release
   (`document-sanity @ git+…@vX.Y.Z`, or `document-sanity==X.Y.Z`). It moves to
   the version of the tool that is running. It never moves down: a project
   pinned newer than this tool says so and is left alone.
2. **The lock.** `uv lock` re-resolves for the new pin (in a uv workspace, the
   workspace's one lock).
3. **The agent skill**, wherever it is installed: in the project, or at the
   root of the repository around it (a joint sanitism repository keeps both
   tools' skills there). A project with no skill installed is left without one.

It doesn't touch what the project owns: documents, `templates/`, `styles/`,
the `Makefile`. A Pages workflow written by an older `pages init` is pointed
out, not rewritten.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from . import init_project as ip

TOOL = "document-sanity"
RELEASES = f"https://github.com/yakaboskic/{TOOL}/releases"
# "document-sanity @ git+https://github.com/yakaboskic/document-sanity.git@v0.2.2"
_GIT_PIN = re.compile(
    rf"({TOOL}(?:\[[^\]]*\])?\s*@\s*git\+https://github\.com/yakaboskic/{TOOL}(?:\.git)?@)"
    r"([^\"'\s#]+)"
)
# "document-sanity==0.2.2"
_PYPI_PIN = re.compile(rf"([\"']{TOOL}(?:\[[^\]]*\])?\s*==\s*)(\d+(?:\.\d+)*)")
_WORKFLOW_VERSION = re.compile(rf"Written by `{TOOL} pages init` \(v([^)]+)\)")


class UpdateError(Exception):
    """The project could not be updated; nothing was written."""


@dataclass
class Report:
    root: Path
    version: str = __version__
    pin: str = ""                       # one line: what happened to the pin
    pin_changed: bool = False
    skill_dirs: list[str] = field(default_factory=list)   # relative to root, may start with ../
    skill_files: int = 0
    lock: str = ""
    notes: list[str] = field(default_factory=list)
    failed: bool = False


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", version)[:3])


def is_release(version: str = __version__) -> bool:
    return re.fullmatch(r"\d+\.\d+\.\d+", version) is not None


def move_pin(text: str, version: str = __version__) -> tuple[str, str, bool]:
    """pyproject.toml with the pin at `version`. Returns (text, what happened, changed)."""
    for pattern, shown in ((_GIT_PIN, "v{}"), (_PYPI_PIN, "{}")):
        m = pattern.search(text)
        if m is None:
            continue
        current = m.group(2)
        if not re.search(r"\d", current):
            return text, f"pinned to `{current}`, not a release tag: left as it is", False
        if _key(current) == _key(version):
            return text, f"already pinned to {shown.format(version)}", False
        if _key(current) > _key(version):
            raise UpdateError(
                f"this project pins {TOOL} {current.lstrip('v')}, newer than the "
                f"{version} that is running. Run the newest release instead: "
                f"`uvx {TOOL}@latest update`."
            )
        new = pattern.sub(lambda mm: mm.group(1) + shown.format(version), text)
        return new, f"{current} → {shown.format(version)}", True
    return text, f"no pinned `{TOOL}` dependency found: nothing to move", False


def skill_homes(root: Path) -> list[Path]:
    """Folders at or above `root` that hold this tool's skill.

    The walk stops at the repository's top (the first folder with `.git`), or
    one level up when there is none, so a skill installed for the whole
    machine (`~/.claude/skills/`) is never taken for the project's.
    """
    root = root.resolve()
    candidates = [root]
    if not (root / ".git").exists():
        for parent in root.parents:
            candidates.append(parent)
            if (parent / ".git").exists():
                break
        else:
            candidates = [root, root.parent]
    home = Path.home().resolve()
    return [
        d for d in candidates
        if d != home and any(
            (d / base / ip.SKILL_NAME / "SKILL.md").is_file() for base in ip.SKILL_DIRS
        )
    ]


def _rel(path: Path, root: Path) -> str:
    import os

    return Path(os.path.relpath(path, root)).as_posix()


def update_project(root: Path, *, lock: bool = True, dry_run: bool = False) -> Report:
    """Update the project at `root` to this release. See the module docstring."""
    root = root.resolve()
    report = Report(root)
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        raise UpdateError(f"{root} has no pyproject.toml: nothing pins {TOOL} here")
    text = pyproject.read_text(encoding="utf-8")

    if is_release():
        new_text, report.pin, report.pin_changed = move_pin(text)
    else:
        new_text = text
        report.pin = f"this is a development build ({__version__}): the pin is left as it is"

    # The skill: refreshed wherever it already is.
    homes = skill_homes(root)
    skill = ip.with_skill({})
    writes: list[tuple[Path, list[str]]] = []
    for home in homes:
        installed = {
            rel: data for rel, data in skill.items()
            if (home / rel.split(f"/{ip.SKILL_NAME}/")[0] / ip.SKILL_NAME).is_dir()
        }
        p = ip.plan(installed, home)
        changed = p.create + p.conflicts
        report.skill_files += len(changed)
        bases = sorted({rel.split(f"/{ip.SKILL_NAME}/")[0] for rel in installed})
        report.skill_dirs += [f"{_rel(home / b / ip.SKILL_NAME, root)}/" for b in bases]
        writes.append((home, changed))
    if not homes:
        report.notes.append(f"no agent skill installed: `{TOOL} skills` adds it")

    workflow = root / ".github" / "workflows" / "pages.yml"
    if workflow.is_file():
        m = _WORKFLOW_VERSION.search(workflow.read_text(encoding="utf-8"))
        if m and m.group(1) != __version__:
            report.notes.append(
                f".github/workflows/pages.yml was written by v{m.group(1)}: "
                f"`{TOOL} pages init --force` regenerates it"
            )

    if dry_run:
        report.lock = "not run (--dry-run)"
        return report

    if report.pin_changed:
        pyproject.write_text(new_text, encoding="utf-8")
    for home, changed in writes:
        ip.write(skill, home, changed)

    if not report.pin_changed:
        report.lock = "unchanged"
    elif not lock:
        report.lock = "not run (--no-lock): run `uv lock`"
    elif shutil.which("uv") is None:
        report.lock = "uv not found: install it, then run `uv lock`"
    else:
        proc = subprocess.run(["uv", "lock"], cwd=root, capture_output=True, text=True)
        if proc.returncode == 0:
            report.lock = "re-resolved"
        else:
            report.failed = True
            last = (proc.stderr.strip() or proc.stdout.strip()).splitlines()[-6:]
            report.lock = "`uv lock` failed; the pin is moved, fix this and run it again:\n" + "\n".join(
                f"        {line}" for line in last
            )
    return report
