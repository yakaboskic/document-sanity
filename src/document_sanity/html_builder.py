#!/usr/bin/env python3
"""
Build an interactive static HTML page from the manuscript sources.

Reads the same inputs as `build` (manifest.yaml + docs/*.md + figures/, etc.)
and emits:

    out/<version>/html/
        index.html      # single-file viewer
        figures/...     # copied verbatim so <img>/<iframe> paths resolve

The generated page is entirely self-contained except for three CDN pulls
(Tailwind Play, KaTeX, and a tiny popover script) — open it in any browser
or serve with `python -m http.server` from the html/ dir.

Highlights:
- Variables are wrapped in <span class="var" data-provenance='{...}'> so
  clicking a value pops up its source / command / description / updated date.
- Figures with .html extensions render as <iframe> (interactive plotly etc.).
- Math renders client-side via KaTeX using macros pulled from the template.
- Tables render from the preview blocks (already markdown-tables by that point).
"""

from __future__ import annotations

import dataclasses
import html as _html
import json
import math
import re
import shutil
from pathlib import Path
from typing import Optional

from .manifest import Manifest, Provenance, expand_table_tokens, resolve_figure
from .preview import parse_macros
from .variable_processor import VariableProcessor
from .md2html import md_to_html
from .bib import load_bib, render_entry_html, BibEntry
from .figure_crop import copy_with_crop, pillow_available
from .labels import collect_labels
from .verbatim import mask_code, unmask_code


def _normalize_plotly_html_figures(figures_dir: Path, verbose: bool = False) -> None:
    """Run Plotly HTML files through plotly_html.normalize — multi-plot files
    become tabbed layouts, all files get the resize-reporter. Idempotent."""
    from .plotly_html import normalize as normalize_plotly

    if not figures_dir.exists():
        return
    for f in figures_dir.glob('*.html'):
        try:
            text = f.read_text(encoding='utf-8')
        except Exception:
            continue
        new_text, n_tabs = normalize_plotly(text)
        if new_text != text:
            f.write_text(new_text, encoding='utf-8')
        if verbose:
            if n_tabs >= 2:
                print(f'    [tabs] {f.name}: {n_tabs} plots → tabbed layout')
            else:
                print(f'    [passthrough] {f.name}: single plot')


def _compute_figures_copy_plan(
    src_dir: Path, html_dir: Path, imported: tuple[Path, ...] | list[Path] = (),
) -> list[tuple[Path, Path]]:
    """Pairs of (source_fig, dest_fig) to copy alongside the HTML output.

    Flattens subdirectories so `figures/suppfig1/suppfig1.pdf` ends up at
    `html/figures/suppfig1.pdf` — this matches how image paths in the rendered
    HTML reference figures (basename only, since they're resolved at build time
    to a single artifact per target). `imported` are the files of figures the
    manifest imports from elsewhere; they join the same folder."""
    src_figs = src_dir / 'figures'
    dest_figs = html_dir / 'figures'
    pairs = []
    if src_figs.exists():
        for f in src_figs.rglob('*'):
            if not f.is_file():
                continue
            # figures/<id>/assets/ holds draw.io source assets — inputs to the
            # composed figure, not build artifacts.
            if 'assets' in f.relative_to(src_figs).parts[:-1]:
                continue
            pairs.append((f, dest_figs / f.name))
    pairs.extend((f, dest_figs / f.name) for f in imported if f.is_file())
    return pairs


def _build_resolve_variable(processor: VariableProcessor, manifest: Manifest):
    """Return a (name, fmt) -> (display, provenance, is_defined, variation_info) callable."""
    var_entries = manifest.variables
    external_vars = processor.external_vars

    # Build a map of variation name -> all possible values seen in external data
    # used for pre-calculating expression results across all combinations.
    variation_values: dict[str, set[str]] = {}
    for ext in external_vars.values():
        for i, v_name in enumerate(ext["variation_names"]):
            vals = variation_values.setdefault(v_name, set())
            for key_tuple in ext["variations"].keys():
                vals.add(str(key_tuple[i]))

    def resolve(name: str, fmt: Optional[str]):
        display = processor.placeholder
        provenance = None
        is_defined = False
        variation_info = None

        if name.startswith("op:"):
            expr = name[3:].strip()
            # Find all potential variable names (alphanumeric words)
            import re
            tokens = re.findall(r'[a-zA-Z_][a-zA-Z0-9_]*', expr)

            # Determine all variation names involved in this calculation
            involved_vars = []
            involved_variation_names = []
            for token in set(tokens):
                if token in external_vars:
                    involved_vars.append(token)
                    for vn in external_vars[token]["variation_names"]:
                        if vn not in involved_variation_names:
                            involved_variation_names.append(vn)
                elif token in processor.default_variations:
                    if token not in involved_variation_names:
                        involved_variation_names.append(token)

            if not involved_variation_names:
                # No dynamic variables involved, just calculate once
                val = processor.evaluate_expression(expr)
                display = processor.format_value(val, fmt)
                is_defined = True
            else:
                # Dynamic calculation: pre-calculate for all combinations of variations
                from itertools import product
                is_defined = True
                display = processor.format_value(processor.evaluate_expression(expr), fmt)

                # Get all possible values for each variation name involved
                # Fallback to current default if no values found in external data
                axes = []
                for vn in involved_variation_names:
                    vals = list(variation_values.get(vn, set()))
                    if not vals and vn in processor.default_variations:
                        vals = [str(processor.default_variations[vn])]
                    if not vals:
                        vals = [""]
                    axes.append(sorted(vals))

                precomputed = {}
                for combination in product(*axes):
                    # Build variations dict for this combination
                    current_variations = dict(zip(involved_variation_names, combination))
                    val = processor.evaluate_expression(expr, variations=current_variations)
                    precomputed[",".join(combination)] = processor.format_value(val, fmt)

                variation_info = {
                    "names": involved_variation_names,
                    "values": precomputed
                }
        elif name in var_entries:
            entry = var_entries[name]
            if entry.value is not None:
                # No spec on the token: the variable's own `format:`, if any.
                display = processor.format_value(entry.value, fmt or entry.format)
                is_defined = True
            if entry.provenance or entry.origin:
                p = entry.provenance or Provenance()
                provenance = {
                    'source': p.source, 'data': p.data, 'command': p.command,
                    'description': p.description, 'updated': p.updated,
                    # An imported variable: the manifest that defines it.
                    'origin': entry.origin,
                }
                provenance = {k: v for k, v in provenance.items() if v}
        elif name in external_vars:
            ext = external_vars[name]
            is_defined = True
            if ext["global_value"] is not None:
                display = processor.format_value(ext["global_value"], fmt)
            else:
                key = tuple(str(processor.default_variations.get(n, "")) for n in ext["variation_names"])
                val = ext["variations"].get(key, "NA")
                display = processor.format_value(val, fmt)
                variation_info = {
                    "names": ext["variation_names"],
                    "values": {",".join(k): processor.format_value(v, fmt) for k, v in ext["variations"].items()}
                }
        elif name in processor.default_variations:
            display = processor.format_value(processor.default_variations[name], fmt)
            is_defined = True
            variation_info = {
                "direct_mapping": name
            }

        return (display, provenance, is_defined, variation_info)

    return resolve


_STATE_LABELS = (
    ("traced", "traced"),
    ("derived", "computed from traced"),
    ("derived-open", "computed from untraced"),
    ("described", "with a provenance note"),
    ("asserted", "typed by hand"),
)
_TABLE_MARK_RE = re.compile('<table class="md-table">\n<thead><tr>\n<th>\x05D(\\d+)\x05')
_FIGURE_RE = re.compile(
    r'<figure class="figure-(?:img|html)"><(?:img|iframe) src="([^"]*)".*?</figcaption>'
    r'|<div class="figure-pdf"><embed src="([^"]*)".*?<p class="caption">.*?</p>',
    re.S,
)
_TAB_TOKEN_RE = re.compile(r'\{\{tab:([a-zA-Z_][a-zA-Z0-9_]*)\}\}')


def _attr(s: str) -> str:
    return _html.escape(str(s), quote=True)


def _plural(n: int, one: str, many: str) -> str:
    return f'1 {one}' if n == 1 else f'{n} {many}'


def _has_provenance(p) -> bool:
    """Whether a provenance record (a Provenance, or the dict a variable's
    span carries) has a field of its own. Where an imported value comes from
    (`origin`) is not provenance."""
    if p is None:
        return False
    if not isinstance(p, dict):
        p = vars(p)
    return any(p.get(f.name) for f in dataclasses.fields(Provenance))


def _citation_year(manifest: Manifest) -> str:
    """The year a \\dapper{} reference carries: metadata `year:`, else the
    year of metadata `date:`, else none ('': the entry carries no year). Never
    the build date: rebuilding must not change what a reference says."""
    meta = manifest.raw.get('metadata') or {}
    for key in ('year', 'date'):
        m = re.search(r'\d{4}', str(meta.get(key) or ''))
        if m:
            return m.group(0)
    return ''


