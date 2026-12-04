# Siemens Protocol Tools — Design

## Purpose

Inspect, search, compare, and assemble Siemens MR protocols from PDF and
`.exar1` exports, with shared command-line and Python APIs. The project aims to
preserve acquisition order and copy links, expose searchable UI parameter names,
and produce scanner-usable archives by copying existing scans and applying
characterized UI edits. XA60 is the writing target. PDF profiles support VB17A,
VE11C, XA30 and XA60; representative older-release archive coverage remains work
to be done.

The [README](README.md#goals-and-current-capabilities) describes current
capabilities and limitations, [TODO.md](TODO.md) tracks outstanding work, and the
[scanner trial guide](docs/scanner_trial/README.md) describes hardware validation.
The sections below the architecture overview retain the PDF parser design; they
are not a complete specification of the newer archive workflows.

## Current architecture and boundaries

- `pipeline.py`, `profiles/`, `layout/`, and `model.py` reconstruct displayed
  protocol data from PDF exports.
- `exar/` reads archive containers, protocol trees, ASCCONV assignments, graph
  identities, execution order, copy references, and add-in content.
- `analysis/archive_view.py` exposes archive scans to analysis using
  characterized ASCCONV-to-UI mappings. ASCCONV takes precedence over stale
  Preview; raw internal assignments remain available for inspection.
- `analysis/query.py` and `analysis/glossary.py` provide shared searches and
  parameter discovery. The file-free glossary uses a catalog learned from PDF
  snapshots; mapping coverage and release-specific applicability are incomplete.
- `analysis/edit.py` provides transactional `EditSession` operations over the
  archive graph. It copies protocols or donor scans, changes steps and links,
  and patches only characterized UI representations. Unmapped and calculated
  variables are preserved. Changes requiring calculated slice positions are
  refused rather than repaired.
- `analysis/validation.py` checks structure and characterized XA60 semantics.
  `analysis/roundtrip.py` compares submitted and returned archives, keeping
  Preview regeneration and characterized save churn separate from substantive
  differences. Console observations are required to establish runnability;
  acquisition success and image quality require separate evidence.

**ASCCONV is authoritative; PDF and Preview are UI mapping evidence.** A known
mapping is not a complete description of a sequence's allowed parameter ranges
or dependencies. The supported writer validates before publication, but offline
validation cannot replace the installed sequence's checks on the scanner.
Low-level container serialization does not enforce the edit session's guarantees.

## Why this is not a plain text extraction job

Protocol printouts use geometric headers, two-column parameter tables, wrapped
labels and values, and repeated controls. Plain text extraction loses the
relationships needed to reconstruct them.

The original design anticipated scrambled fonts requiring OCR. The shipped
example PDFs instead have usable native text layers, including their headers,
across the supported releases. The parser runs native extraction first and falls
back to OCR only where text is missing or unusable. Exact native values are kept;
OCR readings can lose characters, spacing, or scan names and need review.

## Pipeline

The flow is: PDF in, JSON out, in five stages.

1. Load and page inventory. Open with PyMuPDF. For each page, extract native
   spans (text, bounding box, font name, size, weight) and compute a
   printable-character ratio. A low ratio flags a page that needs OCR.

2. Text acquisition per page. For native-text pages, keep the PyMuPDF spans.
   For OCR pages, rasterize at a configurable DPI (300 by default) and run
   tesseract in a mode that returns word-level bounding boxes, then rebuild
   span objects with the same shape as the native ones. Downstream code does
   not care which source a span came from.

3. Layout reconstruction. Group spans into rows by y-position and split each
   page into its two columns by x-position. Within a column, pair a
   left-aligned label with its right-aligned value. Detect section titles.
   Emit an ordered stream of (section, key, value) records per page.

4. Scan splitting. Detect the bordered header box that opens each scan and use
   it to cut the record stream into scans. A scan runs across page breaks
   until the next header box appears.

5. Assembly and output. Build the scan objects, attach the header metadata,
   collect the sections, compute the flattened view, and serialize to JSON.

## Layout reconstruction details

These printouts are two independent columns of small key/value tables. The
reconstruction has to deal with a few specifics that are easy to get wrong, so
they are called out here and are the main thing to tune against real files.

Column split. Each page has a left and a right column of tables. Assign every
span to a column by its x-coordinate against a page-width midpoint, then read
each column top to bottom, left column first. A scan's sections concatenate in
that order across all of its pages.

Section titles. A section title is a line that starts a run of key/value rows
and has no value paired to its right (for example `Routine`,
`Contrast - Common`, `Sequence - Part 1`). In native pages it is also bold,
which is a useful confirming signal. The primary rule is structural (a
standalone left-column line followed by key/value rows) so that it still works
on OCR pages, where font weight is not reliable.

Wrapped labels. Some labels wrap onto a second line while their value stays
aligned with the first line (for example `Start measurement without further
preparation` with the value `Off`). Row grouping must merge a continuation
line that has no value of its own into the label above it.

Header box. The box at the top of each scan holds two lines: a UNC-style path
whose last component is the protocol name, and a summary line of the form
`TA: ... Voxel size: ... PAT: ... Rel. SNR: ... : <sequence>`. Parse these into
scan-level metadata (name, path, TA, voxel size, PAT/iPAT, relative SNR,
sequence binary name, coil selection). The box is bold and boxed, which
distinguishes it from ordinary section titles by position.

## Scan splitting

The header box is the boundary marker. Detecting it gives both the split points
and the per-scan metadata. Practically, a page either opens a new scan (it
starts with a header box) or continues the previous one. The splitter walks the
page-ordered record stream, opens a new scan whenever it sees a header box, and
appends everything after it to the current scan until the next box.

## Output format

The JSON is hierarchical: file, then detected version, then a list of scans.
Each scan carries its header metadata, its sections as an ordered map of
key/value pairs, a flattened view, and the source page numbers.

```json
{
  "source_file": "examples/XA60/R01StressDyn.pdf",
  "software_version": "XA60",
  "detection": { "method": "header-string", "confidence": "high" },
  "scans": [
    {
      "index": 0,
      "name": "T1_MEMPRAGE_64ch",
      "path": "\\Research\\Investigators\\Belleau\\R01StressDyn\\T1_MEMPRAGE_64ch",
      "header": {
        "ta": "6:02 min",
        "voxel_size_mm": "1.0x1.0x1.0",
        // spectroscopy prints "voi_mm" here instead, from a "VoI:" label
        "pat": "2",
        "rel_snr": "1.00",
        "sequence": "tfl_me",
        "coil_selection": "Manual"
      },
      "sections": {
        "Routine": { "Slab Group": "1", "Slices per Slab": "176", "TR": "2530.0 ms" },
        "Contrast - Common": { "TR": "2530.0 ms", "TI": "1100 ms" }
      },
      "flat": {
        "TR": {
          "value": "2530.0 ms",
          "sections": ["Routine", "Contrast - Common"],
          "conflict": false
        }
      },
      "pages": [7, 8, 9]
    }
  ]
}
```

### Handling parameters that appear in several sections

Many parameters are printed in more than one section of the same scan (TR, FoV,
slice thickness, and so on). The hierarchy keeps each occurrence under the
section it appeared in, so no reading is dropped.

The `flat` view then collapses each key to a single entry and records which
sections it came from. When every occurrence agrees, `conflict` is false and
the shared value is stored. When occurrences disagree, `conflict` is true and
the per-section values are kept so the discrepancy is visible instead of one
value being chosen at random. This makes cross-section inconsistencies easy to
find, which is exactly the kind of thing worth catching before a rebuild.

Values are kept as raw strings by default (`"2530.0 ms"`). A normalized numeric
layer that splits value and unit (`{"value": 2530.0, "unit": "ms"}`) is a
reasonable later addition and is listed under future work.

## Version flexibility

Everything version-specific lives in a small profile object. A profile declares
only what differs between releases:

- how to recognize the version from a page (header string patterns, and whether
  native body text is present),
- where the version and scanner strings sit,
- header-box geometry and the summary-line format,
- whether pages are expected to be native-text or OCR-only,
- any column or row thresholds that need adjusting for that release's layout.

Profiles register themselves in a small registry. Auto-detection tries each
profile's recognizer against the first page or two and picks the best match,
with `--release` available to force a choice. Adding a new version means
writing a profile and, if its layout differs, adjusting a threshold or two. The
core extraction, layout, splitting, and output code stays shared.

Detection signals for the current four:

- XA60: the header contains `Numaris/X` and a `VA60` build string.
- XA30: the header contains `Numaris/X` and a `VA30` build string.
- VB17A: the header carries `syngo MR B17`.
- VE11C: the header names the scanner (`Prisma`) with neither a Numaris/X build
  string nor a `syngo MR B__`, and the page body has a native Helvetica text layer.
  It prints no version string of its own, so it is identified by exclusion.

The build string must be matched exactly, not as `VA__`. A pattern loose
enough to cover a sibling release makes that release detect as this one at
high confidence rather than ambiguously — the failure is silent, because
Numaris/X releases share a header grammar and parse fine under the wrong
profile while reporting the wrong version and selecting the wrong vocabulary.

In practice every example of every release carries a usable native text layer,
so the OCR expectation below has never fired; see the note in `README.md`.

Treat detection as best-effort and always allow the override. The examples
folder layout below also gives the test harness a ground-truth label per file.

## Proposed package layout

```
<tool-home>/
  Design.md
  README.md
  pyproject.toml
  src/siemens_protocol/
    __init__.py
    cli.py              # argument parsing, batch mode, entry point
    pipeline.py         # orchestrates the five stages
    model.py            # Protocol / Scan / Section dataclasses + JSON
    flatten.py          # flattened view and conflict detection
    debug.py            # --emit-debug span/geometry dumps
    extract/
      __init__.py
      spans.py          # Span dataclass and page model
      native.py         # PyMuPDF span extraction + printable-ratio check
      ocr.py            # rasterize + tesseract -> spans
    layout/
      __init__.py
      columns.py        # column assignment by x
      rows.py           # row grouping by y, wrapped-label merge
      sections.py       # section-title detection, key/value pairing
    split.py            # header-box detection and scan boundaries
    profiles/
      __init__.py
      base.py           # VersionProfile base class + registry
      numaris_x.py      # header grammar shared by XA30 and XA60
      vb17a.py
      ve11c.py
      xa30.py
      xa60.py
    skills/             # agent skills shipped as package data; `spt skill install`
      siemens-protocol/SKILL.md      # using the spt command line
      siemens-protocol-mcp/SKILL.md  # driving the `spt mcp` server's tools
  examples/
    VB17A/*.pdf
    VE11C/*.pdf
    XA30/*.pdf
    XA60/*.pdf
  tests/
    test_*.py
```

## Command line interface

```
spt parse FILE.pdf [options]
spt parse DIR/     [options]   # batch over a directory
spt list  FILE.pdf [options]   # scan inventory with total TA

--out PATH            write JSON here (default: alongside input, .json)
--release {auto,VB17A,VE11C,XA30,XA60}  force a profile (default: auto)
--version             print the tool's own version and exit
--ocr {auto,always,never}     control OCR fallback (default: auto)
--dpi N               rasterization DPI for OCR pages (default: 300)
--tesseract PATH      tesseract binary, when installed off PATH
--flatten             include the flattened per-scan view (on by default)
--emit-debug PATH     dump per-span geometry for tuning a new version
```

Batch mode walks a directory, parses each PDF, and writes one JSON per file,
which is what the `examples/` tree is set up for.

## Dependencies

- PyMuPDF for native extraction and rasterization. The only hard dependency,
  and it publishes wheels for Linux, macOS and Windows.
- pytesseract and Pillow for the OCR path, behind an `ocr` extra rather than in
  the core dependencies. The extra also needs a native tesseract binary, which
  is the one thing pip cannot supply on any platform; since no example file of
  any release takes the OCR path, requiring it would put a system package in
  front of every user for a fallback none of them reaches.

Everything else is standard library, so the wheel is `py3-none-any`.

## Portability

The parser has no platform-specific logic, but three things are
platform-dependent and each is handled at one place:

- **Finding tesseract.** Searched in order: `--tesseract`, the
  `SIEMENS_PROTOCOL_TESSERACT` variable, `PATH`, then the platform's usual
  install directory. The last step is what makes a stock Windows install work
  at all: its installer writes to Program Files and adds nothing to `PATH`, so
  a `PATH`-only lookup reports tesseract missing on a machine that has it. The
  error message quotes that platform's install command, not all three.
- **Output encoding.** Values routinely contain multiplication signs,
  superscripts and the minus sign. A Windows console reports UTF-8 but a
  *redirected* stream falls back to the legacy code page, which has no `×` or
  `³` in cp437 and no `−` in cp1252. The CLI therefore puts stdout and stderr
  on UTF-8 before doing anything else, matching what the JSON writer already
  does. The failure it prevents depends on redirection rather than on content,
  which makes it hard to attribute.
- **Path separators.** Paths are used through `os.path` throughout, which is
  portable. The one place that matters is a path *written into a file*: the
  golden snapshots record a repo-relative source path and compare it across
  machines, so it is normalized to POSIX form. Without that, a Windows run
  fails every snapshot on the separator before comparing a parameter.

## Testing

The example files live under `examples/VERSIONNUMBER/`, for instance
`examples/VB17A/`, `examples/VE11C/`, `examples/XA30/` and `examples/XA60/`. The parent folder name is the expected
software version for each file, which gives the test harness a ground-truth
label for free and lets it check auto-detection at the same time.

Suggested checks:

- Version auto-detection matches the folder name for every example.
- Scan count and scan names match a small hand-checked expectation per file.
- A handful of known parameter values per scan match exactly, including at
  least one value that appears in multiple sections, to confirm both the
  hierarchy and the flattened view.
- Conflict detection fires on a constructed case where two sections disagree.
- Golden JSON snapshots per example file, regenerated deliberately, so layout
  or profile changes surface as reviewable diffs.

Use full, uncropped exports for the golden snapshots. Cropped samples do not
exercise the scan splitter across a realistic run of scans.

## Skill packaging

Two skills ship inside the package, under `src/siemens_protocol/skills/`,
and `spt skill install` copies them into Claude Code's skills directory. They
are package data rather than repository files so that the copy an agent reads
always describes the installed version; rerunning the command after an upgrade
refreshes it, and a copy someone edited is refused rather than overwritten
unless `--force` is given. Links inside them are absolute, because an
installed copy has no repository around it.

`siemens-protocol` describes when to reach for the tool (any Siemens protocol
PDF or archive) and how to call the CLI. `siemens-protocol-mcp` is its
counterpart for the MCP server: the tools document their own arguments, so the skill covers what a
schema cannot -- the order to call them in, that results are paged windows,
that a printout and an archive answer different questions, and that a writer
refusal is reported rather than worked around.

## Diff command

Implemented; see `README.md`. Compares two protocols scan by scan, or two
individual scans within or across protocols, separating substantive parameter
differences from cosmetic relabeling between releases.

Differences are grouped under the section that prints them in the right-hand
protocol, in that file's printed section order, because the right-hand side is
the one being edited. The section provenance comes free from the flattened
view, which already records it to detect cross-section conflicts. `--filter`
restricts the report to one top-level section; it applies after the two sides
are paired, so a parameter that moved between cards is still matched rather
than reported as an addition on one side and a removal on the other.

## Future work

- Numeric normalization layer that splits value and unit and coerces types,
  kept separate from the raw string capture.
- Per-version fixtures added as new software releases arrive, each with its own
  profile and golden snapshots.
