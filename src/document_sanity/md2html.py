#!/usr/bin/env python3
"""
Markdown → HTML converter for the html_builder.

Designed to consume the same markdown docs used as source-of-truth for LaTeX,
but emits HTML suitable for interactive rendering:

- ```latex pass-through blocks are DROPPED (PDF-only).
- document-sanity:preview:begin/end markers are stripped, contents kept (already
  markdown — figures as ![alt](path), math as $$...$$, tables as | ... | grids).
- Inline math $...$, display $$...$$, and \\[...\\] are preserved verbatim for
  client-side KaTeX to render.
- {{VARIABLE}} and {{VARIABLE:fmt}} tokens get wrapped in <span class="var"> with
  a data-provenance JSON blob, so the viewer can show popovers with the source,
  command, description, etc. Substitution into the span's visible text happens
  in the builder, not here.
- Images with .html extensions become <iframe> (for interactive figures like
  plotly exports); everything else is a plain <img>.
- Inline `code` and non-latex fences are verbatim: a `\\cite{key}` in
  backticks shows as written instead of becoming a citation.
"""

import html as _html
import json
import re
import unicodedata
from typing import Any, Callable, Optional

from .verbatim import mask_code, unmask_code


def slugify(text: str) -> str:
    """GitHub-style heading slug: lowercase, alnum + hyphens."""
    # Strip HTML tags, then normalize, lowercase, convert to hyphens
    text = re.sub(r'<[^>]+>', '', text)
    text = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode('ascii')
    text = text.lower()
    text = re.sub(r'[^a-z0-9\s-]', '', text)
    text = re.sub(r'[-\s]+', '-', text).strip('-')
    return text or 'section'


# Preview markers and latex fences we strip before rendering. Accept both the
# current `document-sanity:preview:*` form and the legacy `latex-builder:preview:*`
# form so existing paper repos render without a forced edit.
_PREVIEW_BLOCK_RE = re.compile(
    r'<!--\s*(?:document-sanity|latex-builder):preview:begin[^>]*-->\s*(.*?)\s*<!--\s*(?:document-sanity|latex-builder):preview:end\s*-->',
    re.DOTALL,
)
_LATEX_FENCE_RE = re.compile(
    r'^```latex\s*\n.*?^```\s*$',
    re.MULTILINE | re.DOTALL,
)
_CODE_FENCE_RE = re.compile(r'```(\w*)\s*\n(.*?)```', re.DOTALL)
# One or more HTML comments with nothing else on their line(s). The tempered
# dot stops a match from running past one comment's `-->` into the next.
_COMMENT_LINE_RE = re.compile(
    r'^(?:[ \t]*<!--(?:(?!-->).)*-->)+[ \t]*$',
    re.MULTILINE | re.DOTALL,
)
_COMMENT_LINE = '\x00COMMENT\x00'


# Variable token: {{name}}, {{name:fmt}}, or {{op: expr :fmt}}.
# Match mixed-case identifiers (some variables have lowercase segments like
# ..._AT_RS_eq_...).
_VAR_RE = re.compile(r'\{\{(op:\s*.+?|[A-Za-z_][A-Za-z0-9_]*)(?::([^}]+))?\}\}')


# Image/link markdown
_IMAGE_RE = re.compile(r'!\[([^\]]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)')
_LINK_RE = re.compile(r'(?<!\!)\[([^\]]+)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)')


def _escape(text: str) -> str:
    """HTML-escape while leaving math and protected placeholders alone."""
    return _html.escape(text, quote=False)


def _protect(text: str, pattern: re.Pattern, store: dict,
             counter: list[int], prefix: str) -> str:
    """Replace regex matches with sentinel tokens; save originals for later restore."""
    def repl(m: re.Match) -> str:
        key = f'\x00{prefix}{counter[0]}\x00'
        store[key] = m.group(0)
        counter[0] += 1
        return key
    return pattern.sub(repl, text)


def _restore(text: str, store: dict) -> str:
    for _ in range(3):
        changed = False
        for key, val in store.items():
            if key in text:
                text = text.replace(key, val)
                changed = True
        if not changed:
            break
    return text


