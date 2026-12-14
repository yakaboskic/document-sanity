#!/usr/bin/env python3
"""
Unified manifest parser for document-sanity.

The manifest.yaml is the single source of configuration for each version.
It contains metadata, section ordering, variables, figures, and tables --
all with optional provenance tracking.

Provenance format:
  Each variable, figure, or table can have a provenance block that records
  where the value/file came from and how it was generated.

Variable formats:
  # Simple (no provenance)
  MY_VAR: 42

  # Full (with provenance)
  MY_VAR:
    value: 42
    provenance:
      source: "data/results.csv"
      command: "python scripts/extract.py --metric accuracy"
      description: "Classification accuracy on held-out test set"
      updated: "2026-04-20"

Figure formats:
  my_figure:
    source: figures/plot.png
    width: "\\textwidth"
    provenance:
      data:
        - "data/validation_results.csv"
        - "data/trait_metadata.csv"
      command: "python scripts/plot_validation.py --output figures/plot.png"
      description: "Validation scatter plot"

Table formats:
  my_table:
    source: tables/results.md
    format: markdown  # or csv, latex
    provenance:
      data: ["data/raw_results.csv"]
      command: "python scripts/make_table.py"
      description: "Summary statistics table"

Imports (see imports.py and docs/imports.md):
  imports:
    - from: ../../../shared        # a folder with manifest.yaml, or a YAML file
      variables: [cohort_size]
      figures: all
      tables: {LOCAL_NAME: name_there}

  Imported entries land in `variables` / `figures` / `tables` next to the
  local ones, each with `origin` set to the manifest it came from.
"""

import yaml
import logging
from pathlib import Path
from typing import Any, Optional
from dataclasses import dataclass, field

from .imports import ImportsError, normalize_provenance, normalize_variable, resolve_imports

logger = logging.getLogger(__name__)


@dataclass
class Provenance:
    """Provenance record for a variable, figure, or table."""
    source: Optional[str] = None           # Source file that produced this
    data: list[str] = field(default_factory=list)  # Input data files
    command: Optional[str] = None          # Command to regenerate
    description: Optional[str] = None      # Human description
    updated: Optional[str] = None          # When last updated

    @classmethod
    def from_dict(cls, d: dict) -> 'Provenance':
        data = d.get('data', [])
        if isinstance(data, str):
            data = [data]
        return cls(
            source=d.get('source'),
            data=data,
            command=d.get('command'),
            description=d.get('description'),
            updated=d.get('updated'),
        )

    @classmethod
    def from_fields(cls, fields: dict) -> Optional['Provenance']:
        """From `imports.normalize_provenance` output; None when nothing is set."""
        return cls.from_dict(fields) if fields else None


@dataclass
class VariableEntry:
    """A variable with optional provenance."""
    name: str
    value: Any                              # The actual value (or None for placeholder)
    provenance: Optional[Provenance] = None
    # Format spec used when a token gives none: `{{N}}` prints like `{{N:,}}`
    # for `format: ","`. A spec on the token still wins.
    format: Optional[str] = None
    # Set on an imported entry: the manifest it comes from, relative to this
    # manifest's folder (e.g. `../../../shared/manifest.yaml`).
    origin: Optional[str] = None

    @property
    def is_placeholder(self) -> bool:
        return self.value is None


@dataclass
class ExternalDataEntry:
    source: str
    value_column: str
    name_columns: list[str] = field(default_factory=list)
    variation_columns: list[str] = field(default_factory=list)


