#!/usr/bin/env python3
"""
Variable replacement engine for LaTeX templates.

Supports Python-style formatting:
  {{variable}}          -> Simple replacement
  {{variable:.2f}}      -> 2 decimal places
  {{variable:.3e}}      -> Scientific notation
  {{variable:,}}        -> Thousands separator
  {{variable:.1%}}      -> Percentage

Also handles figure references:
  {{fig:figure_id}}     -> \\includegraphics command
"""

import re
import csv
import logging
import json
from pathlib import Path
from typing import Any, Optional, Callable
from dataclasses import dataclass

from .md2latex import escape_percent

_VERBATIM_BEGIN_RE = re.compile(r'\\begin\{(?:verbatim\*?|Verbatim|lstlisting|minted)\}')
_VERBATIM_END_RE = re.compile(r'\\end\{(?:verbatim\*?|Verbatim|lstlisting|minted)\}')


@dataclass
class UndefinedVariable:
    """Track an undefined variable usage."""
    name: str
    format_spec: Optional[str]
    file_path: str
    line_number: int
    line_content: str


class VariableProcessor:
    """Process LaTeX templates with variable replacement."""

    def __init__(
        self,
        placeholder: str = "XXXX",
        figure_manifest: Optional[Any] = None,
        output_dir: Optional[Path] = None,
        crop_script: Optional[Path] = None,
        figures: Optional[dict] = None,
        figures_dir: Optional[Path] = None,
        target: str = "pdf",
        default_variations: Optional[dict] = None,
    ):
        self.variables: dict[str, Any] = {}
        # name → format spec applied when a token gives none (a variable's
        # `format:` in the manifest). `{{N:.1f}}` still wins over it.
        self.default_formats: dict[str, str] = {}
        self.placeholder = placeholder
        self.undefined_vars: list[UndefinedVariable] = []
        self.used_vars: set[str] = set()
        self.external_vars: dict[str, dict[str, Any]] = {}
        self.default_variations = default_variations or {}
        self.logger = logging.getLogger(__name__)

        # Figure processing (FigureManifest-based)
        self.figure_manifest = figure_manifest
        self.output_dir = output_dir
        self.crop_script = crop_script

        # Figure processing (manifest.yaml-based)
        # figures: dict mapping figure_id -> FigureEntry (from manifest)
        self.figures = figures or {}
        self.figures_dir = figures_dir
        self.target = target  # "pdf" | "html" | "preview" — drives artifact picking

    def load_variables(self, json_path: Path) -> int:
        """Load variables from a JSON file. Returns count of variables loaded."""
        if not json_path.exists():
            return 0
        with open(json_path, 'r') as f:
            data = json.load(f)
        self.variables.update(data)
        return len(data)

    def load_external_data(self, src_dir: Path, external_data_configs: list) -> None:
        """Load variables from external CSV/TSV/JSON files."""
        for config in external_data_configs:
            path = src_dir / config.source
            if not path.exists():
                self.logger.warning(f"External data file not found: {path}")
                continue

            if path.suffix == '.csv':
                with open(path, 'r', encoding='utf-8') as f:
                    reader = csv.DictReader(f)
                    self._process_rows(reader, config)
            elif path.suffix == '.tsv':
                with open(path, 'r', encoding='utf-8') as f:
                    reader = csv.DictReader(f, delimiter='\t')
                    self._process_rows(reader, config)
            elif path.suffix == '.json':
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self._process_rows(data, config)

    def _process_rows(self, rows, config):
        def is_na(val: Any) -> bool:
            """Check if a value represents 'Not Available'."""
            if val is None:
                return True
            s = str(val).strip().lower()
            return s in ("", "na", "n/a", "nan", "null")

        for row in rows:
            # Construct name from only columns that have values (not "NA")
            name_parts = [str(row[c]) for c in config.name_columns if not is_na(row[c])]
            if not name_parts:
                continue
            name = "_".join(name_parts)

            if name in self.variables:
                self.logger.warning(f"External variable '{name}' conflicts with manifest variable.")

            val = row[config.value_column]
            # Try to convert to numeric for proper formatting later
            try:
                if isinstance(val, str):
                    if '.' in val:
                        val = float(val)
                    else:
                        val = int(val)
                elif isinstance(val, (int, float)):
                    pass # already numeric
            except (ValueError, TypeError):
                pass

            vars_info = self.external_vars.setdefault(name, {
                "global_value": None,
                "variation_names": config.variation_columns,
                "variations": {}
            })
            if not config.variation_columns:
                vars_info["global_value"] = val
            else:
                # We need to distinguish between a row that has NO variation columns
                # and a row where variation columns ARE present but are all NA.
                is_all_na_variation = all(is_na(row[c]) for c in config.variation_columns)

                if is_all_na_variation:
                    vars_info["global_value"] = val
                else:
                    variation_vals = ["" if is_na(row[c]) else str(row[c]) for c in config.variation_columns]
                    key = tuple(variation_vals)
                    vars_info["variations"][key] = val

        # Post-process: if a variable has only one unique value across all variations,
        # treat it as a global default.
        for name, info in self.external_vars.items():
            if info["global_value"] is None and info["variations"]:
                unique_values = set(info["variations"].values())
                if len(unique_values) == 1:
                    info["global_value"] = list(unique_values)[0]

    def format_value(self, value: Any, format_spec: Optional[str]) -> str:
        """Format a value using Python format specification."""
        if value == "error":
            return "error"

        if format_spec is None or format_spec == '':
            return str(value) if not isinstance(value, str) else value

        try:
            if isinstance(value, str) and ',' in value:
                if format_spec.strip() == ',':
                    return value
                try:
                    clean = value.replace(',', '')
                    numeric = float(clean) if '.' in clean else int(clean)
                    return format(numeric, format_spec)
                except ValueError:
                    return value
            return format(value, format_spec)
        except (ValueError, TypeError):
            return str(value)

    def get_value(self, var_name: str, variations: Optional[dict] = None) -> Any:
        """Retrieve the numeric or string value of a variable."""
        # Check provided variations first
        if variations is not None and var_name in variations:
            return variations[var_name]

        if var_name in self.variables:
            return self.variables[var_name]

        if var_name in self.external_vars:
            ext = self.external_vars[var_name]
            if ext["global_value"] is not None:
                return ext["global_value"]

            # Use provided variations or default ones
            current_variations = variations if variations is not None else self.default_variations
            key = tuple(str(current_variations.get(n, "")) for n in ext["variation_names"])
            return ext["variations"].get(key, "NA")

        if var_name in self.default_variations:
            return self.default_variations[var_name]

        return None

    def evaluate_expression(self, expr: str, variations: Optional[dict] = None) -> Any:
        """Evaluate a simple arithmetic expression involving variables."""
        # Find all potential variable names (alphanumeric words)
        tokens = re.findall(r'[a-zA-Z_][a-zA-Z0-9_]*', expr)

        # Build evaluation context
        context = {}
        for token in set(tokens):
            val = self.get_value(token, variations)
            if val is not None:
                if isinstance(val, (int, float)):
                    context[token] = val
                elif isinstance(val, str):
                    # Try to convert to numeric for evaluation
                    try:
                        if '.' in val:
                            context[token] = float(val)
                        else:
                            context[token] = int(val)
                    except ValueError:
                        return "error"
                else:
                    # Found but not numeric-convertible
                    return "error"
            # If val is None, it might be a constant or we'll let eval fail if it's meant to be a var

        try:
            # Restrict eval to basic math. No __builtins__.
            return eval(expr, {"__builtins__": {}}, context)
        except Exception:
            return "error"

    def replace_variables(self, content: str, file_path: Optional[str] = None) -> str:
        """Replace all {{variable}}, {{variable:format}}, {{fig:name}}, and {{canva:N}} in content."""
        var_pattern = r'\{\{([a-zA-Z_][a-zA-Z0-9_]*)(?::([^}]+))?\}\}'
        op_pattern = r'\{\{op:\s*(.+?)\s*(?::([^}]+))?\}\}'
        fig_pattern = r'\{\{fig:([a-zA-Z_][a-zA-Z0-9_]*)\}\}'
        canva_pattern = r'\{\{canva:(\d+)\}\}'

        lines = content.split('\n')
        result_lines = []

        from .manifest import resolve_figure

        # A value goes into LaTeX as text, so the % of `{{X:.1%}}` has to be
        # escaped: bare, it makes LaTeX drop the rest of the line. A listing
        # prints what it holds, so a value in one stays as it is.
        verbatim = [False]

        def as_text(value: str) -> str:
            if self.target != "pdf" or verbatim[0]:
                return value
            return escape_percent(value)

        for line_num, line in enumerate(lines, start=1):
            if _VERBATIM_BEGIN_RE.search(line):
                verbatim[0] = True
            elif _VERBATIM_END_RE.search(line):
                verbatim[0] = False

            # Replace figures first (both {{fig:name}} and {{canva:N}} syntax)
            def _resolve_figure_tag(figure_id: str) -> str:
                """Resolve a figure ID to an \\includegraphics command."""
                # Try FigureManifest first (JSON-based)
                if self.figure_manifest and self.output_dir:
                    return self.figure_manifest.generate_includegraphics(
                        figure_id, self.output_dir, self.crop_script
                    )
                # Try manifest.yaml figures
                if figure_id in self.figures:
                    fig_entry = self.figures[figure_id]
                    width = getattr(fig_entry, 'width', '\\textwidth')
                    # Use the format resolver if we have a figures_dir; falls
                    # back to the legacy `source` attribute otherwise.
                    resolved_path = None
                    if self.figures_dir is not None:
                        resolved_path = resolve_figure(
                            fig_entry, self.target, self.figures_dir
                        )
                    if resolved_path is not None and resolved_path.exists():
                        # The LaTeX \input uses a path relative to the build's
                        # figures dir (which is flattened). Use just the basename
                        # so build.py's copy step can match it up.
                        rel = f"figures/{resolved_path.name}"
                        return f"\\includegraphics[width={width}]{{{rel}}}"
                    source = getattr(fig_entry, 'source', None)
                    if source:
                        return f"\\includegraphics[width={width}]{{{source}}}"
                    return f"% FIGURE PLACEHOLDER: {figure_id} (no source)"
                return f"\\includegraphics[width=\\textwidth]{{FIGURE:{figure_id}}}"

            def replace_figure(match: re.Match) -> str:
                return _resolve_figure_tag(match.group(1))

            def replace_canva(match: re.Match) -> str:
                return _resolve_figure_tag(match.group(1))

            line = re.sub(fig_pattern, replace_figure, line)
            line = re.sub(canva_pattern, replace_canva, line)

            # Handle calculations: {{op: expr :fmt}}
            def replace_op(match: re.Match) -> str:
                expr = match.group(1)
                format_spec = match.group(2)
                value = self.evaluate_expression(expr)
                return as_text(self.format_value(value, format_spec))

            line = re.sub(op_pattern, replace_op, line)

            # Then replace variables
            def replace_var(match: re.Match) -> str:
                var_name = match.group(1)
                format_spec = match.group(2) or self.default_formats.get(var_name)
                self.used_vars.add(var_name)

                value = self.get_value(var_name)

                if value is not None and value != self.placeholder:
                    return as_text(self.format_value(value, format_spec))

                self.undefined_vars.append(UndefinedVariable(
                    name=var_name, format_spec=format_spec,
                    file_path=file_path or "<unknown>",
                    line_number=line_num, line_content=line.strip(),
                ))
                return self.placeholder

            result_line = re.sub(var_pattern, replace_var, line)
            result_lines.append(result_line)

        return '\n'.join(result_lines)

    def process_file(self, input_path: Path, output_path: Path) -> None:
        """Process a template file and write the result."""
        content = input_path.read_text(encoding='utf-8')
        processed = self.replace_variables(content, str(input_path))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(processed, encoding='utf-8')

    def get_all_available_variables(self) -> list[str]:
        """Get a sorted list of all available variable names."""
        all_vars = set(self.variables.keys())
        all_vars.update(self.external_vars.keys())
        all_vars.update(self.default_variations.keys())
        return sorted(all_vars)

    def get_unused_variables(self) -> list[str]:
        """Get list of variables defined but never used."""
        return sorted(set(self.variables.keys()) - self.used_vars)

    def has_undefined_variables(self) -> bool:
        """Check if any undefined variables were encountered."""
        return len(self.undefined_vars) > 0

    def print_report(self, verbose: bool = False) -> None:
        """Print a summary report of variable usage."""
        print(f"\n  Variable Report")
        print(f"  {'='*50}")
        print(f"    Defined:   {len(self.variables)}")
        print(f"    Used:      {len(self.used_vars)}")
        print(f"    Undefined: {len(self.undefined_vars)}")

        if self.undefined_vars:
            print(f"\n    WARNING: Undefined variables ({len(self.undefined_vars)}):")
            print(f"    These will be replaced with '{self.placeholder}'")

            by_name: dict[str, list[UndefinedVariable]] = {}
            for uv in self.undefined_vars:
                by_name.setdefault(uv.name, []).append(uv)

            for var_name, usages in sorted(by_name.items()):
                fmts = [u.format_spec for u in usages if u.format_spec]
                fmt_str = f":{fmts[0]}" if fmts else ""
                print(f"      - {var_name}{fmt_str}")
                for usage in usages[:3]:
                    rel_path = Path(usage.file_path).name
                    print(f"          {rel_path}:{usage.line_number}")
                if len(usages) > 3:
                    print(f"          ... and {len(usages) - 3} more")

        if verbose:
            unused = self.get_unused_variables()
            if unused:
                print(f"\n    INFO: Unused variables ({len(unused)}):")
                for var in unused[:10]:
                    print(f"      - {var}")
                if len(unused) > 10:
                    print(f"      ... and {len(unused) - 10} more")