class EvidenceHooks:
    """What a manifest's `evidence:` adds to an HTML build (see evidence.py).

    Passed to md_to_html as `hooks`. In a review build (`review=True` with an
    evidence file) numbers get a state, \\dapper{} becomes a chip and traced
    tables and figures get a door into the Evidence panel. Otherwise this is a
    publication build: \\dapper{} is dropped, or numbered into the references
    after the BibTeX entries (`mode="references"`).
    """

    def __init__(self, manifest: Manifest, processor: VariableProcessor, evidence,
                 *, review: bool, mode: str):
        self.manifest = manifest
        self.processor = processor
        self.evidence = evidence
        self.review = review and evidence is not None
        self.mode = mode
        self.traced: dict[str, str] = {}        # variable name -> claim handle
        self.states: dict[str, int] = {k: 0 for k, _ in _STATE_LABELS}
        self.var_handles: list[str] = []        # claims of the traced numbers shown
        self.chips: list[str] = []              # \dapper{} handles, in order
        self.derivations: dict[str, dict] = {}  # data-var of an {{op:}} -> its tree
        self.doors: list[tuple[str, str]] = []  # (table|figure, file handle)
        self.refs: list[str] = []               # handles numbered into the references
        self.no_evidence: list[str] = []        # \dapper{} with no evidence file
        self.unknown: list[str] = []            # \dapper{} handles not in the file
        self._pending_tables: list[str] = []
        if evidence is not None:
            for name, entry in manifest.variables.items():
                handle = evidence.traced(name, entry.value)
                if handle:
                    self.traced[name] = handle
                else:
                    why = evidence.mismatch(name, entry.value)
                    if why:
                        print(f'  WARNING: variable {name} is not traced: {why}')

    # ── md_to_html's hooks ───────────────────────────────────────────────

    def dapper(self, handle: str) -> str:
        if self.evidence is None:
            self.no_evidence.append(handle)
            return ''
        obj = self.evidence.objects.get(handle)
        if not isinstance(obj, dict):
            self.unknown.append(handle)
            return ''
        if self.review:
            self.chips.append(handle)
            kind = str(obj.get('kind', ''))
            return (f'<span class="dapper-ref-wrap"> <a class="dapper-chip" href="#" '
                    f'data-handle="{_attr(handle)}" data-kind="{_attr(kind)}" '
                    f'title="{_attr(handle)}">{_html.escape(kind)}</a></span>')
        if self.mode == 'references':
            if handle not in self.refs:
                self.refs.append(handle)
            return f'\x01DREF{self.refs.index(handle)}\x01'
        return ''

    def var_attrs(self, name, fmt, display, provenance, is_defined, variation_info) -> list[str]:
        if not self.review:
            return []
        attrs = []
        if name.startswith('op:'):
            state = self._derivation(name, fmt, display, variation_info)
        elif not is_defined:
            return []
        elif name in self.traced:
            state = 'traced'
            handle = self.traced[name]
            if handle not in self.var_handles:
                self.var_handles.append(handle)
            attrs.append(f'data-handle="{_attr(handle)}"')
        elif self._external(name):
            # read from a file listed under external_data: no claim, but not typed
            state = 'described'
            attrs.append('data-source="external_data"')
        elif _has_provenance(provenance):
            state = 'described'
        else:
            state = 'asserted'
        self.states[state] += 1
        return [f'data-state="{state}"'] + attrs

    # ── computed numbers ─────────────────────────────────────────────────

    def _external(self, name: str) -> bool:
        """A variable read from an `external_data` file (not in the manifest's variables)."""
        return name not in self.manifest.variables and name in self.processor.external_vars

    def _state_of(self, name: str) -> str:
        if name in self.traced:
            return 'traced'
        if self._external(name):
            return 'described'
        entry = self.manifest.variables.get(name)
        return 'described' if entry is not None and _has_provenance(entry.provenance) else 'asserted'

    def _leaf(self, name: str) -> Optional[dict]:
        if name not in self.manifest.variables and not self._external(name):
            return None
        value = self.processor.get_value(name)
        if isinstance(value, str):
            # As the evaluator reads a text value.
            try:
                value = float(value) if '.' in value else int(value)
            except ValueError:
                return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        leaf = {'k': 'var', 'name': name, 'value': value, 'state': self._state_of(name)}
        if self._external(name):
            leaf['source'] = 'external_data'
        if name in self.traced:
            leaf['handle'] = self.traced[name]
        return leaf

    def _derivation(self, key: str, fmt, display: str, variation_info) -> str:
        from .evidence import NotTraceable, as_dapper, leaves, op_tree

        d = self.derivations.get(key)
        if d is None:
            expr = key[3:].strip()
            d = {'expr': expr}
            tree = None
            if variation_info:
                d['why'] = 'it depends on a variation'
            else:
                try:
                    tree = op_tree(expr, self._leaf)
                except NotTraceable as e:
                    d['why'] = str(e)
            if tree is not None:
                d['tree'] = tree
                named, why = as_dapper(tree)
                d.update({'dapper': named} if named else {'dapper_why': why})
                names = [x['name'] for x in leaves(tree) if x['k'] == 'var']
            else:
                names = sorted(set(re.findall(r'[A-Za-z_][A-Za-z0-9_]*', expr)))
            d['state'] = 'derived' if all(n in self.traced for n in names) else 'derived-open'
            self.derivations[key] = d
        tree = d.get('tree')
        if tree is not None:
            # The tree computes in its own order (100 * (a / b) as 100 * a / b);
            # within float rounding it is the evaluator's number, which it shows.
            try:
                value = self.processor.evaluate_expression(d['expr'])
            except Exception:
                value = None
            if (isinstance(value, (int, float)) and not isinstance(value, bool)
                    and isinstance(tree['value'], (int, float))
                    and math.isclose(tree['value'], value, rel_tol=1e-9)):
                tree['value'] = value
        # The tree is shown only when it gives the number the builder printed.
        if tree is not None and self.processor.format_value(tree['value'], fmt) != display:
            print(f'  WARNING: {{{{{key}}}}}: its operand tree gives '
                  f'{self.processor.format_value(tree["value"], fmt)!r}, the page prints {display!r}; '
                  'its operands are not shown')
            for k in ('tree', 'dapper', 'dapper_why'):
                d.pop(k, None)
            d['why'] = 'its operand tree does not give the printed number'
        return d['state']

    # ── doors on traced tables and figures ───────────────────────────────

    def _file_handle(self, path: Optional[Path]) -> Optional[str]:
        from .evidence import sha256_file

        if path is None or self.evidence is None or not path.is_file():
            return None
        sha = sha256_file(path)
        return self.evidence.files_by_sha256.get(sha) if sha else None

    def mark_tables(self, md: str, tables: dict, src_dir: Path) -> str:
        """Expand each `{{tab:id}}` whose file is traced, with a mark in its
        first header cell that add_doors turns into the door."""
        if not self.review:
            return md

        def sub(m: re.Match) -> str:
            entry = tables.get(m.group(1))
            if entry is None or not entry.source:
                return m.group(0)
            path = Path(entry.source)
            path = path if path.is_absolute() else src_dir / path
            handle = self._file_handle(path)
            expanded = expand_table_tokens(m.group(0), tables, src_dir) if handle else m.group(0)
            if expanded == m.group(0):
                return m.group(0)
            mark = f'\x05D{len(self._pending_tables)}\x05'
            self._pending_tables.append(handle)
            first, sep, rest = expanded.partition('\n')
            lead = re.match(r'[ \t]*\|?[ \t]*', first).end()   # the mark opens the cell's text
            return first[:lead] + mark + first[lead:] + sep + rest

        return _TAB_TOKEN_RE.sub(sub, md)

    def add_doors(self, html: str, figure_sources: dict[str, Path]) -> str:
        if not self.review:
            return html

        def door(what: str, handle: str) -> str:
            self.doors.append((what, handle))
            label = 'Table' if what == 'table' else 'Figure'
            return (f'<button type="button" class="trace-btn" data-file="{_attr(handle)}" '
                    f'data-what="{what}">{label}: where it came from</button>')

        def table(m: re.Match) -> str:
            handle = self._pending_tables[int(m.group(1))]
            return (door('table', handle) + f'\n<table class="md-table" data-file="{_attr(handle)}">'
                    '\n<thead><tr>\n<th>')

        def figure(m: re.Match) -> str:
            src = _html.unescape(m.group(1) or m.group(2) or '')
            source = figure_sources.get(src[len('figures/'):]) if src.startswith('figures/') else None
            handle = self._file_handle(source)
            return m.group(0) + door('figure', handle) if handle else m.group(0)

        html = _TABLE_MARK_RE.sub(table, html)
        html = re.sub('\x05D\\d+\x05', '', html)   # a mark that did not open a table
        return _FIGURE_RE.sub(figure, html)

    # ── what the page carries ────────────────────────────────────────────

    def side_html(self, toc_html: str) -> str:
        """The block under Contents: the Numbers legend, the summary lines
        and the View switch."""
        objects = self.evidence.objects
        rows = ''.join(
            f'<li><button type="button" data-focus="{k}" aria-pressed="false">'
            f'<span class="ev-dot {k}"></span><span class="n">{self.states[k]}</span>{label}</button></li>'
            for k, label in _STATE_LABELS if self.states[k]
        )
        n_fig = sum(1 for what, _ in self.doors if what == 'figure')
        n_tab = sum(1 for what, _ in self.doors if what == 'table')
        note = f'{_plural(n_fig, "figure", "figures")} and {_plural(n_tab, "table", "tables")} traced'
        cited = set(self.var_handles) | {h for h in self.chips if objects[h].get('kind') == 'claim'}
        accounts = []
        for h in [*self.var_handles, *self.chips]:
            obj = objects.get(h, {})
            acc = h if obj.get('kind') == 'account' else obj.get('account') if obj.get('kind') == 'claim' else None
            if (acc and acc not in accounts and isinstance(objects.get(acc), dict)
                    and objects[acc].get('kind') == 'account'):
                accounts.append(acc)
        claims = []
        for acc in accounts:
            claims += [c for c in objects[acc].get('claims') or [] if c not in claims]
        if claims:
            uncited = [c for c in claims if c not in cited]
            note += (f'<br>{_plural(len(claims), "claim", "claims")}, '
                     + (f'{len(uncited)} not cited here' if uncited else 'all cited here'))
        checked = ' checked' if self.mode == 'references' else ''
        side = (
            '<div class="ev-side"><div class="review-only">'
            + (f'<h3>Numbers</h3><ul class="ev-legend">{rows}</ul>' if rows else '')
            + f'<p class="ev-side-note">{note}</p></div>'
            '<h3>View</h3><div class="seg" role="group" aria-label="View">'
            '<button type="button" data-view="review" aria-pressed="true">Review</button>'
            '<button type="button" data-view="publication" aria-pressed="false">Publication</button></div>'
            f'<label class="ev-side-opt"><input type="checkbox" id="dapper-in-refs"{checked}> '
            'List DAPPER citations in the references</label></div>'
        )
        if toc_html.endswith('</nav>'):
            return toc_html[:-len('</nav>')] + side + '</nav>'
        return f'<nav class="toc">{side}</nav>'

    def payload(self, author: str, year: str) -> dict:
        from .evidence import embedded_objects, leaves, reference_entry

        roots = [*self.var_handles, *self.chips, *(h for _, h in self.doors)]
        for d in self.derivations.values():
            if 'tree' in d:
                roots += [x['handle'] for x in leaves(d['tree']) if x.get('handle')]
        objects = embedded_objects(self.evidence.objects, roots)
        return {
            'author': author,
            'year': year,
            'mode': self.mode,
            'objects': objects,
            'derivations': self.derivations,
            'references': {h: reference_entry(h, objects[h]) for h in self.chips},
        }

    def number_references(self, html: str, n_bib: int, author: str, year: str) -> tuple[str, str]:
        """(html with each \\dapper{} numbered after the BibTeX entries, the list items)."""
        from .evidence import reference_entry

        # Inside an attribute (an image's alt text) the number is plain text.
        html = re.sub(r'alt="[^"]*"', lambda m: re.sub(
            '\x01DREF(\\d+)\x01', lambda k: f' [{n_bib + int(k.group(1)) + 1}]', m.group(0)), html)
        items = []
        for i, handle in enumerate(self.refs):
            n = n_bib + i + 1
            e = reference_entry(handle, self.evidence.objects[handle])
            html = html.replace(
                f'\x01DREF{i}\x01',
                f' [<a class="cite" href="#ref-dapper-{n}" title="{_attr(handle)}">{n}</a>]')
            body = f'<span class="bib-author">{_html.escape(author)}</span>. ' if author else ''
            body += (f'<span class="bib-title">{_html.escape(e["title"])}</span> '
                     f'DAPPER {_html.escape(e["kind"])}, <code>{_html.escape(e["id"])}</code>')
            body += f' ({_html.escape(year)}).' if year else '.'
            items.append(f'<li class="dapper-ref" id="ref-dapper-{n}" value="{n}">'
                         f'<span class="bib-number">[{n}]</span><span class="bib-body">{body}</span></li>')
        return html, '\n'.join(items)

    def report(self) -> None:
        if self.no_evidence:
            print(f'  WARNING: {len(self.no_evidence)} \\dapper{{}} citation(s) dropped: '
                  'the manifest names no `evidence:` file')
        for handle in dict.fromkeys(self.unknown):
            print(f'  WARNING: \\dapper{{{handle}}} dropped: not in the evidence file')
        if self.mode == 'references' and not self.review and self.refs:
            print(f'  {len(self.refs)} DAPPER citation(s) listed in the references')