@dataclass
class FigureEntry:
    """A figure definition with optional provenance.

    A figure can declare multiple artifacts (one per format) so the right one
    gets used for each build target — a `.pdf` for print-quality PDF, `.html`
    for the interactive HTML viewer, `.png` for markdown previewers, etc.

    Three ways to declare sources, from simplest to most explicit:

    1. Implicit directory: no `source` / no `formats`, just `figures/<id>/`
       containing files like `<id>.pdf`, `<id>.html`, `<id>.png`. The resolver
       scans the directory and picks the best-available artifact per target.

    2. Explicit `formats` map, overrides directory auto-detection:
         formats:
           pdf:     figures/fig_1/fig_1.pdf
           html:    figures/fig_1/fig_1.html
           preview: figures/fig_1/fig_1.png

    3. Legacy `source`: single path, used for all targets (still works).
    """
    id: str
    source: Optional[str] = None
    formats: dict[str, str] = field(default_factory=dict)  # target -> path
    width: str = "\\textwidth"
    caption_height: str = "2in"
    crop: bool = True
    provenance: Optional[Provenance] = None
    # Imported figures only: where the entry comes from, and its files (they
    # live outside this document's figures/, so the builders copy them in).
    origin: Optional[str] = None
    files: list[Path] = field(default_factory=list)

    @property
    def is_placeholder(self) -> bool:
        return self.source is None and not self.formats


# Default file-format preference per build target. First extension that exists
# in the figure's directory (or in the `formats` map) wins.
#
# Note on .svg for the 'pdf' target: base pdflatex (with graphicx) does NOT
# support .svg natively — including one yields "Unknown graphics extension".
# The svg package can include them but requires --shell-escape and inkscape,
# which is not in the default template. So .svg is deprioritized below .png
# for pdf and listed last as a desperate fallback.
TARGET_PREFERENCES: dict[str, tuple[str, ...]] = {
    'pdf':     ('pdf', 'png', 'jpg', 'jpeg', 'eps', 'svg'),
    'html':    ('html', 'htm', 'svg', 'png', 'jpg', 'jpeg', 'pdf'),
    'preview': ('png', 'jpg', 'jpeg', 'svg'),
    # Word embeds raster only — DOCX lacks native PDF/SVG support.
    'word':    ('png', 'jpg', 'jpeg', 'gif', 'bmp'),
}


def _find_file_with_extensions(p: Path, prefs: tuple[str, ...]) -> Optional[Path]:
    """Try to find a file by adding/replacing extensions from prefs."""
    if p.exists():
        return p
    for ext in prefs:
        candidate = p.with_suffix(f'.{ext}')
        if candidate.exists():
            return candidate
    return None


def resolve_figure(entry: FigureEntry, target: str,
                   figures_dir: Path) -> Optional[Path]:
    """Return the best artifact path for a figure given a build target.

    Resolution order:
      1. If `entry.formats[target]` is set, use it (absolute or relative to
         figures_dir's parent). Supports extension searching if not found.
      2. If a directory `figures_dir / <id>/` exists, pick the first file
         matching the target's preference order whose stem equals the figure id.
      3. If `entry.source` is set, return it (resolved against figures_dir's
         parent). Supports extension searching if not found.
      4. None.
    """
    prefs = TARGET_PREFERENCES.get(target, TARGET_PREFERENCES['pdf'])
    src_root = figures_dir.parent  # paths in manifest are relative to src/<ver>/

    # (1) explicit per-target override
    if target in entry.formats:
        p = Path(entry.formats[target])
        if not p.is_absolute():
            p = (src_root / p).resolve()
        found = _find_file_with_extensions(p, prefs)
        if found:
            return found

    # (2) directory layout: figures/<id>/<id>.<ext>
    fig_dir = figures_dir / entry.id
    if fig_dir.is_dir():
        for ext in prefs:
            candidate = fig_dir / f'{entry.id}.{ext}'
            if candidate.exists():
                return candidate
        # fallback: pick any file matching id.* regardless of preference
        for f in fig_dir.glob(f'{entry.id}.*'):
            if f.is_file():
                return f

    # (3) legacy `source:` path
    if entry.source:
        p = Path(entry.source)
        if not p.is_absolute():
            p = (src_root / p).resolve()
        found = _find_file_with_extensions(p, prefs)
        if found:
            return found

        logger.warning(f"Figure not found: {entry.source}")
        # As a last resort return the path without extension so callers can
        # emit a placeholder or a broken link for visibility.
        return p.with_suffix('')

    # Last resort fallback if formats was set but nothing found at all
    if target in entry.formats:
        p = Path(entry.formats[target])
        if not p.is_absolute():
            p = (src_root / p).resolve()
        logger.warning(f"Figure not found for target '{target}': {entry.formats[target]}")
        return p.with_suffix('')

    return None


