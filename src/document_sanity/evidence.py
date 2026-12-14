"""The evidence file: what a manifest's `evidence:` key names.

A manifest may name an evidence file (`evidence: <path relative to the
manifest>`), the JSON that `sanitism accounts export` writes. document-sanity
only reads it; nothing here depends on sanitism or on DAPPER. Its shape:

    {"evidence": 1, "dapper": "…",
     "objects": {"<handle>": {"kind": "…", "id": "dapper:…", …}},
     "variables": {"<score name>": "<claim handle>"},
     "files_by_sha256": {"<sha256>": "<file handle>"}}

With no `evidence:` key every build is what it was before. With one:

- `\\dapper{handle}` cites any object of the file. The review page shows it as
  a chip; a publication output drops it, or lists it in the references
  (`dapper_citations: drop | references`, default drop).
- A variable is traced when `variables` has its name and the claim's score
  has the manifest value; a figure or table is traced when the SHA-256 of the
  printed file is in `files_by_sha256`.
- `{{op: …}}` numbers keep their evaluation; this module also reads the
  expression as an operand tree (`op_tree`) so the page can show it.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .verbatim import mask_code, unmask_code

EVIDENCE_VERSION = 1
CITATION_MODES = ("drop", "references")

# `\dapper{handle}`. A handle has no spaces or braces.
DAPPER_TOKEN_RE = re.compile(r'\\dapper\{([^{}]*)\}')
# The token with the whitespace before it, for an inline span of HTML.
DAPPER_INLINE_RE = re.compile(r'\s*\\dapper\{([^{}]*)\}')
# Dropping tokens from a whole document never joins two lines. Mid-line, a
# token goes with the spaces before it (`mid`). Tokens that open a line go
# with the spaces after them, and the line keeps its indent and its break
# (`line`); a line of nothing but tokens goes whole (`eol` matched), so no
# blank line (a paragraph break) is left in its place.
_DAPPER_DROP_RE = re.compile(
    r'(?P<line>^(?P<indent>[ \t]*)(?:\\dapper\{[^{}]*\}[ \t]*)+(?P<eol>\n|\Z)?)'
    r'|(?<=\S)[ \t]*\\dapper\{(?P<mid>[^{}]*)\}', re.M)


def _dropper(found: list[str], keep=lambda m: False):
    def drop(m: re.Match) -> str:
        if keep(m):
            return m.group(0)
        if m.group('line') is not None:
            found.extend(h.strip() for h in DAPPER_TOKEN_RE.findall(m.group('line')))
            return '' if m.group('eol') is not None else m.group('indent')
        found.append(m.group('mid').strip())
        return ''
    return drop

# How the reference list names each kind of object.
KIND_NAME = {
    "claim": "claim", "account": "scientific account", "file": "file",
    "run": "workflow run", "pipeline": "pipeline",
}


class EvidenceError(ValueError):
    """The manifest's evidence file can't be used."""


@dataclass
class Evidence:
    path: Path
    objects: dict[str, dict] = field(default_factory=dict)
    variables: dict[str, str] = field(default_factory=dict)
    files_by_sha256: dict[str, str] = field(default_factory=dict)
    dapper: Optional[str] = None

    def score_of(self, name: str) -> tuple[Optional[str], Optional[dict]]:
        """(claim handle, the claim's score called `name`) for a score name."""
        handle = self.variables.get(name)
        claim = self.objects.get(handle) if handle else None
        if not isinstance(claim, dict) or claim.get("kind") != "claim":
            return handle, None             # only a claim's scores are checked at load
        for score in claim.get("scores") or []:
            if isinstance(score, dict) and score.get("name") == name:
                return handle, score
        return handle, None

    def traced(self, name: str, value: Any) -> Optional[str]:
        """The claim handle when a variable of this name and value is traced."""
        handle, score = self.score_of(name)
        if score is not None and same_value(value, score.get("value")):
            return handle
        return None

    def mismatch(self, name: str, value: Any) -> Optional[str]:
        """Why a variable whose name the file knows is not traced, or None."""
        if name not in self.variables:
            return None
        handle, score = self.score_of(name)
        if score is None:
            return f"{handle} has no score named {name}"
        if not same_value(value, score.get("value")):
            return f"{value!r} here, {score.get('value')!r} in the evidence file ({handle})"
        return None


def load_evidence(path: Path) -> Evidence:
    """Read and check an evidence file. Raises EvidenceError."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise EvidenceError(f"can't read the evidence file {path}: {e.strerror or e}") from None
    except UnicodeDecodeError as e:
        raise EvidenceError(f"the evidence file {path} is not UTF-8 text: {e}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise EvidenceError(f"the evidence file {path} is not JSON: {e}") from None
    if not isinstance(data, dict):
        raise EvidenceError(f"the evidence file {path} is not a JSON object")
    version = data.get("evidence")
    if isinstance(version, bool) or version != EVIDENCE_VERSION:
        raise EvidenceError(
            f"the evidence file {path} is version {version!r}; this document-sanity "
            f"reads version {EVIDENCE_VERSION}"
        )
    parts = {}
    for key in ("objects", "variables", "files_by_sha256"):
        value = data.get(key, {})
        if not isinstance(value, dict):
            raise EvidenceError(f"the evidence file {path}: `{key}` is not an object")
        parts[key] = value
    where = _shape_error(parts) or _non_finite(data, "")
    if where:
        raise EvidenceError(f"the evidence file {path}: {where}")
    return Evidence(path=Path(path), dapper=data.get("dapper"), **parts)


# What the builder reads from an object, by kind: field -> its shape. "text"
# is a string; "texts" a list of strings; "records" a list of objects, and
# ("record", {...}) one object, each with the fields given checked in turn.
# Other fields, and these when absent, are not checked.
_COMMON = {"kind": "text", "id": "text", "name": "text", "label": "text",
           "statement": "text", "proposition": "text"}
_SHAPES = {
    "claim": {"account": "text", "derived_from": "texts",
              "scores": ("records", {"name": "text", "located": ("records", {"file": "text"})})},
    "file": {"sha256": "text", "generated_by": ("record", {"run": "text"}),
             "used_by": ("records", {"run": "text"})},
    "run": {"run": "text", "pipeline": "text", "inputs": ("records", {"file": "text"}),
            "outputs": ("records", {"file": "text"})},
    "pipeline": {"definition": "text"},
    "account": {"claims": "texts"},
}
_TYPE_NAME = {dict: "an object", list: "a list", str: "text", bool: "true or false",
              int: "a number", float: "a number", type(None): "null"}


def _shape_error(parts: dict) -> Optional[str]:
    """Where the evidence file's shape differs from what the builder reads, or None."""
    for key in ("variables", "files_by_sha256"):
        for name, value in parts[key].items():
            if not isinstance(value, str):
                return f'{key}["{name}"] is {_TYPE_NAME.get(type(value), type(value).__name__)}, expected a handle (text)'
    for handle, obj in parts["objects"].items():
        where = f'objects["{handle}"]'
        if not isinstance(obj, dict):
            return f"{where} is {_TYPE_NAME.get(type(obj), type(obj).__name__)}, expected an object"
        kind = obj.get("kind")
        fields = dict(_COMMON, **(_SHAPES.get(kind, {}) if isinstance(kind, str) else {}))
        err = _check_fields(obj, fields, where)
        if err:
            return err
    return None


def _check_fields(obj: dict, fields: dict, where: str) -> Optional[str]:
    for name, shape in fields.items():
        if name not in obj:
            continue
        err = _check(obj[name], shape, f"{where}.{name}")
        if err:
            return err
    return None


def _check(value: Any, shape, where: str) -> Optional[str]:
    def got(v: Any) -> str:
        return _TYPE_NAME.get(type(v), type(v).__name__)

    if shape == "text":
        return None if isinstance(value, str) else f"{where} is {got(value)}, expected text"
    if shape == "texts":
        if not isinstance(value, list):
            return f"{where} is {got(value)}, expected a list of text"
        bad = next((i for i, v in enumerate(value) if not isinstance(v, str)), None)
        return None if bad is None else f"{where}[{bad}] is {got(value[bad])}, expected text"
    kind, fields = shape
    if kind == "record":
        if not isinstance(value, dict):
            return f"{where} is {got(value)}, expected an object"
        return _check_fields(value, fields, where)
    if not isinstance(value, list):
        return f"{where} is {got(value)}, expected a list of objects"
    for i, item in enumerate(value):
        if not isinstance(item, dict):
            return f"{where}[{i}] is {got(item)}, expected an object"
        err = _check_fields(item, fields, f"{where}[{i}]")
        if err:
            return err
    return None


def _non_finite(value: Any, where: str) -> Optional[str]:
    """Where a NaN or an infinity sits (Python's json reads them; a browser's
    JSON.parse does not, and the page's review layer would not start)."""
    if isinstance(value, float) and not math.isfinite(value):
        return f"{where or 'the top level'} is {value!r}, which is not a number JSON allows"
    if isinstance(value, dict):
        for k, v in value.items():
            err = _non_finite(v, f'{where}["{k}"]' if where else str(k))
            if err:
                return err
    elif isinstance(value, list):
        for i, v in enumerate(value):
            err = _non_finite(v, f"{where}[{i}]")
            if err:
                return err
    return None


def manifest_evidence(manifest) -> Optional[Evidence]:
    """The manifest's evidence file, loaded once per Manifest; None with no key."""
    if not getattr(manifest, "evidence", None):
        return None
    cached = getattr(manifest, "_evidence_cache", None)
    if cached is None:
        cached = load_evidence(manifest.evidence_path)
        manifest._evidence_cache = cached
    return cached


def citation_mode(manifest) -> str:
    """`dapper_citations`: drop (default) or references. Raises EvidenceError."""
    mode = getattr(manifest, "dapper_citations", None) or "drop"
    if mode not in CITATION_MODES:
        raise EvidenceError(f"dapper_citations: {mode!r} (expected drop or references)")
    return mode


def same_value(a: Any, b: Any) -> bool:
    """A manifest value and a claim score's value are the same number or text."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if a is None or b is None:
        return False
    na, nb = _number(a), _number(b)
    if na is not None and nb is not None:
        return na == nb
    return str(a) == str(b)


def _number(v: Any) -> Optional[float]:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.replace(",", ""))
        except ValueError:
            return None
    return None


_SHA_CACHE: dict[tuple[str, float, int], str] = {}


def sha256_file(path: Path) -> Optional[str]:
    """SHA-256 of a file's bytes, or None when it can't be read."""
    try:
        st = path.stat()
        key = (str(path.resolve()), st.st_mtime, st.st_size)
        if key not in _SHA_CACHE:
            _SHA_CACHE[key] = hashlib.sha256(path.read_bytes()).hexdigest()
        return _SHA_CACHE[key]
    except OSError:
        return None


# ── \dapper{} in publication outputs ─────────────────────────────────────────

def drop_dapper(text: str) -> tuple[str, list[str]]:
    """(text without its `\\dapper{}` tokens and the space before each, the handles).

    Code (inline spans and non-LaTeX fences) is left as written."""
    if "\\dapper{" not in text:
        return text, []
    masked, code = mask_code(text)
    found: list[str] = []
    return unmask_code(_DAPPER_DROP_RE.sub(_dropper(found), masked), code), found


# What a PDF build defines `\dapper` as when a token still reaches LaTeX
# (a template, a title, a variable value): nothing, and no space before it.
# `\ifhmode` keeps `\unskip` out of vertical mode (a token opening a paragraph).
DAPPER_LATEX_DEF = r'\providecommand{\dapper}[1]{\ifhmode\unskip\fi}'
# `\dapper` as a LaTeX control word.
DAPPER_LATEX_RE = re.compile(r'\\dapper(?![A-Za-z@])')
# LaTeX that is printed as written: verbatim environments and \verb.
_TEX_VERBATIM_RE = re.compile(
    r'\\begin\{(verbatim\*?|Verbatim|lstlisting|minted)\}.*?\\end\{\1\}'
    r'|\\verb\*?([^A-Za-z\s*]).*?\2', re.S)


def dapper_in_latex(text: str) -> bool:
    """Whether LaTeX source uses `\\dapper` outside verbatim."""
    return "\\dapper" in text and bool(DAPPER_LATEX_RE.search(_TEX_VERBATIM_RE.sub("", text)))


def drop_dapper_tex(text: str) -> tuple[str, list[str]]:
    """`drop_dapper` for LaTeX source (a `.tex` section or table): the same
    rule, with verbatim environments and `\\verb` left as written."""
    if "\\dapper{" not in text:
        return text, []
    found: list[str] = []
    spans = [v.span() for v in _TEX_VERBATIM_RE.finditer(text)]

    def in_verbatim(m: re.Match) -> bool:
        return any(a <= m.start() < b for a, b in spans)

    return _DAPPER_DROP_RE.sub(_dropper(found, in_verbatim), text), found


def reference_entry(handle: str, obj: dict) -> dict:
    """{title, kind, id} for the reference list entry of a cited object."""
    kind = obj.get("kind", "")
    if kind == "claim":
        title = obj.get("proposition") or obj.get("statement") or handle
    elif kind == "run":
        title = obj.get("name") or (f"Run {obj['run']}" if obj.get("run") else handle)
    else:
        title = obj.get("name") or obj.get("label") or handle
    title = str(title).strip()
    if title and title[-1] not in ".!?":
        title += "."
    return {"title": title, "kind": KIND_NAME.get(kind, kind), "id": obj.get("id", "")}


# ── the objects a page embeds ────────────────────────────────────────────────

def _references(obj: dict) -> list[str]:
    """Handles one object leads to (an account's claims are not followed)."""
    out: list[Any] = []
    kind = obj.get("kind")
    if kind == "claim":
        out.append(obj.get("account"))
        out += obj.get("derived_from") or []
        for score in obj.get("scores") or []:
            for loc in (score or {}).get("located") or []:
                out.append((loc or {}).get("file"))
    elif kind == "file":
        out.append((obj.get("generated_by") or {}).get("run"))
        out += [(u or {}).get("run") for u in obj.get("used_by") or []]
    elif kind == "run":
        out.append(obj.get("pipeline"))
        out += [(x or {}).get("file") for x in (obj.get("inputs") or []) + (obj.get("outputs") or [])]
    elif kind == "pipeline":
        out.append(obj.get("definition"))
    return [h for h in out if isinstance(h, str)]


def embedded_objects(objects: dict[str, dict], roots) -> dict[str, dict]:
    """The objects a page needs: `roots` and everything they lead to.

    An account brings its claims' records (its panel lists them) but not what
    those claims lead to."""
    keep: dict[str, dict] = {}
    stack = sorted({r for r in roots if isinstance(r, str)}, reverse=True)
    while stack:
        h = stack.pop()
        if h in keep or not isinstance(objects.get(h), dict):
            continue
        keep[h] = objects[h]
        stack.extend(sorted(_references(objects[h]), reverse=True))
    for h in sorted(keep):
        if keep[h].get("kind") == "account":
            for c in keep[h].get("claims") or []:
                if isinstance(c, str) and c not in keep and isinstance(objects.get(c), dict):
                    keep[c] = objects[c]
    return {h: keep[h] for h in sorted(keep)}


def script_json(data: Any) -> str:
    """JSON for a <script type="application/json"> block: sorted keys, and no
    `<` (so no `</script>` or `<!--`) inside it."""
    return json.dumps(data, indent=1, sort_keys=True, allow_nan=False).replace("<", "\\u003c")


# ── {{op: …}} as an operand tree ─────────────────────────────────────────────

_OPS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/"}
_DAPPER_OP = {"+": "SUM", "-": "DIFFERENCE", "*": "PRODUCT", "/": "RATIO", "pct": "PERCENTAGE"}
_HUNDRED = {"k": "const", "value": 100}


class NotTraceable(ValueError):
    """The expression is outside + - * / over variables and numbers."""


def op_tree(expr: str, leaf) -> dict:
    """The operand tree of `expr`, values filled in. Raises NotTraceable.

    `leaf(name)` returns the leaf for a variable ({"k": "var", "name", "value",
    …}) or None when the name is not a variable with a number. `100 * a / b`
    and `100 * (a / b)` are one percentage; `a + b + c` is one sum.
    """
    try:
        node = ast.parse(expr.strip(), mode="eval").body
    except SyntaxError:
        raise NotTraceable("the expression does not parse") from None
    t = _tree(node, leaf)
    try:
        _value(t)
    except ArithmeticError as e:            # a / 0: the builder prints `error`
        raise NotTraceable(f"it can't be computed ({e})") from None
    if any(isinstance(x["value"], float) and not math.isfinite(x["value"]) for x in _nodes(t)):
        # .inf or .nan in a variable, or an overflow: JSON has no such number
        raise NotTraceable("it is not a finite number")
    return t


def _nodes(t: dict) -> list[dict]:
    return [t] + ([x for a in t["args"] for x in _nodes(a)] if t["k"] == "op" else [])


def _is_op(t: dict, op: str) -> bool:
    return t["k"] == "op" and t["op"] == op


def _tree(n: ast.AST, leaf) -> dict:
    if isinstance(n, ast.Constant) and type(n.value) in (int, float):
        return {"k": "const", "value": n.value}
    if isinstance(n, ast.Name):
        t = leaf(n.id)
        if t is None:
            raise NotTraceable(f"{n.id} is not a variable with a number")
        return t
    if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
        op, a, b = _OPS[type(n.op)], _tree(n.left, leaf), _tree(n.right, leaf)
        if op == "/" and _is_op(a, "*") and len(a["args"]) == 2 and a["args"][0] == _HUNDRED:
            return {"k": "op", "op": "pct", "args": [a["args"][1], b]}           # 100 * a / b
        if op == "*" and _HUNDRED in (a, b) and (_is_op(a, "/") or _is_op(b, "/")):
            return {"k": "op", "op": "pct", "args": (a if _is_op(a, "/") else b)["args"]}  # 100 * (a / b)
        args = (a["args"] if op in "+*" and _is_op(a, op) else [a]) + [b]       # a + b + c is one sum
        return {"k": "op", "op": op, "args": args}
    raise NotTraceable("only + - * / over variables and numbers can be traced")


def _value(t: dict) -> Any:
    if t["k"] != "op":
        return t["value"]
    v = [_value(a) for a in t["args"]]
    if t["op"] == "+":
        r = sum(v)
    elif t["op"] == "*":
        r = 1
        for x in v:
            r *= x
    elif t["op"] == "-":
        r = v[0] - v[1]
    else:
        r = (100 if t["op"] == "pct" else 1) * v[0] / v[1]
    t["value"] = r
    return r


def leaves(t: dict) -> list[dict]:
    return [t] if t["k"] != "op" else [x for a in t["args"] for x in leaves(a)]


def as_dapper(t: dict) -> tuple[Optional[str], Optional[str]]:
    """The derivation as DAPPER's ValueDerivation would name it, or why it can't."""
    if t["k"] == "var":
        return (t["name"], None) if t.get("handle") else (None, f"{t['name']} has no located value")
    if t["k"] == "const":
        return None, "a constant is an operand"
    parts = [as_dapper(a) for a in t["args"]]
    bad = next((why for name, why in parts if name is None), None)
    if bad:
        return None, bad
    return _DAPPER_OP[t["op"]] + "(" + ", ".join(name for name, _ in parts) + ")", None


# ── the review layer's own CSS and JS (shipped beside this module) ──────────

def review_assets() -> tuple[str, str]:
    here = Path(__file__).parent
    return (here / "review.css").read_text(encoding="utf-8"), (here / "review.js").read_text(encoding="utf-8")