def _render_variable_span(name: str, fmt: Optional[str],
                          resolve_variable: Callable[[str, Optional[str]], tuple],
                          hooks: Any = None) -> str:
    """Return the <span> HTML for a {{VAR}} token.

    resolve_variable(name, fmt) must return (display_text, provenance_dict_or_None,
    is_defined_bool, variation_info_or_None).
    """
    display, provenance, is_defined, variation_info = resolve_variable(name, fmt)
    classes = ['var']
    if not is_defined:
        classes.append('var-undefined')
    if provenance:
        classes.append('var-has-provenance')
    if variation_info:
        classes.append('var-has-variations')

    attrs = [f'class="{" ".join(classes)}"', f'data-var="{_escape(name)}"']
    if fmt:
        attrs.append(f'data-fmt="{_escape(fmt)}"')
    if provenance:
        prov_json = json.dumps(provenance, ensure_ascii=True)
        attrs.append(f"data-provenance='{_html.escape(prov_json, quote=True)}'")
    if variation_info:
        var_json = json.dumps(variation_info, ensure_ascii=True)
        attrs.append(f"data-variations='{_html.escape(var_json, quote=True)}'")
    if hooks is not None:
        attrs.extend(hooks.var_attrs(name, fmt, display, provenance, is_defined, variation_info))

    return f'<span {" ".join(attrs)}>{_escape(display)}</span>'


_SCI_RE = re.compile(r'(-?\d+(?:\.\d+)?)[eE]([+-]?\d+)')


def _prettify_sci_in_math(text: str) -> str:
    """Inside math content, rewrite `8.65e-09` → `8.65 \\times 10^{-9}`."""
    return _SCI_RE.sub(
        lambda m: f'{m.group(1)} \\times 10^{{{int(m.group(2))}}}',
        text,
    )