@dataclass
class TableEntry:
    """A table definition with optional provenance.

    Supported `format` values:
      - csv       : comma-separated; expanded to a markdown pipe table
      - tsv       : tab-separated; expanded to a markdown pipe table
      - markdown  : the source file is already a markdown table; inlined
      - latex     : the source file is a raw .tex tabular fragment; the
                    user references it via \\input{tables/foo.tex} inside
                    a ```latex block in their markdown (no token expansion)

    The csv/tsv/markdown formats are the data-driven path: a single
    `{{tab:id}}` token in markdown expands to a markdown pipe table on
    load, which then flows through md2latex / md2html / md2docx natively.
    """
    id: str
    source: Optional[str] = None
    format: str = "latex"
    provenance: Optional[Provenance] = None
    origin: Optional[str] = None            # imported tables only (source is absolute)


def _csv_to_markdown_table(text: str, sep: str) -> str:
    """Convert delimited text to a markdown pipe table. Empty rows are
    skipped; cells are stripped. The first row is the header."""
    import csv
    import io
    rows = [row for row in csv.reader(io.StringIO(text), delimiter=sep) if any(c.strip() for c in row)]
    if not rows:
        return ""
    header = [c.strip() for c in rows[0]]
    body = [[c.strip() for c in r] for r in rows[1:]]
    out = ["| " + " | ".join(header) + " |"]
    out.append("|" + "|".join("---" for _ in header) + "|")
    for r in body:
        # Pad short rows
        cells = list(r) + [""] * (len(header) - len(r))
        out.append("| " + " | ".join(cells[: len(header)]) + " |")
    return "\n".join(out)


def expand_table_tokens(md: str, tables: dict, src_dir: "Path") -> str:
    """Replace {{tab:id}} tokens in `md` with the table's markdown
    representation. Only csv/tsv/markdown formats are expanded — `latex`
    is left to the user's own \\input{}. Unresolved ids are left
    untouched and surface as 'undefined' through the variable processor."""
    import re as _re
    pattern = _re.compile(r'\{\{tab:([a-zA-Z_][a-zA-Z0-9_]*)\}\}')

    def _resolve(m):
        tid = m.group(1)
        entry = tables.get(tid)
        if entry is None or not entry.source:
            return m.group(0)
        path = Path(entry.source)
        if not path.is_absolute():
            path = src_dir / path
        if not path.exists():
            return m.group(0)
        text = path.read_text(encoding='utf-8')
        fmt = (entry.format or "").lower()
        if fmt == "csv":
            return _csv_to_markdown_table(text, sep=",")
        if fmt == "tsv":
            return _csv_to_markdown_table(text, sep="\t")
        if fmt == "markdown":
            return text.strip()
        # latex / unknown — leave the token alone
        return m.group(0)

    return pattern.sub(_resolve, md)


@dataclass
class AuthorInfo:
    """Author metadata."""
    name: str
    email: Optional[str] = None
    affiliations: list[int] = field(default_factory=list)
    equal_contribution: bool = False


