---
name: siemens-protocol-mcp
description: Drive the siemens-protocol MCP server (tools list_inputs, inspect_archive, inspect_protocol, search_scans, lookup_glossary, compare_protocols, compare_archives, check_protocol, validate_archive, compare_scanner_return, inspect_diffusion, review_archive_change, inspect_review, export_archive) to read, search, compare and edit Siemens MR protocols from PDF printouts and XA .exar1 archives. Use this whenever those tools are available and the user asks anything about a Siemens scanner protocol, scan parameters (TR, TE, FOV, slice thickness, multiband, PAT), what changed between two protocol exports, which scans use a sequence, a protocol rebuild after a software upgrade, or making an edited .exar1 to load on the scanner -- even if they never mention MCP.
---

# Using the siemens-protocol MCP server

The server reads Siemens MR protocol exports -- PDF printouts (VB17A, VE11C,
XA30, XA60) and XA `.exar1` archives -- from directories the operator exposed
as named *roots*, and, if an output directory was configured, stages and
exports edited XA60 archives. Its tools may appear prefixed, e.g.
`mcp__siemens-protocol__inspect_archive`. If none are connected, the user
needs to register the server with their client -- for Claude Code,
`claude mcp add siemens-protocol -- spt mcp --root NAME=DIR` (add
`--output-dir DIR` to allow edits); the
[README](https://github.com/bbfrederick/protoparser/blob/main/README.md#local-mcp-server)
covers other clients. For shell use of the same package, the
`siemens-protocol` skill covers the `spt` command line.

The tools describe their own arguments; this skill is about using them in the
right order, reading results correctly, and not over-claiming.

## Addressing files, programs and scans

Everything starts from `list_inputs`. It returns file references of the form
`{"root": "protocols", "path": "site/Potpourri_P1.exar1"}`; pass those back
verbatim. Absolute paths and paths outside a root are refused by design, so
don't construct them. Parsed-JSON protocols and custom policy files are not
discovered -- the user has to tell you their relative path.

An archive can hold many *programs* (protocols); a whole-scanner export holds
hundreds. Call `inspect_archive` (use `match` to filter by a path substring on
big exports) and copy a program's `path` -- a list of components such as
`["Investigators", "Frederick", "Potpourri_P1"]` -- into a protocol
reference:

```json
{"file": {"root": "protocols", "path": "Potpourri_P1.exar1"},
 "program": ["Investigators", "Frederick", "Potpourri_P1"]}
```

`program` is required when an archive holds several; a PDF needs none. A
PDF's release is detected; if a reading looks garbled, `list_profiles` names
the parser profiles to pass as `release`. Add
`"scan": {...}` to narrow to one scan. Scan names repeat (option scans,
repeated runs), so after `inspect_protocol` with `view: "inventory"` prefer
selecting by `index` (acquisition order) or, for archives, `step_index`
(running order including pauses) rather than by `name` alone.

When a reference is wrong the error says why and usually lists the nearest
valid program paths. Read it and retry with one of those, rather than
guessing.

## Paging: results are windows, not wholes

Every list comes back as `{"items", "total", "next_offset"}`. `page`
(`{"offset", "limit"}`, default 20, max 100) applies to the tool's main list;
`collection` picks another list to page instead -- `warnings`,
`errors`, or a nested one such as `sent_validation.findings`. Other lists are
cut at 100 entries.

So check `total` before saying "there are N" or "none", and follow
`next_offset` when the answer depends on the whole list. An unknown
`collection` returns the names that exist.

For one scan's parameters, keep the result small and precise:
`view: "parameters"` with `sections: ["Geometry"]` (a card, or a page like
`"Geometry - Common"`) and/or `parameter: "thick"` (a name substring).
`include_flat: true` adds the per-key view, a list of its own
(`collection: "flat"`), whose entries carry `conflict` -- a key printed with
different values on different cards, which is worth reporting.

**Printout or archive: they answer different questions.** A PDF is what the
console displayed; an archive is what it stored. Cards are a feature of the
printout, so when an archive is read, its card view is *reconstructed* from
stored fields: it can never show a conflict, and a setting no mapping
decodes appears as the console stored it rather than as printed. On a CMRR
BOLD scan, for example, the archive reads `SAR Assistant: 7100` and
`Start measurements: 617` where the printout says `Off` and
`Single Measurement`, and `True`/`False` where it says `On`/`Off`. So:

- "Is anything printed inconsistently?" is a question about the **PDF** --
  use the printout when there is one, and say so if there is only an archive.
- Don't report a bare code like `7100` as a setting's value. Give the
  printout's reading when there is one, or say the archive stores an
  undecoded code.
- For stored values, sequence ownership, links and anything to edit, use the
  **archive**.

The two usually share a stem (`Potpourri_P1.pdf` / `Potpourri_P1.exar1`).

## Finding scans: queries

`search_scans` and `lookup_glossary` take a typed query. Name filters --
`region`, `exam`, `protocol`, `scan`, `path`, `sequence`, `family`, `vendor`
-- match literally ignoring case, or as a regex with a `re:` prefix. `where`
is a condition over displayed parameters:

```json
{"sequence": "cmrr_mbep2d_bold",
 "where": {"all": [{"parameter": "tr", "op": "<", "value": "1 s"},
                   {"not": {"parameter": "multi_band_acceleration_factor", "op": "=", "value": 8}}]}}
```

Operators: `= == != > >= < <= ~` (regex), `exists`, and `state` with
`known/missing/unknown/conflicting`. Units convert (`"2 s"` equals
`"2000 ms"`). A scan where a condition cannot be decided is left out unless
`include_unknown` is set -- mention that when a search comes back smaller
than expected.

Parameter names are glossary names (lowercase, underscores). When unsure what
a control is called, or whether it can be edited, ask `lookup_glossary` with a
`sequence` -- with `files` it reports what those exports actually store.

## Comparing and checking

- `compare_protocols`: two protocols, or two scans when either side selects
  one (a scan in each of two files, or two scans in one file). Report the
  substantive differences; relabelled, recased and reformatted keys are
  cosmetic churn between releases. A key renamed *and* changed in value is
  substantive. An add plus a remove may be a rename the tool declined to
  guess -- say so rather than calling a parameter lost. `exact_keys` turns off
  cross-release name matching; `sections` limits to cards.
- `compare_archives`: which programs changed between two archives, matched
  by exact path. A program renamed on re-save shows as one removed and one
  added; compare the two programs with `compare_protocols` instead.
- `check_protocol`: deviations from a site policy. A rule only fires where its
  parameter is printed, so silence is not proof that every setting is right.
- `inspect_protocol` `view: "sequences"`: who supplied each sequence (stock
  Siemens, a named third party, or `unrecognized`). Third-party sequences are
  what force a manual rebuild after an upgrade.
- `inspect_diffusion`: diffusion vector tables embedded in archives.

## Editing an archive (only when the write tools exist)

`review_archive_change`, `inspect_review` and `export_archive` appear only if
the operator gave the server an output directory. Editing is XA60 only, and
the source archive is never modified.

0. **Pin down the target before exporting.** Names like "the rest scan"
   often match several scans (`search_scans` with `scan: "re:rest"` shows
   them). Ask which one is meant rather than exporting an edit of every
   candidate -- an export the user pre-approved for one scan is not approval
   for four. Staging publishes nothing, so do stage the edit on a candidate
   to find out what the writer accepts or refuses, and put that answer
   beside the question instead of a guess.
1. **Stage.** `review_archive_change` with the source `file` and a `change`
   of kind
   - `patch`: `query` plus `changes`, e.g. `{"tr": "2 s"}` -- printed labels or
     glossary names with displayed values and units. The query must name
     scans (`scan`, `path`, `sequence`, `family` or `vendor`) or carry a
     parameter condition; region/exam/protocol alone would edit whole folders
     and is refused.
   - `assemble`: an ordered plan of operations (copy a protocol, insert donor
     scans, move, delete, rename, add a pause, link, patch), with donor
     archives under `sources`.
   - `extract`: copy chosen programs, by exact path, into a new archive.

   ```json
   {"file": {"root": "protocols", "path": "Potpourri_P1.exar1"},
    "change": {"kind": "patch",
               "query": {"protocol": "Potpourri_P1",
                         "scan": "Minn_CMRR_2.3mm_S8_rest_6min"},
               "changes": {"tr": "2 s"}}}
   ```

   A staging refusal comes back as an error naming each refused parameter
   and why.
2. **Read the review.** It returns `summary` (whether the candidate passed,
   finding counts by severity, operation count), a paged manifest and a
   `review_id`. Page the findings with `inspect_review` and
   `collection: "serialized_semantic_validation.findings"` -- that report
   describes the bytes that would actually be exported.
3. **Show the user** what changed and every warning, and get their go-ahead,
   unless they have already asked for the export.
4. **Export.** `export_archive` with the `review_id` and a new `.exar1`
   basename. An existing file is never replaced; pick another name if told it
   exists. The returned `sha256` identifies the exact reviewed bytes.

Reviews expire after 30 minutes, at most eight are open, and each is consumed
by its export. On expiry, stage again.

**A refusal is an answer, not an obstacle.** The writer edits only controls
whose stored representation has been characterized, and refuses rather than
guesses: unmapped labels, values outside what was verified, edits that would
need sequence-calculated fields recomputed (slice thickness or gap changes
that move per-slice positions), selections matching nothing or too much.
Report the refusal and its reason. Don't route around it by editing a
different field, splitting the request or loosening the selection -- the
protocol on the scanner is what's at stake. Instead offer the user what
*would* work: the part of the request that was not refused, as a separate
change they confirm, or making the refused change on the console, where the
sequence recalculates what depends on it.

## What you can and can't claim

- Offline validation passing means the package's supported checks passed. It
  does **not** mean the scanner will accept or run the protocol; every
  manifest says `scanner_acceptance: "unobserved"` for that reason. Say so
  when handing over an exported archive.
- Scanner evidence comes from the user: `validate_archive` with
  `checklist: true` gives blank observation records; the user fills each
  `status` (`runnable`, `greyed_out`, `not_tested`) from the console; then
  `compare_scanner_return` compares the submitted archive with the scanner's
  re-export (both copied into an input root). `allow_derived` accepts values
  the console recalculates, such as scan time. Even `scanner_confirmed` says
  the protocol loaded and ran as recorded, not that the images are good.
- In an archive, ASCCONV is the stored protocol; the `Preview` summary and the
  printout are displays of it and can be stale. A scan carrying
  `ConversionNeeded` will be greyed out on the console.
- Values are strings with units (`"2530.0 ms"`); keys suffixed `#2`, `#3` are
  real repeats within one card (a second slice group), not duplicates.

## A typical session

```text
list_inputs                         -> pick the file references
inspect_archive {file}              -> program paths
inspect_protocol {protocol, view: "inventory"}         -> scans, pauses, links
inspect_protocol {protocol + scan, view: "parameters",
                  sections: ["Contrast"]}              -> the values asked about
compare_protocols {left, right}     -> what moved between two exports
```

Keep calls narrow (a program, a scan, a card) and page deliberately; the
large exports are tens of megabytes and the first read of one takes seconds,
after which the server serves it from memory until the file changes.