def _convert_inline(text: str,
                    resolve_variable: Callable[[str, Optional[str]], tuple],
                    escape_text: bool = True,
                    resolve_citation: Optional[Callable[[str], tuple]] = None,
                    resolve_ref: Optional[Callable[[str], tuple]] = None,
                    hooks: Any = None) -> str:
    """Convert a single line of markdown prose to HTML.

    Escapes LaTeX/HTML special characters, preserves math and citations,
    and wraps {{VAR}} tokens with provenance spans.
    """
    store: dict[str, str] = {}
    counter = [0]

    # 0. Protect inline code before anything else: `\cite{key}`, `$x$` or
    # `{{VAR}}` in backticks is syntax to show, so none of the passes below
    # may touch it.
    def _code(m: re.Match) -> str:
        key = f'\x00K{counter[0]}\x00'
        inner = m.group(1)
        # Strip LaTeX escape sequences; in code/HTML we want the literal chars
        for esc, lit in [('\\_', '_'), ('\\&', '&'), ('\\%', '%'),
                         ('\\#', '#'), ('\\$', '$'),
                         ('\\{', '{'), ('\\}', '}')]:
            inner = inner.replace(esc, lit)
        store[key] = f'<code>{_escape(inner)}</code>'
        counter[0] += 1
        return key
    text = re.sub(r'(?<!`)`([^`]+?)`(?!`)', _code, text)

    # 1. Protect math so we can substitute variables inside it as plain
    # TeX (no span wrappers) and rewrite scientific notation into \times 10^N.
    def _protect_math(m: re.Match) -> str:
        content = m.group(0)
        def _math_var(vm: re.Match) -> str:
            name = vm.group(1).strip()
            fmt = vm.group(2)
            display, _, _, _ = resolve_variable(name, fmt)
            return _prettify_sci_in_math(display)
        content = _VAR_RE.sub(_math_var, content)
        content = _prettify_sci_in_math(content)
        key = f'\x00M{counter[0]}\x00'
        store[key] = content
        counter[0] += 1
        return key

    text = re.sub(r'\$\$.+?\$\$', _protect_math, text, flags=re.DOTALL)
    text = re.sub(r'(?<!\$)\$(?!\$)[^$\n]+?\$(?!\$)', _protect_math, text)
    text = re.sub(r'\\\[.+?\\\]', _protect_math, text, flags=re.DOTALL)
    text = re.sub(r'\\\(.+?\\\)', _protect_math, text, flags=re.DOTALL)

    # 2. Now wrap any variable tokens left OUTSIDE math with provenance spans.
    var_spans: dict[str, str] = {}

    def _var_repl(m: re.Match) -> str:
        key = f'\x00V{counter[0]}\x00'
        name = m.group(1).strip()
        fmt = m.group(2)
        var_spans[key] = _render_variable_span(name, fmt, resolve_variable, hooks)
        counter[0] += 1
        return key
    text = _VAR_RE.sub(_var_repl, text)

    # 3. Protect LaTeX commands whose args we don't want mangled (\cite, \ref, \label).
    def _cite(m: re.Match) -> str:
        keys = [k.strip() for k in m.group(1).split(',') if k.strip()]
        key = f'\x00C{counter[0]}\x00'
        if resolve_citation is not None:
            pieces = []
            for k in keys:
                num, href = resolve_citation(k)
                if num is None:
                    pieces.append(
                        f'<span class="cite cite-missing" title="{_escape(k)}">?</span>'
                    )
                else:
                    target = href if href else f'#ref-{k}'
                    pieces.append(
                        f'<a class="cite" href="{_escape(target)}" title="{_escape(k)}">{num}</a>'
                    )
            store[key] = '[' + ', '.join(pieces) + ']'
        else:
            pretty = ', '.join(keys)
            store[key] = f'<span class="cite" title="{_escape(pretty)}">[{_escape(pretty)}]</span>'
        counter[0] += 1
        return key
    text = re.sub(r'\\cite[a-z]*\{([^{}]+)\}', _cite, text)

    # \dapper{handle}: a citation of an evidence-file object, not a BibTeX
    # key. The hook's HTML takes the whitespace before the token along, so a
    # dropped citation leaves no stray space.
    if hooks is not None and '\\dapper{' in text:
        def _dapper(m: re.Match) -> str:
            key = f'\x00C{counter[0]}\x00'
            store[key] = hooks.dapper(m.group(1).strip())
            counter[0] += 1
            return key
        text = re.sub(r'\s*\\dapper\{([^{}]*)\}', _dapper, text)

    def _ref(m: re.Match) -> str:
        key = f'\x00R{counter[0]}\x00'
        label = m.group(1)
        if resolve_ref is not None:
            display, href = resolve_ref(label)
        else:
            display, href = label, f'#{label}'
        store[key] = (f'<a class="ref" href="{_escape(href)}">'
                      f'{_escape(display)}</a>')
        counter[0] += 1
        return key
    text = re.sub(r'\\(?:ref|eqref|pageref|autoref|nameref)\{([^{}]+)\}', _ref, text)

    # \label{foo} alone — emit an anchor
    def _label(m: re.Match) -> str:
        key = f'\x00L{counter[0]}\x00'
        store[key] = f'<a id="{_escape(m.group(1))}"></a>'
        counter[0] += 1
        return key
    text = re.sub(r'\\label\{([^{}]+)\}', _label, text)

    # Protect pre-existing <a id="..."></a> anchors (e.g., emitted by the
    # latex-fence scanner for \label{} inside ```latex blocks) so the later
    # HTML-escape step doesn't turn them into literal `&lt;a id...`.
    def _anchor(m: re.Match) -> str:
        key = f'\x00A{counter[0]}\x00'
        store[key] = m.group(0)
        counter[0] += 1
        return key
    text = re.sub(r'<a id="[^"]+"></a>', _anchor, text)

    # 4. Convert \textit / \textbf / \emph / \texttt / \underline inline commands
    # (they leak through from LaTeX-native source docs).
    def _textit(m: re.Match) -> str:
        key = f'\x00T{counter[0]}\x00'
        store[key] = f'<em>{_escape(m.group(1))}</em>'
        counter[0] += 1
        return key
    text = re.sub(r'\\(?:textit|emph)\{([^{}]*)\}', _textit, text)

    def _textbf(m: re.Match) -> str:
        key = f'\x00T{counter[0]}\x00'
        store[key] = f'<strong>{_escape(m.group(1))}</strong>'
        counter[0] += 1
        return key
    text = re.sub(r'\\textbf\{([^{}]*)\}', _textbf, text)

    def _texttt(m: re.Match) -> str:
        key = f'\x00T{counter[0]}\x00'
        inner = m.group(1)
        for esc, lit in [('\\_', '_'), ('\\&', '&'), ('\\%', '%'),
                         ('\\#', '#')]:
            inner = inner.replace(esc, lit)
        store[key] = f'<code>{_escape(inner)}</code>'
        counter[0] += 1
        return key
    text = re.sub(r'\\texttt\{([^{}]*)\}', _texttt, text)
    # \underline{X} -> just X (no HTML equivalent without changing semantics)
    text = re.sub(r'\\underline\{([^{}]*)\}', r'\1', text)

    # \textsuperscript{X} / \textsubscript{X} (from LaTeX-native sources)
    # AND <sup>X</sup> / <sub>X</sub> (the portable markdown form). Both
    # land as <sup>/<sub> in HTML; protect via the placeholder store so
    # the angle brackets aren't HTML-escaped in step 5.
    def _sup(m: re.Match) -> str:
        key = f'\x00T{counter[0]}\x00'
        store[key] = f'<sup>{_escape(m.group(1))}</sup>'
        counter[0] += 1
        return key
    def _sub(m: re.Match) -> str:
        key = f'\x00T{counter[0]}\x00'
        store[key] = f'<sub>{_escape(m.group(1))}</sub>'
        counter[0] += 1
        return key
    text = re.sub(r'\\textsuperscript\{([^{}]*)\}', _sup, text)
    text = re.sub(r'\\textsubscript\{([^{}]*)\}', _sub, text)
    text = re.sub(r'<sup>(.+?)</sup>', _sup, text, flags=re.IGNORECASE)
    text = re.sub(r'<sub>(.+?)</sub>', _sub, text, flags=re.IGNORECASE)

    # 5. Now escape the remaining prose. Strip LaTeX escape sequences
    # (\_, \&, \%, \#, \$, \{, \}) first — they're LaTeX-only artifacts and
    # should display as the literal character in HTML.
    if escape_text:
        parts = re.split(r'(\x00[VMCRLKTA]\d+\x00)', text)
        escaped = []
        for p in parts:
            if p in var_spans or p in store:
                escaped.append(p)
            else:
                for esc, lit in [('\\_', '_'), ('\\&', '&'), ('\\%', '%'),
                                 ('\\#', '#'), ('\\$', '$'),
                                 ('\\{', '{'), ('\\}', '}')]:
                    p = p.replace(esc, lit)
                escaped.append(_escape(p))
        text = ''.join(escaped)

    # 6. Convert markdown inline formatting
    # images first (so ![alt](url) doesn't collide with links)
    def _img(m: re.Match) -> str:
        alt, src, title = m.group(1), m.group(2), m.group(3)
        title_attr = f' title="{_escape(title)}"' if title else ''
        if src.lower().endswith('.html') or src.lower().endswith('.htm'):
            # Interactive (e.g., Plotly) figure — embed as a self-sizing
            # iframe. The page-level JS attaches a load handler that reads
            # the iframe's contentDocument.body.scrollHeight and removes the
            # scrollbar, so the figure expands to its natural height.
            return (f'<figure class="figure-html">'
                    f'<iframe src="{_escape(src)}"{title_attr} '
                    f'class="interactive-fig" loading="lazy" '
                    f'scrolling="no" frameborder="0"></iframe>'
                    f'<figcaption class="caption">{_escape(alt)}</figcaption></figure>')
        if src.lower().endswith('.pdf'):
            return (f'<div class="figure-pdf">'
                    f'<embed src="{_escape(src)}" type="application/pdf" '
                    f'class="w-full min-h-[500px] rounded-lg border"/>'
                    f'<p class="caption">{_escape(alt)}</p></div>')
        # `alt` is an HTML attribute, so it cannot carry the rich caption:
        # variable/math/etc. placeholders are restored to tags (e.g.
        # <span class="var ...">) after this pass, and their embedded quotes
        # would terminate the attribute early (spilling the caption into the
        # page body). Resolve placeholders to tag-stripped plain text and
        # neutralize quotes for the attribute; the full caption still renders
        # in the <figcaption> below.
        _resolve = {**store, **var_spans}
        alt_attr = re.sub(
            r'\x00[VMCRLKTA]\d+\x00',
            lambda mm: _html.escape(
                re.sub(r'<[^>]+>', '', _resolve.get(mm.group(0), '')), quote=True),
            alt,
        ).replace('"', '&quot;')
        return (f'<figure class="figure-img">'
                f'<img src="{_escape(src)}" alt="{alt_attr}"{title_attr} '
                f'class="mx-auto max-w-full rounded-lg"/>'
                f'<figcaption class="caption">{_escape(alt)}</figcaption></figure>')
    text = _IMAGE_RE.sub(_img, text)

    # links
    def _lnk(m: re.Match) -> str:
        t, u, title = m.group(1), m.group(2), m.group(3)
        title_attr = f' title="{_escape(title)}"' if title else ''
        return f'<a href="{_escape(u)}"{title_attr}>{_escape(t)}</a>'
    text = _LINK_RE.sub(_lnk, text)

    # Emphasis follows CommonMark's flanking rule: an opening delimiter is not
    # followed by whitespace and a closing one is not preceded by it.
    # Paragraphs reach this function with their soft-wrapped source lines
    # joined by spaces, so WITHOUT the rule a stray '**' or '*' would let a
    # non-greedy match swallow everything up to the next loose delimiter into
    # one <strong> or <em>. Spans also stay within one line: '.' is
    # newline-insensitive (no re.DOTALL) and the italic class excludes '\n'.
    # bold+italic ***...***
    text = re.sub(r'\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*', r'<strong><em>\1</em></strong>', text)
    text = re.sub(r'\*\*(?=\S)(.+?)(?<=\S)\*\*', r'<strong>\1</strong>', text)
    # italic *...*
    text = re.sub(r'(?<!\w)\*(?=\S)([^*\n]+)(?<=\S)\*(?!\w)', r'<em>\1</em>', text)

    # 7. Restore protected placeholders. Inner items (variables) may be nested
    # inside outer items (math), so restore OUTER first, then iterate both until
    # stable.
    combined = {**store, **var_spans}
    for _ in range(5):
        changed = False
        for key, val in combined.items():
            if key in text:
                text = text.replace(key, val)
                changed = True
        if not changed:
            break

    # 8. Convert literal newlines to <br/> tags to preserve formatting
    text = text.replace('\n', '<br/>\n')

    return text