@dataclass
class Metadata:
    """Document metadata."""
    title: Optional[str] = None
    authors: list[AuthorInfo] = field(default_factory=list)
    affiliations: dict[int, dict] = field(default_factory=dict)
    abstract: Optional[str] = None
    # When the manifest's `abstract:` is a bare path to a markdown file
    # (e.g. `abstract: docs/abstract.md`), `abstract` holds the loaded file
    # content and `abstract_source` holds the original path. Builders use this
    # flag to know the content is markdown (and so convert it for LaTeX) and to
    # round-trip the pointer rather than inlining the body on save().
    abstract_source: Optional[str] = None
    keywords: list[str] = field(default_factory=list)
    template: str = "article"
    word_template: Optional[str] = None   # .docx template stem (optional)
    # Style overrides — bare names resolve to styles/<name>.yaml or
    # styles/<name>.css, parallel to template:/word_template:. A path
    # ending in .yaml/.yml/.json/.css is taken as-is (relative to project
    # root, or absolute).
    word_styles: Optional[str] = None
    html_styles: Optional[str] = None
    # When False, builders skip the auto-rendered title/authors/
    # affiliations/abstract/keywords block and start directly with
    # sections. Useful for proposals or document types where the
    # template handles its own front matter. Manifest fields are still
    # populated and available for variable substitution.
    render: bool = True
    document_class: Optional[str] = None
    # A short notice set apart at the top of the body, ahead of the first
    # section, in every output: centered, italic, small type. For restrictive
    # legends, CUI banners, distribution statements. Markdown; rendered
    # whether or not `render` is set.
    notice: Optional[str] = None


