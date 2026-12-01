# Imports

A manifest can take variables, figures and tables from another manifest, so a
number that a paper, its proposal and its talk all quote is written down once.

```yaml
# src/manuscript/manifest.yaml
imports:
  - from: ../../../shared            # a folder holding manifest.yaml, or a YAML file
    variables: [cohort_size, effect_size]
    figures: [study_design]
    tables: all
  - from: ../proposal                # another document in this project
    variables: {BUDGET: total_budget}   # local name: the name over there
```

Then use them like anything declared locally: `{{cohort_size}}`,
`{{fig:study_design}}`, `{{tab:cohort}}`.

## What `from` can point at

Any manifest that follows the shape below. `from` is relative to the manifest
that declares the import.

| Target | Example |
|---|---|
| A shared folder: `manifest.yaml` plus `figures/` and `tables/` | `../../../shared` |
| Another document | `../proposal` |
| A [presentation-sanity](https://github.com/yakaboskic/presentation-sanity) project | `../../../present` |
| A YAML file by name | `../../numbers.yaml` |

The target is read as plain YAML, never built, so it doesn't have to be a
document-sanity project. presentation-sanity reads the same `imports:` block
the same way, which is what lets one `shared/manifest.yaml` feed a paper and a
deck.

## Choosing what to import

Each of `variables`, `figures` and `tables` takes one of:

| Form | Meaning |
|---|---|
| `all` | everything of that kind the target declares |
| `[a, b]` | those names |
| `{LOCAL: remote}` | `remote` over there, used as `LOCAL` here (a list item can be a one-key mapping too) |

An entry that names none of the three imports everything. `- ../../../shared`
is short for that.

## The shared shape

**Variables.** A bare value, or a mapping with `value`. Provenance can be flat
or nested under `provenance:`; both tools read both. `format` is the spec a
token uses when it gives none, so `{{cohort_size}}` prints `12,453` here and
`<DataValue var="cohort_size" />` prints the same in a deck. A spec on the
token (`{{cohort_size:d}}`) still wins.

```yaml
variables:
  cohort_size:
    value: 12453
    format: ","
    description: "Participants after QC filtering"
    source: data/results.csv
    command: python scripts/qc.py
    updated: "2026-09-30"
```

**Figures.** Declared under `figures:` and found as files, in this order: the
entry's `formats:` and `source:` paths, `figures/<id>/<id>.<ext>` next to the
target manifest, then `public/figures/<id>.<ext>` (where presentation-sanity
exports what it draws). Each output still picks its best format: PDF prefers
`.pdf`, the HTML viewer `.html` or `.svg`, Word a raster. `width`, `crop` and
`caption_height` come along.

**Tables.** A `source` file and a `format` (`csv`, `tsv`, `markdown`,
`latex`). When `format` is left out it is taken from the extension.

`source`, `data` and `command` in an imported entry's provenance stay as
written, relative to the manifest that declares them. The HTML viewer's
provenance panel adds "imported from …" with that manifest's path.

## What fails

An import resolves or the command stops; nothing falls back to `XXXX`.

- the target doesn't exist, or has no `manifest.yaml`
- the target doesn't declare the name (its own imports are not passed on:
  import from the manifest that defines the thing)
- the name is also defined in this manifest, or imported twice (import one
  under another name)
- a variable has no `value`, a figure has no file, a table's file is missing
- an imported figure file has the same file name as one under this document's
  `figures/` (a build puts them in one folder)
- the target sets `metadata.notice`. `site` refuses to publish a document with
  a notice, and an import would carry its contents past that check. It is
  allowed when this document carries a notice too, or when the entry says
  `allow_notice: true`.

`build`, `html`, `word`, `preview`, `check` and `site` all stop on these.

What an import guarantees is that the thing exists. Whether an output can use
the formats that exist is the same rule as for a local figure: Word needs a
raster (`.png`, `.jpg`) and shows a captioned placeholder without one, and
pdflatex can't include an `.svg`. Give a shared figure a `.png` next to its
`.svg` if a paper will use it.

## Where the files go

Imported figures and tables are copied into each build next to the local ones
(`out/<doc>/latex/figures/`, `out/<doc>/html/figures/`, …). Preview blocks
point at the original file with a relative path, so they render on GitHub as
long as the target is in the same repository.

`document-sanity new-version` copies a document folder as it is, `imports:`
included. The copy sits next to the original, so its relative paths still
resolve; and because an import is a pointer, a snapshot keeps following the
shared value. To freeze a number in a snapshot, define it in that snapshot's
manifest instead of importing it.