def _convert_table(block_lines: list[str],
                   resolve_variable: Callable[[str, Optional[str]], tuple],
                   resolve_citation: Optional[Callable[[str], tuple]] = None,
                   resolve_ref: Optional[Callable[[str], tuple]] = None,
                   hooks: Any = None) -> str:
    """Convert a markdown pipe-table to an HTML <table>."""
    if len(block_lines) < 2:
        return '\n'.join(block_lines)

    def _split_cells(row: str) -> list[str]:
        row = row.strip()
        if row.startswith('|'):
            row = row[1:]
        if row.endswith('|'):
            row = row[:-1]
        return [c.strip() for c in row.split('|')]

    header = _split_cells(block_lines[0])
    body_rows = [_split_cells(r) for r in block_lines[2:]]

    out = ['<table class="md-table">']
    out.append('<thead><tr>')
    for h in header:
        out.append(f'<th>{_convert_inline(h, resolve_variable, resolve_citation=resolve_citation, resolve_ref=resolve_ref, hooks=hooks)}</th>')
    out.append('</tr></thead>')
    out.append('<tbody>')
    for row in body_rows:
        out.append('<tr>')
        for c in row:
            out.append(f'<td>{_convert_inline(c, resolve_variable, resolve_citation=resolve_citation, resolve_ref=resolve_ref, hooks=hooks)}</td>')
        out.append('</tr>')
    out.append('</tbody></table>')
    return '\n'.join(out)