class Manifest:
    """Parse and provide access to a version's manifest.yaml."""

    def __init__(self, manifest_path: Path):
        self.path = manifest_path
        self.raw: dict = {}
        self.metadata = Metadata()
        self.sections: list[str] = []
        self.variables: dict[str, VariableEntry] = {}
        self.figures: dict[str, FigureEntry] = {}
        self.tables: dict[str, TableEntry] = {}
        self.external_data: list[ExternalDataEntry] = []
        self.default_variations: dict[str, Any] = {}
        self.import_sources: list[Path] = []    # manifests that `imports:` read
        # `evidence:` — an evidence file (sanitism accounts export), relative
        # to this manifest; read by evidence.py. `dapper_citations:` says what
        # a publication output does with \dapper{} (drop | references).
        self.evidence: Optional[str] = None
        self.dapper_citations: str = 'drop'

        if manifest_path.exists():
            self._load()

    @property
    def evidence_path(self) -> Optional[Path]:
        return (self.path.parent / self.evidence) if self.evidence else None

    def _load(self) -> None:
        """Load and parse the manifest.yaml."""
        with open(self.path, 'r') as f:
            self.raw = yaml.safe_load(f) or {}

        self._parse_metadata()
        self._parse_sections()
        self._parse_variables()
        self._parse_figures()
        self._parse_tables()
        self._parse_external_data()
        evidence = self.raw.get('evidence')
        self.evidence = str(evidence) if evidence else None
        self.dapper_citations = self.raw.get('dapper_citations') or 'drop'
        self._resolve_imports()

    def _resolve_imports(self) -> None:
        """Add what `imports:` names to variables, figures and tables.

        Raises ImportsError (a ValueError) when an import can't be honoured:
        a build never goes ahead with a placeholder where an import was meant.
        """
        if not self.raw.get('imports'):
            return
        imported = resolve_imports(
            self.path,
            self.raw,
            local={
                'variables': set(self.variables),
                'figures': set(self.figures),
                'tables': set(self.tables),
            },
            importer_has_notice=bool(self.metadata.notice),
        )
        for name, v in imported.variables.items():
            self.variables[name] = VariableEntry(
                name=name, value=v.value, format=v.format,
                provenance=Provenance.from_fields(v.provenance), origin=v.origin,
            )
        local_files = self._local_figure_names()
        for name, f in imported.figures.items():
            formats = {}
            for target, prefs in TARGET_PREFERENCES.items():
                best = f.best(prefs, target)
                if best is not None:
                    formats[target] = str(best)
            for path in f.files:
                clash = local_files.get(path.name)
                if clash is not None and clash != path:
                    raise ImportsError(
                        f"{self.path}: imported figure `{name}` ({f.origin}) brings "
                        f"{path.name}, and so does {clash}. Builds put every figure file "
                        "in one folder, so one would replace the other: rename one."
                    )
                local_files[path.name] = path
            spec = f.spec
            self.figures[name] = FigureEntry(
                id=name,
                formats=formats,
                width=spec.get('width', '\\textwidth'),
                caption_height=spec.get('caption_height', '2in'),
                crop=spec.get('crop', True),
                provenance=Provenance.from_fields(f.provenance),
                origin=f.origin,
                files=f.files,
            )
        for name, t in imported.tables.items():
            self.tables[name] = TableEntry(
                id=name, source=str(t.source), format=t.format,
                provenance=Provenance.from_fields(t.provenance), origin=t.origin,
            )
        self.import_sources = imported.sources

    def _local_figure_names(self) -> dict[str, Path]:
        """File name → path for everything under this document's figures/."""
        figures_dir = self.path.parent / 'figures'
        if not figures_dir.is_dir():
            return {}
        return {
            p.name: p.resolve() for p in figures_dir.rglob('*')
            if p.is_file() and 'assets' not in p.relative_to(figures_dir).parts[:-1]
        }

    def imported_figure_files(self) -> list[Path]:
        """Files of imported figures, for the builders to copy next to the local ones."""
        seen: dict[Path, None] = {}
        for entry in self.figures.values():
            for path in entry.files:
                seen.setdefault(path, None)
        return list(seen)

    def imported_table_files(self) -> list[Path]:
        return [Path(t.source) for t in self.tables.values() if t.origin and t.source]

    def get_variable_formats(self) -> dict[str, str]:
        """Variable name → its default format spec, for those that set one."""
        return {name: e.format for name, e in self.variables.items() if e.format}

    def _parse_metadata(self) -> None:
        raw = self.raw.get('metadata', {})
        if not raw:
            return

        authors = []
        for a in raw.get('authors', []):
            if isinstance(a, str):
                authors.append(AuthorInfo(name=a))
            elif isinstance(a, dict):
                authors.append(AuthorInfo(
                    name=a.get('name', ''),
                    email=a.get('email'),
                    affiliations=a.get('affiliations', []),
                    equal_contribution=a.get('equal_contribution', False),
                ))

        affiliations = {}
        for k, v in raw.get('affiliations', {}).items():
            affiliations[int(k)] = v if isinstance(v, dict) else {'name': str(v)}

        abstract, abstract_source = self._resolve_abstract(raw.get('abstract'))

        self.metadata = Metadata(
            title=raw.get('title'),
            authors=authors,
            affiliations=affiliations,
            abstract=abstract,
            abstract_source=abstract_source,
            keywords=raw.get('keywords', []),
            template=raw.get('template', 'article'),
            word_template=raw.get('word_template'),
            word_styles=raw.get('word_styles'),
            html_styles=raw.get('html_styles'),
            render=raw.get('render', True),
            document_class=raw.get('document_class'),
            notice=raw.get('notice'),
        )

    def _resolve_abstract(self, value: Any) -> tuple[Optional[str], Optional[str]]:
        """Resolve the manifest `abstract:` value.

        Returns (abstract_content, abstract_source). When the value is a bare
        single-line path to a markdown file (ends in `.md` and resolves to a
        file next to the manifest), the file content is loaded and the original
        path is returned as the source. Otherwise the value is passed through
        verbatim as an inline string (source is None). A `.md`-looking path that
        does not resolve to a file is left inline with a warning, so the typo
        shows up in the output rather than crashing the build.
        """
        if not isinstance(value, str):
            return value, None
        candidate = value.strip()
        if '\n' not in value and candidate.endswith('.md'):
            src = self.path.parent / candidate
            if src.is_file():
                return src.read_text(encoding='utf-8'), candidate
            print(f"    WARNING: abstract file not found: {candidate} "
                  f"(resolved to {src}); treating as inline text")
        return value, None

    def _parse_sections(self) -> None:
        self.sections = self.raw.get('sections', [])

    def _parse_variables(self) -> None:
        raw = self.raw.get('variables', {})
        for name, val in raw.items():
            if isinstance(val, dict) and 'value' in val:
                # Full form: a value, an optional default `format`, and
                # provenance either nested under `provenance:` or flat
                # (description/source/data/command/updated), the way
                # presentation-sanity writes it. One shape feeds both tools.
                v = normalize_variable(val)
                self.variables[name] = VariableEntry(
                    name=name,
                    value=v['value'],
                    provenance=Provenance.from_fields(v['provenance']),
                    format=v['format'],
                )
            else:
                # Simple form: key: value
                self.variables[name] = VariableEntry(name=name, value=val)

    def _parse_figures(self) -> None:
        raw = self.raw.get('figures', {})
        for fig_id, spec in raw.items():
            if not isinstance(spec, dict):
                continue
            # Normalize figure IDs to strings (YAML may parse numeric keys as int)
            fig_id_str = str(fig_id)
            prov = None
            if 'provenance' in spec:
                prov = Provenance.from_dict(spec['provenance'])
            formats = spec.get('formats') or {}
            if not isinstance(formats, dict):
                formats = {}
            self.figures[fig_id_str] = FigureEntry(
                id=fig_id_str,
                source=spec.get('source'),
                formats={str(k): str(v) for k, v in formats.items()},
                width=spec.get('width', '\\textwidth'),
                caption_height=spec.get('caption_height', '2in'),
                crop=spec.get('crop', True),
                provenance=prov,
            )

    def _parse_tables(self) -> None:
        raw = self.raw.get('tables', {})
        for tbl_id, spec in raw.items():
            if not isinstance(spec, dict):
                continue
            prov = None
            if 'provenance' in spec:
                prov = Provenance.from_dict(spec['provenance'])
            self.tables[tbl_id] = TableEntry(
                id=tbl_id,
                source=spec.get('source'),
                format=spec.get('format', 'latex'),
                provenance=prov,
            )

    def get_variable_values(self) -> dict[str, Any]:
        """Get a flat dict of variable name -> value (for the variable processor)."""
        return {name: entry.value for name, entry in self.variables.items()}

    def get_template_name(self) -> str:
        return self.metadata.template

    def save(self, path: Optional[Path] = None) -> None:
        """Serialize manifest back to YAML."""
        path = path or self.path
        data = {}

        # Metadata
        meta = {}
        if self.metadata.title:
            meta['title'] = self.metadata.title
        if self.metadata.authors:
            meta['authors'] = []
            for a in self.metadata.authors:
                entry: dict[str, Any] = {'name': a.name}
                if a.email:
                    entry['email'] = a.email
                if a.affiliations:
                    entry['affiliations'] = a.affiliations
                if a.equal_contribution:
                    entry['equal_contribution'] = True
                meta['authors'].append(entry)
        if self.metadata.affiliations:
            meta['affiliations'] = self.metadata.affiliations
        if self.metadata.abstract_source:
            # Preserve the file pointer rather than inlining the loaded body.
            meta['abstract'] = self.metadata.abstract_source
        elif self.metadata.abstract:
            meta['abstract'] = self.metadata.abstract
        if self.metadata.keywords:
            meta['keywords'] = self.metadata.keywords
        if self.metadata.template != 'article':
            meta['template'] = self.metadata.template
        if self.metadata.word_template:
            meta['word_template'] = self.metadata.word_template
        if self.metadata.document_class:
            meta['document_class'] = self.metadata.document_class
        if self.metadata.notice:
            meta['notice'] = self.metadata.notice
        if meta:
            data['metadata'] = meta

        # Sections
        if self.sections:
            data['sections'] = self.sections

        # Imports stay a pointer: imported entries are never written out as
        # if they were defined here.
        if getattr(self, 'raw', None) and self.raw.get('imports'):
            data['imports'] = self.raw['imports']
        if getattr(self, 'evidence', None):
            data['evidence'] = self.evidence
        if getattr(self, 'dapper_citations', 'drop') != 'drop':
            data['dapper_citations'] = self.dapper_citations

        # Variables
        local_vars = {n: e for n, e in self.variables.items() if not e.origin}
        if local_vars:
            vars_out: dict[str, Any] = {}
            for name, entry in local_vars.items():
                if entry.provenance or entry.format:
                    v: dict[str, Any] = {'value': entry.value}
                    if entry.format:
                        v['format'] = entry.format
                if entry.provenance:
                    prov: dict[str, Any] = {}
                    if entry.provenance.source:
                        prov['source'] = entry.provenance.source
                    if entry.provenance.data:
                        prov['data'] = entry.provenance.data
                    if entry.provenance.command:
                        prov['command'] = entry.provenance.command
                    if entry.provenance.description:
                        prov['description'] = entry.provenance.description
                    if entry.provenance.updated:
                        prov['updated'] = entry.provenance.updated
                    v['provenance'] = prov
                if entry.provenance or entry.format:
                    vars_out[name] = v
                else:
                    vars_out[name] = entry.value
            data['variables'] = vars_out

        # Figures
        local_figs = {i: e for i, e in self.figures.items() if not e.origin}
        if local_figs:
            figs_out: dict[str, Any] = {}
            for fig_id, entry in local_figs.items():
                spec: dict[str, Any] = {}
                if entry.source:
                    spec['source'] = entry.source
                elif not entry.formats:
                    spec['source'] = None
                if entry.formats:
                    spec['formats'] = dict(entry.formats)
                if entry.width != '\\textwidth':
                    spec['width'] = entry.width
                if entry.caption_height != '2in':
                    spec['caption_height'] = entry.caption_height
                if entry.provenance:
                    prov_d: dict[str, Any] = {}
                    if entry.provenance.data:
                        prov_d['data'] = entry.provenance.data
                    if entry.provenance.command:
                        prov_d['command'] = entry.provenance.command
                    if entry.provenance.description:
                        prov_d['description'] = entry.provenance.description
                    spec['provenance'] = prov_d
                figs_out[fig_id] = spec
            data['figures'] = figs_out

        # Tables
        local_tbls = {i: e for i, e in self.tables.items() if not e.origin}
        if local_tbls:
            tbls_out: dict[str, Any] = {}
            for tbl_id, entry in local_tbls.items():
                spec_t: dict[str, Any] = {}
                if entry.source:
                    spec_t['source'] = entry.source
                if entry.format != 'latex':
                    spec_t['format'] = entry.format
                if entry.provenance:
                    prov_t: dict[str, Any] = {}
                    if entry.provenance.data:
                        prov_t['data'] = entry.provenance.data
                    if entry.provenance.command:
                        prov_t['command'] = entry.provenance.command
                    if entry.provenance.description:
                        prov_t['description'] = entry.provenance.description
                    spec_t['provenance'] = prov_t
                tbls_out[tbl_id] = spec_t
            data['tables'] = tbls_out

        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'w') as f:
            yaml.dump(data, f, default_flow_style=False, sort_keys=False, allow_unicode=True)

    def _parse_external_data(self) -> None:
        raw = self.raw.get('external_data', [])
        if not isinstance(raw, list): raw = []
        for entry in raw:
            if not isinstance(entry, dict) or 'source' not in entry: continue
            name_cols = entry.get('name_columns', [])
            if isinstance(name_cols, str): name_cols = [name_cols]
            var_cols = entry.get('variation_columns', [])
            if isinstance(var_cols, str): var_cols = [var_cols]
            self.external_data.append(ExternalDataEntry(
                source=entry['source'], value_column=entry.get('value_column', 'Value'),
                name_columns=name_cols, variation_columns=var_cols
            ))
        self.default_variations = self.raw.get('default_variations', {})
        if not isinstance(self.default_variations, dict): self.default_variations = {}