def _render_header_html(manifest: Manifest, title: str) -> str:
    return ('<header class="paper-header">\n'
            f'        <div id="top" class="paper-title">{title}</div>\n'
            f'        {_render_authors_html(manifest)}\n'
            f'        {_render_affiliations_html(manifest)}\n'
            '      </header>')


def _render_authors_html(manifest: Manifest) -> str:
    meta = manifest.metadata
    if not meta.authors:
        return ''
    parts = []
    for a in meta.authors:
        sup = ''
        if a.affiliations:
            sup = '<sup>' + ','.join(str(x) for x in a.affiliations) + '</sup>'
        parts.append(f'<span class="author">{a.name}{sup}</span>')
    return '<div class="authors">' + ' '.join(parts) + '</div>'


def _render_affiliations_html(manifest: Manifest) -> str:
    aff = manifest.metadata.affiliations
    if not aff:
        return ''
    items = []
    for num, info in sorted(aff.items()):
        if isinstance(info, dict):
            parts = [info.get('department'), info.get('institution'), info.get('address')]
            text = ', '.join(p for p in parts if p)
        else:
            text = str(info)
        items.append(f'<li><sup>{num}</sup> {text}</li>')
    return '<ol class="affiliations">' + ''.join(items) + '</ol>'


class CitationCollector:
    """Assigns numbers to bib keys in first-appearance order during rendering."""

    def __init__(self, bib_entries: dict[str, BibEntry]):
        self.bib_entries = bib_entries
        self.order: list[str] = []  # keys in the order they were first seen
        self._numbers: dict[str, int] = {}

    def resolve(self, key: str) -> tuple:
        """(number_int_or_None, href_str_or_None) for a cite key."""
        # Auto-number keys, even if missing from the bib (renders as '?')
        if key not in self._numbers and key in self.bib_entries:
            self._numbers[key] = len(self.order) + 1
            self.order.append(key)
        if key in self._numbers:
            return (self._numbers[key], f'#ref-{key}')
        return (None, None)

    def render_bibliography_html(self) -> str:
        if not self.order:
            return ''
        items = []
        for i, key in enumerate(self.order, start=1):
            items.append(render_entry_html(self.bib_entries[key], i))
        return (
            '<section class="paper-section" id="references">'
            '<h1 id="references">References</h1>'
            '<ol class="references">'
            + '\n'.join(items)
            + '</ol></section>'
        )


def _make_resolve_ref(labels: dict[str, tuple[str, int]]):
    """Build a (key) -> (display, href) callable for md_to_html's resolve_ref."""
    def _resolve(key: str) -> tuple:
        if key in labels:
            # Return the number alone (hyperlinked), matching LaTeX \ref, which
            # emits just the number. The prose supplies the noun ("Section",
            # "Figure"), so returning "Section N" here would double it.
            _, num = labels[key]
            return f'{num}', f'#{key}'
        return key, f'#{key}'
    return _resolve


def _render_section_html(body: str, title: Optional[str] = None) -> str:
    if title:
        return f'<section class="paper-section"><h1>{title}</h1>\n{body}\n</section>'
    return f'<section class="paper-section">{body}</section>'


_DAPPER_IN_HEADING_RE = re.compile(
    r'<span class="dapper-ref-wrap">.*?</span>'
    r'|\s*\[<a class="cite" href="#ref-dapper-\d+"[^>]*>\d+</a>\]', re.S)
_HEADING_RE = __import__('re').compile(
    r'<h([1-4])\s+id="([^"]+)">(.*?)</h\1>',
    __import__('re').DOTALL,
)