def _drop_comment_lines(lines: list[str]) -> list[str]:
    """Remove the _COMMENT_LINE placeholders. A comment set apart by blank
    lines (or opening the text) also takes the blank line after it, so the
    spacing is what it would be without the comment."""
    kept: list[str] = []
    skip_blank = False
    for line in lines:
        if line == _COMMENT_LINE:
            skip_blank = not kept or not kept[-1].strip()
            continue
        if skip_blank and not line.strip():
            skip_blank = False
            continue
        skip_blank = False
        kept.append(line)
    return kept


def md_to_html(md_content: str,
               resolve_variable: Callable[[str, Optional[str]], tuple],
               resolve_citation: Optional[Callable[[str], tuple]] = None,
               resolve_ref: Optional[Callable[[str], tuple]] = None,
               hooks: Any = None) -> str:
    """Convert a markdown doc to an HTML fragment (not a full document).

    Args:
        md_content: Raw markdown including ```latex blocks and preview markers.
        resolve_variable: Callback (name, fmt) -> (display_text, provenance_dict_or_None,
                          is_defined_bool) used to render {{VAR}} tokens.
        resolve_citation: Callback (key) -> (number_int, href_str_or_None). If
                          provided, \\cite{key} renders as a numbered hyperlink
                          [N] pointing at #ref-key.
        resolve_ref: Callback (key) -> (display_text, href_str). Used to turn
                     \\ref{tab:x} into "Table 3" linked to #tab:x when the
                     caller has a label-to-number map.
        hooks: Optional object for the evidence file (html_builder's
               EvidenceHooks). `hooks.dapper(handle)` gives the HTML for a
               \\dapper{handle} token, which takes the whitespace before it
               along; `hooks.var_attrs(name, fmt, display, provenance,
               is_defined, variation_info)` gives extra attributes for a
               variable's <span>. Without hooks \\dapper{} stays as written.
    """
    # Drop ```latex fences but preserve any \label{} inside them as <a id>
    # anchors so \ref{} links actually resolve to something in the HTML.
    def _replace_latex_fence(m: re.Match) -> str:
        content = m.group(0)
        labels = re.findall(r'\\label\{([^{}]+)\}', content)
        if not labels:
            return ''
        return ''.join(f'<a id="{_escape(lbl)}"></a>' for lbl in labels)
    text = _LATEX_FENCE_RE.sub(_replace_latex_fence, md_content)

    # Code is verbatim: hold it out of the comment, preview-marker and
    # \FloatBarrier passes below (back in before the block walk).
    text, code = mask_code(text)

    # Preview markers: keep the content, drop the <!-- markers -->
    def _unwrap_preview(m: re.Match) -> str:
        return m.group(1)
    text = _PREVIEW_BLOCK_RE.sub(_unwrap_preview, text)

    # Strip bare HTML comments (including the metadata ones we inserted for
    # section labels, figure captions in the source, etc.) UNLESS they wrap
    # label anchors — we keep those by converting <!-- \label{x} --> to anchors.
    text = re.sub(
        r'<!--\s*\\label\{([^{}]+)\}\s*-->',
        lambda m: f'<a id="{_escape(m.group(1))}"></a>',
        text,
    )
    # A comment on its own line(s) goes with its lines: left as a blank line
    # it would add a <br/> or split the paragraph around it.
    text = _COMMENT_LINE_RE.sub(_COMMENT_LINE, text)
    text = re.sub(r'<!--.*?-->', '', text, flags=re.DOTALL)

    # \FloatBarrier and the like — LaTeX-only, drop
    text = re.sub(r'\\FloatBarrier\b', '', text)
    text = unmask_code(text, code)

    lines = _drop_comment_lines(text.split('\n'))
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            # Headings provide their own margins. Skip every blank line in a
            # run adjacent to a heading so HTML does not add empty rows.
            next_content = i + 1
            while next_content < n and not lines[next_content].strip():
                next_content += 1
            previous_is_heading = bool(out and re.match(r'^<h[1-6]\b', out[-1]))
            next_is_heading = bool(
                next_content < n
                and re.match(r'^#{1,6}\s+', lines[next_content].strip())
            )
            if not previous_is_heading and not next_is_heading:
                out.append('<br/>')
            i += 1
            continue

        # Code fence (non-latex)
        if stripped.startswith('```'):
            lang = stripped[3:].strip()
            i += 1
            code_lines = []
            while i < n and not lines[i].strip().startswith('```'):
                code_lines.append(lines[i])
                i += 1
            i += 1  # skip closing
            code_html = _escape('\n'.join(code_lines))
            lang_attr = f' data-lang="{_escape(lang)}"' if lang else ''
            out.append(f'<pre><code{lang_attr}>{code_html}</code></pre>')
            continue

        # Heading
        m = re.match(r'^(#{1,6})\s+(.+)$', stripped)
        if m:
            level = len(m.group(1))
            raw_title = m.group(2)
            # If the comment-to-anchor step inserted a <a id="..."></a> inside
            # the title (from a <!-- \label{} --> trailing comment), lift that
            # label out to use as the heading id and strip the anchor from the
            # displayed title.
            label_ids = re.findall(r'<a id="([^"]+)"></a>', raw_title)
            clean_title = re.sub(r'<a id="[^"]+"></a>', '', raw_title).strip()
            # A \dapper{} citation is no part of the heading's id.
            slug_title = (re.sub(r'\s*\\dapper\{[^{}]*\}', '', clean_title)
                          if '\\dapper{' in clean_title else clean_title)
            slug = label_ids[0] if label_ids else slugify(slug_title)
            title_inline = _convert_inline(clean_title, resolve_variable, resolve_citation=resolve_citation, resolve_ref=resolve_ref, hooks=hooks)
            extra_anchors = ''.join(
                f'<a id="{lid}"></a>' for lid in label_ids[1:]
            )
            out.append(f'<h{level} id="{slug}">{title_inline}</h{level}>{extra_anchors}')
            i += 1
            continue

        # Horizontal rule / page break
        if re.match(r'^---+$', stripped) or re.match(r'^\*\*\*+$', stripped):
            out.append('<hr/>')
            i += 1
            continue

        # Unordered list. Each item may span several soft-wrapped source lines;
        # fold the continuation lines (non-blank, not a new marker or block) into
        # the item so wrapped list entries render as one <li> instead of breaking
        # the list apart.
        if re.match(r'^[-*+]\s', stripped):
            out.append('<ul>')
            while i < n and re.match(r'^\s*[-*+]\s', lines[i]):
                item_lines = [re.sub(r'^\s*[-*+]\s+', '', lines[i]).strip()]
                i += 1
                while i < n and lines[i].strip() and not _is_block_start(lines[i]):
                    item_lines.append(lines[i].strip())
                    i += 1
                out.append(f'<li>{_convert_inline(" ".join(item_lines), resolve_variable, resolve_citation=resolve_citation, resolve_ref=resolve_ref, hooks=hooks)}</li>')
            out.append('</ul>')
            continue

        # Ordered list (same soft-wrap folding as the unordered case).
        if re.match(r'^\d+\.\s', stripped):
            out.append('<ol>')
            while i < n and re.match(r'^\s*\d+\.\s', lines[i]):
                item_lines = [re.sub(r'^\s*\d+\.\s+', '', lines[i]).strip()]
                i += 1
                while i < n and lines[i].strip() and not _is_block_start(lines[i]):
                    item_lines.append(lines[i].strip())
                    i += 1
                out.append(f'<li>{_convert_inline(" ".join(item_lines), resolve_variable, resolve_citation=resolve_citation, resolve_ref=resolve_ref, hooks=hooks)}</li>')
            out.append('</ol>')
            continue

        # Table: pipe-separated with `|---|` separator row
        if '|' in stripped and i + 1 < n and re.match(r'^\s*\|?\s*[-:]+', lines[i + 1]):
            block = []
            while i < n and '|' in lines[i].strip():
                block.append(lines[i])
                i += 1
            out.append(_convert_table(block, resolve_variable, resolve_citation, resolve_ref, hooks=hooks))
            continue

        # Blockquote
        if stripped.startswith('>'):
            quote_lines = []
            while i < n and lines[i].strip().startswith('>'):
                quote_lines.append(lines[i].strip().lstrip('>').strip())
                i += 1
            out.append('<blockquote>'
                       + _convert_inline(' '.join(quote_lines), resolve_variable,
                                         resolve_citation=resolve_citation,
                                         resolve_ref=resolve_ref, hooks=hooks)
                       + '</blockquote>')
            continue

        # Regular paragraph — gather until blank line / block boundary
        para_lines = []
        while i < n and lines[i].strip() and not _is_block_start(lines[i]):
            para_lines.append(lines[i].strip())
            i += 1
        if para_lines:
            # Join soft-wrapped source lines with a space (standard markdown
            # collapses single newlines within a paragraph) so prose reflows to
            # the page width instead of preserving the source line breaks, and so
            # emphasis spanning a wrap boundary still matches.
            out.append(f'<p>{_convert_inline(" ".join(para_lines), resolve_variable, resolve_citation=resolve_citation, resolve_ref=resolve_ref, hooks=hooks)}</p>')
            continue
        i += 1

    return '\n'.join(out)


def _is_block_start(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.startswith('#'):
        return True
    if stripped.startswith('```'):
        return True
    if re.match(r'^---+$', stripped) or re.match(r'^\*\*\*+$', stripped):
        return True
    if stripped.startswith('>'):
        return True
    if re.match(r'^[-*+]\s', stripped):
        return True
    if re.match(r'^\d+\.\s', stripped):
        return True
    return False