def _extract_toc(sections_html: str) -> list[dict]:
    """Walk the combined sections HTML and extract headings for the sidebar TOC."""
    toc = []
    for m in _HEADING_RE.finditer(sections_html):
        level = int(m.group(1))
        slug = m.group(2)
        raw_title = m.group(3)
        # Strip HTML tags for TOC display (keeps math readable as plain text)
        import re as _re
        if 'dapper-ref-wrap' in raw_title or '#ref-dapper-' in raw_title:
            # \dapper{} in a heading: its chip, or its number in a
            # publication's references, is no part of the Contents entry
            raw_title = _DAPPER_IN_HEADING_RE.sub('', raw_title)
        clean = _re.sub(r'<[^>]+>', '', raw_title).strip()
        toc.append({'level': level, 'slug': slug, 'title': clean})
    return toc


def _render_toc_html(toc: list[dict]) -> str:
    if not toc:
        return ''
    items = []
    for entry in toc:
        indent_class = f'toc-h{entry["level"]}'
        items.append(
            f'<li class="{indent_class}">'
            f'<a href="#{entry["slug"]}">{entry["title"]}</a>'
            f'</li>'
        )
    return '<nav class="toc"><h3>Contents</h3><ul>' + ''.join(items) + '</ul></nav>'


INDEX_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>{title}</title>
<script src="https://cdn.tailwindcss.com"></script>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.css"/>
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.js"></script>
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/contrib/auto-render.min.js"></script>
<style>
  :root {
    --border: 214 32% 91%;
    --muted: 220 14% 96%;
    --muted-foreground: 220 9% 46%;
    --accent: 221 83% 53%;
  }
  #variation-panel {
    position: fixed; top: 0; right: -350px;
    width: 350px; height: 100%;
    background: white; border-left: 1px solid #e2e8f0;
    z-index: 200; transition: right 0.3s; padding: 2rem;
    overflow-y: auto; box-shadow: -4px 0 6px -1px rgb(0 0 0 / 0.1);
  }
  #variation-panel.open { right: 0; }
  .gear-btn {
    position: fixed; top: 1.5rem; right: 1.5rem;
    z-index: 210; cursor: pointer; font-size: 1.5rem;
    color: #64748b; transition: transform 0.3s;
  }
  .gear-btn:hover { transform: rotate(90deg); color: #0f172a; }
  .variation-group { margin-bottom: 1.5rem; padding-bottom: 1rem; border-bottom: 1px solid #f1f5f9; }
  .variation-group h4 { margin-bottom: 0.5rem; color: #475569; font-size: 0.75rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; }
  .var-select { width: 100%; padding: 0.5rem; border: 1px solid #e2e8f0; border-radius: 0.375rem; background: white; font-size: 0.875rem; }
  .var-has-variations { border-bottom: 1px dashed #3b82f6; cursor: help; }

  body {
    font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    color: #111827;
    margin: 0;
    padding: 0;
    line-height: 1.65;
  }
  .layout {
    display: grid;
    grid-template-columns: 240px minmax(0, 820px) 0px;
    gap: 2rem;
    justify-content: center;  /* keep columns centered regardless of panel state */
    max-width: 1480px;
    margin: 0 auto;
    padding: 2rem 1.5rem 6rem;
    /* Material-style ease-in-out for the column-width shift */
    transition: grid-template-columns .45s cubic-bezier(0.4, 0, 0.2, 1);
  }
  .layout.prov-open {
    grid-template-columns: 240px minmax(0, 1fr) 380px;
  }
  @media (max-width: 900px) {
    .layout { grid-template-columns: 1fr; justify-content: stretch; }
    .toc { position: static !important; max-height: none !important; }
    .layout.prov-open { grid-template-columns: 1fr; }
    .provenance-panel { display: none !important; }
  }
  .toc {
    position: sticky;
    top: 1.5rem;
    align-self: start;
    max-height: calc(100vh - 3rem);
    overflow-y: auto;
    font-size: .85rem;
    padding-right: .5rem;
    border-right: 1px solid hsl(var(--border));
  }
  .toc h3 {
    font-size: .75rem;
    text-transform: uppercase;
    letter-spacing: .1em;
    color: hsl(var(--muted-foreground));
    margin: 0 0 .75rem 0;
    font-weight: 600;
  }
  .toc ul { list-style: none; padding: 0; margin: 0; }
  .toc li { margin: .15rem 0; }
  .toc li a {
    display: block;
    padding: .15rem .5rem;
    border-radius: .25rem;
    color: #374151;
    transition: background .1s, color .1s;
  }
  .toc li a:hover { background: hsl(var(--muted)); color: hsl(var(--accent)); text-decoration: none; }
  .toc li a.active { background: color-mix(in srgb, hsl(var(--accent)) 12%, transparent); color: hsl(var(--accent)); font-weight: 500; }
  .toc-h1 a { font-weight: 600; }
  .toc-h2 { padding-left: 0.75rem; }
  .toc-h3 { padding-left: 1.75rem; font-size: .8rem; }
  .toc-h4 { padding-left: 2.5rem; font-size: .75rem; color: hsl(var(--muted-foreground)); }
  /* Qualify with .content because Tailwind Play CDN injects preflight AFTER
     the page's <style>, resetting bare `h1 { ... }` rules. Higher specificity
     (class selector) beats Tailwind's element selector. */
  .content h1, .content h2, .content h3, .content h4 {
    font-weight: 700; line-height: 1.25; color: #0f172a;
  }
  /* Paper title: a distinct element, centered, larger. Not a section heading. */
  .paper-title {
    font-size: 2.25rem; font-weight: 700; line-height: 1.2;
    letter-spacing: -0.015em; color: #0f172a;
    text-align: center; margin: 0 0 1.25rem 0;
  }
  /* Section and subsection headings: left-aligned, sized for in-document use. */
  .content h1 {
    font-size: 1.875rem; margin-top: 3rem; margin-bottom: 1rem;
    letter-spacing: -0.01em;
  }
  .content h2 {
    font-size: 1.5rem; margin-top: 2.5rem; margin-bottom: .75rem;
    letter-spacing: -0.005em;
  }
  .content h3 { font-size: 1.25rem; margin-top: 2rem; margin-bottom: .5rem; font-weight: 600; }
  .content h4 { font-size: 1.05rem; margin-top: 1.5rem; margin-bottom: .4rem; font-weight: 600; color: #334155; }
  .toc h3 {
    font-size: .75rem; text-transform: uppercase; letter-spacing: .1em;
    color: hsl(var(--muted-foreground)); margin: 0 0 .75rem 0; font-weight: 600;
  }
  .abstract h2 {
    border: none; font-size: 1rem; text-transform: uppercase;
    letter-spacing: .08em; margin: 0 0 .5rem 0; padding: 0;
    font-weight: 700; color: hsl(var(--muted-foreground));
  }
  .paper-section { margin-top: 3rem; }
  .paper-section:first-of-type { margin-top: 0; }
  .paper-section > h1:first-child,
  .paper-section > h2:first-child { margin-top: 0; }
  .abstract,
  .content p,
  .content li,
  .content figcaption,
  .content th,
  .content td {
    text-align: justify;
    text-justify: inter-word;
  }
  p { margin: .75rem 0; }
  a { color: hsl(var(--accent)); text-decoration: none; }
  a:hover { text-decoration: underline; }
  code { background: hsl(var(--muted)); padding: 0.1rem 0.35rem; border-radius: .25rem; font-size: 0.9em; }
  pre { background: hsl(var(--muted)); padding: 1rem; border-radius: .5rem; overflow-x: auto; }
  blockquote { border-left: 3px solid hsl(var(--border)); padding-left: 1rem; color: hsl(var(--muted-foreground)); margin: 1rem 0; }
  /* Prose lists. Scoped to .paper-section so Tailwind's preflight (which resets
     list-style/padding) is overridden for body content without touching the
     TOC, references, or provenance lists that intentionally have no markers. */
  .paper-section ul, .paper-section ol { margin: 1rem 0; padding-left: 1.6rem; }
  .paper-section ul { list-style: disc; }
  .paper-section ol { list-style: decimal; }
  .paper-section li { margin: .35rem 0; padding-left: .2rem; }
  .paper-section li::marker { color: hsl(var(--muted-foreground)); }
  figure { margin: 3rem 0; text-align: center; }
  figure img { display: inline-block; max-width: 100%; border-radius: .5rem; box-shadow: 0 1px 3px rgba(0,0,0,0.1); }
  figure figcaption, .figure-html .caption, .figure-pdf .caption {
    font-size: .9rem; color: hsl(var(--muted-foreground)); margin-top: 1rem;
    text-align: center; padding: 0 1rem; line-height: 1.5;
  }
  .figure-html, .figure-pdf { margin: 3rem 0; }
  /* Interactive (Plotly / HTML) figures. The embedded figure uses
     postMessage to tell the parent its natural height; parent resizes the
     iframe to match. 420px is a reasonable fallback while the message is
     in flight. */
  iframe.interactive-fig {
    display: block; 
    width: 100%;
    border: 1px solid hsl(var(--border));
    border-radius: .5rem;
    background: white;
    transition: height .2s ease-out;
  }

  /* Expand-to-modal button — injected onto every figure at runtime. */
  figure.figure-img, figure.figure-html, .figure-pdf { position: relative; }
  .fig-expand-btn {
    position: absolute; top: .5rem; right: .5rem; z-index: 5;
    width: 2rem; height: 2rem;
    display: flex; align-items: center; justify-content: center;
    border: 1px solid hsl(var(--border));
    background: rgba(255, 255, 255, .9);
    border-radius: .375rem;
    cursor: pointer;
    color: #475569;
    opacity: 0; transition: opacity .15s, color .15s, background .15s;
    backdrop-filter: blur(4px);
  }
  figure.figure-img:hover .fig-expand-btn,
  figure.figure-html:hover .fig-expand-btn,
  .figure-pdf:hover .fig-expand-btn { opacity: 1; }
  .fig-expand-btn:hover { color: hsl(var(--accent)); background: white; }
  .fig-expand-btn svg { width: 1rem; height: 1rem; }

  /* Modal overlay + dialog */
  .fig-modal-backdrop {
    position: fixed; inset: 0; z-index: 100;
    background: rgba(15, 23, 42, .6);
    display: none;
    align-items: center; justify-content: center;
    padding: 2rem;
    opacity: 0; transition: opacity .2s ease;
  }
  .fig-modal-backdrop.visible { display: flex; opacity: 1; }
  .fig-modal {
    background: white;
    border-radius: .75rem;
    box-shadow: 0 25px 50px -12px rgba(0,0,0,.5);
    width: min(95vw, 1600px);
    height: min(92vh, 1100px);
    display: flex; flex-direction: column;
    overflow: hidden;
    transform: scale(.97); transition: transform .2s ease;
  }
  .fig-modal-backdrop.visible .fig-modal { transform: none; }
  .fig-modal-head {
    display: flex; align-items: center; justify-content: space-between;
    padding: .75rem 1rem;
    border-bottom: 1px solid hsl(var(--border));
    flex: 0 0 auto;
  }
  .fig-modal-caption {
    font-size: .85rem; color: hsl(var(--muted-foreground));
    margin: 0; padding-right: 1rem;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .fig-modal-close {
    background: none; border: none; cursor: pointer;
    width: 2rem; height: 2rem;
    display: flex; align-items: center; justify-content: center;
    border-radius: .375rem; color: #475569; flex: 0 0 auto;
  }
  .fig-modal-close:hover { background: hsl(var(--muted)); color: #0f172a; }
  .fig-modal-body {
    flex: 1 1 auto; min-height: 0;
    padding: 1rem;
    display: flex; align-items: center; justify-content: center;
    overflow: auto;
    background: #fafafa;
  }
  .fig-modal-body img {
    max-width: 100%; max-height: 100%; object-fit: contain;
    border-radius: .25rem;
  }
  .fig-modal-body iframe, .fig-modal-body embed {
    width: 100%; height: 100%;
    border: 1px solid hsl(var(--border)); border-radius: .25rem;
    background: white;
  }
  p + figure, figure + p { margin-top: 2.5rem; }
  p + .figure-html, p + .figure-pdf { margin-top: 2.5rem; }
  .figure-html + p, .figure-pdf + p { margin-top: 2.5rem; }
  .md-table { width: 100%; border-collapse: collapse; margin: 1rem 0; font-size: .9rem; }
  .md-table th, .md-table td { border: 1px solid hsl(var(--border)); padding: .4rem .6rem; text-align: left; }
  .md-table thead th { background: hsl(var(--muted)); font-weight: 600; }
  .md-table tr:nth-child(even) td { background: color-mix(in srgb, hsl(var(--muted)) 50%, white); }

  /* Variable styling (inline, in prose) */
  .var {
    background: color-mix(in srgb, hsl(var(--accent)) 10%, transparent);
    padding: 0.05rem 0.25rem;
    border-radius: .25rem;
    font-variant-numeric: tabular-nums;
    cursor: default;
  }
  .var.var-has-provenance { cursor: help; text-decoration: underline dotted; text-underline-offset: 3px; }
  .var.var-active {
    background: color-mix(in srgb, hsl(var(--accent)) 30%, transparent);
    outline: 2px solid hsl(var(--accent));
    outline-offset: 1px;
  }
  .var.var-undefined {
    background: color-mix(in srgb, #ef4444 20%, transparent);
    color: #991b1b;
  }
  a.cite { color: hsl(var(--accent)); text-decoration: none; padding: 0 .1rem; }
  a.cite:hover { text-decoration: underline; }
  .cite-missing { color: #991b1b; }
  .ref { color: hsl(var(--accent)); font-style: italic; }
  ol.references { list-style: none; padding-left: 0; counter-reset: none; }
  ol.references li {
    display: grid; grid-template-columns: 2.5rem 1fr; gap: .25rem;
    padding: .5rem 0; border-bottom: 1px solid hsl(var(--border));
    font-size: .9rem;
  }
  ol.references li:target {
    background: color-mix(in srgb, hsl(var(--accent)) 12%, transparent);
    margin: 0 -1rem; padding: .5rem 1rem;
    border-radius: .25rem;
  }
  ol.references .bib-number { color: hsl(var(--muted-foreground)); font-variant-numeric: tabular-nums; }
  ol.references .bib-title { font-weight: 500; }
  ol.references .bib-venue { color: hsl(var(--muted-foreground)); }

  /* Provenance side panel. Kept in DOM so the grid transitions smoothly from
     0 → 380px for the third column. overflow:hidden clips the content while
     the column width is small. */
  .provenance-panel {
    position: sticky;
    top: 1.5rem;
    align-self: start;
    max-height: calc(100vh - 3rem);
    overflow: hidden auto;
    padding: 1.25rem 1rem 1rem 1rem;
    border-left: 1px solid hsl(var(--border));
    font-size: .875rem;
    line-height: 1.5;
    opacity: 0;
    visibility: hidden;
    transform: translateX(16px);
    transition:
      opacity .35s cubic-bezier(0.4, 0, 0.2, 1),
      transform .45s cubic-bezier(0.4, 0, 0.2, 1),
      visibility 0s linear .45s;
  }
  .layout.prov-open .provenance-panel {
    opacity: 1;
    visibility: visible;
    transform: none;
    /* Delay the fade-in slightly so the column widens first, then content
       eases in — feels like one coordinated motion. */
    transition:
      opacity .35s cubic-bezier(0.4, 0, 0.2, 1) .12s,
      transform .45s cubic-bezier(0.4, 0, 0.2, 1) .08s,
      visibility 0s;
  }
  .prov-head { display: flex; align-items: baseline; justify-content: space-between; margin-bottom: 1rem; }
  .prov-title {
    font-size: .75rem; text-transform: uppercase; letter-spacing: .1em;
    color: hsl(var(--muted-foreground)); font-weight: 600; margin: 0;
  }
  .prov-close {
    background: none; border: none; cursor: pointer;
    color: hsl(var(--muted-foreground)); font-size: 1.25rem; line-height: 1;
    padding: .125rem .5rem; border-radius: .25rem;
  }
  .prov-close:hover { background: hsl(var(--muted)); color: #0f172a; }
  .prov-graph { display: flex; flex-direction: column; align-items: stretch; gap: .25rem; margin-bottom: 1rem; }
  .prov-node {
    border: 1px solid hsl(var(--border)); border-radius: .5rem;
    padding: .6rem .75rem; background: white;
    transition: border-color .15s;
  }
  .prov-node:hover { border-color: color-mix(in srgb, hsl(var(--accent)) 50%, hsl(var(--border))); }
  .prov-node .prov-label {
    display: block; font-size: .65rem; text-transform: uppercase;
    letter-spacing: .08em; color: hsl(var(--muted-foreground));
    font-weight: 600; margin-bottom: .25rem;
  }
  .prov-node.inputs { background: color-mix(in srgb, #60a5fa 10%, white); border-color: color-mix(in srgb, #60a5fa 30%, hsl(var(--border))); }
  .prov-node.command { background: color-mix(in srgb, #f59e0b 10%, white); border-color: color-mix(in srgb, #f59e0b 30%, hsl(var(--border))); font-family: ui-monospace, SFMono-Regular, monospace; font-size: .8rem; word-break: break-word; }
  .prov-node.output { background: color-mix(in srgb, #16a34a 10%, white); border-color: color-mix(in srgb, #16a34a 35%, hsl(var(--border))); }
  .prov-node ul { list-style: none; padding: 0; margin: 0; }
  .prov-node li { padding: .1rem 0; font-family: ui-monospace, SFMono-Regular, monospace; font-size: .8rem; word-break: break-word; }
  .prov-node li + li { border-top: 1px dashed hsl(var(--border)); margin-top: .25rem; padding-top: .35rem; }
  .prov-arrow {
    display: flex; align-items: center; justify-content: center;
    color: hsl(var(--muted-foreground)); font-size: 1.25rem; line-height: 1;
    height: 1.25rem;
  }
  .prov-output-name { font-family: ui-monospace, SFMono-Regular, monospace; font-size: .85rem; font-weight: 600; }
  .prov-output-value {
    display: inline-block; margin-left: .5rem; padding: .05rem .35rem;
    background: hsl(var(--muted)); border-radius: .25rem;
    font-family: ui-monospace, SFMono-Regular, monospace; font-variant-numeric: tabular-nums;
  }
  .prov-description {
    font-size: .85rem; color: hsl(var(--muted-foreground));
    margin: 0 0 1rem 0;
  }
  .prov-updated {
    font-size: .75rem; color: hsl(var(--muted-foreground));
    text-align: right; margin: .75rem 0 0 0;
    font-variant-numeric: tabular-nums;
  }
  .prov-empty {
    color: hsl(var(--muted-foreground)); font-style: italic;
    padding: 1rem; text-align: center;
  }

  .paper-header {
    margin-bottom: 2rem; border-bottom: 1px solid hsl(var(--border));
    padding-bottom: 1.5rem; text-align: center;
  }
  .authors { margin-top: 1rem; font-size: 1rem; }
  .author { margin: 0 .5rem; }
  .affiliations { font-size: .85rem; color: hsl(var(--muted-foreground)); padding-left: 1.5rem; margin-top: .5rem; }
  .abstract { background: hsl(var(--muted)); padding: 1.25rem; border-radius: .5rem; margin: 1.5rem 0; }
  .notice { text-align: center; font-style: italic; font-size: .875em; margin: 1.5rem 0; }
  hr { border: 0; border-top: 1px solid hsl(var(--border)); margin: 2rem 0; }
  iframe { background: white; }
</style>
</head>
<body>
  <div class="layout">
    {toc_html}
    <div id="variation-panel">
      <div class="prov-head">
        <h3 class="prov-title">Variations</h3>
        <button class="prov-close" type="button" onclick="toggleVariationPanel()">&times;</button>
      </div>
      <div id="variation-controls"></div>
    </div>
    <div class="gear-btn" onclick="toggleVariationPanel()" title="Settings">&#9881;</div>
    <div class="content">
      {header_html}

      {abstract_html}

      <main>
        {notice_html}
        {sections_html}
      </main>
    </div>
    <aside class="provenance-panel" id="provenance-panel" aria-hidden="true">
      <div class="prov-head">
        <h3 class="prov-title">Provenance</h3>
        <button class="prov-close" type="button" aria-label="Close provenance panel">&times;</button>
      </div>
      <div id="prov-body"></div>
    </aside>
  </div>

  <!-- Figure expand-to-modal dialog (shared by all figures) -->
  <div id="fig-modal-backdrop" class="fig-modal-backdrop" role="dialog" aria-modal="true" aria-hidden="true">
    <div class="fig-modal" role="document">
      <div class="fig-modal-head">
        <p class="fig-modal-caption" id="fig-modal-caption"></p>
        <button type="button" class="fig-modal-close" id="fig-modal-close" aria-label="Close figure">&times;</button>
      </div>
      <div class="fig-modal-body" id="fig-modal-body"></div>
    </div>
  </div>

  <script>
    // KaTeX auto-render with our template's \\newcommand macros wired in
    const katexMacros = {katex_macros_json};
    document.addEventListener("DOMContentLoaded", function () {
      renderMathInElement(document.body, {
        delimiters: [
          {left: "$$", right: "$$", display: true},
          {left: "\\\\[", right: "\\\\]", display: true},
          {left: "$", right: "$", display: false},
          {left: "\\\\(", right: "\\\\)", display: false}
        ],
        macros: katexMacros,
        throwOnError: false,
        strict: "ignore"
      });
    });

    // Provenance side panel: click a variable to render its graph.
    const layout = document.querySelector(".layout");
    const panel = document.getElementById("provenance-panel");
    const panelBody = document.getElementById("prov-body");
    const panelClose = panel.querySelector(".prov-close");
    let activeVar = null;

    function escapeHtml(s) {
      return String(s).replace(/[&<>"']/g, c => ({
        "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
      })[c]);
    }

    function renderProvenance(data, varName, varFmt, displayValue) {
      const label = varFmt ? `${varName}:${varFmt}` : varName;
      const inputs = data.data && data.data.length ? data.data : [];
      const fullName = escapeHtml(label);
      const parts = [];

      // 1. Description as muted text (no background card)
      if (data.description) {
        parts.push(`<p class="prov-description">${escapeHtml(data.description)}</p>`);
      }

      // 2. Graph: inputs -> command -> output variable
      let graphHtml = '<div class="prov-graph">';
      if (inputs.length) {
        graphHtml += '<div class="prov-node inputs">';
        graphHtml += '<span class="prov-label">inputs</span>';
        graphHtml += '<ul>' + inputs.map(d => `<li>${escapeHtml(d)}</li>`).join("") + '</ul>';
        graphHtml += '</div>';
        graphHtml += '<div class="prov-arrow">&#8595;</div>';
      } else if (data.source) {
        graphHtml += '<div class="prov-node inputs">';
        graphHtml += '<span class="prov-label">source</span>';
        graphHtml += `<ul><li>${escapeHtml(data.source)}</li></ul>`;
        graphHtml += '</div>';
        graphHtml += '<div class="prov-arrow">&#8595;</div>';
      }
      if (data.command) {
        graphHtml += '<div class="prov-node command">';
        graphHtml += '<span class="prov-label">command</span>';
        graphHtml += escapeHtml(data.command);
        graphHtml += '</div>';
        graphHtml += '<div class="prov-arrow">&#8595;</div>';
      }
      graphHtml += '<div class="prov-node output">';
      graphHtml += '<span class="prov-label">variable</span>';
      graphHtml += `<span class="prov-output-name">${fullName}</span>`;
      graphHtml += `<span class="prov-output-value">${escapeHtml(displayValue)}</span>`;
      graphHtml += '</div></div>';
      parts.push(graphHtml);

      // 3. Updated timestamp right-aligned under the graph
      if (data.updated) {
        parts.push(`<p class="prov-updated">updated ${escapeHtml(data.updated)}</p>`);
      }
      // 4. An imported variable names the manifest that defines it; its
      // paths above are relative to that manifest.
      if (data.origin) {
        parts.push(`<p class="prov-updated">imported from ${escapeHtml(data.origin)}</p>`);
      }

      panelBody.innerHTML = parts.join("");
    }

    function openProvenance(target) {
      if (activeVar) activeVar.classList.remove("var-active");
      activeVar = target;
      target.classList.add("var-active");
      try {
        const data = JSON.parse(target.dataset.provenance);
        renderProvenance(data, target.dataset.var, target.dataset.fmt || "", target.textContent);
        layout.classList.add("prov-open");
        panel.setAttribute("aria-hidden", "false");
      } catch (err) { console.error(err); }
    }

    function closeProvenance() {
      if (activeVar) {
        activeVar.classList.remove("var-active");
        activeVar = null;
      }
      layout.classList.remove("prov-open");
      panel.setAttribute("aria-hidden", "true");
    }

    document.body.addEventListener("click", (e) => {
      const target = e.target.closest(".var.var-has-provenance");
      if (target) {
        e.preventDefault();
        if (activeVar === target) {
          closeProvenance();
        } else {
          openProvenance(target);
        }
        return;
      }
      // Ignore clicks inside the panel itself
      if (e.target.closest(".provenance-panel")) return;
    });

    panelClose.addEventListener("click", closeProvenance);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeProvenance();
    });

    // Auto-resize interactive (Plotly / HTML) figures. Each embedded .html
    // figure has a tiny script injected at build time that posts its
    // content's scrollHeight back to us via postMessage. Works around
    // Chrome's file:// same-origin restrictions on contentDocument reads.
    window.addEventListener("message", (e) => {
      if (!e || !e.data || typeof e.data.latexBuilderFigureHeight !== "number") return;
      const h = e.data.latexBuilderFigureHeight;
      
      document.querySelectorAll("iframe.interactive-fig").forEach(iframe => {
        if (iframe.contentWindow === e.source) {
          // Get the current height of the iframe
          const currentHeight = parseInt(iframe.style.height) || 0;
          
          // Circuit breaker: Only resize if the difference is greater than 5 pixels.
          // This prevents infinite loops caused by minor fractional pixel adjustments.
          if (Math.abs(currentHeight - h) > 5) {
            iframe.style.height = h + "px"
        }}
      });
    });

    // Expand-to-modal for every figure. Adds a corner button on each
    // .figure-img / .figure-html / .figure-pdf; clicking opens a large modal
    // that mirrors the figure's content (img/iframe/embed) at viewport scale.
    document.addEventListener("DOMContentLoaded", () => {
      const expandIcon = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9V4h5M16 9V4h-5M4 11v5h5M16 11v5h-5"/></svg>`;
      const figures = document.querySelectorAll(".figure-img, .figure-html, .figure-pdf");
      figures.forEach((fig) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "fig-expand-btn";
        btn.setAttribute("aria-label", "Expand figure");
        btn.title = "Expand";
        btn.innerHTML = expandIcon;
        btn.addEventListener("click", (e) => {
          e.preventDefault();
          openFigureModal(fig);
        });
        fig.appendChild(btn);
      });

      const backdrop = document.getElementById("fig-modal-backdrop");
      const body = document.getElementById("fig-modal-body");
      const caption = document.getElementById("fig-modal-caption");
      const closeBtn = document.getElementById("fig-modal-close");

      function openFigureModal(fig) {
        body.innerHTML = "";
        // Prefer iframe (interactive), then img, then embed (pdf)
        const iframe = fig.querySelector("iframe");
        const img = fig.querySelector("img");
        const embed = fig.querySelector("embed");
        let node;
        if (iframe) {
          node = document.createElement("iframe");
          node.src = iframe.getAttribute("src");
          node.setAttribute("frameborder", "0");
          node.setAttribute("scrolling", "auto");
        } else if (img) {
          node = document.createElement("img");
          node.src = img.getAttribute("src");
          node.alt = img.getAttribute("alt") || "";
        } else if (embed) {
          node = document.createElement("embed");
          node.src = embed.getAttribute("src");
          node.type = embed.getAttribute("type") || "application/pdf";
        } else {
          return;
        }
        body.appendChild(node);
        const captionEl = fig.querySelector("figcaption, .caption");
        caption.textContent = captionEl ? captionEl.textContent.trim() : "";
        backdrop.classList.add("visible");
        backdrop.setAttribute("aria-hidden", "false");
        document.body.style.overflow = "hidden";
      }

      function closeFigureModal() {
        backdrop.classList.remove("visible");
        backdrop.setAttribute("aria-hidden", "true");
        body.innerHTML = "";
        document.body.style.overflow = "";
      }

      closeBtn.addEventListener("click", closeFigureModal);
      backdrop.addEventListener("click", (e) => {
        if (e.target === backdrop) closeFigureModal();
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && backdrop.classList.contains("visible")) {
          closeFigureModal();
        }
      });

      // Size-feedback for iframes inside the modal: reuse the same
      // postMessage protocol so the interactive figure matches the modal's
      // natural space.
      window.addEventListener("message", (e) => {
        if (!e || !e.data || typeof e.data.latexBuilderFigureHeight !== "number") return;
        const modalIframe = body.querySelector("iframe");
        if (modalIframe && modalIframe.contentWindow === e.source) {
          // In the modal we've already given the iframe 100% of the body,
          // so just let the iframe keep its size — no-op here, but the
          // handler above (outside the modal) will also fire and resize the
          // original figure as needed.
        }
      });
    });

    function toggleVariationPanel() { document.getElementById('variation-panel').classList.toggle('open'); }
    const variationState = {default_variations_json};
    const variationsBySection = {};

    function updateDynamicVariables() {
      document.querySelectorAll('.var-has-variations').forEach(span => {
        const data = JSON.parse(span.dataset.variations);
        if (data.direct_mapping) {
          span.textContent = variationState[data.direct_mapping] || "NA";
          return;
        }
        const key = data.names.map(name => variationState[name] || "").join(',');
        if (data.values[key] !== undefined) {
          span.textContent = data.values[key];
          span.classList.remove('var-undefined');
        } else {
          span.textContent = "NA";
          span.classList.add('var-undefined');
        }
      });
    }

    document.addEventListener("DOMContentLoaded", () => {
      const allVars = document.querySelectorAll('.var-has-variations');
      const controls = document.getElementById('variation-controls');
      const varNames = new Set();

      allVars.forEach(span => {
        const data = JSON.parse(span.dataset.variations);
        const names = data.direct_mapping ? [data.direct_mapping] : (data.names || []);
        names.forEach(n => {
           varNames.add(n);
           if (variationState[n] === undefined) variationState[n] = "";
        });
      });

      varNames.forEach(name => {
        const group = document.createElement('div');
        group.className = 'variation-group';
        group.innerHTML = `<h4>${name}</h4><select class="var-select" data-var="${name}"><option value="">None</option></select>`;
        const select = group.querySelector('select');
        const values = new Set();
        allVars.forEach(span => {
          const d = JSON.parse(span.dataset.variations);
          if (d.direct_mapping === name) {
              // Direct mappings don't have a 'values' map in the same way,
              // but we can infer the possible values from other variables
              // that use this variation name.
          }
          if (d.names) {
              const idx = d.names.indexOf(name);
              if (idx !== -1) Object.keys(d.values).forEach(k => values.add(k.split(',')[idx]));
          }
        });
        values.forEach(v => {
          if (!v) return;
          const opt = document.createElement('option');
          opt.value = v; opt.textContent = v;
          if (variationState[name] == v) opt.selected = true;
          select.appendChild(opt);
        });
        select.onchange = (e) => {
           variationState[name] = e.target.value;
           updateDynamicVariables();
        };
        controls.appendChild(group);
      });
      updateDynamicVariables();
    });

    // Scroll-spy: highlight the TOC entry matching the heading currently in view.
    document.addEventListener("DOMContentLoaded", () => {
      const tocLinks = Array.from(document.querySelectorAll(".toc a[href^='#']"));
      if (!tocLinks.length) return;
      const linksBySlug = new Map(tocLinks.map(a => [a.getAttribute("href").slice(1), a]));
      const headings = Array.from(document.querySelectorAll("main h1[id], main h2[id], main h3[id], main h4[id]"));
      if (!headings.length) return;
      const observer = new IntersectionObserver((entries) => {
        entries.forEach(entry => {
          const link = linksBySlug.get(entry.target.id);
          if (!link) return;
          if (entry.isIntersecting) {
            tocLinks.forEach(a => a.classList.remove("active"));
            link.classList.add("active");
          }
        });
      }, { rootMargin: "-40% 0px -55% 0px" });
      headings.forEach(h => observer.observe(h));
    });
  </script>
</body>
</html>
"""


def build_html(root_dir: Path, version: str, open_browser: bool = False,
               verbose: bool = False, publication: bool = False) -> bool:
    """Emit out/<version>/html/index.html from src/<version>/ sources.

    With an `evidence:` file in the manifest the page carries the review
    layer. `publication` builds the page as a publication output instead, in
    out/<version>/html-publication/: no review layer, and \\dapper{}
    citations dropped or listed in the references (`dapper_citations:`).
    """
    src_dir = root_dir / 'src' / version
    manifest_path = src_dir / 'manifest.yaml'
    docs_dir = src_dir / 'docs'

    if not manifest_path.exists():
        print(f'  Error: manifest not found at {manifest_path}')
        return False
    if not docs_dir.exists():
        print(f'  Error: docs not found at {docs_dir}')
        return False

    print(f'\n  Building HTML: {version}')
    print(f'  Source: {src_dir}')

    manifest = Manifest(manifest_path)
    processor = VariableProcessor(placeholder='XXXX', default_variations=manifest.default_variations)
    processor.variables.update(manifest.get_variable_values())
    processor.default_formats.update(manifest.get_variable_formats())
    processor.load_external_data(src_dir, manifest.external_data)
    resolve = _build_resolve_variable(processor, manifest)
    from .evidence import EvidenceError, citation_mode, manifest_evidence
    try:
        evidence = manifest_evidence(manifest)
        hooks = EvidenceHooks(manifest, processor, evidence, review=not publication,
                              mode=citation_mode(manifest))
    except EvidenceError as e:
        print(f'  Error: {e}')
        return False
    if evidence is not None:
        print(f'  Evidence: {manifest.evidence} '
              f'({"publication: no review layer" if publication else "review layer"})')
    html_dir = root_dir / 'out' / version / ('html-publication' if publication else 'html')
    figure_sources = {dest.name: src for src, dest in _compute_figures_copy_plan(
        src_dir, html_dir, manifest.imported_figure_files())}
    bib_entries = load_bib(root_dir, version)
    citations = CitationCollector(bib_entries)
    if verbose:
        print(f'  Loaded {len(bib_entries)} bibliography entries')

    labels = collect_labels(manifest, src_dir)
    resolve_ref = _make_resolve_ref(labels)
    if verbose:
        print(f'  Indexed {len(labels)} label(s) for cross-references')

    # Template macros for KaTeX (mirrors preview's expansion)
    macros: dict[str, str] = {}
    template_name = manifest.get_template_name() if manifest else 'article'
    for cand in (root_dir / 'templates' / f'{template_name}.tex',
                 root_dir / f'{template_name}.tex'):
        if cand.exists():
            macros = parse_macros(cand.read_text(encoding='utf-8'))
            break
    # KaTeX expects macros keyed with the leading backslash
    katex_macros = {f'\\{k}': v for k, v in macros.items()}

    # Build a stem→FigureEntry lookup so we can upgrade image paths to the
    # HTML-preferred artifact (e.g., pigean-figure-3.png → pigean-figure-3.html
    # as an <iframe>). We need to match by both the figure id AND by the file
    # stem of its source/formats paths, because preview blocks bake paths in.
    import re as _re
    figures_dir = src_dir / 'figures'
    fig_by_stem: dict[str, object] = {}
    for fig_id, entry in manifest.figures.items():
        fig_by_stem[fig_id] = entry
        if entry.source:
            fig_by_stem[Path(entry.source).stem] = entry
        for fmt_path in entry.formats.values():
            fig_by_stem[Path(fmt_path).stem] = entry

    _IMAGE_RE = _re.compile(r'!\[([^\]]*)\]\(([^)\s]+)\)')

    def _upgrade_figure_path(md: str) -> str:
        """Swap image paths in markdown to each figure's html-preferred artifact.
        Also rewrite ../figures/ to figures/ (output dir layout)."""
        def _sub(m: _re.Match) -> str:
            alt = m.group(1)
            path = m.group(2)
            # Extract filename stem, look up in manifest
            p = Path(path)
            stem = p.stem
            if stem in fig_by_stem:
                resolved = resolve_figure(fig_by_stem[stem], 'html', figures_dir)
                if resolved is not None and resolved.exists():
                    # Use basename only — figures get copied flat into html/figures/
                    # and nested subdir paths get flattened by _flatten_copy below.
                    return f'![{alt}](figures/{resolved.name})'
            # No manifest entry: just do the ../figures/ → figures/ rewrite
            return f'![{alt}]({path.replace("../figures/", "figures/")})'
        # An image in code is an example to show as written, not a figure.
        md, code = mask_code(md)
        return unmask_code(_IMAGE_RE.sub(_sub, md), code)

    section_htmls: list[str] = []
    pseudo = {'_bibliography', '_toc'}
    for section_ref in manifest.sections:
        if section_ref in pseudo:
            # Bibliography/TOC are LaTeX artifacts; skip in HTML for now
            continue
        doc_path = src_dir / section_ref
        if not doc_path.exists():
            print(f'  WARNING: section not found: {section_ref}')
            continue
        md_text = doc_path.read_text(encoding='utf-8')
        # Expand {{tab:id}} on the raw markdown so md_to_html sees a native
        # pipe table (as the LaTeX and Word paths do).
        md_text = hooks.mark_tables(md_text, manifest.tables, src_dir)
        md_text = expand_table_tokens(md_text, manifest.tables, src_dir)
        md_text = _upgrade_figure_path(md_text)
        body = md_to_html(md_text, resolve, resolve_citation=citations.resolve, resolve_ref=resolve_ref,
                          hooks=hooks)
        body = hooks.add_doors(body, figure_sources)
        section_htmls.append(_render_section_html(body))
        if verbose:
            print(f'    Rendered: {section_ref}')

    # Abstract (if present), rendered as an inline markdown snippet.
    # metadata.render: false means the document owns its front matter, so
    # the title/authors/abstract block is left out (as in LaTeX and Word).
    abstract_html = ''
    if not manifest.metadata.render:
        print('  Skipping title/abstract block (manifest.metadata.render: false)')
    elif manifest.metadata.abstract:
        abs_body = md_to_html(manifest.metadata.abstract, resolve,
                              resolve_citation=citations.resolve, hooks=hooks)
        abstract_html = f'<aside class="abstract"><h2>Abstract</h2>{abs_body}</aside>'

    # Notice (restrictive legend, CUI banner, ...) set apart ahead of the first section
    notice_html = ''
    if manifest.metadata.notice:
        notice_html = f'<div class="notice">{md_to_html(manifest.metadata.notice, resolve, hooks=hooks)}</div>'

    # Bibliography section — appended after all cited sections so numbering
    # reflects first-appearance order (matches natbib unsrt convention).
    references_html = citations.render_bibliography_html()
    author = ', '.join(a.name for a in manifest.metadata.authors if a.name)
    year = _citation_year(manifest) if evidence is not None else ''
    if hooks.refs:
        # \dapper{} citations of a publication build, numbered after the
        # BibTeX entries (the abstract and notice render after the sections).
        n_bib = len(citations.order)
        parts = [abstract_html, notice_html, *section_htmls]
        joined, items = hooks.number_references('\x02'.join(parts), n_bib, author, year)
        abstract_html, notice_html, *section_htmls = joined.split('\x02')
        if references_html:
            references_html = references_html[:-len('</ol></section>')] + '\n' + items + '</ol></section>'
        else:
            references_html = ('<section class="paper-section" id="references">'
                               '<h1 id="references">References</h1>'
                               f'<ol class="references">{items}</ol></section>')
    if references_html:
        section_htmls.append(references_html)
    hooks.report()

    # The page <title> keeps metadata.title either way; only the visible
    # header goes when the document renders its own front matter.
    title = manifest.metadata.title or 'Manuscript'
    header_html = _render_header_html(manifest, title) if manifest.metadata.render else ''

    sections_joined = '\n'.join(section_htmls)
    toc = _extract_toc(sections_joined)
    toc_html = _render_toc_html(toc)
    if hooks.review:
        toc_html = hooks.side_html(toc_html)

    html = INDEX_TEMPLATE.replace("{title}", title) \
                          .replace("{header_html}", header_html) \
                          .replace("{abstract_html}", abstract_html) \
                          .replace("{notice_html}", notice_html) \
                          .replace("{sections_html}", sections_joined) \
                          .replace("{toc_html}", toc_html) \
                          .replace("{katex_macros_json}", json.dumps(katex_macros)) \
                          .replace("{default_variations_json}", json.dumps(processor.default_variations))

    if hooks.review:
        # The review layer joins the builder's own style and script; the
        # objects it shows ride along as one JSON block ahead of the script.
        from .evidence import review_assets, script_json
        css, js = review_assets()
        html = html.replace('</style>\n</head>', css + '</style>\n</head>', 1)
        html = html.replace('<body>\n', '<body data-mode="review">\n', 1)
        i = html.rfind('\n  <script>\n')
        data = script_json(hooks.payload(author, year))
        html = (html[:i] + '\n  <script type="application/json" id="dapper-data">\n'
                + data + '\n  </script>' + html[i:])
        j = html.rfind('  </script>\n</body>')
        html = html[:j] + js + html[j:]

    # Write output
    html_dir.mkdir(parents=True, exist_ok=True)
    index_path = html_dir / 'index.html'
    index_path.write_text(html, encoding='utf-8')

    # Write available variables
    vars_list = processor.get_all_available_variables()
    vars_out_path = root_dir / 'out' / version / 'available_variables.txt'
    vars_out_path.write_text("\n".join(vars_list), encoding='utf-8')
    print(f'  Available variables written: {vars_out_path}')

    # Copy figures so <img>/<iframe> paths resolve. The copy plan flattens
    # subdirectories (figures/foo/foo.png → figures/foo.png) and crop_with_copy
    # trims vertical whitespace from raster images unless the manifest opts out.
    crop_by_stem: dict[str, bool] = {}
    for fig_id, entry in manifest.figures.items():
        for p in [entry.source] + list(entry.formats.values()):
            if p:
                crop_by_stem[Path(p).stem] = entry.crop

    n_copied = n_cropped = 0
    for src_fig, dest_fig in _compute_figures_copy_plan(
            src_dir, html_dir, manifest.imported_figure_files()):
        crop = crop_by_stem.get(src_fig.stem, True)
        mode, info = copy_with_crop(src_fig, dest_fig, crop=crop)
        if mode == 'cropped':
            n_copied += 1
            n_cropped += 1
            if verbose and info:
                print(f'    [cropped] {src_fig.name}: {info}')
        elif mode == 'copied':
            n_copied += 1

    # Post-process interactive (.html) figures: normalize Plotly exports
    # (multi-plot → tabbed layout) and inject the parent-side resize reporter.
    # See src/latex_builder/plotly_html.py and docs/html-multi-plot-standard.md.
    _normalize_plotly_html_figures(html_dir / 'figures', verbose=verbose)

    print(f'  HTML written: {index_path}')
    msg = f'  Figures copied: {n_copied}'
    if pillow_available():
        msg += f' ({n_cropped} cropped)'
    else:
        msg += ' (Pillow not installed — cropping skipped)'
    print(msg)

    if open_browser:
        import webbrowser
        webbrowser.open(f'file://{index_path}')

    return True
