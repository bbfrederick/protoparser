# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

`spt` (the command; the package installs as `siemens-protocol` and
imports as `siemens_protocol`) parses Siemens MR protocol PDF exports into hierarchical JSON
(one entry per scan, sections of key/value parameters, plus a flattened view that
flags parameters printed inconsistently across sections). Supports VB17A, VE11C, XA30 and XA60.
Runs on Linux, macOS and Windows; the package is pure Python and PyMuPDF ships
wheels for all three. `siemens_protocol.exar` additionally reads and rewrites
XA `.exar1` protocol archives -- see [The .exar1 archives](#the-exar1-archives).
See `Design.md` for the design and `README.md` for usage.

### Environment

**Current writing rule (2026-09-30, user clarification):** ASCCONV is the source
of truth; Preview is mapping evidence and a regenerable summary. Only
characterized representations of controls exposed in the UI may be written.
Do not recalculate sequence-derived fields. The supported writer now refuses
thickness/gap edits needing calculated per-slice positions; it does **not** call
`geometry.recentre`. Older notes below describing automatic repair are historical.
Read/phase FOV remain mapped UI controls and their encoded ratio is maintained.
`analysis.validation` reports stale Preview as a warning and explicit
`ConversionNeeded` as an error. `roundtrip` reports internal changes, Preview
regeneration, and characterized save churn separately; runnability requires
explicit, submitted-protocol-bound console observations. Tests and a control/edit
scanner trial are documented in `docs/scanner_trial/README.md`; new hardware results
must not be inferred from offline tests or the historical return files.

```bash
.venv/bin/python -m pytest -n auto  # always use .venv, not system python3; -n auto for the whole suite
.venv/bin/pip install -e ".[dev]"   # pymupdf, pytesseract, pillow, pytest, pytest-xdist, black, isort
```

- `import pymupdf`, not `import fitz` (deprecated alias, emits a warning)
- zsh aborts the **entire** command line on a failed glob (`--include=*.py`,
  `rm -rf ... *.egg-info`). Quote globs: an unquoted one that matched nothing
  made a `rm -rf .git` never run, so a "builds without git" test silently read
  the real repo and passed for the wrong reason.
- No `timeout` on macOS. Use the Bash tool's own timeout, or
  `perl -e 'select(undef,undef,undef,20)'` to sleep.
- **Another session may be committing into this working tree while you work.**
  Three commits landed mid-session under the same git identity, so the
  start-of-session `git status` is a snapshot that goes stale. Never `git
  stash` here: it will sweep up work that is not yours, and a `pop` landing
  on a different stack entry loses it. Check `git diff` before assuming a
  modified file is one you touched.
- OCR is an optional extra (`pip install -e ".[ocr]"`) plus a native tesseract
  binary: `brew install tesseract`, `apt install tesseract-ocr`, or
  `winget install UB-Mannheim.TesseractOCR`. Found on PATH, else in the
  platform's usual install directory, else via `SIEMENS_PROTOCOL_TESSERACT`
  or `--tesseract`. Keep it out of the core dependencies: no example of any
  release takes the OCR path, so requiring it would put a non-pip step in
  front of every user.

### Versioning

- The git tag is the only source. `pyproject.toml` declares `dynamic = ["version"]`;
  never add a literal back to it or to `__init__.py`.
- `src/siemens_protocol/_version.py` is generated at build time and gitignored.
- Release with `git tag v0.2.0 && git push --tags`. Nothing else to edit.
- Docker excludes `.git`, so the version is passed in as a build arg and
  forwarded via `SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SIEMENS_PROTOCOL`. That
  string must be PEP 440, so derive it with `python -m setuptools_scm`, never
  from `git describe`: `0.1.0-23-gabc1234` raises `InvalidVersion` in the build
  backend, so passing it did not make an unreleased-looking image, it made no
  image at all. `builddocker.sh` did exactly that, and both Docker workflows
  passed no version, which is why every published image reported
  `0.0.0.dev0+unknown`. A Docker tag cannot hold the result verbatim either --
  `+` is illegal in a tag, so `builddocker.sh` swaps it for `_`.
- `--version` before a subcommand = the tool's version; `--release` after one
  = the Siemens profile. `--version` survives as a hidden alias for the latter.
- Never find-and-replace across the three names (command `spt`,
  distribution `siemens-protocol`, import `siemens_protocol`). `__version__`,
  the OCR install hint and `SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SIEMENS_PROTOCOL`
  all key off the *distribution* name and break silently if it moves.

### Cross-platform rules

- Never `open()` without `encoding=`; the default differs by platform.
- Any path written *into a file* (golden snapshots) must be normalized to `/`,
  or every snapshot fails on Windows on the separator alone.
- `cli.use_utf8_output()` runs first in `main()`. Windows leaves a redirected
  stdout on the legacy code page, which cannot encode the `×` and `³` these
  protocols print — so the failure appears only when output is piped.
- `tests/test_portability.py` covers all three from any machine. CI is the
  real check: Linux, macOS and Windows against Python 3.10 and 3.14.

### Testing

- `examples/<VERSION>/*.pdf` — the folder name is the ground-truth version label
- `examples/<VERSION>/*.exar1` — protocol archives, discovered the same way.
  `SIEMENS_PROTOCOL_EXAR_DIR` names a directory whose archives are used *as
  well*, not instead: `examples/` is always scanned, and archives found through
  the variable carry no version label, so a test needing one reads the
  archive's own baseline. Remove the shipped archives and 25 corpus-driven
  tests skip while 10 pure-unit ones still pass, which reads like a pass --
  so CI asserts both that discovery found something and that nothing skipped,
  the same two-halves guard the OCR and front-end suites have.
- `SIEMENS_PROTOCOL_REGEN=1 .venv/bin/python -m pytest tests/test_golden.py` — regenerate snapshots
- `pythonpath = ["tests"]` in pyproject lets tests import `conftest` helpers directly
- Verify layout changes with the token-conservation test in `tests/test_pipeline.py`:
  every body token must land in exactly one key, value, or section title. It catches
  silent drops that spot-checking values does not.
- A skip-guard must ask the same question the code asks. `_tesseract_available()`
  probed pytesseract directly (PATH only) while `ocr_page` uses full discovery, so
  the OCR tests skipped on Windows where the tool itself finds the binary --
  invisibly, because a skip reads like a pass. CI now asserts they actually ran.
- `gh` is installed and authenticated, so CI is readable directly: `gh pr checks <n>`
  for status (`--watch` blocks until they finish), `gh run list` to find a run, and
  `gh run view <id> --log` or `--log-failed` for the output. Job logs 403 only without
  auth, so the old `curl` route to a check-run's annotations is no longer needed.
  Still have CI steps emit `::error::<message>`: `--log-failed` hands back the whole
  step, and that one line is what says which of a few hundred assertions went red.
- **Run the whole suite in parallel: `.venv/bin/python -m pytest -n auto`.**
  Serially it takes 13-28 minutes depending on load, which is long enough to
  hold up work, and a bare `pytest` *is* serial: `-n auto` is deliberately not
  in `addopts`, because CI's targeted steps grep their own output for
  `skipped` and xdist workers interleave it. So the flag has to be typed, and
  forgetting it is how a whole session's worth of runs went serial. Start it
  in the background and keep working. A single file is seconds and needs no
  `-n`; worker start-up would cost more than it saves. Still run the whole
  thing before reporting done -- the corpus sweeps are where a change to one
  reader surfaces in another.

  One thing still bounds it. **Other sessions share this machine**: a second
  full run -- and a *serial* one from another session is the usual case --
  pushed the load average past 50 and a parallel run to 13-14 minutes, so
  check `ps` for a running `pytest` before starting another.

  **The single-test floor is gone, and removing it is worth reading as a
  pattern.** xdist distributes whole tests, so the two self-drive sweeps --
  one loop each over the whole corpus -- held one worker for ~400 s and
  ~200 s while the rest idled, and no `-n` could reach inside a test. They
  are now one case per archive/PDF pair, 21 and 6 of them, and the two
  together run in **133 s** against ~600 s. `--durations=30` names the
  current worst offenders; when the slowest is a *loop*, the fix is
  parametrizing it rather than a bigger `-n`.

  What that cost, and it is the part to copy: **a loop can assert things a
  parametrized case cannot.** Both sweeps counted what they had driven and
  asserted a floor -- `checked >= 10`, `available >= 4` -- which is what
  stopped them passing on a corpus that had quietly stopped being
  discoverable. One case per pair cannot say that: an empty parameter set is
  reported as a *skip*, and zero cases passing reads exactly like every case
  passing. So each sweep keeps a companion test asserting the length of the
  list its cases are generated from, and splitting a sweep without one
  reintroduces the skip-reads-like-a-pass failure the whole guard structure
  exists to prevent.

  It also *gained* something, by accident of having to be explicit. The old
  loop moved on silently when a printout stopped pairing with its archive
  (`if not report.matched: continue`), so a pair could leave the sweep
  without saying so. A case has to decide, so it asserts the pairing --
  and all 21 pass, which means that branch had never once been taken.

- **Redirect a suite run to a file; never pipe it.** A shell pipeline reports
  the *last* command's status, so `pytest -n auto | tail -60` exits 0 on a
  failing suite and the summary line saying `1 failed` scrolls past inside
  output the caller reads as a success. `> suite.log 2>&1` keeps pytest's own
  exit code. `tail` also buffers, so nothing reaches the log until the process
  ends, which defeats polling the file for progress -- and a wait loop written
  as `until [ -s log ]` is then satisfied by whatever writes first, which on
  one occasion was `black` while pytest still had eleven minutes to run. Poll
  for the summary line itself (`grep -qE "[0-9]+ (passed|failed)"`), not for
  the file being non-empty.

  Checking that `-n auto` really took effect has the same shape. There are no
  `popen-gw` process names to grep for on macOS -- an xdist worker is a bare
  interpreter path with no distinguishing argv -- so a name-based check reports
  zero workers for a run that has twelve. Ask the process tree instead:
  `ps ax -o pid,ppid,command | awk '$2=='<pytest pid>.

### The MCP server (`spt mcp`)

- **The schema is the agent's only documentation.** It never sees the README,
  so every argument and every nested model field carries a `description`, and
  queries are the typed `QueryModel` rather than a bare object.
  `test_every_tool_argument_is_described_for_an_agent` walks `$defs` as well
  as top-level arguments: checking only the top level passed while every
  `ScanSelector` field was undescribed.
- **The read cache is shared, so nothing that edits may use it.**
  `Inputs.archive` and `Inputs.protocol` keep recent reads keyed on path,
  mtime and size; documents are handed out as deep copies, archives are not.
  `stage_change` and its donors therefore call `read` directly, because an
  edit mutates the archive it is given. `Archive.programs` rebuilds every
  program's running order per access (2.2 s on the whole-scanner export), so
  `Inputs.programs` keeps the rows beside the archive they came from.
- **`page` applies to one list.** `page_report` pages the chosen
  `collection` and bounds the rest at `SIDE_LIMIT`; one window over every
  list made a page of scans silently page away the warnings beside it.
- **Every failure goes through `execute`.** FastMCP forwards `str(exc)` of
  anything a handler lets escape, unredacted, so the last clause catches
  `Exception`, logs the traceback to stderr and returns a redacted message.
- **The agent skills are package data, and the MCP one must name every
  tool.** `src/siemens_protocol/skills/<name>/SKILL.md` ships in the wheel
  and `spt skill install` copies it, so a new tool needs a mention there:
  `test_the_mcp_skill_names_every_tool_the_server_offers` fails otherwise,
  and caught `list_profiles` missing on its first run. Links inside a skill
  must be absolute -- an installed copy has no repository around it. An
  editable install reads the source tree, so only CI's wheel step proves
  `package-data` still carries them.
- **Handler bodies run on a worker thread, one at a time.** `execute` awaits
  `anyio.to_thread.run_sync` and the body takes the server's `threading.Lock`,
  because the read cache and review state are shared. Run inline, a 4 s
  archive read stalled pings and cancellations for 4 s. The lock is a
  `threading.Lock` taken in the worker, not an `anyio.Lock`, so it guards the
  thing that actually races -- the synchronous body.
- **A review returns a `summary` and a paged manifest; `inspect_review` pages
  the rest.** The full manifest was ~15 KB for an 18-scan program. The summary
  counts `serialized_semantic_validation`, since that is the exported bytes.
- **Never publish with a bare `os.link`.** exFAT, FAT32 and many network
  shares refuse hard links, and those are what archives travel to a scanner
  on. `publish.claim` links where it can and otherwise copies into a file
  opened `"xb"`, removing a partial copy; `EditSession.write`, the CLI report
  writer and `export_archive` all go through it. The export re-hashes the
  published file, since a copy, unlike a link, can differ from what was
  reviewed.

### Run timings (`--debug-timings`)

Any subcommand takes `--debug-timings`, before or after the subcommand, and
prints calls, total and mean per operation to stderr on exit -- including
when the run fails. `timing.py` holds the labels and the report.

- **Time the primitive, not the CLI call site.** The labels sit on
  `store.read`, `archive.from_container`, `Archive.programs`/`path_of`/the
  instance index, `parse_document`, `address.select`, `diff_scans` and so
  on, so every subcommand, including one added later, is covered without
  touching it. `timing.py` is top-level for the same reason `paths.py` is:
  `exar/` may not import `analysis`, and both need it.
- **Totals are inclusive, and the report says so.** A protocol diff's row
  also contains each scan diff's; the rows do not sum to the wall clock. A
  label nested inside *itself* counts once, by the outermost call
  (`select_all` calling `select`). Timing is aggregated rather than printed
  per call because name matching runs thousands of times in one diff.
- **The check that matters is whether the rows account for the wall
  clock.** The first version timed the name match (0.4 ms) and not the
  program listing that has to happen before it (33 s), so a whole-scanner
  diff showed 10% of its time itemized. When a run's rows fall well short of
  the wall clock, profile it (`python -m cProfile -o out.prof -m
  siemens_protocol.cli ...`) and give the missing operation a label rather
  than guessing. That is how the instance-index rebuild below was found.
- **A subcommand's copy of the flag must default to `argparse.SUPPRESS`.**
  A subparser writes its defaults over the namespace the top-level parser
  filled, so a `False` there silently undoes `spt --debug-timings diff ...`.
  `test_the_flag_is_accepted_on_either_side_of_the_subcommand` fails if it
  is changed, and was confirmed to by making the change.

### The GUI

- It is a page served to the browser by a stdlib `http.server`, not a toolkit.
  Tkinter was the obvious choice and is the wrong one: `_tkinter` is missing
  from this machine's Homebrew Python 3.14 (only `python-tk@3.10` is installed),
  and Debian needs `apt install python3-tk`. That is the same non-pip step the
  OCR extra exists to avoid. PySide6 costs ~150 MB and LGPL. The browser is
  already installed on all three platforms.
- `gui/commands.py` is the single description of the CLI's surface. Forms are
  generated from it *and* arguments are built from it, so a new CLI flag is one
  entry there and nothing else. `tests/test_gui.py` fails if a subcommand is
  added to `cli.py` and not exposed (`gui` itself is the one exclusion — running
  it from inside itself would nest a second server).
- The command line the page shows comes from `/api/preview`, which calls the
  same `build_argv` the Run button does. Do not rebuild it in JavaScript; a
  preview that drifts from what runs is worse than no preview.
- Output is a subprocess (`python -m siemens_protocol.cli`), not an in-process
  `cli.main()`. `main` writes to the process-global `sys.stdout`, which cannot
  be captured safely while the server thread is live, and a thread cannot be
  cancelled. stdout and stderr are merged deliberately: a `warning:` line is
  only useful beside the file that produced it.
- The browser polls with `since` = lines it has seen, which is *absolute*,
  while the buffer's indices shift every time the cap trims its front. Indexing
  the list with `since` directly makes the browser silently skip output. Track
  lines dropped and subtract. `MAX_LINES` must also clear the biggest thing the
  tool prints — `parse --stdout` on the largest example is 33 222 lines, and a
  cap of 20 000 was cutting the JSON's own opening brace off.
- A loopback bind is not a security boundary: any page in the user's browser can
  reach it, and this server runs commands. Three guards, all tested — a
  per-session token in a header, a `Host` check (DNS rebinding), and no CORS
  header ever. Static files come from an explicit three-name map, not a path
  join.
- `subprocess.Popen(` contains the substring `open(`, so it trips
  `test_every_file_the_package_opens_declares_an_encoding`. Do not add it to
  that test's exclusions — `Popen` really does choose an encoding for its pipes,
  and forgetting it breaks on Windows exactly as a bare `open()` would. The test
  now balances parentheses to read the whole call, which also covers any
  `open(...)` Black has wrapped across lines.
- Path arithmetic in `browse._parent` takes the path module as an argument so
  `ntpath` rules can be driven from macOS. That is not decoration: stripping a
  trailing separator makes `C:\` look like it has a parent (`C:`), and a bare
  `C:` on Windows resolves against the current directory *on that drive*, so
  the picker's Up button would jump somewhere unrelated. Normalize, then
  compare. A test asserting `entry["path"].startswith(dir + os.sep)` cannot
  catch a hand-assembled `"/"` path on macOS, where the two are identical --
  drive the seam instead, the way the rest of `test_portability.py` does.
- Headless Chrome hangs on this machine, even on a `data:` URL, so the front end
  cannot be checked that way. `tests/test_frontend.py` runs `app.js` under
  `node:vm` against the DOM shim in `tests/frontend/dom.mjs` and a live server,
  driving it the way a person would. No dependency to install; the tests skip
  without `node`, and CI asserts they did not skip.
- The front end's expectations come from the server, not from this file: tabs
  are compared against the spec the page was sent, the picker's listing against
  `/api/browse` for the same directory, the previewed line against
  `/api/preview` for the values the page is holding. That is what keeps a new
  release or a new example folder from editing a test. Reading the page's own
  `state` needs `vm.runInContext` -- app.js declares it with `const`, which
  lands in the context's lexical scope and never on the sandbox object.
- Nothing in that harness sleeps for a fixed interval; every check polls its
  own condition to a deadline. Two things this caught, both of which had a
  check passing for the wrong reason first: a `<dialog>` keeps its contents
  after `close()`, so waiting for a reopened picker to show a directory is
  answered instantly by the previous session's entries -- drive the picker
  once, and only between directories whose listings differ. And the long
  subprocess timeout belongs on the one `settle` that waits for the run to
  finish, not on the checks that follow it: give them all 180 s and a page
  where Run never re-enables takes nine minutes to report instead of eight
  seconds.
- `GuiServer` overrides `server_bind` to skip `socket.getfqdn`. `HTTPServer`
  calls it to fill `server_name` for CGI handlers; there are none here and
  nothing reads it, but it is a *reverse DNS lookup* and it runs inside
  `serve()` -- before `launch` prints the URL that carries the session token.
  On a machine whose resolver has no answer for `127.0.0.1` the GUI therefore
  looks hung with no way in. This is what failed on macOS CI while Windows
  passed, and it was invisible locally, where the lookup returns in 6 ms. The
  test removes the resolver rather than the platform: monkeypatch
  `socket.getfqdn` to raise and assert binding never calls it.

- The shim records every `getElementById` that missed rather than returning
  `null`. Renaming an id in `index.html` alone otherwise throws inside a
  listener, which in a browser looks like a button that silently stopped
  working.

### Vocabularies

Adding one alias is rarely one edit. `saturation_region` was added to VE11C and
XA60 alone, turned four tests red, and had to be reverted; what re-landing it
needs is below, and the same applies to any new canonical name.

- **A canonical name must be accounted for by every release.** `check()` refuses
  one that only some define, because a one-sided name can never pair with
  anything and that is what a typo looks like. A release that genuinely lacks
  the parameter says so in its `absent` block, with a written reason — that is
  how `b1_shim` and `image_scaling` pass without VB17A defining them. `absent`
  and `aliases` may not both claim the same name.
- **Read the label off a real export, not off a sibling release.** VB17A prints
  `Sat. region 1`, numbering the region in the label itself, where VE11C prints
  `Sat. region` and lets the parser add `#2` for the repeat. Copying VE11C's key
  into VB17A would map nothing. Grep `tests/golden/*.json` for the spelling: the
  snapshots are every example's parsed output and are quicker to search than the
  PDFs.
- **A release with no example that prints the parameter is not evidence it lacks
  one.** No XA30 example prints a saturation region — only `Saturation Mode`,
  which is a different parameter — so `absent` there is a claim about XA30, not
  about the examples, and needs to be true of the release.
- `test_shipped_vocabularies_hold_up_against_the_examples` verifies every shipped
  alias against **one pair**, R01StressDyn in VE11C and XA60, and reports a
  mapping it does not see as "mapped but never printed in this export". A label
  that appears only in other examples fails there while being perfectly correct.
  Widen the check to every pair that prints the label rather than deleting the
  mapping or adding an example to that one pair.

### Third-party sequence detection

`analysis/sequences/catalog.json` names the customer sequences;
`analysis/sequences/__init__.py` matches scans against it. The point of the
feature is that Siemens' conversion handles stock sequences and third-party
ones are what force a manual rebuild.

- **Three detectors, each sufficient alone, never AND-ed.** The sequence binary,
  the Special card, and VB17A's stated `sequence_owner`. An AND of the first two
  finds *zero* third-party sequences on VB17A,
  which prints no Special card in any of its 110 example scans -- the only
  `Special` string in those PDFs is `Special sat.`, a Geometry parameter, which
  is why the card is matched on the section *title* and not on a substring.
  VB17A compensates by printing the sequence *file* name (`cmrr_mbep2d_bold`)
  where Numaris/X prints only the kernel (`epfid`). Conversely one XA30 scan
  (`T1w_MEMPR_vNav`) has no readable sequence field and only the card finds it.
- **`base_binaries` gates the Special-card route only, never `binaries`.** It
  exists to split one fingerprint across the kernels it rides on -- CMRR's MB
  card is `epfid` for BOLD and `epse` for diffusion. Gating the binary route
  with it would drop every VB17A match. An empty binary deliberately *fails* a
  gate, so a kernel-less scan falls to a lower-priority entry that says the
  base sequence is unknown rather than being handed BOLD or diffusion by sort
  order.
- **`priority`, not condition count, decides between two matches.** The CMRR
  package entry names six labels; the multiband variant names two plus a
  kernel. The variant is the narrower answer and the count says the opposite.
- **`unrecognized` is a third verdict, not a soft "third-party".** On the
  corpus every non-empty Special card *is* third party, but that is a fact
  about 19 files, not a law: `resolve` is a Siemens product sequence that does
  print a Special card on some builds. Calling it `stock` is the worse error --
  it reports a protocol as converting cleanly when it may not. Keep the stock
  kernel list conservative for the same reason: a missing kernel costs a look,
  a wrong `stock` costs a rebuild.
- Do not read `\\USER\` as a customer marker. It is the protocol tree root, and
  `\\USER\...\localizer` is stock. `CustomerSeq` is the real marker and appears
  in none of the shipped examples, so `path_markers` is supported but
  unexercised by the corpus.
- `Scan.to_dict` recomputes provenance on every serialization rather than
  caching it, so a catalog fix reaches JSON parsed before the fix. `listing.py`
  recomputes it too. Both read `sections`, never `flat`, so `--no-flatten` JSON
  keeps working -- there is a test for that.
- `test_sequences.py` asserts against the golden snapshots rather than a frozen
  list, so a new example folder tightens it. It fails if a shipped signature
  matches nothing in the examples: a signature no example exercises is one
  nothing verifies. Widen the examples rather than deleting the signature.
- **Which detector can name a sequence depends on which file you have, and the
  archive wins where both exist.** A Numaris/X page prints the *kernel*, so
  `cmrr_mbep2d_se` and `cmrr_mbep2d_diff` both read as `epse` there and only
  the Special card can separate them; an `.exar1` prints the sequence *file
  name* and settles it outright. `cmrr-mb-epi-se` therefore carries both
  routes -- `binaries` for the archive, `base_binaries` plus `special_all` for
  the page -- and the two agree on every corpus scan that has both.

  Deriving the card route needed the archive to label the page: joining the 18
  archive/PDF pairs on scan name gives each printed Special card the binary
  that actually wrote it, and the fingerprints then separate cleanly.
  `Triggering scheme` is on all 17 SE scans and on none of the 23 diffusion
  ones, nor anywhere in their 22-label union; `Disable B1 control loop` and
  `PF omits higher k-space` are on every diffusion card and no SE one. That is
  a method worth reusing for the next signature: the printout says what the
  card holds and the archive says whose card it is, and neither file answers
  both questions alone.

  Two shipped scans *named* `cmrr_mbep2d_se` were reported as diffusion before
  this entry, because with multiband on they print the generic MB card on the
  spin-echo kernel. It was first landed with `priority` 30 to correct them and
  that was unnecessary: SE names three Special labels against diffusion's two,
  so it already outranked it on weight at equal priority. Check `rank()`
  before reaching for a priority -- the claim that condition count said the
  opposite was simply false here, and a priority added on a wrong reading is
  one nothing will ever question.

  **What separates them properly is a card, not a label.** A diffusion scan
  has to prescribe directions and b-values, so the console always prints a
  `Diff` card; every Special-card label is a checkbox someone can clear. All
  96 corpus scans matching `cmrr-mb-epi-diffusion` print one, nothing that is
  not diffusion prints one, and `cards_all` is the clause that says so. That
  makes diffusion positively identified rather than identified by SE beating
  it, which is why SE is back at 20.

  The card group is the *first* component of the printed title, where
  `special_keys` reads the last: a title is `<group> - <page>`, so `Special`
  is a page of the `Sequence` card while `Diff` is a group with pages. VE11C
  splits diffusion into `Diff - Body`, `Diff - Neuro` and `Diff - Composing`
  against Numaris/X's single `Diff`, so matching the tail yields `Body` and
  `Neuro` and misses all 26 VE11C diffusion scans -- which is exactly the
  first thing this got wrong.

  `cards_all` gates the Special-card route only, never `binaries`, for the
  same reason `base_binaries` does and a sharper one: a scan read from an
  `.exar1` prints no cards at all, so gating the binary route would make every
  archive stop matching.
- **Two sequences can share a vendor, a family and almost a kernel name.**
  CMRR ships two semi-LASERs by different authors: Deelchand's, which a VE11C
  page calls `sead`, a Numaris/X page `slaser` and an archive
  `svs_slaser_dkd`; and Auerbach's, which a page calls `slasr`. One character
  separates the two kernels. They are told apart by their cards, which share
  exactly one label out of 9 and 39 -- Deelchand's prints `GOIA/FOCI` and
  `FA AutoCalib`, Auerbach's the `OVS` and `VAPOR` blocks -- and the corpus is
  overwhelmingly Deelchand's, 421 scans against 7. Both attributions came from
  the protocols' owner; neither is inferable from the binary name, and
  `dkd-semilaser` carried the family label `semi-LASER single-voxel
  spectroscopy` for both until he said otherwise.

  It also shows the two files disagreeing about what they can resolve. An
  archive names `eja_svs_slaser` and `eja_csi_slaser` apart; a page prints
  `slasr` for both and their Special cards share 39 of 40 labels, the one
  difference being an option that may simply be off.

  **What the page does say is whether there is a phase-encoding matrix, and
  that is what single-voxel means.** `Scan Res. A >> P` and `R >> L` are
  absent on all 27 single-voxel spectroscopy scans in the corpus and are 8 or
  16 on all 6 CSI ones, with nothing against; they are printed only on
  `Resolution - Common`. `parameters_at_most` is the clause -- the only one
  that reads a printed *value* rather than a label's presence -- and it is
  satisfied by absence as well as by a small number, because a sequence with
  no such setting prints none. The bound is 1 rather than 0 on the owner's
  reading that a 1 x 1 matrix would mean the same thing; only absence is
  observed. A label printed on several cards must satisfy the bound on every
  one, which is the flattening trap the `Position` note describes, met here in
  the matching rules rather than in a reader.

  `parameters_at_least` is its mirror and deliberately not its negation:
  absence *fails* there where it satisfies here. That is what lets the
  single-voxel and CSI entries partition rather than overlap -- "at most 1"
  and "at least 2" cannot both hold, and a scan printing a 1 goes to the
  single-voxel entry alone. Written as two negations it would have had a gap
  at 1 that both entries claimed, on a value neither the corpus nor the owner
  rules out.

  The eja spectroscopy suite now runs to eleven sequences over six kernels, and
  it is where each clause earns its place: `slasr` splits single voxel from CSI
  by the phase-encoding matrix, `press`/`laser`/`steam`/`mslsr`/`mpres` split
  by kernel, MEGA-semi-LASER against MEGA-PRESS splits by a card carrying
  one label from each of the two techniques its name names, and the three
  diffusion-weighted builds split from their parents on one label.

  **The card names the author and the kernel names the technique, and neither
  is sufficient.** 22 labels -- the VAPOR delays, the spoiler and timing
  controls -- are printed by every eja sequence, so the card says only whose
  implementation this is. PRESS, LASER and STEAM are techniques anyone may
  implement, so the kernel says only which one. The entries pair them, and a
  test asserts every scan printing those five kernels in the corpus is an
  `eja_` scan, because keying on a technique name would be reckless if Siemens
  shipped a sequence using it.
- **A card fingerprint can name a technique rather than a sequence, and then
  it over-claims.** `cmrr-megapress` matched on `MEGA flip angle` and
  `Editing pulse BW`, which are what *any* MEGA-edited sequence prints, so it
  also claimed three `mslsr` scans -- and MEGA-PRESS and MEGA-semi-LASER are
  different sequences, per the protocols' owner. `base_binaries: ["mpres"]`
  gates the card route to its own kernel and costs nothing, since `mpres` is
  the kernel on both VE11C and XA60 and the binary route is never gated, so an
  archive still resolves by the sequence file name. The three scans are
  `unrecognized` now, which is the right answer until someone names them.

  The general shape is worth watching for: labels that describe a *technique*
  -- editing, multiband, navigation -- are shared by every sequence using it,
  where labels naming a sequence's own implementation are not. The CMRR
  multiband card had the same problem and is why `base_binaries` exists at
  all; this is the second instance, so treat a two-label fingerprint of common
  parameters as needing a gate rather than as a signature.
- **A sequence only the unshipped corpus runs cannot be given a signature.**
  `eja_svs_slaser_diff` is Auerbach's diffusion-weighted semi-LASER, named by
  the protocols' owner, and it appears 22 times in
  `archive/P1/Investigators.exar1` and nowhere in `examples/`. An entry for it
  would be one `test_every_shipped_signature_matches_something_in_the_examples`
  fails on, correctly: nothing shipped would exercise it. The fix that rule
  names is to widen the examples, which means shipping one of the seven DWS
  protocols that run it -- not to relax the test, and not to write the entry
  and let it sit unverified. It is recorded here so the attribution is not
  lost while the example is missing. The same applies to `eja_svs_press_diff`
  and `eja_svs_steam_diff`, which sit beside it unnamed.

  **That blocker is lifted and the three entries are written.** All three run
  in `scanner_returns/CORPUS_CONSISTENT.exar1` and again in
  `allcustomer_20260909`, the second with a printout beside it -- which is
  what a card fingerprint needs, since an archive prints no cards at all.
- **A diffusion-weighted eja build is its parent plus one label, and no
  card.** `cmrr-press-diff`, `cmrr-semilaser-diff` and `cmrr-steam-diff` are
  each their parent's Special card with `Diffusion weighting` added -- 38 to
  39, 40 to 41, 36 to 37 -- and that label is on 6 of 1487 corpus scans, which
  are exactly these three sequences in those two exports. The kernel is the
  parent's, one character for one character, so neither the page nor the
  archive separates the pair alone; joining them on scan name over 12 pairs,
  6 each way in three archives, is what gives each printed card the binary
  that wrote it.

  **The obvious first reach is wrong here.** CMRR's multiband EPI diffusion is
  identified by the `Diff` card it cannot help printing, and these print *no*
  `Diff` card at all -- their card groups are identical to their parents' --
  so `cards_all` matches nothing. A diffusion-weighted single-voxel scan
  prescribes b-values on the sequence's own card rather than on the geometry
  cards an imaging diffusion scan needs.

  `Diffusion weighting` alone names a *technique*, which is the trap
  `cmrr-megapress` fell into, so each entry carries it on top of its parent's
  implementation labels and behind the same kernel gate. That also settles the
  ranking without a priority: naming one more condition outranks the parent on
  weight, which is what `rank()` compares after priority. Both entries really
  do match a diff scan -- the parent's conditions are a subset -- so the
  ordering is load-bearing and a test says so.

  **Two of the three attributions were derived and then confirmed, which is
  the order that makes them safe.** The owner had named only
  `eja_svs_slaser_diff` as Auerbach's diffusion-weighted semi-LASER;
  `eja_svs_press_diff` and `eja_svs_steam_diff` were read off the
  card-and-kernel pairing the suite is already identified by -- the card is
  Auerbach's own implementation, the kernel is PRESS or STEAM, the extra label
  says diffusion-weighted -- and put to him as a derivation to check rather
  than written as settled. He confirmed both, so all three now stand on the
  same footing as the rest of the suite. Note what was *not* done: the binary
  names would have given the same two answers directly, and reading them that
  way is what the attribution rule forbids -- `rslh_ep3d_vaso` looked just as
  obvious and was wrong.
- **Most vendor attributions come from the protocol's owner, not the exports.**
  No export names a sequence's author; the exports give a binary name, a
  parameter fingerprint, and (on VB17A only) SIEMENS-or-USER. Everything past
  that -- CMRR, MGH, UIUC, DZNE Bonn, Manus Donahue -- was supplied by the
  user and lives in each signature's `note`. Do not "correct" one of these
  from a plausible inference: the note says where it came from, and a guess
  overwriting a confirmation is a silent regression. The binary name is the
  most tempting inference and the one to resist hardest. Two of these
  sequences carry their author's initials in it -- `ZPL_epsi_fid` for Zhi-Pei
  Liang, `rslh_ep3d_vaso` for Renzo Huber -- which makes the prefix look like
  a reliable key, and it is not: the VASO sequence was attributed to the wrong
  institution on exactly that basis before its owner corrected it to DZNE
  Bonn. Read the initials as a hint worth asking about, never as an answer. `dual-echo-pcasl` is deliberately left
  `unattributed (site-installed)` because that one is genuinely unknown.
- **`sequence_owner` is the export saying so, so it decides the verdict.** VB17A
  introduces the binary with `SIEMENS:` or `USER:`; `profiles/vb17a.py` has
  always parsed it and nothing consumed it until now. It partitions all 110
  VB17A scans and agrees with both fingerprints everywhere, which is what
  earns it precedence over `stock_binaries` -- a static list beaten by a
  per-scan statement. A signature still supplies the *identity*: `USER` says
  the sequence is not Siemens', not which one it is. Only VB17A prints it, so
  it cannot replace the other two.
- **A stated owner of SIEMENS contradicting a third-party signature yields
  `unrecognized`, not a silent pick.** Two disagreeing signals is exactly a
  scan a person should look at, which is what that verdict means. No shipped
  example does it; the branch exists so a future one is visible rather than
  quietly resolved.
- **The corpus now has two tiers, and only one is exactly pinned.**
  `examples/XA60/Frederick_P2/` is an investigator-level export -- 31 protocols
  from one directory, PDFs for 14 -- imported in bulk to widen the sequence
  corpus rather than chosen example by example. It roughly doubles the scan
  count and brings 26 binaries the catalog has never seen, so
  `test_the_shipped_examples_are_accounted_for_apart_from_a_pinned_few` now
  excludes it and still holds *exactly* over every curated example, unchanged
  by the import. The import gets its own counted pin instead --
  `INVESTIGATOR_UNACCOUNTED` (73 scans over 11 kernels: `fl_r`, `pc`, `press`,
  `slasr`, `spcR`, `steam`, `laser`, `svs_edit`, `fl_rr`, `MDME`, `fldyn`) --
  which fails on drift without claiming those scans are identified. That count
  comes down as attributions arrive **from the protocols' owner**; writing
  signatures to make it fall would be attribution by inference, which is the
  one thing this file forbids throughout.
- **The unrecognized *rate* was retired, because it measured the corpus and
  not the catalog.** It was unrecognized scans over curated scans, asserted
  under 5%, and it had already been raised from 2% and had two tiers
  excluded from it. Per export the legitimate figures run 4.2% to 50%:
  `GAPS_ONE_4` is one scan of two, `CORPUS_CONSISTENT` is 43% because it was
  *built* to carry what nothing names, the roster export is 23% because it
  states the gap list once. The aggregate sat under 5% only because many
  large fully-named protocols diluted them -- so the bound was measuring
  dilution, and the next curated example running three unnamed sequences
  would have tripped it for no reason to do with the catalog.

  Everything it was a proxy for is already exact: the named pin catches a
  signature that stops matching *and* one that starts over-claiming,
  immediately and by scan name, which no rate can do. What replaces it is the
  one thing the two pins leave open -- each looks at its own tier, so an
  export excluded from both would be answered by neither.
  `test_no_unrecognized_scan_escapes_every_pin` sweeps the whole corpus and
  subtracts what each pin claims; falsified three ways, dropping the roster
  from the named pin leaves 8 scans standing, dropping the scanner returns 24,
  emptying the bulk binary set 62. The lesson generalizes: a threshold over a
  corpus that grows is a tripwire on its own composition, and the fix is an
  exact pin plus a coverage check, never a bigger number.
- **A roster export weights sequences, not scans.**
  `examples/XA60/allcustomer_20260909.{exar1,pdf}` is one scan per
  customer sequence installed on the scanners -- 35 of them, every one
  current, none carrying `ConversionNeeded`. So all 35 are exemplar-grade by
  the baseline rule at once, and twelve of them
  (`CMRR_XFL_mbPCASL`, `NoiseSensitivityMap`, `ZPL_RG_EPSI_FID_v1h`,
  `ZPL_RG_EPSI_FID_v2e`, `ZPL_RG_EPSI_SE_v1b`, `can_neuromelanin_pk`,
  `dkd_svs_sLASER`, `eja_csi_fid`, `eja_fid`, `eja_svs_press_diff`,
  `eja_svs_slaser_diff`, `eja_svs_steam_diff`) get their first
  *console-authored* copy in `examples/` -- until now they appeared only
  inside archives this library assembled and a scanner handed back, which are
  current but are our own construction round-tripped. It is also, by
  construction, a list of
  the catalog's gaps stated exactly once each: 8 of its 35 are unrecognized,
  against 60 in the other 1211 curated scans. That is what made it trip the
  scan-weighted rate, and the rate is what gave way -- the file needed an
  exclusion no other check wanted, which is the clearest evidence that the
  bound rather than the file was wrong. Its scans are pinned by *name* in
  `UNACCOUNTED_ROSTER`, which is stricter than the count the bulk import
  gets, since all 35 are chosen and every gap is a sequence already
  unaccounted for elsewhere.
- The corpus stands at 947 third-party, 410 stock and 130 unrecognized, pinned by
  `test_the_shipped_examples_are_accounted_for_apart_from_a_pinned_few`.
  `tse_crusher` (`Flair axial low SAR`) is labelled `USER` and so reports
  third-party; `fl3d_rd` (`vessels_head`) is labelled `SIEMENS` and is also in
  `stock_binaries`. The five unaccounted scans are all in `XA60-Potpourri`,
  added for the `.exar1` work rather than for sequence detection: Siemens
  kernels (`epfid`, `epse`, `fl`) carrying MGH's FLEET/ACS modifications, whose
  extra parameters no signature claims. They recur in all three Potpourri
  exports (P1, P1_changed, P2), so the pinned set is the product of five scan
  names and three export names rather than fifteen literals -- a *sixth*
  unaccounted scan, or one of these five quietly resolving, still fails. That test asserted zero before, and relaxing it was
  the deliberate act the previous wording called for; writing signatures to
  force it back to zero would mean attributing sequences from inference alone,
  which is exactly what the attribution rule above forbids.

### The .exar1 archives

`siemens_protocol.exar` reads and rewrites the protocol archives XA exports.
None of this is documented by Siemens; every claim below was established
against real exports and is asserted in `tests/test_exar.py` rather than
assumed. `SiemensProtocols.md` holds the domain background this rests on --
what a scan, protocol and session are, and how the scanner organizes them --
supplied by the user rather than derived, so prefer it to inference and keep
the two consistent.

**Module map, current as of the low-level/high-level split** -- every
`patch.*`/`build.*`/`probe.*` reference below still names the right *symbol*,
just not the file it used to live in:
- `exar/patch.py` no longer exists. Its ASCCONV text codec
  (`ascconv_bounds`/`read_ascconv`/`write_ascconv`/`insert_ascconv`/
  `remove_ascconv`/`expand`/`format_like`) and the per-protocol facts
  (`sequence_of`, `sequence_stamp`, `build_id`, `is_churn`) moved to
  `exar/ascconv.py`, unchanged, since they carry no knowledge of what a
  printed label means. Everything that does -- `Mapping`, `MAPPINGS`,
  `CARDS`/`cards_for`, `Applied`/`Skipped`/`Manifest`, `applies_to`,
  `display`, `resolve`, `encode`, `patch_document`, `apply` -- moved to
  `analysis/generate/mappings.py`. Two formerly-private helpers callers
  outside the file now need were given public names: `_store` ->
  `ascconv.store_ascconv`, `_model` -> `ascconv.default_literal`.
- `exar/build.py` and `exar/probe.py` moved wholesale to
  `analysis/generate/build.py` and `analysis/generate/probe.py` -- both are
  driver/tooling logic built on the mappings table, not format mechanics.
- `exar/inspect.py`'s `card_view` (an archive's parameters under the cards a
  printout would show them on, needing `MAPPINGS`) moved to
  `analysis/archive_view.py` for the same reason.
- `tests/test_layering.py` enforces the boundary this implies: nothing under
  `exar/`, `extract/`, `layout/` or `profiles/` may import `analysis`.

- **Three published sources describe this format, and they agree with what
  was derived here.** Tobias Rautenkranz's `exar1-read`
  (https://gitlab.com/tobiasrautenkranz/exar1-read, GPL-3.0), the NeuroStars
  thread "Parsing EXAR files" (https://neurostars.org/t/parsing-exar-files/20237)
  and a Stack Overflow answer
  (https://stackoverflow.com/questions/79412814/). They independently confirm
  the container (SQLite), raw DEFLATE at `wbits=-15`, the
  `EDF V1: ContentType=syngo.MR.ExamDataFoundation.Data.<Kind>;` header line,
  JSON beneath it, XProtocol in `Data`, SHA-1 content addressing, .NET
  `Guid.ToByteArray` ordering, the `Instance`/`Element`/`Content`/`Branch`/
  `ChangeSet`/`InstanceChangeSet`/`ElementToInstanceMap` tables, the
  `FirstStepId`/`LinksFrom`/`LastStepId` chain, and that **the Card grouping a
  printout shows is not in the archive** -- which is the same conclusion the
  `archive_view.scan_from_step` note reaches. Nothing already established had
  to change.

  Four things they add. `Content.Format` is the literal `"DS"`, checked rather
  than assumed (confirmed on all 20 corpus archives). `InstanceChangeSet.State`
  is `0` current, `1` change, `2` delete -- the corpus has only 0 and 1, so
  the delete state is taken on their word and nothing here depends on it, the
  live set coming from the element map. `EdfDecisionStep` is a seventh step
  kind, absent from the corpus and now in `STEP_KINDS`: listing a kind that
  never appears costs nothing, while omitting one drops its step from the
  running order and reports the file as corrupt. And a `.exar1-journal`
  beside an archive means an interrupted write rather than a second file.
- **The structure document states the folder tree twice, and only one
  direction was known here.** Beside `ParentDirectoryId` it carries
  `RootDirectoryId`, `SubdirectoryIds` and `SubprogramElementIds` -- the tree
  downwards, and the top named outright. `Archive.directory_children` and
  `declared_root` read them, and `validate` now checks the two directions
  against each other.

  This is the one place a source would have saved real work. Reading the tree
  wrongly is what turned a 97 MB whole-scanner export into 61 empty folders
  and 499 orphan protocols, and it presented as a *small file* rather than as
  an error -- with both directions in hand it is a one-line disagreement.
  They agree on all 20 corpus archives, and `RootDirectoryId` is the unique
  zero-parent directory in every one, so this is pure redundancy, which is
  exactly what makes it worth checking. Note `SubprogramElementIds` appears
  in none of the three sources; it was found by dumping the document once the
  others named where to look.
- **Exactly one *live* instance is an `EdfStructure`.** The `Instance` table
  holds a second, the placeholder branch's, which is the single orphaned
  content row every console archive carries -- so a raw-table count says two
  and the live set says one. `tree_root` now picks the node that actually
  declares `ParentDirectoryId` rather than the first it meets: on the corpus
  they are the same node, and a reader reaching the other would report a flat
  archive rather than an error.
- **The folder tree is on the root node, not in the node hierarchy.** An
  `EdfDirectory` carries no `Children` in any corpus archive -- 0 of 61 in the
  whole-scanner export -- and an `EdfProgram` has no `ParentElementId`, so
  reading the tree the way the rest of the format works gives 61 folders with
  nothing in them and 499 orphan protocols. It is in the root `EdfStructure`'s
  own content document, under `ParentDirectoryId`, and that map is keyed in
  **two GUID spaces at once**: a directory appears under its `ObjectId` and a
  program under its `Element_id`. Resolving every key in one space finds all
  61 directories, misses all 499 programs, and reads as a tree of empty
  folders rather than as a lookup in the wrong space -- the same trap the
  three-GUID-space note above describes, inside a single map. Values are
  always a directory `ObjectId`, with the all-zero GUID at the top.
  `Archive.directory_parents`, `parent_of` and `path_of` read it; the
  recovered path agrees with the printed one component for component
  (`Investigators/Frederick/Potpourri_P1/localizer_64ch_uncombined`), the two
  differing only at the root, where the archive says `Root/Export` and the
  page prints `\\Research`.
- **The scanner's tree is Region / Exam / Program / scan, and this centre
  names the same levels folder / investigator / protocol / scan.** The two
  schemes are synonyms level for level, per the protocols' owner, and any CLI
  option naming a level accepts both spellings -- `--program`/`--protocol`,
  `--left-program`/`--left-protocol` -- as argparse aliases of one `dest`, so
  code reads `args.program` either way. `SiemensProtocols.md` holds the table.
  In `Root/Export/Investigators/Baker/PCM`, `Investigators` is the
  region/folder, `Baker` the exam/investigator and `PCM` the
  program/protocol; `Root/Export` sits above the region in every archive
  seen, since a region is the highest level the console exports. So a
  "folder" is a *region*, never any directory: do not call an exam-level
  directory an "investigator folder". That is exactly the tree the archive
  stores and the PDF prints: an `EdfStructure` root holding `EdfDirectory`
  nodes -- `Investigators`, `Frederick` -- with `EdfProgram` the protocol,
  matching the `\\Research\Investigators\Frederick\Potpourri_P1\<scan>` path
  in every exported page. It also says what a multi-program archive *is*: an
  export taken at the Exam or Region level rather than at a single Program,
  which is why the XA30 backup holds seven.
- **A program carries its own name, and it is the cheapest pairing check
  there is.** The label on the `EdfProgram` node matches the protocol
  component of the path the PDF prints, on all 28 archive/PDF pairs in the
  corpus. It reached that state by catching a real error rather than by
  agreeing from the start: `31P CSI 20230503 NOE.exar1` once held a program
  named `CHR-MDD` whose scans shared only two names with the PDF beside it --
  a CHR-MDD export saved under the wrong file name, so anything treating the
  two files as versions of one protocol was comparing unrelated data. That
  file has since been replaced and the pair now agrees, which is why the check
  survives as a guard rather than as a live exception. Run it before comparing
  anything: it is one string and it catches a whole class of error that
  agreeing scan names does not. Note it is a check on the *protocol*, not on
  the scan count -- the replaced 31P pair is 14 steps against 13 printed
  scans, the difference being an `EdfInteractionStep` the PDF rightly does not
  print.

  The corpus is one protocol carried on two XA60 scanners: `Potpourri_P1`
  and `Potpourri_P2`, each with its PDF export. Two re-saved variants are the
  answer keys the mappings rest on: `Potpourri_P2_changed` moves TR alone on five
  scans, and `Potpourri_P1_changed` moves many parameters across five scans
  including the Special card, with its own PDF. Having the PDF beside the archive
  is what lets the two readers be checked against each other, and having a
  before/after pair is the only way to learn where a printed value is stored --
  `sWipMemBlock` in particular is unreadable without one.

- **The format is five layers deep**: SQLite -> raw DEFLATE (`wbits=-15`, no
  zlib or gzip wrapper) -> a one-line `EDF V1: ContentType=...;` header -> a
  Newtonsoft JSON document -> and, in `EdfProtocolContent.Data`, the XProtocol
  text with its `### ASCCONV BEGIN ###` block. Numaris/X did not replace
  XProtocol, it wrapped it, so `alTR[0] = 650000` sits in an XA archive exactly
  as it did on VB17.
- **`Content.Hash` is the SHA-1 of the *decompressed* header-plus-JSON**, not of
  the stored blob and not of the JSON alone. That is the whole write path: build
  the document, prepend the header, hash, deflate. Hash the wrong bytes and the
  archive's own references stop resolving.
- **Three GUID spaces meet in `Instance`, and mixing them yields a plausible
  wrong answer.** `Id` is one version of a node; `Element_id` is the node across
  versions and is what the packed `Children` blobs reference; `ObjectId` is the
  domain object and is what the *JSON payloads* reference (`FirstStepId`,
  `LinksFrom`). Indexing `Children` through the object map raises `KeyError` if
  you are lucky and silently finds nothing if you are not. A test in
  `test_exar.py` did exactly this while being the test written to guard it.
- **Step order is a linked list, not the `Children` blob.** Walk `FirstStepId`
  and follow `LinksFrom` to `LastStepId`. The blob holds the same eighteen steps
  permuted, so reading it yields a full set of scans with every value correct
  and every scan attached to the wrong name -- the TR *multiset* still matches
  the PDF, which is why a spot check passes. The order assertion also checks
  that the two orders genuinely differ, so the test cannot pass vacuously on an
  archive that happens to store steps in running order.
- **`Children` holds .NET mixed-endian GUIDs** (`uuid.UUID(bytes_le=...)`),
  sixteen bytes each. Reading them big-endian gives well-formed GUIDs that match
  no element, so the failure is an empty tree rather than an error.
- **A renamed program arrives under its new name, and the whole assembly
  round-trips unchanged.** The capabilities archive was rebuilt as
  `CAPABILITIES_TEST` and came back as `CAPABILITIES_TEST`: 54 scans, running
  order preserved, all 25 edits held, all ten links identical and their
  eleven copies still byte-identical. 44 of the 54 protocols returned
  byte-identical in ASCCONV; nine differed only in the derived scan times,
  and `rslh_ep3d_vaso` reproduced the same three coupled formulas to the
  digit -- on a rebuild with every GUID regenerated, so that is two
  independent scanner passes agreeing rather than one observation repeated.
- **A generated archive inherits its template's program name, and the
  console disambiguates rather than complaining.** An archive seeded from
  `Potpourri_P1` arrives on the scanner as `Potpourri_P1 (2)`, so a protocol
  built from a template is named after whichever export seeded it unless
  something says otherwise. `generate.rename` is that: a program, a step or a
  directory is renamed by rewriting the locale table on its label node, which
  re-hashes nothing else -- the protocols come back byte-identical. It refuses
  a node whose label is shared with another, which no corpus archive does but
  the format does not forbid.
- **Scan names are not in the protocol.** They hang off `Instance.LabelElement_id`
  on an `EdfString` node whose content is a locale table. That is deliberate:
  renaming a scan must not re-hash the protocol. The key is not always the same
  -- most archives use `""` for the default, but some write `"en"` with no empty
  key at all, and both spellings are in the corpus. Reading only `""` yields a
  nameless tree on those, which looks like a reader that cannot find the labels
  rather than one looking under the wrong key.
- **`Preview` is the bridge to the PDF.** Each protocol carries a flat map of
  `{Label, Unit, Value}` entries whose labels are the ones the PDF prints -- `TR`,
  `Slice Thickness`, `FOV Read`. It is a per-protocol dictionary from printed
  label to protocol path, so the PDF-to-protocol mapping can largely be derived
  rather than hand-authored. Multi-echo scans print `TE 1`..`TE 4` and have no
  bare `TE`, so an exact-label lookup returning nothing there is correct.
- **A value lives in two places and both must be patched.** Changing TR moved
  `Preview["sub.0.msr.tr.0"].Value` (ms, float) *and* ASCCONV `alTR[0]` (us, int).
  Patch only the preview and the console lists a number the scan will not use;
  patch only the ASCCONV and the list goes stale. The console also recomputes
  derived values -- `lScanTimeSec` followed TR -- which a patcher does not.
- **"Two places" is the simple case; there are four shapes.** Some parameters
  are an ASCCONV *array*: `FOV Read` and `Slice Thickness` are replicated across
  every `sSliceArray.asSlice[]` element -- three on a localizer, sixty-four on a
  multi-slice EPI -- and writing element zero alone yields a protocol that loads,
  lists correctly and is wrong. Some are *derived*: `FOV Phase` is a percentage
  on the card but millimetres in the protocol, `dPhaseFOV = dReadoutFOV * pct/100`.
  Some are ASCCONV *only*: nothing on the Special card appears in `Preview` at
  all, so those have no preview side to keep in sync. And `Preview` is the
  console's listing, not a mirror of the printout -- a multi-echo scan prints
  `TE 1`..`TE 4` and `Preview` carries only the first, the rest living in
  `alTE[1..3]` alone.
- **The per-slice array is computed, not stored, so do not try to map it.**
  Every element of `sSliceArray.asSlice[]` is a function of six group
  quantities -- centre position, normal, in-plane rotation, thickness,
  distance factor and slice count::

      position[i] = centre + normal * ((i - (n - 1) / 2) * step)
      step        = thickness * (1 + distance factor)

  with `sNormal`, `dThickness` and `dInPlaneRot` identical on every slice.
  Verified on a 60-slice EPI to a worst deviation of 14 nanometres, and then
  against `paramcheck/XA60/extravals_*`, which varies the inputs independently
  (one archive per reference mode, the four otherwise identical):
  the step is exactly `thickness * (1 + distance factor)` at distance factors
  0, 20% and 50% and thicknesses 2.5 and 3.0 mm. Before that pair the two
  factors had only ever been seen at values where they could not be told
  apart -- one scan with a distance factor of zero, where `step` and
  `thickness` are the same number. This is
  why the geometry labels look like a cascade: `Position`, `Orientation`,
  `Rotation`, `Slices`, `Slice Thickness` and `Distance Factor` each move six
  to twelve `asSlice[]` fields, and none of those fields is independent. The
  right target is the six inputs plus this recomputation -- and under the
  consistency rule above that is not merely tidier, it is the only safe
  option: a recomputed array is internally consistent by construction, where
  a partly written one never is.
- **The slice array re-centres; it does not grow from slice zero.** Adding
  slices (60 to 63) or widening the spacing (distance factor 0 to 50%) leaves
  the group centre exactly where it was, across all fifteen `extravals`
  copies, which include tilts, a double oblique and rotations. (Those fifteen
  now ship four times over, once under each reference mode, so the sweep sees
  60 -- repetitions rather than further evidence.) So
  the six inputs plus the recomputation really are enough -- nothing has to
  be carried over from the array being replaced. The centre itself is a free
  parameter and often is *not* the isocentre: `geomopts/G04` translates the
  group deliberately, which is what makes "centred on the isocentre" a
  property of those particular copies rather than a rule, and a test written
  that way fails on G04.
- **The printed slab extent is edge-to-edge, and the obvious formula is
  wrong in a way that hides.** `F >> H` is `(n - 1) * step + thickness`, the
  distance from the outer face of the first slice to the outer face of the
  last. The naive `n * step` agrees on four of the five `extravals` copies
  and misses the fifth by a millimetre, which is exactly small enough to read
  as rounding -- it is not a stored field at all, so anything writing it is
  writing a derived quantity.
- **The slice normal follows from the printed orientation.** A printout names
  a primary plane and up to two tilts, and the stored normal is exactly::

      normal = (-sin S * cos C,  -sin C,  cos S * cos C)

  in `(dSag, dCor, dTra)`, with `Transversal` `(0,0,1)` and the other two
  cardinals likewise. Agreement is exact -- to every digit stored -- on 445
  corpus scans. The composition order is the part that needed data: one angle
  at a time fits either order, so it rests on `extravals` X08
  (`T > S15.0 > C10.0`), the corpus's only double oblique. The form covers
  transversal-primary orientations; a coronal- or sagittal-primary one needs
  its own and the corpus has exactly one, on `SPECIAL_ACC`, which is excluded
  anyway. With this the sixth formula input is derivable, so the whole slice
  array can be built from the printout plus thickness, distance factor and
  count.
- **In-plane rotation is radians of the printed degrees**, on 413 of 415
  scans, and `PROBE_NAV` confirmed it by controlled edit: 0.2 written into a
  3D vNav's only slice element printed `11.46 deg`, which is that many
  radians.

  **It is still not a mapping, and the exceptions are why.** Five corpus
  scans -- `pd+t2_tse_tra` in three archives, plus `tse_MDME`, `tse_dixon`
  and `BEAT` -- store **exactly** pi/2 and print `0.00 deg`, so writing the
  printed value back would destroy the stored rotation. The self-drive sweep
  refuses a `Rotation` mapping for exactly those five, and that refusal was
  taken rather than excused: an exception list here would be five scans the
  driver silently degrades.

  The obvious explanation is refuted. It is *not* an explicit adjust volume
  overriding the display -- none of the five stores
  `sAdjData.sAdjVolume.dInPlaneRot` at all. All five being exactly pi/2 looks
  instead like the console expressing a read/phase swap as a rotation, which
  would make the printed `0.00` correct and the stored pi/2 not a rotation in
  the printed sense. Untested.

  Two things the same probe found about where that value prints. The only
  `Rotation` row on that scan sits under **`System - Adjust Volume`**, and
  writing the *slice's* rotation moved it while the adjust volume stored none
  -- the section names one object and displays another's value, exactly as
  the printed `Position` does. And a lone
  `sAdjData.sAdjVolume.sPosition.dCor` created in an otherwise empty adjust
  volume was **deleted** by the console, the whole `sAdjData.sAdjVolume.*`
  family coming back empty, so that object is all-or-nothing.
- **The printed `Position` is the slice-group centre on 463 of 517 scans**,
  mapping `L/R` to `dSag`, `A/P` to `dCor` (A negative) and `H/F` to `dTra`.
  It is *not* reliable enough to write through: several spectroscopy scans
  print the VoI position instead, so the printed position and the slice
  centre are describing different objects. Of the six inputs this is the one
  still lacking a clean derivation. Of the 54 that disagree, 9 are multi-group
  scans where the printed value is the *first* group's centre rather than the
  mean over all of them and 6 are the spectroscopy case, leaving 39 -- mostly
  `T1_MEMPRAGE_64ch` and other 3D scans -- genuinely unexplained.
- **Read `Position` from the section that prints it, never from a flattened
  scan.** A scan prints `Position` up to four times -- `Routine`,
  `Geometry - Common`, `Geometry - AutoAlign` and `System - Adjust Volume` --
  and the last of those describes a *different object*, per the three-frames
  note above. Collapsing a scan's sections into one dict lets Adjust Volume
  win, which turns every scan whose adjust volume sits at isocentre into a
  spurious mismatch: measured that way the corpus reports 115 disagreements
  instead of 54, and all four of `extravals`' apparent failures were
  manufactured.
- **The sign of every printed coordinate is now settled, by a probe rather
  than by the corpus.** This replaces the entry that stood here, which said
  the R/L sign could not be determined: taking `R` as positive `dSag` agreed
  on 463 scans and negative on 465, because almost every scan sits at
  `dSag = 0`. Two scans is noise and neither spelling was established.

  `PROBE_NAV` wrote the three components of a **3D** scan's slab centre --
  one assignment each, since `sSliceArray.lSize` is 1 on a 3D acquisition and
  there is no per-slice array to keep consistent -- and read the printout::

      dSag = +20.0  ->  L20.0        dSag = -20.0  ->  R20.0
      dCor = +20.0  ->  P20.0        (template -20.0 printed A20.0)
      dTra = +30.0  ->  H30.0        (template -30.0 printed F30.0)

  So **L, P and H are the positive halves** and R, A and F the negative ones.
  The A/P reading already recorded above is confirmed; the R/L one is now
  evidence rather than a coin toss.

  Note what this does *not* settle, because the sentence it appears to
  contradict is about a different parameter. The `Table Position` note below
  says "L, P, F and I are the negative halves ... R, A, S and H the positive
  ones", which disagrees on L and P -- but that note also says only the H/F
  pair is exercised by the corpus, and H/F agrees here. The L and P halves of
  that sentence were generalization, not evidence, and are now contradicted
  for the slice `Position`. Whether `Table Position` really spells its own
  axes the other way is untested.
- **The reference mode does not affect the slice geometry.** The console's
  table-positioning choice is stored once per protocol, in
  `EdfProgramContent.TablePositioningMode`: `FIX`, `ISO`, `LocalRange`, or
  empty for derive-from-protocol. `paramcheck/XA60/extravals_{FIX,ISO,LOC,
  derive}` are the same nineteen scans saved under each of the four, and they
  are identical in every other respect -- zero differing ASCCONV fields across
  all three comparisons against FIX, identical printed parameters in all four
  PDFs, identical stored slice centres, and 19/19 printed-against-stored
  agreement in each. So the mode is a setting beside the geometry rather than
  in it, and it is not a candidate explanation for the 39 above. This is worth
  more than the usual corpus correlation because it is a controlled four-way
  split: the aggregate rates by mode differ (7% for FIX against 33% for
  derive), and that is entirely which protocols happen to carry which mode.
- **Three geometry objects share the frame and must not be assumed to follow
  each other.** `sAAInitialOffset.SliceInformation` carries the slice normal
  on 395 of 445 corpus scans, so it largely tracks the slice geometry;
  `sAdjData.sAdjVolume` matches on 3, so the adjust volume is a separate
  object that has to be written on its own. Nothing in the corpus varies the
  adjust volume while holding the slices still, so which of the two it is --
  independent, or derived by a rule not yet seen -- is open.
- **`geometry.py` recomputes the array rather than mapping it.** `read_group`
  reads the six inputs, `SliceGroup.position` places each slice and `rebuild`
  writes them back; `agrees` reports how far a stored array sits from the
  recomputed one, which is under 7e-12 mm on all 351 single-group arrays in
  the corpus. Two mappings made this necessary rather than merely nice:
  `Slice Thickness` and `Distance Factor` are both written today, and both
  change the *spacing*, so writing either without recomputing leaves sixty
  positions describing the old geometry -- an inconsistent set, and the
  console answers those by greying the scan out.
- **A rebuild only writes what actually changed.** Recomputing the centre
  slice of a 63-slice array gives 8.81e-19 where the console wrote 5.55e-17;
  both are zero, and rewriting one for the other would make every later diff
  of that protocol useless. `rebuild` therefore skips any assignment already
  within `TOLERANCE`, which is what makes it a provable no-op on an untouched
  protocol -- the one check that exercises reading, computing and formatting
  at once.
- **The table-positioning mode is a program property with no effect on the
  geometry.** `paramcheck/XA60/extravals_{FIX,ISO,LOC,derive}` are the same
  nineteen scans saved under each mode, and all nineteen protocols are
  byte-identical across the four. The setting lives in `EdfProgramContent` as
  `TablePositioningMode`, taking `FIX`, `ISO`, `LocalRange` or an empty
  string for derive-from-protocol. So it cannot be what explains the printed
  `Position` disagreeing with the stored slice centre.
- **A multi-group array interleaves its groups, and the formula holds within
  each.** `extravals`' localizers carry one, two and three groups.
  `sSliceArray.lSize` is the total; `sGroupArray.asGroup[i].nSize` is each
  group's share; and the array is ordered by *acquisition*, so with three
  groups the first slice of each comes first and group 0 occupies indices 0,
  3 and 4. Reading such an array as one progression takes the step between
  indices 0 and 1 -- two different groups -- and yields a number belonging to
  neither, so `read_group` refuses rather than describing the first group.
  Membership is recoverable: slice *i* opens group *i*, and
  `sGroupArray.anMember` lists the rest in group order, terminated by `-1`.
- **Multi-group slice arrays are still unexercised for writing.** 420 of 445 scans
  carry one slice group; `extravals` adds localizers with two and three, which
  is enough to read the layout and not enough to write one -- no copy varies a
  group's own count, spacing or position. Anything reaching into a second
  group is writing into a shape the corpus has never demonstrated.
- **`dThickness` is the slice on a 2D acquisition and the whole slab on a 3D
  one.** `sKSpace.ucDimension` is 2 or 4 and decides which; on all eight 3D
  protocols `dThickness` is exactly the displayed thickness times
  `sKSpace.lImagesPerSlab`. Writing the displayed number straight in would put
  1.0 where the protocol holds 176.0. This was caught by the mapping test
  re-deriving its evidence rather than trusting the table, which is the whole
  reason that test exists.
- **`FOV Phase` cannot be reproduced exactly from a percentage.** The console
  quantises it to a ratio the hardware can realise -- 29/30 of the read FOV,
  printed as 96.7% -- so writing `read * 96.7/100` lands within a rounding of
  the console's value but not on it. Assert to within the printed precision and
  say so in the manifest; do not fudge the number to match.
- **`sWipMemBlock` has no global meaning, so its mappings are per sequence.**
  It is scratch memory the sequence binary reads as it likes. `alFree[0]` is MT
  Flip Angle on `can_neuromelanin` and a packed word of checkbox flags on CMRR's
  multiband sequences; `alFree[1]` is Readout polarity on `tfl_mgh_epinav_ABCD`
  and Protocol filename on `ep_moco_nav_set_ABCD`; `alFree[12]` is Nav. location
  on the MPRAGE navigator and Include Nav. on the SPACE one. A table treating an
  index as one parameter would write a flip angle into CMRR's flags, so anything
  reaching into `sWipMemBlock` must name its sequences and a test enforces it.
- **Parameters are not independent, and only the scanner can say whether a set
  of them is consistent.** Each sequence checks its own parameters, and it
  re-checks on every update -- but only on the scanner, with the sequence
  loaded. Around any value there is a range that changes nothing else;
  outside it the console either forbids the change or moves other parameters
  to compensate, and some parameters accept only discrete values and snap to
  the nearest allowed one. A protocol written with a combination the sequence
  rejects still loads into the archive, and the console then greys the scan
  out: it cannot be opened or modified at all, only rebuilt from a consistent
  starting set, which is why an inconsistent scan has to be deleted before
  the protocol can be saved or printed. This is the frame for everything below: **no amount of
  offline checking can establish that a patched protocol is valid.** What this
  layer can promise is that it wrote what it was asked to; whether the result
  is acceptable is a question only a scanner answers. That is what happened to
  `Include Nav. = Off`, and it is why the same bytes loaded in one archive and
  were rejected in another -- consistency is a property of the whole parameter
  set, not of the field being written.
- **A PDF is proof of consistency, and that is what makes coverage a
  correctness question rather than a fidelity one.** A protocol printout can
  only be generated from a consistent protocol, so every parameter set in
  every example PDF is one some sequence accepted. That cuts both ways for
  the driver. Writing *all* of a PDF's parameters into an archive would aim
  at a set already known to be consistent; writing the tenth of them that is
  mapped produces a hybrid of that PDF and the template, and a hybrid of two
  consistent sets is not itself consistent. So mapping coverage is not only
  about how much of the printout survives -- it is what decides whether the
  result can be loaded at all, and the manifest's count of inherited values
  is a measure of that risk rather than a footnote.
- **A mapping is verified at the value it was derived at.** The option scans
  are console-authored, so every value in them is one the sequence accepted.
  Replaying those is safe by construction; writing an arbitrary value through
  the same mapping is not, and a large step is likelier to leave the range
  than a small one. Prefer the smallest change that demonstrates a write.
- **Coupled parameters must move together or not at all -- but the stated
  consequence was wrong.** `AutoAlign` printed as `---` moves
  `ucAARegionMode` as well as `ucAARefMode`, and `encode` refusing a choice
  it has not seen is still the right behaviour: a refusal costs a look.

  What this entry used to claim is that writing half the pair "produces
  exactly the inconsistent set above", costing a greyed-out scan. `PROBE_RUN1`
  wrote `ucAARegionMode` alone and the scan **loaded, was not greyed out, and
  printed `AutoAlign` with an empty value** -- the `---` state itself. So the
  refusal is conservative rather than protective, and the cost of a
  half-written pair is a blanked display, not an uninspectable scan. Keep the
  refusal; do not keep the reason.

  **`AutoAlign: Head` and `AutoAlign: ---` are stored identically, so no
  amount of pairing separates them.** A suggestion reached this session that
  the 71 printed `Head` readings could be paired against their archives to
  recover a bare `Head` code, the mapping carrying only eight `Head > ...`
  choices. Checking it is what showed there is nothing to recover: **all 71
  store `ucAARefMode = 1` and `ucAARegionMode = 1`**, which is byte for byte
  the `---` state that 326 readings share. The printed difference is carried
  by a third field, and this is the flattening trap in a new place -- two
  printed strings over one stored pair.

  `ucAAMode` is the candidate and the corpus cannot confirm it: it is 2 on
  every `Head` scan and 1 on every `---` one, and **all 30 mode-2 scans are
  the AutoAlign scout itself** (`AALScout`), so the field and the sequence are
  perfectly confounded. A differential over the two groups finds fifteen other
  keys that separate them and every one is a scout-versus-everything-else
  difference of the same kind -- base resolution, dwell time, the protocol
  name. Writing `ucAAMode` on a non-scout is the only thing that tells them
  apart, which is `PROBE_AAMODE` in round 7. A lone `ucAAMode = 8` also sits
  on one scan with no readable sequence name and nothing has looked at what
  it prints.

  **That probe ran and `ucAAMode` is refuted.** Written `1 -> 2` into a
  `can_neuromelanin` donor -- a non-scout, which is the whole point -- the
  value held and **not one printed row moved**. The donor prints `AutoAlign`
  on both `Routine` and `Geometry - AutoAlign`, and both still read `---`
  after the write, so this is a visible probe answering no rather than the
  invisible-under-a-switch case: the row was there to change and did not.

  What that licenses is narrow and worth stating exactly. `ucAAMode = 2` is
  **not sufficient** to print `Head` with `ucAARefMode` and `ucAARegionMode`
  at the `---` state; it does not show the field is irrelevant, only that it
  is not the switch on its own. Since all 71 `Head` readings store that same
  pair, and the corpus's whole case for `ucAAMode` was a correlation
  perfectly confounded with `AALScout`, the field is now the *weaker*
  hypothesis rather than the leading one, and what prints `Head` is open
  again. The next thing to try is the pair and the mode written together,
  which no round has done.

  Note what this does to the reading above. The `---` state is left unmapped
  because writing half the coupled pair blanks the display -- that still
  holds, and now there is a second reason not to map it from the printout: a
  protocol printing `Head` and one printing `---` are indistinguishable in
  those two fields, so a mapping keyed on either string would be wrong about
  the other.
- **`paramcheck/XA60/` extends the option-scan method to the common cards.**
  Six archives, one CMRR BOLD scan repeated with a single console option
  varied per copy, split by printed card. They take `MAPPINGS` from 41 to 67.
  What made them usable is that the labels come from the PDF: `Preview` names
  only about forty console-summary parameters and the varied options are
  mostly not among them, so the archive alone yields almost nothing.
- **A PDF beside an archive is not evidence it is an export *of* it.** The
  first delivery had the six archives shifted one place against the six PDFs
  while every PDF still printed its own protocol name in its header path, so
  filename and content both agreed and the pairing was still wrong. Deriving
  through that attaches a real label to the wrong field. `test_each_option_
  scan_pairs_with_its_own_export` checks every scan's printed values against
  that archive's own `Preview` -- a thousand comparisons over the six -- which
  is what turned the pairing from an assumption into a check. It also caught
  a PDF carrying one scan twice, where positional alignment silently shifted
  everything after it and the value checks still passed, so align by name
  wherever names are unique and drop the ones that are not.
- **ASCCONV is written in the schema's order, not alphabetically.**
  `ulWrapUpMagn` precedes `ucReconstructionPrio` precedes `lAverages`, so a
  created assignment's position cannot be derived from its name.
  `SPARSE_ANCHORS` records the assignment each sparse scalar follows, read off
  the console's own output and stable wherever the key appears; inserting
  after that anchor reproduces all 545 such assignments in the corpus byte for
  byte. `insert_ascconv` reports "nowhere to put it" by returning the text
  unchanged, which the writer must treat as a refusal -- unchecked it is a
  write reported as applied that wrote nothing.
- **Sparseness and spelling are observations, not rules.**
  `ucStaticFieldCorrection` is a `uc` flag written `0x0`/`0x1` and is present
  on all 321 corpus scans even while off, while `ucReconstructionPrio` beside
  it is deleted when off -- so `SPARSE_KEYS` is a list. The same for spelling:
  the `sAdjData` and `sWorkflow` flags are written `0x1` and the four
  `sSliceArray.ucImageNumb*` beside `ucMode` are written `1`, which is why
  `HEX_KEYS` and `INT_KEYS` are both enumerated. Both were found by the replay
  test writing `1.0` and `0x0` where the console wrote `1` and nothing.
- **An enum carries only the choices the option scans exercised.** These vary
  each option once, so most new enums have two of their values and `encode`
  refuses the rest. That is the intended behaviour: `AutoAlign` printed as
  `---` is refused, and rightly, because it moves `ucAARegionMode` as well as
  `ucAARefMode` and writing half a coupled pair is worse than declining.
- **`Measurements` is the first mapping needing an offset.** The card counts
  measurements from one and `lRepetitions` counts repeats, so four is stored
  as three. `Mapping.offset` applies before `scale`.
- **Each echo is written on its own; do not shift the train from `TE 1`.**
  Changing the displayed `TE 1` does move all four echoes by the same delta in
  these exports, preserving spacing -- but that is because CMRR's multi-echo
  BOLD has its echo spacing at the minimum, so the later echoes have nowhere
  else to go. Spacing varies independently in other sequences and settings, so
  generalising the observed shift into a rule would be inference dressed as
  evidence. `TE 2`/`TE 3`/`TE 4` map to `alTE[1..3]` instead, verified by
  agreement on 126-129 scans apiece: a driver writes every echo the printout
  names and reproduces either case without needing to know which applies.
- **The option scans are `paramcheck/`, deliberately outside `examples/`.**
  They are evidence for deriving mappings rather than examples of what the
  tool parses, and the corpus fixtures must not discover them as either.
- **The option-scan archives are what pin the Special card**, and nothing else
  can. `CMRR_optionscan_P1`, `MEMPRAGE_optionscan_P1` and `NAV_optionscan_P1`
  each hold one sequence repeated with a single option changed per copy -- 33,
  7 and 31 scans -- so diffing each against its group's baseline gives one
  labelled change against one moved field. That yields three encodings: values
  written directly, small-integer enums (`Averaging` is 1=None 2=Linear 3=RMS
  4=RMS only 5=Mean), and CMRR's fourteen-bit flags word in `alFree[0]`.
  `tests/test_exar_patch.py` replays all 62 toggles through the patcher and
  requires every one to reproduce the console.
- **`sWipMemBlock` arrays are sparse: an assignment holding zero is not
  written at all.** A CMRR protocol with every Special-card box unticked has no
  `alFree[0]` line, and setting `Remeasure` to zero deleted its line rather
  than writing `0`. Elements are listed in ascending index order, so creating
  one means inserting it among its siblings and not appending. A patcher that
  only overwrites existing assignments cannot turn a first flag on, which is
  how this was found.
- **An absent element has two readings, and "zero" is only the first.** Where
  the sequence supplies its own default for an element nobody has set, absence
  displays *that*, which need not be the choice stored as zero.
  `Protocol filename` is the case: 46 corpus setters store 1, 2 or 3, Generic
  is 1, and the setter in `allcustomer_20260909` prints `Generic` with no
  `alFree[1]` at all -- corroborated by `sWipMemBlock.tFree`, which names
  `Prisma_epi_moco_navigator.prot` there and tracks the same three-way choice
  on every setter that stores one. `Mapping.absent_choice` records it, and
  only a mapping actually observed in that state may claim one: reading
  absence as the first choice generally would be inference. Both readings have
  to stand together -- dropping "absent is zero" turns `MTC`, `Prio Recon` and
  three others red at once, since those really are choice 0 omitted.
- **A flags word carries bits no mapping claims.** Comparing a whole `alFree[0]`
  against the console's is therefore wrong; compare the bit a mapping claims.
  The Potpourri edit toggled `Echoes in separate series`, which no option scan
  has pinned, and it shares the word with fourteen options that are pinned.
- **ASCCONV doubles carry twelve significant figures.** That reproduces all 919
  distinct float literals in the reference archives, and so does Python's
  `repr` -- but `repr` spells a freshly computed value with its binary tail
  (`201.26200000000003` where the console writes `201.262`), so it is the wrong
  choice for the one job the formatter has.
- **Byte-exact round-trip is not the goal, because the console is not
  byte-stable either.** Re-saving an unmodified protocol regenerates all 67
  GUIDs, rewrites `sCoilSelectMeas.aRxCoilSelectData[N].tCheckUUID` and the GUID
  *leading* `sWipMemBlock.tFree`, flips ASCCONV whitespace between `  =  ` and
  `\t = \t`, and updates `sSpecPara.lFinalMatrixSizePhase` / `...Read`, which
  despite their names hold a *date and time* (`20260825` / `155206`). Assert
  semantic equality against that churn list, never bytes. Establishing this
  needed the unchanged-vs-changed pair; without it the obvious acceptance test
  is the wrong one.
- **Only the GUID in `sWipMemBlock.tFree` is churn; the rest of it is the
  sequence build stamp.** CMRR writes
  `<guid>||Sequence: R017 nxva60a/main r/91b106c1e; May 15 2026 12:56:25 by eja`,
  and while the GUID differs between any two saves the tail is identical across
  every export, both scanners and every edit. `patch.sequence_stamp` returns it
  with the GUID dropped. Treating the whole field as churn -- which this file
  did at first -- would normalize away the only record of which binary wrote a
  protocol. And `tFree` is sequence-private like the rest of the block: the ABCD
  navigators put a `.prot` file name there with no GUID, and `tfl_mgh_multiecho`
  writes nothing at all.
- **The Special card can change between sequence builds, so a mapping is only
  verified for the build it was derived from.** Everything in `MAPPINGS` came
  from binaries stamped `R017 ... r/91b106c1e`. A later CMRR release is free to
  renumber `alFree` indices or move a flag bit, and nothing in the protocol
  would announce it -- the values would simply land in the wrong parameter. If
  a second build ever enters the corpus, check the option-scan diffs against it
  before trusting the table. A second build *has* now arrived, which is what
  `Mapping.builds` answers; deriving mappings for it still needs option scans
  taken on that build. Note also what the stamp does *not* say: it reads `R017`
  whether the binary was 017pre15 or a later 017, so the commit and build time
  are what identify a build exactly.
- **Unmodified content is written back from its original blob**, never
  recompressed. Our zlib does not reproduce the console's DEFLATE stream, so
  regenerating every blob would rewrite all fifty rows on a no-op round trip and
  make any later diff useless. `Envelope.stored` is what holds that; dropping it
  on edit is what re-addresses the content.
- **`json.dumps(obj, indent=2, ensure_ascii=False)` with CRLF and
  `envelope.dotnet_double` reproduces Newtonsoft byte for byte** -- all 596
  content blobs across every console-authored archive re-encode to their exact
  stored bytes and hash back to their stored address. Doubles are the whole
  difficulty: .NET's round-trip format writes fifteen significant figures when
  that round-trips and seventeen when it does not, where Python's `repr` gives
  the shortest round-tripping form. The two agree on almost everything and
  disagree on the field strength, `2.8936200141906738` against
  `2.893620014190674`. `json.dumps` has no hook for float formatting, so floats
  are carried through the encoder as marked strings and substituted after; the
  marker has to be printable, because the encoder escapes control characters
  whatever `ensure_ascii` says.
- **A scanner has now loaded patched archives and written them back**, which
  is the only test that can validate the write path rather than merely
  comparing it to another export. Five archives, 41 scans each changing one
  mapped parameter, every scan loaded and every value survived. Those returns
  ship as `examples/XA60/*_loadtest.{exar1,pdf}` beside the sources they came
  from, and `test_exar_patch.py` asserts that no scan went missing and that
  every ASCCONV field differing from the source is one a mapping writes. The re-saved
  files then differ from what we wrote in exactly one respect: the console
  recompresses (its DEFLATE is tighter -- 770 KB against our 934 KB) and
  otherwise the ASCCONV text is identical field for field, churn included.
- **A scan can be added to an archive, and the scanner accepts it.** Four
  duplicated scans loaded, kept their running order, and one carrying an edit
  kept its own protocol -- 19 distinct protocols in and 19 out. So generation
  is not blocked by the format. Adding one scan means three new instances
  (step, protocol, label) with fresh ids in all three GUID spaces, an `Element`
  row and an `InstanceChangeSet` row for each, three pairs appended to the head
  changeset's `ElementToInstanceMap`, and the step's element appended to the
  program's `Children`.
- **A step can be imported out of a *different* archive**, which is what lets
  one file hold sequences no single export carries. The store being
  content-addressed makes that mostly a matter of copying the step's and
  protocol's `Content` rows across; `Envelope.stored` is what keeps an
  unmodified protocol byte-identical rather than recompressed, so an imported
  scan can be asserted equal to its donor. Two things do *not* survive the
  move on their own. A step's `ParentElementId` names the program, which
  within one file is the source's own and across two is a node that does not
  exist -- so `duplicate_step` writes the target's program explicitly, a no-op
  in the same-archive case. And the baseline is the compatibility key the
  scanner checks, so an import across releases is refused rather than
  producing a well-formed archive that will not load. Every corpus archive is
  `VA60A`, so that guard is staged in a test rather than found.
- **A scanner has loaded links this library wrote, and repaired a coupled
  set rather than refusing it.** 54 scans in and 54 out: 25 sequences that
  print a Special card, drawn from five exports, each carrying one edit; and
  ten copy references from one source, one per menu group, on eleven
  deliberately identical scans. Every edit survived, all six Special-card
  ones included. All ten links came back with the same source, target, group
  and constraint, and the eleven copies were still byte-identical -- so
  `link_steps` writes a link the console accepts, which nothing before this
  had shown.
- **The console reconciles what it can on import, which is a second outcome
  beside greying a scan out.** Fifteen of the 25 came back byte-identical in
  ASCCONV; nine differed only in `lScanTimeSec`/`lTotalScanTimeSec`, the
  derived times `Manifest.stale` already names. The interesting one is
  `rslh_ep3d_vaso`, where moving TR by 10 ms left three coupled fields
  stale and the console recomputed all three exactly::

      alTI[0] = 24 * TR + 10320
      alTI[1] = 72 * TR + 10320
      alTR[1] = 96 * TR + 20640

  exact at both the old and the new TR. So an incomplete write of a coupled
  set is not automatically the greyed-out scan: where the sequence can derive
  the rest, it does, and the protocol comes back consistent and changed in
  more places than were written. That does not weaken the rule -- which
  outcome you get is still only knowable on a scanner, and `Include Nav. =
  Off` is the same shape and was refused -- but "rejected" and "silently
  repaired" are both live, and a diff of what came back is the only way to
  tell which happened.
- **A scanner has loaded a cross-archive assembly.** Forty scans, 22 of them
  appended by the library and six imported out of a *different* export; 33
  loaded. Every imported scan that loaded kept its own content -- three
  carrying an edit and three byte-identical controls -- so importing a step
  across archives is sound, and 11 of the 12 checkable edits came back exactly
  as written.
- **A protocol from an older CMRR build can be rejected on import, whatever
  we write.** The three `hcp_mbep2d_*` scans failed in both copies -- the
  edited one *and the unedited control byte-identical to its donor* -- which
  is what proves the cause is not the patcher. The user's account is that
  CMRR releases sometimes recompose the flags word, so the console
  reconciling an old-build protocol against the installed binary is where it
  breaks; that happens at *import*, which is why an untouched copy fails
  alongside an edited one. A donor archive is therefore not evidence that the
  target scanner can use what it holds. Do not read "not printed in its own
  PDF" as the same signal: `BIAS_BC` and `T1_MEMPRAGE_64ch_gr2` are unprinted
  too and loaded fine.

  **"Rejected" was too strong, and the distinction matters.** Sent on their
  own in a four-scan archive, all three imported, came back byte-identical
  and kept the running order -- and every one was greyed out, so the console
  stored them faithfully and refused to run them. What the earlier assembly
  showed was those scans not arriving at all; what this shows is that the
  same protocols can arrive and be inconsistent. So the outcome is not a
  property of the protocol alone, and a scan being greyed out here is the
  ordinary consistency verdict rather than the old-build reconciliation
  failing. The reconciliation account still fits the first observation; it no
  longer explains both.
- **A `sWipMemBlock` bit mapping is gated on the sequence build, not just the
  sequence.** `Mapping.builds` names the builds a mapping was derived from and
  `applies_to` refuses outside them; all fourteen CMRR flag bits carry
  `CMRR_R017`. The trigger was the corpus gaining a second CMRR generation --
  `hcp_mbep2d_bold` alone carries `ve11c/master r/5b0256d+` (Dec 2016) and
  `R016 ve11c/master r/e634e98` (Dec 2017) beside the mapped sequences'
  `R017 nxva60a/main r/91b106c1e`. Compare with `build_id`, never whole
  stamps: the three sequences of one release are compiled minutes apart, so
  the timestamp separates `bold` from `se`, not one release from another.
  The refusal must also name the *build*, since blaming the sequence yields
  "mapped for cmrr_mbep2d_bold, but this protocol runs cmrr_mbep2d_bold".
  CMRR is not quite the only sequence that stamps a build, though it is the
  only *mapped* one: sweeping the corpus with `archive` found
  `rslh_ep3d_vaso` writing `vx_ep3d 7b674ae rslh6.0`, a commit and a version
  with no `;`, so `build_id` returns it whole and it can never match a gate.
  That is the safe direction -- a refusal, not a loose match -- but do not
  read `build_id`'s no-semicolon case as meaning "a `.prot` file name". The
  ABCD navigators do write one of those (three spellings, not two:
  `Prisma_epi_moco_navigator{,_ABCD_tfl,_ABCD_space}.prot`) and
  `can_neuromelanin`/`tfl_mgh_multiecho` write nothing, so those mappings are
  unguardable this way and leave `builds` empty rather than pretending. Two
  tests hold the gate honest: one that every gated mapping still resolves
  across the corpus, one that a staged later build refuses.
- **An off-grid value is stored faithfully and displayed snapped to the grid.**
  `MT Flip Angle` written as 371 comes back from the scanner as 371 in the
  archive and prints `370 degrees`; `MT Offset` 1501 prints `1500 Hz`. Both
  parameters move in tens, which is also why the controlled edits that
  established them were 370->360 and 1500->1490. So a PDF disagreeing with the
  archive by less than one step is the console's display, not a failed write --
  but it does mean a printout cannot verify an off-grid edit, and it is unknown
  which of the two the sequence acts on. Pick an on-grid value when the point
  is to prove a write.

  **A second behaviour exists and is the opposite one.**
  `Gradient Max. Amplitude` on `dkd_svs_sLASER` was sent as 33 and came back
  **stored** as 36, printing 36 against the template's 37 -- so there the
  console quantises on the way in rather than only on the way out. Both
  behaviours are now observed and nothing says which parameters take which,
  so a returned value differing from the one written is not by itself a
  refusal: compare it against the printout before concluding anything.
- **A scan can be rejected as inconsistent for reasons outside its own
  protocol.** `Include Nav. = Off` on `space_mgh_epinav_ABCD` was refused in
  the every-sequence archive, while byte-identical ASCCONV -- same source
  protocol, same single edit -- loaded, round-tripped with *zero* fields
  changed, and printed in the NAV option-scan load test. Two explanations were
  tested and both fail: the sources do not differ (0 differing fields), and the
  sequence does not need an adjacent setter (the NAV option scan carries 13
  SPACE vNavs and no SPACE setter at all). What remains untested is the pair:
  the every-sequence archive *does* carry `ABCD_T2w_SPC_vNav_setter`, so a
  setter still expecting a navigator may contradict a vNav that has switched
  one off. Deriving option interdependencies needs an option scan whose
  baseline includes the setter.
- **The live set is the head changeset's element map, not the instances that
  changeset touched.** A `ChangeSet` names two `ElementToInstanceMap` rows: a
  `BaseElementMapId` holding the tree as of an earlier point and a
  `DeltaElementMapId` holding this save's changes, each a flat run of 32-byte
  records -- element id then instance id, both .NET mixed-endian GUIDs -- with
  the delta superseding the base element by element. `InstanceChangeSet`
  records what a changeset *touched*, so filtering it to the head describes
  the last save's delta and calls it the file.

  That is right on an archive written in one changeset and catastrophically
  wrong otherwise, and it read as a *small archive* rather than as a failure:
  `archive/P1/Investigators.exar1` is a 97 MB whole-scanner export written by
  twelve successive `CopyProgramsPipeline` saves, and reading at the head
  yielded **21 instances of 31164** -- 317 KB of JSON from a 97 MB file, with
  no error anywhere. The map gives 28109 base plus 3056 delta, which is every
  `Element` row: 499 programs, 61 directories, 8217 scans, 1953 pauses. Every
  other corpus archive gains exactly the same four nodes under the fix -- two
  `EdfDirectory` and their two `EdfString` labels, the scaffolding an earlier
  changeset created and the last one never touched -- which is precisely what
  made the folder tree look flat.

  One archive gains far more than four. `NAV_optionscan_P1_loadtest` goes
  from 104 instances to 203 and from one program to **two**, both named
  `NAV_optionscan_P1 (2)` with the same 31 scans, sitting under
  `Investigators/Frederick` and `Investigators (2)/Frederick`. So the console
  disambiguates a repeated *directory* name exactly as it does a program
  name, and the archive really was imported twice; the old reader saw one
  copy and reported it as the file. Whether the other multi-tree observation
  in this file -- the every-sequence return resolving to a 14-step protocol
  with its 33 saved scans in a prior changeset -- is the same phenomenon is
  not established, and that archive is not in the corpus to check.

  Surfacing the duplicate broke the driver in a way worth keeping in mind:
  `apply_protocol` paired against `archive.steps`, which flattens every
  program, so each scan name appeared twice against a printout that names it
  once, and the guard against pairing a repeated name to the wrong copy
  refused all 31 -- a driver that writes nothing, reported as a clean run.
  `build.target_steps` now picks one program: a lone one, or the one
  `program_name` reads out of the printout's header, and `exar --program`
  says which when that is ambiguous.
- **The corpus holds 19 sequence binaries, 16 of which write into
  `sWipMemBlock`** and so print a Special card; `patch.MAPPINGS` covers eight.
  Detect them by an *indexed* assignment (`sWipMemBlock.alFree[0] =`), never
  by the block's name: every protocol declares `sWipMemBlock`, so a substring
  test matches `gre` and `tse` as well and a test written that way asserts
  nothing. Two of the sixteen -- `resolve` and `tfl` -- are Siemens'. "Prints
  a Special card" and "is third party" are separate questions, which is the
  same distinction `analysis/sequences/catalog.json` draws with its
  `unrecognized` verdict.
- **`EdfProgramContent` has five parallel maps keyed by step id, not one.**
  `LinksFrom` (outgoing), `LinksTo` (incoming, as `$ref` back-pointers into the
  link objects `LinksFrom` defines), `Ranks` (`{Rank: 0..N, StepId}`, the
  running order), and `RelationsFrom`/`RelationsTo`, which carry the
  prescription links (below). A step present in only some of them leaves the
  console unable to build the program, which it reports by showing the folder
  tree with no protocols in it -- the same symptom as an archive exported from
  an empty folder node, and the first duplication attempt was rejected exactly
  that way. All five maps are keyed by every step and their keys are lexically
  sorted; the lists inside them are not, so do not sort on re-encode.
- **Prescription links live in `RelationsFrom`, and nowhere else.** Linking one
  scan's slices, centre or table position to another's is a console feature the
  printout does not record at all: in `examples/XA60/copyparametertest`, twelve
  scans linked to a thirteenth print byte-identical parameter sets, and their
  protocols differ from the source's only in the two churn fields. So the
  linkage is a property of the *program*, not of any protocol, and nothing in a
  scan's own XProtocol says it is linked -- which is why the archive is the only
  place to read one from. An `EdfProgramRelation` carries `SourceId` and
  `TargetId` as step `ObjectId`s, `Kind: "CopyReference"`, `Constraint: 1`, an
  empty `State`, and a `Data` string holding one `EdfCopyReferenceParameters`
  XML element. `RelationsTo` mirrors it with `$ref` back-pointers, exactly as
  `LinksTo` mirrors `LinksFrom`. The edges form a star from the source, so one
  `$values` list holds every scan slaved to that scan; the list is in creation
  order, which coincides with rank order only by accident -- `copyparametertest`
  agrees with it and `CHR-MDD` (ranks 11, 15, 22, 24, 26, 30, 19, 20) does not,
  so sorting on re-encode looks right on one file and is wrong on the next.
  `archive.Link` decodes one relation, `Archive.links_of` / `Program.links` read
  a program's, and `Program.copy_references` filters to the ones that are links.
- **The link's `Data` element is a group name plus four independent flags.**
  `Group` takes ten values -- `Slices`, `SaturationRegions`,
  `SlicesAndSaturationRegions`, `CenterOfSlicesAndSaturationRegions`,
  `AdjustmentVolume`, `SlicesAndAdjustmentVolume`, `MeasurementParameters`,
  `TablePosition`, `Navigators`, `Everything` -- and beside it sit
  `CopyPhaseEncodingDirection`, `CopySteps`, `IgnoreLastStep` and
  `IgnoreMeasurements`, all `"True"`/`"False"`. The flags are orthogonal to the
  group rather than further values of it: the two scans exercising them are
  `CenterOfSlicesAndSaturationRegions` with one flag flipped. `IgnoreLastStep`
  and `IgnoreMeasurements` are `False` on every relation in the corpus, so
  their spelling is known and their behaviour is not.
- **`AdjustmentVolume` and `MeasurementParameters` are separate menu items,
  and an export missing one is what makes them look like the same item.** The
  first `copyparametertest` had eleven links and no adjustment-volume scan,
  so `AdjustmentVolume` appeared absent from the vocabulary while the scan its
  author had labelled `adj` sat on `MeasurementParameters` -- which reads
  exactly like the console writing the adjustment-volume choice under a
  surprising name. It is not: the second export adds a twelfth scan and the two
  groups appear side by side. The lesson generalizes past this table, since it
  is the same shape as a release that "lacks" a parameter no example prints:
  a menu item no export exercises is a fact about the export.
  `test_the_copy_parameter_export_exercises_every_link_group` therefore asserts
  set *equality* against `COPY_REFERENCE_GROUPS` rather than containment, so a
  vocabulary that outruns its evidence fails rather than passing quietly.
- **A converted protocol is the corpus's only branching one, and it brings
  three step kinds and a third relation kind.** `examples/XA60/K23EB_20210802`
  is a VE11C protocol the scanner converted; `examples/VE11C/K23EB_20210802.pdf`
  is the original. It carries an `EdfWorkflowStep` (`Patient View`) and an
  `EdfSplitStep`/`EdfJoinStep` pair bracketing a *branch* in the running order,
  joined by a `SplitJoin` relation that comes symmetrically -- split to join and
  join back to split -- with no payload. So "not a `CopyReference`" does not
  mean "meaningless": there are three kinds, and only the empty one is
  unexplained.
- **A program's children are not all steps.** That archive holds two
  `EdfString` children beside its 45 steps, and it is the only one in the
  corpus that does. Anything comparing the link chain against `Children` must
  count only the step kinds on both sides; comparing against every child
  reported the file as structurally broken -- `validate` said so, and so did
  the step-order sweep, both for the same reason.
- **A second relation shape exists, is unexplained, and is the common case.**
  `31P CSI 20230503 NOE` carries 21 relations with `Kind: ""`, `Constraint: 0`
  and empty `Data`, duplicated ten deep between the same two pairs of steps
  beside five real `CopyReference`s. Sweeping the whole corpus with `archive`
  puts that in proportion: **1248 of 1440 relations across 18 of 51 programs**
  are this shape, so it is not a quirk of one export. The duplication holds
  everywhere -- `K23EB_20210802` has 98 of them over 19 distinct step pairs,
  the deepest repeated nine times -- and they are not the running order
  mirrored into the relations map, which was the obvious guess: only 2 of
  those 19 pairs are adjacent in the chain. Do not read `Constraint`/`Kind` as
  always populated, and **do not treat a relation count as a link count**: the
  first `archive` summary line did, and reported a 17-link protocol as having
  117.
- **A generated archive can be rejected whole, and the symptom is the folder
  tree with no protocols under it.** `corpus_gaps.exar1` (96 scans)
  and `corpus_all.exar1` (117) -- built locally to send to the scanner, and
  not shipped: the archives this library generates are evidence for a round
  trip rather than examples of what it parses, so they stay out of the repo
  and `outbound/` is gitignored -- both opened on the scanner, navigated to
  `Investigators/Frederick`, and showed nothing there -- and in scanner terms a
  *Program* is a protocol, so that is the program failing to build, not a
  program opening empty. Every offline check passed: the tree resolves to
  `.../Frederick/CORPUS_GAPS`, all five step-keyed maps carry all 96 steps,
  ranks are 0..95, `Element.Type`, `InstanceChangeSet.State`, the element map,
  link field-sets, `Children` refs and every content hash match a console
  export, and no `$ref` precedes its `$id`. Two real defects were found and
  fixed anyway (below), and **neither is established as the cause**: the
  40-scan assembly that loaded 33 back went through the same code and carried
  both.

  **Size is not the answer, and a single protocol can stop a whole program
  from importing.** The same 96 sequences were then sent as four chunks of
  25, and 2 and 4 imported while 1 and 3 were refused -- same size, same
  build path, same seed, so what differs is which protocols are in them.
  That is a stronger failure than the greying-out rule describes: a scan the
  console dislikes normally arrives and is greyed out, and six scans whose
  binaries were missing were simply dropped from the 40-scan assembly while
  the program still built. Here nothing arrives at all. Which scan does it is
  not decidable offline -- the chunks were split alphabetically and the
  failures follow no category -- so the retry is nine groups of six, where one
  bad scan costs five others instead of twenty-four. The three
  `hcp_mbep2d_*` are grouped together deliberately, being already known to be
  refused whatever we write.
- **A scanner has imported and re-exported 49 generated scans with every
  protocol byte-identical**, running order preserved and no scan missing --
  including the 26 it greyed out. So "inconsistent" is a verdict the console
  records against a protocol it has stored faithfully, not an edit to it, and
  a re-export is not an edit (which is what the churn list already predicted).
  It is the cleanest evidence yet that the write path is sound: what fails is
  the console's judgement of these protocols, not our construction of them.
- **Moving a protocol into a new program can make it inconsistent, and for
  the corpus's rarest sequences that is the common case rather than the
  exception.** 26 of the 49 that imported were greyed out, each a byte-exact
  copy of a protocol some console authored -- so consistency really is a
  property of the whole parameter set in its context, as the greying-out rule
  says, and a protocol lifted out of the export it was written in has lost
  that context. The 23 that survived are the ones with printouts now.
- **Every sequence in the corpus now has a scanner verdict, and the split is
  68 / 46 / 3.** Six rounds of import-and-export classified all 117: **68
  consistent** (53 of them gap sequences that had no printout at all before,
  now covered by one 53-scan export), **46 imported and greyed out**, and
  **3 that refuse to import** -- `blade`, `ciss`, `medic`. The three counts
  are exhaustive and disjoint, which is the check that the classification is
  complete rather than merely large.

  The final round is what makes the classification trustworthy. The verdicts
  were derived over four rounds of differently-shaped archives; the fifth
  rebuilt them into one 53-scan `CORPUS_CONSISTENT` and **all 53 printed**,
  with `CORPUS_INCONSISTENT` returning all 41 protocols byte-identical and
  only its anchor printable. So the split predicts behaviour in a build the
  predictions were not derived from, rather than merely describing the rounds
  that produced it.

  53 scans in one program is also the largest this library has had a scanner
  accept, against the 74 of the biggest console-authored program in the
  corpus.
- **`sProtConsistencyInfo.tBaselineString` is `"ConversionNeeded"` on a
  protocol the console will grey out, and it never appears on one that
  loads.** Across the 96 scans with a scanner verdict: **43 of 43** carrying
  it were greyed out, and **0 of 53** consistent scans carry it. So it is a
  *sufficient* predictor, checkable offline, and the first thing found that
  anticipates the greying-out rule instead of merely restating that only a
  scanner can say.

  It is not *necessary*: three greyed-out scans do not carry it --
  `ep2d_asl`, `svs_edit`, `BEAT_FQ_nav` -- so absence means "not predicted to
  fail", never "will load". Keep the asymmetry, because inverting it is the
  expensive error.

  **Whether an export carries flagged scans at all is an export option.**
  Per the protocols' owner, the console includes a scan needing conversion
  only when "Show inconsistent" is checked at export time; unchecked, those
  scans are left out of the `.exar1` with nothing in the file saying so. The
  flag itself is per scan -- it lives in each scan's own protocol -- so an
  archive holding none is not evidence the protocol on the scanner has none,
  and a scan count lower than the printout's can be this rather than a
  reader fault.

  **And a console protocol mixes flagged and current scans as a matter of
  course.** Within `examples/`, the only programs mixing the two are ones
  this library assembled, which suggested a console export is all one way.
  It is not: `archive/P1/Investigators20260918.exar1`, a whole-scanner export
  taken *with* "Show inconsistent", holds 1380 flagged scans of 8443 across
  245 of its 514 programs, and **240 of those 245 mix** flagged and current
  scans. The shipped console exports simply were not taken with the option.
  So judge the flag per scan, never per protocol.

  The field beside it says where the protocol came from:
  `sProtConsistencyInfo.tMeasuredBaselineString` on `ZPL_RG_EPSI_FID_v1h` is
  `"N4_VE11C_LATEST_20160120"` -- the Numaris 4 baseline spelling, which is
  only recognisable at all because a Siemens-published VE11S archive was read
  a day earlier. `ulVersion` is useless here: all six greyed-out catalogued
  protocols read `66010002`, the XA60 value, because the archive was written
  by an XA60 console. The protocol's *origin* release is in
  `sProtConsistencyInfo`, not in the protocol version.

  This also separates the two failure modes. `blade`, `ciss` and `medic` --
  the three that stop a program building outright -- carry no
  `tBaselineString` at all, so whatever refuses them is not conversion.
- **A repeated scan name is ordinary, not a hazard to route around.** An
  option scan runs thirty copies of one sequence, `Keto MRS` prints
  `fastestmap` five times, and `MEMPRAGE_optionscan` repeats its name six
  times over seven scans. Earlier notes here said to *drop* names that are
  not unique before joining a printout to an archive; that was a workaround
  and it silently discarded real scans. **Pair them instead**: group by name
  and zip the groups in running order, which both sides preserve.
  `build.pair_scans` is that rule in one place, and `apply_protocol` already
  worked this way -- the tests were the half still dropping duplicates, which
  is how a printed `Coronal` came to be compared against a *different*
  scan's stored normal.

  A group whose two sides differ in length is still skipped rather than
  guessed at. That is the scanner-return case -- the printouts were taken
  after the inconsistent scans were deleted, so the PDF is a subset -- and
  choosing which stored copy a printed one refers to would write one scan's
  values into another. Positional pairing across the whole list is *not* the
  fallback: `geomopts` prints 27 scans against 26 steps.
- **The `Sequence` card belongs to the binary, so a label printed only there
  is sequence-private.** `Keto MRS`'s spectroscopy scans print
  `Measurements` on `Sequence - Common` and `Sequence - Special` reading 9,
  counting transients, while `lRepetitions` is absent -- one measurement.
  That is a different parameter from the `Measurements` a Contrast, Inline or
  BOLD card prints, which is the one `lRepetitions` stores, and the driver
  was writing the first into the second. `build.sequence_card_only` refuses
  a general mapping for such a label; only a mapping scoped to `sequences`
  may claim one. Exactly one label is affected across the corpus, on 76
  scans, so this excludes a genuine collision rather than a class.

  Note the shape: `Sequence - Special` is a *page* of the `Sequence` card, so
  the Special-card rule and this one are the same rule. It is the flattening
  trap the `Position` note describes, met a third time.
- **An empty `Preview` means the protocol is awaiting conversion.** 24 of 24
  empty ones across 973 corpus protocols carry `ConversionNeeded`, and none
  of the 928 current protocols is empty. So the test asserts emptiness
  *implies* staleness rather than tolerating it, which is stricter than
  demanding a preview outright.
- **Three printout readings the wider corpus corrected.** A sequence with
  more than one repetition time prints `TR 1` and no bare `TR`, exactly as a
  multi-echo scan prints `TE 1`..`TE 4`. An unlocalized FID prints neither a
  voxel size nor a VoI -- `eja_fid` and `fid` are the only two such scans in
  1426, and `eja_csi_fid`, the same kernel with phase encoding, prints a
  voxel like anything else. And an acquisition time can run to hours:
  `1:42:33 h`, which the clock pattern had anticipated as `1:02:03` while
  allowing only `min` after it.
- **`sWipMemBlock.alFree[15]` is an ABCD-generation field.** Every navigator
  whose binary ends `_ABCD` carries it -- 226 scans, no exception -- and the
  older ones never do: `tfl_mgh_multiecho_epinav`, `tfl_multiecho_epinav_711`
  and `tse_vfl_mgh_epinav` write a `.prot` name with no flag at all. Both
  setters are outside it whatever they are called, `ep_moco_nav_set` beside
  `ep_moco_nav_set_ABCD`. The rule was previously written as "must be the
  setter", which was true of a narrower corpus.
- **The printed orientation of a single-voxel spectroscopy scan describes its
  VoI, not a slice.** Of the 21 in the corpus, 10 print `Coronal` against a
  stored transversal normal and 11 print `Transversal`, which matches only
  because `(0, 0, 1)` is what an unused slice normal already holds -- so not
  one is evidence for the normal formula, and keeping the agreeing half would
  count a coincidence as a confirmation. Same object confusion as the printed
  `Position`.

  The tolerance on that formula now follows the *printed* precision rather
  than being a fixed number: angles print to a tenth of a degree, so a
  prediction may sit `radians(0.05)` per tilt away. `tgse_asl` at
  `T > C7.0 > S0.8` is 5.9e-4 out for that reason and was the only one of 421
  comparisons above the old 2e-4 bound. Widening cannot hide a wrong
  composition order -- on `extravals` X08 the two orders differ by 7.1e-3 --
  but it does cost `tgse_asl` as evidence, since its own two orders differ by
  1.0e-4, below the allowance. X08 remains the only scan that can settle it.
- **Choose an exemplar by baseline, not by which export is shipped.** When one
  sequence has several copies in the corpus, the copy to keep is the one
  needing no conversion -- `sProtConsistencyInfo.tBaselineString` absent
  rather than `"ConversionNeeded"` -- and among stale copies the later
  measured baseline (`N4_VE11C_LATEST_20160120` over
  `N4_VE11B_LATEST_20150530`). The rule was supplied by the protocols' owner
  as later-release-wins; the mechanism above is what implements it, since
  `tBaselineString` never holds a release string, only that flag.

  Applied to the whole corpus it moves exactly one exemplar of 117:
  `ZPL_RG_EPSI_FID_v1h` has 9 copies, 4 of them current, and all 4 are in the
  unshipped whole-scanner export -- so the old picker's
  prefer-a-shipped-donor rule chose a stale one and that scan was greyed out.
  Everything else is already the best available.

  **Choose it per sequence, not per binary name**, because a binary can be
  renamed between releases. This file said 42 sequences have no current copy
  anywhere, `svs_slaser_dkd` among them at 422 of 422 needing conversion, and
  concluded that none of this centre's protocols for it was ever re-saved.
  That was wrong, and wrong in the way a binary-keyed sweep always will be:
  the sequence *was* re-saved, under `dkd_svs_sLASER`, which is what an XA60
  console writes. Grouping the corpus by sequence identity rather than by
  spelling gives **41**, and `dkd-semilaser` is the one signature whose
  binaries split that way -- 14 current under the new name, 0 under the old.

  So an exemplar search must ask the catalog which binaries are one sequence
  before concluding that none is current. For the remaining 41 there is
  genuinely no current copy and the fix is a fresh save on the scanner, but
  "no current copy of this *binary*" is never that finding on its own.
- **Searching for other renamed binaries: one detector works and two do not.**
  The question is whether `svs_slaser_dkd` -> `dkd_svs_sLASER` is the only
  rename in the corpus, and the discipline that answers it is calibration --
  a known rename exists, so a detector that cannot recover *it* cannot be
  trusted about anything else.

  Two fail that test outright. **Protocol similarity**: ASCCONV key sets are
  ~90% shared boilerplate, so `svs_slaser_dkd`'s nearest neighbour is
  `fastestmap` at 0.922 and the true partner does not place; weighting keys
  by rarity lifts the partner only to second of 66, at 0.186 against
  `fastestmap`'s 0.646. That is not a tuning failure, it is the finding --
  two builds of one sequence across a release boundary share little rare
  vocabulary, because conversion changes the parameter set. **String
  similarity** fails too: the closest installed name to `svs_slaser_dkd` is
  `eja_svs_slaser_diff` at 0.73, because reordering defeats a character
  ratio. Any candidate list from either is noise, and both produced
  confident-looking lists of known-distinct sequences -- `hcp_` against
  `cmrr_`, TSE against TFL, `_tb` variants.

  What works is **token-set equality**, case-folded and split on `_`, which is
  exactly the shape of the known rename. Over 117 binaries it finds three
  collisions and no others: the `dkd` pair, `ep2d_bold_MGH`/`ep2d_bold_mgh`
  and `ep2d_diff_MGH`/`ep2d_diff_mgh`.
- **Binary names vary in case, and the two case pairs are not the same
  phenomenon.** The roster carries the lower-case spelling of each and
  neither upper-case one, so only one of each is installed.

  `ep2d_bold_MGH` is **all current** across 12 scans beside `ep2d_bold_mgh`'s
  29, the two appear in the *same archives*, and their `sWipMemBlock` index
  sets are near-identical (one a subset of the other). An obsolete
  pre-rename name would not be current, so this is one sequence written two
  ways -- the scanner's filesystem is case-insensitive and the protocol
  records whatever case was stored.

  `ep2d_diff_MGH` looks like the `dkd` case -- 31 all stale against
  `ep2d_diff_mgh`'s 17 all current -- and its `sWipMemBlock` index set is
  **disjoint** from the lower-case one's, sharing not one index. Asked, the
  protocols' owner said he does not know, thinks it likely the same sequence,
  and that some of the differences are hard to explain. So it stays open, and
  what follows is what the corpus can and cannot contribute to it.

  **The difference is at the binary, not in how the scans were configured.**
  That was the obvious benign explanation -- a sparse block omits an
  assignment holding zero, so two protocols of one sequence can write
  different indices -- and it is ruled out by the *uniformity*: all 31
  upper-case scans write exactly one index set and all 17 lower-case ones
  exactly one, with no variation inside either group, even though the
  upper-case scans carry five different protocol names. Where settings really
  do vary the corpus shows it: `cmrr_mbep2d_bold` writes four distinct index
  sets over 185 scans and `cmrr_mbep2d_diff` three over 81. Two fixed disjoint
  sets are a property of the binaries.

  That still does not separate "one sequence, two builds" from "two
  sequences", because a build may renumber the card -- which is exactly what
  `Mapping.builds` exists to refuse. It does settle that the lower-case
  mapping must never decode the upper-case protocol.

  **For the BOLD pair that is now answered by a controlled edit, and the
  answer is that they share a card.** `ep2d_bold_MGH` is current, so unlike
  the diffusion pair its card can be printed: round 7's `PROBE_MGHCASE`
  wrote `adFree[4]` 1.0 -> 2.0 into an `ep2d_bold_MGH` donor and the card
  printed `VERSE Factor: 1.00 -> 2.00` -- the same label the lower-case
  family already maps at the same index, clean and attributable. That is
  labels agreeing rather than indices agreeing, which is the only evidence
  that counts here, and it is one label: the other ten probes were 8
  refusals and a blind element, so nothing else on that card was compared.

  **The widening had to be written out, and that is deliberate.**
  `applies_to` compares the binary *exactly* -- `VERSE Factor` returned
  `False` on the upper-case donor and decoded nothing -- so case folding is
  in the catalog's `names_binary` and **not** in the mapping table. Do not
  add it there. The diffusion pair holds *disjoint* `sWipMemBlock` index
  sets, so a fold would hand `ep2d_diff_MGH` a table derived from a card it
  demonstrably does not share, which is the one thing the paragraph above
  says must never happen. Case folding is safe for deciding *which sequence
  this is* and unsafe for deciding *what its card means*: the first is a
  filesystem's spelling, the second is a property of the build. So
  `ep2d_bold_MGH` is a fourth name on one mapping, on its own evidence, and
  the other lower-case mappings stay where they are -- `Imaging Dummy TRs`
  at `alFree[20]` was not probed on the upper-case spelling and was not
  widened.

  **And the evidence that would settle it cannot be obtained.** Comparing the
  printed Special *labels* would say whether these are one card renumbered or
  two different parameter sets, since labels carry meaning where indices do
  not. But a `ConversionNeeded` protocol cannot be opened or printed at all --
  that is what greying out means -- so no printout of `ep2d_diff_MGH` exists
  or can be made, on any scanner that would still need one. The upper-case
  protocols are plainly legacy: one is named `dti-mgh-72-8-Trio ac_pc`, and
  Trio is two scanner generations back. Every lower-case protocol, meanwhile,
  carries the never-set ASCCONV name `Initialized by sequence`, so the corpus
  holds no *authored* example of the current spelling either.
- **A binary now matches whatever case it is written in.** The scanner's
  filesystem is case-insensitive and the `ep2d_bold` pair proves the
  variation is real, so comparing exactly reported the unlisted spelling as
  an *unrecognized sequence* -- which reads like "nobody has named this"
  rather than like a failed comparison, and is the worse of the two
  failures. `names_binary` folds case for the binary route and the kernel
  gate, and `Catalog.stock_family` does the same for the Siemens kernel list.

  All seven comparison sites had to move together. Folding the signatures
  while comparing the kernel list exactly would make one spelling
  third-party and the other stock, which is why the fold lives in two
  helpers rather than at each site. An empty binary still matches nothing,
  which `base_binaries` depends on: a scan whose header carried no sequence
  field must *fail* a kernel gate rather than pass it vacuously.

  No corpus verdict moved -- zero binaries were named by a signature only
  under another case, and every exact accounting pin still holds. Folding
  can, though, create an ambiguity that exact comparison hid, so `check`
  now refuses two signatures claiming one binary once case is folded.
  `base_binaries` is deliberately outside that rule: sibling signatures
  share a kernel gate on purpose, `slasr` gating three semi-LASER variants
  that their cards separate, and `epse` gating both the SE and diffusion
  multiband entries.

  The owner vocabularies are left exact. `%SiemensSeq%`/`%CustomerSeq%` and
  VB17A's `SIEMENS:`/`USER:` are strings the export writes rather than names
  on a filesystem, and the corpus spells each one way.
- **The owner's account of the greyed-out catalogued sequences, and what the
  archive adds to it.** `ep2d_DE_pcasl_iPAT`, `ep2d_bold_MGH_tb` and
  `mjd_mclean_flipback` are VE11C/VB17-era sequences with no XA60 build at
  this centre, which is why they cannot load -- supplied by the protocols'
  owner, not inferred. `svs_slaser_dkd` and `ZPL_RG_EPSI_FID_v1h` he reports
  as installed and working, and could not explain; `ep2d_se_VASO` he did not
  address.

  `ConversionNeeded` covers all six, which resolves the puzzle without
  contradicting him: the *protocol* is stale even where the *sequence* is
  current. `svs_slaser_dkd` runs 422 corpus scans and its sequence is
  installed -- what fails is this protocol, saved under an older baseline and
  never converted. Do not read a greyed-out scan as evidence its sequence is
  missing.

  For this one the sequence is not merely installed, it is *re-saved and in
  the corpus* under `dkd_svs_sLASER`. The binary was renamed between
  releases, so the two spellings are one sequence and the current protocols
  are filed under the name the old sweep was not looking for.
- **A catalogued sequence can be greyed out too, and six of twenty-one were.**
  `ZPL_RG_EPSI_FID_v1h`, `ep2d_DE_pcasl_iPAT`, `ep2d_bold_MGH_tb`,
  `ep2d_se_VASO`, `mjd_mclean_flipback` and `svs_slaser_dkd` all carry catalog
  signatures *because shipped examples exercise them* -- `svs_slaser_dkd`
  runs 421 corpus scans -- and all six went inconsistent on being moved into a
  new program. Having a signature, a printout and hundreds of corpus scans
  says nothing about whether a protocol lifted out of its export will load
  somewhere else, which is the context rule again and the sharpest instance of
  it: these are the sequences we know best.
- **The console's repairs are reproducible.** Importing `CORPUS_CONSISTENT`
  changed exactly four protocols -- `BEAT`, `fl3d_vibe`, `se_mc`, `space` --
  and they are the same four, with the same field sets, that it changed when
  the same protocols arrived in differently-shaped archives a round earlier:
  the parametric-mapping functor stripped from `fl3d_vibe` and `se_mc`,
  `sCommonIterRecon.*`/`sPat.*`/the derived times recomputed on `BEAT` and
  `space`. Two independent imports agreeing field for field makes these
  repairs a property of the protocol meeting this console, not an artefact of
  one import. 49 of 53 came back untouched.
- **Every archive a console wrote carries exactly one orphaned content row,
  and it is an `EdfStructureContent`.** That is the placeholder branch's;
  `NAV_optionscan_P1_loadtest` has two, and nothing else in 21 archives has
  any. A generated one carried **95**, all `EdfProgramContent`: content is
  addressed by hash, so rewriting the program document re-addresses it and
  strands the old row, and appending is a loop -- 96 scans left 96 program
  documents beside one program instance. Every check that walked live nodes
  passed, because the stranded rows are by definition unreachable.
  `Archive.prune` collects them at `write`, and only what this library
  created *or displaced*: origin alone is not enough, since seeding from a
  one-scan export and appending to it strands that export's own program
  document, which arrived with the file. A plain read-and-write still drops
  nothing, on all 20 corpus archives.
- **Appending a step broke the lexical key order this file already
  recorded.** The five maps are keyed in sorted order with `$id` first in
  every archive the scanner has accepted, ours included; appending puts the
  new key last. Newtonsoft reads these into dictionaries and so probably does
  not care, which is the argument for matching rather than debating -- it
  costs nothing and removes a difference from every known-good file.
  `generate.sort_step_maps` restores it and `validate` now refuses both this
  and the stranded content, so neither can ship again.
- **The blocker is one scan, it is not the exotic ones, and nothing offline
  finds it.** The 48 stranded sequences went back as nine groups of six and
  six imported; 3, 4 and 8 were refused. Group 4 is six small ordinary
  protocols -- `ciss`, three `csi_*`, two `can_neuromelanin` -- at 16 coils
  and one slice, while group 1's three `hcp_mbep2d_*` at 130-172 KB imported
  without complaint, so it is not size, coil count, slice count or how
  unusual the sequence is. `csi_st` imported while `csi_fid`, `csi_se` and
  `csi_slaser` did not; `se_mc` imported while `se` did not. Sweeping every
  ASCCONV key and XProtocol tag over the 38 accepted scans and the 18
  refused ones finds **no** key present in even two of the three refused
  groups and absent from every accepted scan. So there is no offline
  discriminator to write a check against, and the only instrument left is
  bisection on a scanner.
- **Three protocols stop a program importing, and nothing in them says why.**
  Bisection ran to singles: `blade`, `ciss` and `medic` are refused **alone**,
  in a two-scan archive holding nothing but the control -- so the cause is
  inside those protocols and is not an interaction between scans, which a
  single-scan program is the smallest possible test of. `ZPL_RG_EPSI_FID_v2f`,
  `csi_fid` and `jn_svs_special_ve11c` imported alone and clear their pairs.

  What the search excludes is more useful than what it found. Against the 93
  scans now observed to import -- a 1067-key vocabulary -- there is **no**
  ASCCONV key or XProtocol tag the three blockers share and the accepted
  scans lack (`ciss` and `medic` have none at all; `blade` has only
  `sBladePara.*`, which is what the corpus's one BLADE sequence would carry
  regardless). Sweeping *values* rather than keys finds seven keys where all
  three hold something unseen, and all seven are per-scan unique by nature --
  `alTR`, `dRefSNR`, `lScanTimeSec`, `tProtocolName`. It is not size, coils,
  slices, sequence family or stock-versus-third-party: `csi_se`/`csi_slaser`
  import while `ciss` does not, `resolve`/`se`/`petra` import while `medic`
  does not, and all three blockers are `%SiemensSeq%`. Nor is it provenance:
  `petra` and `se` appear only in the same unshipped whole-scanner export and
  import fine.

  All three are licensed Siemens product options (BLADE/PROPELLER, CISS,
  MEDIC), which is the leading explanation -- a sequence the scanner does not
  have cannot be reconciled and the program does not build -- and it is not
  established: `petra` is an option too and imported. What settles it is a
  question for the console rather than the archive, and the protocol is the
  wrong place to keep looking.
- **The earlier bisection, for the record: one scan per group of six.** The eighteen went back as nine pairs; six imported and exactly one
  pair from each of the three refused groups came back refused --
  `{ZPL_RG_EPSI_FID_v2f, blade}`, `{ciss, csi_fid}`,
  `{jn_svs_special_ve11c, medic}`. One offender per group of six, so the
  count is small and the cause is still unnamed. All eighteen returned
  protocols were byte-identical this round, with no repairs at all.

  Repeating the key sweep against every scan now *known* to import -- a
  1067-key vocabulary over three rounds -- leaves `blade` as the only
  candidate carrying anything unseen, `sBladePara.*`. That is weak evidence
  rather than an answer: it is the corpus's only BLADE sequence, so a unique
  parameter family is what it would have whether or not it is the offender,
  and the other two pairs show nothing at all. Note also what the pairs rule
  out on their own: `csi_se` and `csi_slaser` import while one of `ciss` and
  `csi_fid` does not, and `resolve`, `se` and `petra` import while one of
  `medic` and `jn_svs_special_ve11c` does not -- so it is not stock-versus-
  third-party, and it is not the sequence family.
- **The console repairs an imported protocol in the XProtocol as well as in
  ASCCONV, and it can remove a reconstruction step.** `fl3d_vibe` and
  `se_mc` came back with their parametric-mapping functor gone --
  `<Connection."c1">` losing its `T1mapFunctor`/`T2mapFunctor`, `EXECUTE`
  emptied and `sParametricMapping.*` changed -- and `BEAT` and `space` came
  back with `sCommonIterRecon.*`, `sPat.*` and the derived scan times
  recomputed. Every repair recorded before this was an ASCCONV assignment, so
  a diff that reads only the ASCCONV block will report these four protocols
  as returning unchanged. 45 of 49 did return byte-identical, which is what
  makes the four legible rather than lost in churn.
- **`tSequenceFileName` can carry a subdirectory under the owner prefix.**
  `%CustomerSeq%\Andre\tfl_mgh_multiecho`, `%CustomerSeq%\MGH_Moco\
  ep_moco_nav_set`, and one scan spelling it `%CustomerSeq%\\MGH\
  ep2d_bold_mgh` with a doubled separator. Four binaries appear under both a
  bare and a subdirectory spelling, so the field is not a flat
  `prefix\binary` pair and counting distinct *values* overcounts the
  sequences by four. Nothing is broken by it -- `sequence_owner` splits on the
  first separator and `header_of` takes the binary with `rsplit`, which are
  the right readings by luck rather than by design, and worth keeping
  deliberately: a `split("\\")[1]` would hand the catalog `Andre`.
- **Links are dropped by `duplicate_step`, correctly but silently.** It writes
  empty `RelationsFrom`/`RelationsTo` entries for the new step, which is right
  for a fresh scan and wrong for a copy of a linked one -- an imported scan
  arrives unslaved with nothing announcing it.
- **A protocol and a label each carry `ParentElementId` pointing at their own
  step**, and only the step points at the program. The console resolves a
  step's protocol through that reverse link rather than through the step's
  `Children` blob, so a copy that keeps the source's pointer is served the
  source's protocol. That is invisible while the copy is identical and silently
  discards every edit once it is not: the second attempt loaded all 22 scans
  and returned the edited copy with its source's TR. Any generated scan needs
  one deliberately edited parameter or the test cannot fail.
- **`Instance.Tags` on a protocol carries `#ContentHash|<sha1 of the Data
  string>`**, which is neither the `ContentHash` column nor the stored blob's
  hash. It matches all 18 protocols in the reference archive.
  `replace_content` recomputes it. A stale one is tolerated on load -- two
  scans in the NAV option scan shared one and both kept their values -- but it
  is derivable and describes the content.
- **Import and re-export is not the same as editing.** `tCheckUUID`, the GUID
  leading `sWipMemBlock.tFree` and the date hidden in `sSpecPara.lFinalMatrixSize*`
  are regenerated when a protocol is *edited on the console*, and left alone
  when one is merely loaded and exported again. The churn list above was
  derived from an edited pair, so it describes the wider case; do not expect
  those fields to move on a round trip through the scanner.
- **`store.py` copies the schema out of `sqlite_master`** rather than declaring
  it, so a baseline that adds a column still round-trips without a code change.
  Storage classes are preserved deliberately: sqlite is dynamically typed, and a
  GUID written back as a blob would still store, still look right, and no longer
  equal the same GUID held as text elsewhere in the file. Both appear in one
  `Instance` row -- the id columns are text, `Children` is a blob.
- **Read at the real branch, not the placeholder.** Every archive carries a
  second `Branch` row whose `Baseline` is `-` and whose head resolves to no live
  instances; reading there yields an empty tree that looks like a corrupt file.
  The real row's baseline is the compatibility gate the scanner checks:
  `MAJORVERSION:VA60A, PROTOCOL:66010002, ADDIN:NXMAINLINE, EDF:1, SEQUENCE:1`.
- **Two scanners differ only in the churn fields, plus the coils.** P1 and P2
  are the same protocol imported onto two XA60 systems. Five of eighteen
  protocols are byte-identical; the other thirteen differ *only* in
  `tCheckUUID`, `sWipMemBlock.tFree` and the date-and-time hiding in
  `sSpecPara.lFinalMatrixSize*` -- every one already on the churn list above,
  which was derived from re-saving one archive and is here confirmed on a
  completely independent axis. No acquisition parameter differs. The single
  real difference is hardware: `aRxCoilSelectData[1].aFFT_SCALE` has 58
  entries on P1 and 20 on P2, on the one scan using a second coil array. A
  generator moving a protocol between scanners must not copy that across.
- **A step in the running order need not run anything.** `EdfPauseStep` is an
  instruction an operator put between scans -- "Count down with RA to start of
  scan", "Pause for saliva collection", "Do NOT add Raw Filter to 3D MPR" --
  carrying an `EdfMeasurementStepContent` with injector fields and no protocol
  child. Ten of `CHR-MDD`'s thirty-three steps are pauses, and the reader
  raised on all three archives that arrived with them. They are named, they are
  in the chain, and the PDF does not print them as scans, so anything walking
  *scans* skips them: `Step.is_pause` reads the instance kind, `runs_a_protocol`
  reads the content, and a test asserts the two always agree because either
  alone could be wrong.
- **A printout carries fewer digits than the protocol.** One scan prints
  `TE 1 = 54 ms` for a stored `54.16`, so writing the printed value back drops
  0.16 ms. `build.agrees_at_printed_precision` treats a printed value as
  matching when the stored one rounds to it at the precision actually printed;
  without it, driving an archive from its own PDF degrades it.
- **Strip a printed unit only after whitespace.** Matching it anywhere turns
  `RMS` into `R`, because `MS` is a unit and the comparison is
  case-insensitive -- which then fails to resolve as an `Averaging` choice.

  **The leading `\s+` is also what makes the vocabulary safe to extend, and
  it needed extending.** `us` and `#` were missing until the spectroscopy and
  EPSI cards arrived, whose parameters are overwhelmingly pulse durations and
  echo counts. Every reading of such a label was being compared *with* its
  unit against a decoded bare number, so `'2560'` met `'2560 us'` and a great
  many confirmed mappings read as contradicting their own printouts --
  measured against the table as it now stands, **30 mapped labels print a
  bare `us` and 19 a bare `#`**, 1214 and 115 readings across the examples. That is the failure mode to expect from a missing unit -- not a
  parse error but a pile of mappings appearing to be wrong, which is easy to
  mistake for a bad derivation and hard to mistake for a vocabulary gap. A
  card carrying parameters unlike anything already mapped is the moment to
  check `UNIT_SUFFIX` before trusting a disagreement.

  Round 6 added two more spellings, and found both that way rather than by
  a test going red. `lines` (`NoiseSensitivityMap` prints `384 lines`) and
  an optional **trailing period** -- CMRR's pCASL writes `1500000 us.`
  under a label itself spelled `Labeling Duration.`, so the period is that
  author's punctuation and not a decimal point. Eight readings and two
  across the examples. The trailing `\.?` is safe for the same reason the
  leading `\s+` is -- it can only match after a unit that itself followed
  whitespace -- and `RMS` and `Linear` still survive the pattern.
- **A readable archive can hold no protocols at all.** Exporting an empty
  folder node rather than the protocol tree yields a valid SQLite file with
  the directory scaffolding, a `Root` label and nothing else -- five
  `Instance` rows against a real export's sixty-seven. It is an export
  mistake, not a corrupt file, so `read` must not raise; but a corpus sweep
  asserting things about scans has nothing to say about one and would report
  the mistake as a reader failure. `conftest.EXAR_PROTOCOL_FILES` partitions
  the corpus, and the sweeps that need scans take `protocol_archive_path`
  while the structural ones (envelope, hashing, GUID layout) still take
  `archive_path` and are exercised by it.
- **Driving an archive from its own PDF must write nothing, and sweeping
  every pair rather than one is what makes that check bite.** It exercises
  units, scales, the derived basis, sparse arrays and change detection at
  once, so a mapping that writes when asked to reproduce what is already
  there is wrong about something. Run across the whole corpus it found
  `Table Position` writing a sign flip on the nineteen scans holding -32.
  Five pairs are named exceptions where the printout and the
  storage legitimately disagree: four scanner returns, where an off-grid
  value is stored faithfully and displayed snapped, and the 31P export, whose
  spectroscopy scan prints 400 under `FOV Phase` where the stored ratio is
  100% of a 400 mm read FOV. A second test requires each of those to *still*
  write something, so an exception that stops being one is removed rather
  than left hiding the next offender.
- **A printed coordinate is a magnitude plus a direction letter, and the
  letter carries the sign.** Siemens prints `F32` for a protocol holding
  `-32`: L, P, F and I are the negative halves of the three axes and R, A, S
  and H the positive ones. **Only the H/F half of that sentence is evidence**,
  and the other half is now contradicted where it has been measured: a probe
  wrote the slice `Position` directly and got `L` for a positive `dSag` and
  `P` for a positive `dCor`, the opposite spelling. Either the convention
  differs per label or the L/P generalization was simply wrong; what holds
  here is `H`/`F`, which is all `negative_letters` claims. On a two-column
  card the letter lands in a field
  of its own, which the parser names `Table Position #2`, so a mapping
  reading only the number is reading a magnitude. That is what flipped the
  sign, and `Mapping.sign_from` is the fix -- `H` against a non-negative
  stored value and `F` against a negative one on all 300 corpus comparisons,
  none against. A letter that is neither is refused rather than read as
  positive by default, since the alternative is a silent sign flip on a
  release that spells one differently. The same shape is why the printed
  `Position` is still unmapped -- there the letters are recoverable too, but
  several spectroscopy scans print the VoI position under that label rather
  than the slice centre, which no letter can disambiguate.
- **`expand` must ask which array *elements* exist, not which carry the
  field.** A sparse member such as `sGroupArray.asGroup[0].dDistFact` is left
  out while the group it belongs to is right there, so searching for the
  field found nothing and `Distance Factor` was refused with a reason that
  was not true. `lRepetitions` is sparse the same way -- absent on 585 corpus
  scans, which is one measurement -- and `Measurements` was unwritable on
  every one of them. Both were found by the driver reporting refusals, which
  is the manifest earning its keep.
- **A driver-built archive has been checked against an answer key.** Driving
  `Potpourri_P1` with the `Potpourri_P1_changed` printout, against the
  console's own edit of the same protocol: **201** of the fields the console
  moved are reproduced exactly, 29 are left at the template as unmapped, and
  153 differ. Coverage is about 30% of printed parameters, up from a tenth.
  Three classes account for every difference: 67 `dPhaseFOV` off by at most
  0.083 mm from the console's quantised ratio, one `alFree[0]` differing in
  bit 29 which no mapping claims, and 85 slice positions carrying the
  template's group centre because the printed `Position` is unmapped. That
  last class is what recomputing the array *exposes* -- before `recentre`
  those 128 assignments sat in the inherited column instead, where being
  wrong was invisible, and the tally was 158 exact against 157 inherited. So
  the honest reading of 158 to 201 is that 43 positions became right and 85
  moved from silently wrong to visibly wrong; the array is now internally
  consistent either way, which is the property that decides whether a scan
  loads.
- **`spt exar <archive> <pdf>` is the driver**, and its
  manifest is as much the point as its output. Roughly a tenth of what a
  protocol prints has a verified mapping, so a built archive is mostly the
  template it started from; the report states that fraction, counts inherited
  values and names the unmapped parameters by frequency, which is what says
  where the next mapping is worth deriving. Driving an archive from its *own*
  PDF must write nothing -- that one check exercises units, scales, the derived
  basis, sparse arrays and change detection at once, and it caught two spurious
  writes where a printed `0.00` met an assignment a sparse array omits.
- **A scanner has loaded a driver-built archive and kept every value it was
  given.** `examples/XA60/driver_loadtest.exar1` is the answer-key build above
  after a round trip: 18 scans in and 18 out, running order preserved, the
  program still named `DRIVER_TEST` and nothing greyed out. All **226**
  ASCCONV fields the driver wrote came back byte-identical, and all 226
  genuinely differed from the template, so none of that agreement is the
  template agreeing with itself. Fourteen of the eighteen XProtocol texts are
  byte-identical and the other four differ only in churn; thirteen whole
  protocol documents are identical, the fourteenth differing only in the
  embedded ASCCONV block noted below. That is what the answer-key comparison
  could not establish: a hybrid of two consistent parameter sets -- 226 fields
  from the printout beside 173 inherited from the template -- is not consistent
  by construction, and only a scanner can say. It says yes for this one, and
  still says nothing about whether the result is the protocol anyone wanted.
  Note what "kept every value" does not cover, which is the next bullet: the
  archive also came back with an incoherent slice array, in fields no mapping
  wrote and this comparison therefore never looked at.
- **The self-drive check now covers a protocol this package wrote, not only
  ones it read.** With its printout beside it, `driver_loadtest` joins the
  sweep: 18 scans matched, **0 values written**, which is the same invariant
  applied to a built archive rather than a console-authored one. It also adds
  50 comparisons to the flag-bit sweep, against a card the scanner itself
  printed from what we stored -- the first check that *our* flag words display
  as intended, as opposed to that a console's word decodes correctly.
  "Console-authored" in that test's name is a claim about the PDF, which is
  still the console's export, and the docstring now says so.
- **Measured at the printout, the driver reproduced 80 of the 87 parameters
  the console changed -- 92%.** `examples/XA60/driver_loadtest.pdf` is the
  return's own export, so the intended result can be compared against what
  arrived: for every (section, label) the console moved between
  `Potpourri_P1` and `Potpourri_P1_changed`, is the built protocol printing
  the target or still the template? Do not confuse this with the ~30%
  coverage figure, which is over *everything a protocol prints*. Both are
  honest and they measure different things: most printed parameters are never
  edited, and the mapped ones are disproportionately the ones people do edit.
  Six of the seven misses are Special-card parameters no mapping claims --
  `Physio recording` twice, `Triggering scheme`, `FFT scale factor`,
  `Echoes in separate series` (the bit-29 word from the answer key) -- and
  `Averaging`, refused for the sequence reason below. Compare per printed
  section rather than through `flat`, for the reason the `Position` note
  already gives.
- **The console recomputes `Bandwidth` on import, so a parameter can move
  without anyone writing it.** No mapping touches it; the template prints
  2222 Hz/Px, the target 2186, and what came back is 2272. It follows from
  base resolution and readout FOV, both of which the driver did change, so
  the console derived it -- the same behaviour as `lScanTimeSec` and the VASO
  TI formulas, now seen on an ordinary acquisition parameter. It is the one
  difference in that sweep that is neither the target nor the template, which
  is a useful shape to watch for: a third value means something downstream
  recomputed.
- **`Averaging` agrees on 37 of 37 scans across *two* sequences, and is still
  refused on the second.** It was derived from `tfl_mgh_multiecho`, and
  `tfl_mgh_epinav_ABCD` prints it too: decoding `sWipMemBlock.alFree[4]` with
  the same table agrees on 27 of that sequence's scans with three distinct
  values, and on 10 of the original's with all five. That is good evidence
  and it is the wrong kind -- printout-against-stored tests the *decoder*,
  since the console displays what it stores, exactly as the flag-bit sweep
  does. Widening a `sWipMemBlock` mapping needs a controlled toggle on the
  second sequence, which is what an option scan is for. Until then the driver
  refuses and the manifest *says so*: `BuildReport.out_of_scope` separates a
  label one derivation away from working from the forty nothing has looked
  at, which `inherited` alone cannot.

  **That toggle has now been run, and the answer is no.** `PROBE_NAV` wrote
  `alFree[4]` at 2, 3, 4 and 5 into `tfl_mgh_epinav_ABCD`; every one came back
  reverted to 1, each dragging the full 651-field reconciliation described
  below. So the widening is *refused by the scanner*, not merely unproven,
  and the driver's refusal stands on evidence rather than on caution. The
  rule has since been exercised in the other direction -- `FFT scale factor`
  and `Physio recording` widened from `cmrr_mbep2d_bold` to
  `cmrr_mbep2d_diff` on a controlled toggle in probe round 5 -- so it
  discriminates rather than merely refusing. Note
  what this cost to learn: printout-against-stored agreement on 37 of 37
  scans predicted nothing about whether the field could be written. `build.covered_elsewhere` asks the
  mapping table rather than parsing `resolve`'s prose, so rewording a reason
  cannot reclassify anything.
- **The duplicate-name trap bit a second time, in an analysis rather than a
  test.** `MEMPRAGE_optionscan_P1` prints seven scans named
  `T1_MEMPRAGE_64ch`, so a `{name: printed}` dict keeps only the last and
  every archive step joins to it -- manufacturing six `Averaging`
  disagreements that vanish when duplicated names are dropped. Same lesson as
  `geomopts` printing `G22` twice, and worth restating because it appeared in
  a throwaway sweep where nothing was there to catch it: any join on scan
  name must drop names that are not unique, whether or not it is a test.
- **An inconsistent slice array is not caught by the scanner, so "it loaded"
  is a weaker signal than the greying-out rule suggests.** The driver wrote
  `Slice Thickness` 2.3 to 2.2 across all 64 elements of a CMRR EPI and left
  `sPosition` describing the 2.3 mm geometry, putting the outermost slices
  `(64 - 1) / 2 * 0.1` = 3.15 mm from where they belong. The console loaded
  the scan, did not grey it out, printed nothing about it, and returned the
  array untouched -- while its own edit of the same protocol recomputed all
  64 positions. So the consistency check the console runs does not cover the
  slice array against its group inputs, and a protocol can come back from a
  scanner incoherent in a way nothing announced. It is pinned as
  `KNOWN_INCONSISTENT_ARRAYS` in `tests/test_exar_geometry.py` rather than
  excluded, so a second one fails. `build.recentre` is the fix: it rebuilds
  an array that *this* write invalidated, leaves one that arrived broken
  alone, and skips multi-group arrays, which `read_group` refuses anyway.
  This is the strongest argument yet for the corpus sweep -- the archive was
  checked field by field against what we sent, agreed on all 226, and the
  defect was in a field nobody wrote. Note the converse case, which looks like
  the same bug and is not: a one-slice group puts its slice *at* the centre and
  the step never enters, so `localizer_64ch_uncombined` -- a three-plane scout,
  three groups of one -- takes a thickness write with nothing to recompute, and
  `read_group` declining to describe it is correct rather than a gap.
- **`insert_ascconv` is validated on a scanner, not merely against another
  export.** `sWipMemBlock.adFree[3]` is absent from the template, was created
  between `adFree[2]` and `adFree[4]`, and came back in that position with the
  console's own spelling. Creating a sparse assignment is the part of the write
  path with no console output to imitate, so this is the first evidence it
  produces something a scanner accepts rather than something that merely parses.
- **A `Preview` value can hold its own ASCCONV block, and it churns
  separately.** `can_neuromelanin`'s `sub.0.msr.sg.0.ori` is a
  `GradDirPatDblImpl` block carried inside a preview entry, and it returned
  respelled `\t = \t` where we sent `  =  ` -- on a scan whose *main* ASCCONV
  is byte-identical. So the whitespace churn is a property of each block the
  console re-serializes, not of the protocol, and a preview diff has to
  tolerate it exactly as an ASCCONV diff does. Beyond that block the only
  preview movement across all eighteen scans is `sub.0.msr.time_sec` on the two
  scans whose TR or TE moved, which is the derived scan time `Manifest.stale`
  already names.
- **The ABCD navigators' `tFree` is rewritten on import, so it is not a
  faithful carrier.** It holds a `.prot` file name rather than a build stamp,
  and the one scan the driver edited came back holding
  `Prisma_epi_moco_navigator.prot` where we sent
  `Prisma_epi_moco_navigator_ABCD_tfl.prot`; the five navigator scans we left
  alone kept theirs. The name it lands on tracks `alFree[15]` (`ABCD
  navigator`, which the driver moved 2 to 1) on every scan across the two
  returns that carries both -- except `T09`/`T19` in the NAV option-scan
  return, which hold `alFree[15] = 1` beside an `_ABCD_*.prot` name.

  Sweeping the whole corpus with `archive` settles the part left open above,
  and not the way it was guessed. **On console-authored scans the rule is
  exception-free**: all 53 of them pair `alFree[15] = 2` with an `_ABCD_*`
  name (20 space, 30 tfl) and `= 1` with the bare one (1 space, 2 tfl), with
  nothing against. **`T09`/`T19` are not console-authored**, which was the
  proposed explanation -- `NAV_optionscan_P1` holds them at `2/_ABCD_tfl` and
  `2/_ABCD_space`, so the move to 1 is the driver's, exactly as in the
  `driver_loadtest` scan. The two returns therefore disagree on identical
  input: the console rewrote the name to bare on one and left `_ABCD_*`
  standing on the other. So the rewrite is real and its trigger is *not* the
  value -- it is something that differs between two imports, which is a
  sharper open question than the one this bullet started with, and the
  counterexample is on the import side rather than the authoring side.

  The setter is outside the rule entirely: `ep_moco_nav_set_ABCD` carries no
  `alFree[15]` on any of its 42 corpus scans and takes all three names, so
  its `.prot` says which vNav it sets up rather than anything about the flag.
  Three names, not two -- see the `build_id` note below for the vocabulary.
  Either way the field is already churn, so nothing reads it -- what changes
  is that "no GUID" did not mean "stable".
- **A flags word agrees with its own printout on every console-authored scan
  in the corpus**: 3662 bit comparisons over 361 scans, none against, with all
  fourteen mapped bits observed set somewhere -- so a bit in the wrong place
  fails rather than agreeing by everything being off.
  `test_every_flag_bit_agrees_with_the_card_that_printed_it` sweeps it.
- **That check tests the decoder, not the conversion, and cannot tell the two
  apart.** Whether the console remapped a converted protocol's bits or copied
  the word verbatim, it *displays* what it stores under the current layout, so
  printout-against-bitfield agreement is guaranteed either way. The question
  "did conversion preserve the author's intent" needs the *original release's*
  printout, which is why `K23EB_20210802` ships with its VE11C export beside
  it: 304 of 304 shared Special-card readings identical across the conversion.
  A verbatim copy under a changed layout would have shifted those. What that
  still cannot establish is that some *other* old build shares the layout --
  only that this one's did, or that the console fixed it.
- **The one disagreement is a scan we wrote, not one a console authored.**
  `CMRR_optionscan_P1_loadtest`'s `T10_Force_equal_slice_timing_True` comes
  back from the scanner holding bits 1 and 20 while its returned printout shows
  every flag off -- the console displaying something other than the word it
  stored. The neighbouring `T01`-`T14` toggles all came back consistent, so it
  is a property of that write. It is pinned in `KNOWN_FLAG_DISAGREEMENTS`
  rather than excluded, so it stays visible and a *second* case fails. What
  causes it is open and needs a scanner.
- **A converted protocol's ASCCONV is trustworthy; its stamp says so and the
  card confirms it.** `K23EB_20210802` was converted from VE11C in 2021, so its
  CMRR scans look like a case where the mappings should not apply -- and they
  are fine, because the scanner rebound the protocol to its own binary. Every
  CMRR scan stamps `R017 nxva60a/main r/91b106c1e; May 15 2026`, the build the
  mappings were derived from, and its `ulVersion` and ASCCONV header are
  identical to a natively authored XA60 protocol: nothing inside marks it as
  converted at all. Decoding its `alFree[0]` with the R017 bit table agrees
  with the printed Special card on 166 comparisons with none against, and not
  vacuously -- bits 0, 8, 9 and 12 all vary across four distinct words, and
  `Pre_PA_CCF_distortion` is separated from its siblings by bit 8 alone. Bit 27
  is not printed by the XA export but is by the VE11C one, and agrees on 17.
  Across the conversion 304 of 304 shared Special-card readings are identical.
  What changed is the card's *shape*: R017 drops `Fat sat. offset`,
  `Fat saturation FA`, `Disable B1 control loop` and `Sinc exc. pulse BWTP` and
  gains `Force GPA balance`. So regenerating ASCCONV from such a printout would
  be a downgrade -- the card carries four fewer parameters and less precision
  than the protocol it would overwrite. The file that would justify that work
  is one whose scans still stamp an *old* build; `hcp_mbep2d_bold` is the
  corpus's only one and it has no option scans.
- **A converted export prints an asterisk after every scan name**, in the
  contents listing and in the header path both
  (`...\\K23EB_20210802\\localizer *`), while the archive's label carries none.
  The parser is right to keep it -- it is really printed -- so the join is what
  tolerates it: `build.match_name` strips it from both sides. Comparing raw
  matched 0 of that export's 24 scans and wrote nothing, which reads exactly
  like a template holding an unrelated protocol rather than like a name
  mismatch.
- **The printed-precision guard has to cover the mappings `Preview` does not.**
  `Preview` carries about forty console-summary parameters, so `TE 2` and the
  whole Special card reach the writer with no previous displayed value, and the
  fallback comparison was on the ASCCONV literals -- exact. A stored 92.06 ms
  met a printed `92` and was written, degrading the protocol on a run that
  should have written nothing. `build.stored_display` inverts a plain scaled
  mapping so the same printed-precision test applies; a flag bit, an enum and a
  derived value are still compared as before.
- **Report an absent sparse assignment the same way on both sides.** The flag
  path spelled a missing `alFree[0]` as `"0"` before the write and `(absent)`
  after, so a protocol with every box unticked -- where the console omits the
  word entirely -- read as a change on every bit the card printed. That is ten
  spurious writes on one scan, and it is why the self-drive check is worth more
  than it looks: both this and the precision bug above surfaced only because
  driving an archive from its own PDF must write *zero* values.
- **A contents listing runs for as many pages as it needs, and the test oracle
  has to follow it too.** `tests/test_scans._table_of_contents` read only the
  page carrying the heading, so on a protocol whose listing spills it reported
  scans as absent from a page that names them -- 22 of `Mair test`'s 74. The
  parser was right and the oracle was narrow, which is the more dangerous way
  round: for every smaller protocol it had been silently checking against a
  partial list. It now follows the spill to the first page that opens a scan,
  detected by the `TA:` banner rather than by the path, since the heading page
  prints the protocol root and would match a path test. Verified it did not
  get *weaker* in the process: no listing contains scan-body vocabulary, and a
  fabricated scan name is still rejected.
- **Match what you can and report the rest; never fail on an incomplete set.**
  This applies to every tool that pairs an archive, a backup or an export with
  PDFs. We rarely have a printout for every protocol -- `Frederick_P2` is an
  investigator-level export with 31 programs and PDFs for 14 -- so an unmatched
  program is the ordinary case, not an error. `build.pair_programs` returns a
  `Pairing` of what matched plus both unmatched sides, and callers say what
  they skipped rather than refusing to run.
- **Pair on the program name from the printed header, never on the file name.**
  The scanner requires a program name to be unique within an exam, so the
  protocol component of the printed path identifies it exactly;
  `build.program_name` reads it. A file name is whatever someone called the
  export afterwards and can be renamed or duplicated. Take that component
  alone, not the whole path: the root varies between exports -- this directory
  prints `\\Research\Investigators - validated on FIT\Frederick` where the
  rest of the corpus prints `\\Research\Investigators\...` -- so anything
  matching on the full path fails across sites.
- **A pairing is confirmed by the scans, and exact agreement is the wrong
  bar.** All 14 `Frederick_P2` pairs agree on scan count and running order,
  and three disagree on exactly one name: two protocols had a scan renamed
  after the PDF was exported (`DWI_98Dir_InvPE-Off`/`-On`,
  `eja_svs_press`/`eja_svs_laser`) and one holds `T1w_MPR  SAG` where the
  console prints the double space as one. Requiring the name sets to match
  would reject three good pairs, which is the argument for pairing on the
  program name and *checking* with the scans rather than the reverse.
- **Scans are matched to the template by name, and an unmatched one is
  reported rather than guessed at.** The PDF names a sequence by kernel
  (`epfid`) and the archive by sequence file (`cmrr_mbep2d_bold`), so there is
  no reliable way to pick a donor scan to copy. `generate.duplicate_step` is
  available to a caller who knows which scan to copy; the driver will not
  choose one.
- **`patch.resolve` falls back to the label `Preview` prints.** A multi-echo
  scan prints `TE 1` where a single-echo one prints `TE`, and the preview entry
  is labelled the same way, so resolving through it follows the printout
  instead of duplicating every spelling in the table. Without that the driver
  silently skipped TE on exactly the scans that print it differently.
- **A Siemens-published VE11S archive reads, round-trips and re-hashes
  exactly, which is the first evidence from outside this centre.**
  `shoulder_4ch_flex.exar1` (0.53 MB) is a shoulder protocol Siemens
  distributes from magnetomworld; the Stack Overflow question links it. Every
  archive in the corpus came from one site's two scanners, so this is the
  first independent file the reader has met, and it is not even the same
  Numaris generation: **`.exar1` is not an XA format**. Its baseline is
  `N4_VE11S_LATEST_20170215` -- Numaris 4, VE11S, and a different baseline
  *spelling* with no keyed fields at all, against XA's
  `MAJORVERSION:VA60A, PROTOCOL:66010002, ...`.

  Nothing had to change to read it. 33 steps in one program, the folder tree
  resolving to `Root/New Tree/Shouolder/Flex_4Ch/routine` (the typo is the
  file's), `validate` clean, all **76 content blobs re-encoding to their
  stored hash** -- so the Newtonsoft serializer derived from XA60 reproduces
  a 2017 Numaris 4 file byte for byte. A read-and-write round trip is
  identical in every table, every content row, the running order and all 28
  protocols. `sequences` names all 28 scans as stock Siemens; one step is an
  `EdfPauseStep` used as a section divider (`----T1----`).

  **The slice-geometry model holds too**: 24 groups read, worst deviation of
  the stored array from the recomputed one 7.1e-15 mm. That formula was
  derived entirely from XA60 `extravals` copies, and this is a release eight
  years older agreeing with it.

  Two differences worth knowing. `major_version` returned empty until the
  underscore spelling was handled, since the release is a token rather than a
  field. And a VE11S protocol *names* its first `<XProtocol>` block
  `MultiStep Controller` where an XA60 one leaves it unnamed -- both carry
  two blocks and the ASCCONV sits in the second, so this is a labelling
  difference rather than a structural one. It is what the Stack Overflow
  answer printed, and reading it as "a protocol document with no parameters"
  would be wrong.

  The file is not in `examples/`: it is Siemens' to distribute, and whether
  to redistribute it in this repository is not a decision this layer should
  make. It lives outside the corpus and is named here so it can be fetched
  again.
- **The first XA30 archive says the format model is release-independent.**
  `MAJORVERSION:VA30A, PROTOCOL:63010001` against XA60's `66010002`, and all
  39 protocols decode with an ASCCONV block and a `Preview` map while all
  16 571 content blobs re-encode to their stored hash. Nothing in the
  envelope, hashing or GUID layers needed a release dimension.
- **An archive can hold more than one program, and a backup does.** That XA30
  file is a *backup* rather than an export: seven `EdfProgram` nodes, one per
  protocol, 43 steps between them. `Archive.program` used to return the first
  and `steps` described its eight, which reads exactly like a successful read
  of the whole file. So `program` now *raises* when there are several rather
  than picking one -- returning a guess is the failure it exists to prevent --
  and callers use `programs` (a `Program` per protocol, each with its own
  ordered steps), `program_nodes`, or `steps_of(program)`. `steps` is every
  step across every program, which is unchanged for a single-protocol export.
  `duplicate_step` takes an explicit `program=`, since appending to whichever
  came first would put a scan in an unrelated protocol.
- **A step's `ObjectId` is not unique, and reading it as one serves the wrong
  protocol.** This corrects what stood here before, which claimed copying a
  protocol inside a directory *reuses* the source's step node -- "one element
  id per shared object id". It is the other way round: the copy gets its own
  element and its own live instance and keeps the source's `ObjectId`, so
  `Frederick_P2` has 510 live step instances over 510 elements but only 435
  distinct object ids, 67 objects carrying two instances apiece.

  That matters because the running order is a chain of *object* ids. Resolving
  it through an archive-wide object index keeps one instance per object and
  hands both programs the same one, so 75 step elements were never walked and
  27 protocol documents never read. **39 of the 67 pairs hold different
  protocols**, one being `eja_svs_laser` beside `eja_svs_press` -- different
  sequences, and the wrong one was returned. `steps_of` now resolves each
  chain id against the program's own `Children`, which are element ids, with
  the global index as a fallback no corpus archive needs.

  The check that should have caught it was passing vacuously, and for the same
  reason: `_step_coverage` compared *object* ids, 435 against 435, while 75
  elements sat in no running order. It counts elements now. The earlier claim
  had all three of its "checks" phrased in the space that hides the problem,
  which is the general lesson -- a GUID-space error cannot be checked in the
  space it occurs in.
- **A step's `ParentElementId` is on the `Instance` row, not in its content.**
  Step content is a handful of injector and voice-command fields and on some
  steps is `{"$id": "1"}` alone. Reading the parent off the document therefore
  returns `None` for every step and makes any check against it pass or fail
  uniformly -- which is what "0 of 67 name their program" looked like before
  the column was read instead, where the answer is 67 of 67.
- **Per-program checks and archive-wide ones answer different questions.**
  A program's chain is compared against *its own* `Children`, because a
  backup's programs each legitimately run a fraction of the file's steps --
  the old tally against every step in the archive is what reported the backup
  as broken. What that tally really guarded is a step in the file that no
  chain runs, and each program stays internally consistent when one is
  dropped, so it survives as `_step_coverage`: every live step in exactly one
  running order, no orphans and no step claimed twice. `_parents` likewise
  checks each step against the program that runs *it*, not against "the"
  program.
- Program order is the store's own row order. It is stable and assumes nothing
  about the directory tree, but it is not known to match the console's display
  order -- worth checking against a readable backup.
- The XA30 backup arrived as a cloud placeholder that materializes on read and
  is later evicted, so it reads as 142 MB once and 0 bytes afterwards, failing
  nine corpus tests with a different error each time (`no such table: Content`,
  `archive declares no branch`). That is the file, not the reader. The
  multi-program shape is therefore staged in `tests/test_exar_generate.py`
  out of a real export, and `test_every_step_in_a_corpus_archive_belongs_to_
  exactly_one_program` is written archive-wide so a readable backup tightens
  it rather than needing a new test.

- **`extract` copies a subgraph into a new container; it never edits the
  source.** `exar/extract.py` takes the chosen programs' closure in *element*
  space -- `Children`, `LabelElement_id`, `DescriptionElement_id`,
  `Element.CommentElement_id`, never the upward `ParentElementId` -- plus the
  directories above them and the root `EdfStructure`, and copies those rows
  (every *version* of each kept element, so each changeset still resolves)
  into a fresh `store.Container`. It keeps "everything live except what only
  a dropped program or directory owns" rather than "only what the kept side
  reaches", so a node belonging to no program is not lost for being unnamed.
  The one rewritten document is the structure's, which states the tree four
  ways -- `ParentDirectoryId`, `SubdirectoryIds`, `SubprogramElementIds` and
  a flat `ProgramElementIds` not described anywhere above -- plus its
  `Children` blob listing the directories; all five are filtered alike. The
  identity check is extracting *every* program, which must reproduce the
  source row for row on every corpus archive.

  **Two `validate` rules were missing, and the first extractor passed without
  them.** `_directory_tree` compares the tree's two directions with each other,
  and a structure document still naming protocols that are no longer in the
  file agrees with itself perfectly; nothing asked whether the named nodes
  exist. Likewise nothing asked whether an element-map or `InstanceChangeSet`
  record names real rows, and the reader silently skips one that does not.
  Both found by mutating the extractor, and both hold on every corpus archive,
  so they are properties of a well-formed file rather than of an extraction:
  `_tree_nodes_exist` and `_store_references`. A third leak -- a dropped
  protocol's label surviving -- no structural rule can see, since an unowned
  `EdfString` is well-formed; the test for it is that single-program extracts
  partition the source's non-tree nodes exactly.

  An extracted archive has not been imported on a scanner yet.

#### Probing a sequence with a generated archive

`siemens_protocol.analysis.generate.probe` builds archives that ask a
scanner questions, and decodes the returns. An option scan authored on the
console varies a
*printed option* and we diff the archives: the label is known and the stored
field is discovered. A probe archive inverts that -- we vary a stored field,
the scanner prints a card, and the printout says which label that field
drives. Seven rounds have run; they took `MAPPINGS` from 115 to 250 and
settled six questions this file had recorded as open. 13 of those came from
no scanner trip at all -- `Finding.attributable` re-read returns already in
hand, which is the cheapest round there is and the one to try before
building another archive. The table stands at 251: `1st Signal/Mode` is the
one entry no probe round produced, so do not reconcile the 250 to a count of
`MAPPINGS` -- it is a figure about the rounds, not about the table.

**Round 7 is the shape to copy when a sweep has stopped paying.** Five
archives, 21 probes, 41 scans, all returned with nothing greyed out. It was
built so that *every* outcome was worth having, which is what a round has to
be once the cheap surface is gone: rounds 4 to 6 spent 553 probes and could
afford a majority of blind ones, where this round spent 21 and needed each
to decide something. Three of its five questions
existed because an earlier round got something wrong or could not separate
two readings, and a sweep cannot fix either: the donor has to be chosen for
the question. It returned **one new mapping, one widening, three closed
hypotheses and eight refusals**, and the two closed hypotheses in the
"queued" list below were deleted on the strength of it. Rounds 4 to 6 are
where the method stopped adding mappings one at a time: 553 probes over
twenty archives, and -- more usefully for planning the next round -- 163
elements shown to print nothing and 95 the sequence refuses to have
written.

Round 6 is also where the *targeting* became the expensive part rather than
the decoding. A corpus survey before building it found that most of the
largest untouched cards cannot be probed at all: `svs_slaser_dkd` (32
elements), `hcp_mbep2d_{bold,se,diff}` (26-27 each), `tgse_multipcasl_current`
(18) and `pulseq_v151` (16) have **no current copy anywhere** -- every corpus
copy carries `ConversionNeeded`, so the donor would be greyed out and deleted
before the question was asked.

**A fresh console save is the fix for only some of those, and reading the
survey as if it were the fix for all of them was wrong.** The protocols'
owner reports `tgse_multipcasl_current` and `pulseq_v151` as VE11C-era
sequences with **no XA60 equivalent at all**, so there is nothing to save and
nothing to probe -- they carry the largest unprobed element sets of anything
current and are worth zero. `hcp_mbep2d_*` is separately closed: it is on
record as refusing to import whatever we write. That leaves
`dkd_svs_sLASER` as the one sequence where a save would still buy something,
which is a request to make of a person rather than a build to run.

The general shape is worth keeping: a survey ranks by *how much is unknown*,
and "unknown" and "knowable" are different questions. Round 7 dropped the two
obsolete sequences on the owner's word, having no way to tell from the corpus
that a `ConversionNeeded` protocol is stale rather than orphaned.

- **The inversion is worth having because the two directions cost differently.**
  An option scan costs a console session per option; a probe costs a
  dictionary entry, so one load puts fifty questions at once. It also asks
  three things the console direction cannot: which fields may be written
  alone, what the console recomputes from them, and which fields have no
  printed representation at all -- that last one being invisible to the
  driver's coverage accounting, which cannot otherwise tell a parameter
  nobody has mapped from one that is not printed.
- **There is a fourth outcome, and it is the one with no visible signal.**
  Beside accepted, greyed out, and silently repaired, there is **refused and
  reconciled**: the console reverts the written value *and* rewrites
  unrelated parts of the protocol, while the scan loads, is not greyed out,
  and prints as a plausible protocol. An impossible TR reverted to the
  template's value and took the entire manual coil selection with it, 504
  assignments deleted, `Coil Selection` going `Manual` -> `ACS All but
  spine`. Nothing announced it. Only a field-by-field diff of the return
  finds it, which is why the archive must be re-exported and not just the
  PDF.
- **Separate the three by whether the written value survived, never by how
  much moved.** A value that *held* beside other movement is a parameter the
  sequence derives from it -- moving TR recomputed the scan time. A value
  *reverted* with nothing else moving is a field the sequence simply owns,
  which is what `sIR.adFree[1..4]` on a CMRR EPI turned out to be. A value
  reverted that *dragged other fields with it* is the console refusing and
  rebuilding. `Finding.reconciled` is that last case and deliberately carries
  no threshold, since a threshold over a corpus that grows is a tripwire on
  its own composition.
- **A refusal returns the *template's* value; a third value is something
  else entirely.** `reconciled` used to read "the write did not survive and
  other fields moved", which conflates declining with quantising. Writing
  171 into the ZPL EPSI's `alFree[21]` returned **185** against a template
  holding 190 -- neither what was asked nor what was there, which is the
  console choosing a legal value, the same shape this file already records
  for `Bandwidth` and for `Gradient Max. Amplitude`. Writing 0 into
  `alFree[19]` returned the template's 2, which is declining.
  `Finding.refused` now compares against `before` and `Finding.snapped` is
  its complement.

  What makes this more than bookkeeping is that the three ZPL probes the old
  rule lumped together -- `alFree[0]`, `alFree[19]` and `alFree[21]` --
  carried an **identical nine-field cascade**, and two of them are genuine
  refusals while the third is a quantisation. So the size of the disturbance
  says nothing about which outcome it is, which is the "never by how much
  moved" rule above meeting a case where it actually bites: reading the
  cascade would have called all three refused and discarded a live reading.
  A returned value differing from the one written is not by itself a
  refusal. Compare it against the template.
- **Writing zero into a sparse element is honoured by deleting it, and that
  reads as a refusal unless you ask.** A `sWipMemBlock` array omits an
  element holding zero, so writing `0` and reading absence back is the
  console doing exactly what it was told. This sat undetected through three
  rounds because it never came up; round 4 probed every lone `1` at `0` --
  the state a card is likeliest to display differently -- which made it the
  common case overnight. **Across rounds 4 and 5 the console honoured 40 such
  writes, 16 in round 4 and 24 in round 5, and 10 of them are clean
  mappings** that would otherwise have been filed as refusals.
  `probe._zeroed` asks `ascconv.omits_zero` and is why `verdict` is `held`
  rather than `absent` there. Note the asymmetry with the bullet above: both
  are cases where the *stored* side cannot be read without knowing what the
  template held and what the key's spelling rules are, which is the argument
  for decoding through the manifest rather than by diffing two archives.
- **The reconciliation is deterministic per protocol, and not the same
  between protocols.** All five refused probes on the CMRR EPI moved a
  byte-identical 510-field set; all four on the ABCD vNav moved a
  byte-identical 651-field set; the two sets differ. So the response is a
  property of the protocol meeting this console rather than one global
  behaviour, and its size follows that protocol's own coil block. The vNav's
  also reaches into *mapped* parameters -- `alFree[9]`, `alFree[12]`,
  `sPrepPulses.lFatWaterContrast` -- so a reconciled probe's printed
  differences belong to the reconciliation and not to the question asked.
- **Corpus variance picks the targets, and its blind spot is the reason to
  probe at all.** A key holding one value across every scan anyone saved is
  derived or never offered; one taking many is a key people set.
  `probe.settable_keys` ranks by that, and it cut a CMRR BOLD protocol's 1786
  assignments to **52** candidates once churn, the computed slice array, the
  coil block and the mapped keys came out. But the prior measures what *this
  site* varies, not what the console offers: it was nearly exhausted after
  one run, and `lAverages`, `sPat.ucPATMode`, `sKSpace.ucDynamicMode` and
  `sKSpace.ucPhasePartialFourier` are constant across all 285 corpus scans of
  that sequence and invisible to it. `Dynamic Mode` was found by probing one
  of those, so the second round's targets have to come from the unmapped
  *label* list rather than from the ranking.
- **A value coincidence is a hypothesis; the probe is what makes it evidence.**
  Deelchand's semi-LASER prints `Gradient factor 85 %` and holds
  `alFree[19] = 85`, and seven such coincidences were put to the scanner at
  once: **seven of eight confirmed**, and the eighth was the point -- both
  `alFree[13]` and `alFree[17]` held 16 against a single printed
  `HSn modulation 16`, so at most one could be right. It is `alFree[17]`;
  `alFree[13]` is a water-suppression mode selector that prints under other
  labels entirely. Reading either off the number alone would have been the
  attribution-by-inference this file forbids throughout, and would have been
  wrong half the time here.
- **A probe under a switch is not a probe of the switch.** A sub-option
  beneath a flag that is off is invisible by construction -- `sRawFilter.ucMode`
  and `lSlope_256` were written faithfully into a protocol whose `ucOn` was
  absent and printed nothing at all. `Probe.context` writes the switch
  alongside, and then the *switch's* printed change is inherited by every
  probe under it: three filter probes appeared to move a line `ucOn` had
  already been pinned to. So **a run that writes a context must also ask that
  context alone**, and `decode` subtracts the control's effect where one
  exists and marks the finding `confounded` where none does. Absence of a
  control is not evidence the probe caused what moved.
- **Prefer the smallest change -- but a smaller one does not rescue a
  refusal.** Round 3 re-asked every field round 2 had refused, at one step
  instead of a plausible jump: the multiband factor 8 -> 7 rather than 6,
  `lAverages` written together with `dAveragesDouble` since the console
  writes both, `alFree[21]` 40000 -> 41000, `adFree[8]` 110 -> 109. **Every
  one was refused again.** So a refusal generally means the sequence owns the
  field, not that the value was out of range, and the remedy is to stop
  asking rather than to ask more gently.
- **A field that prints nothing is a result, and across rounds 4 and 5 it is
  the *majority* result.** 98 of 373 probes were written, accepted, held
  their value, and moved not one printed parameter, against 174 that named a
  label. `MAPPINGS` records only the positives, so nothing in the code
  remembers these -- and the next round, choosing targets the same way, asks
  them again. That is a whole archive's worth of scanner time spent
  re-deriving a known answer, which is the argument for writing them down
  here rather than the usual one about prose. By card: **18 of 40** on
  `cmrr_mbep2d_diff`, 19 on the eja suite's shared card, 8 on
  `ZPL_RG_EPSI_FID_v1h`, 4 on `fastestmap`, 2 on `rslh_ep3d_vaso`, 1 on
  `ep2d_bold_mgh`. It is also the outcome the console direction cannot
  produce at all: an option scan starts from a printed label, so a parameter
  with no printed representation is unreachable by construction, and the
  driver's coverage accounting cannot tell it from one nobody has mapped.

  Round 6 adds 65 more over ten archives and makes the point harder: two
  of its cards are *nothing but* negatives. `tfl_b1map` returned 5 blind
  and 3 refused, `resolve` 3 blind, and neither yielded a single mapping.
  Those are cheap archives to have sent and expensive ones to send twice,
  which is the whole argument for writing a blind element down.

  Round 7 adds 4, and they are the round's most valuable results rather
  than its leftovers: `sWipMemBlock.alFree[10]` on `eja_svs_mpress` (which
  is what withdrew a wrong mapping), bit 15 of `alFree[0]` on
  `cmrr_mbep2d_bold`, `ucAAMode` on `can_neuromelanin`, and
  `sWipMemBlock.adFree[5]` on `ep2d_bold_MGH`. Three of the four were asked
  *as* hypotheses someone had proposed, so "prints nothing" is what closed
  them -- a blind element is not only a gap in coverage, it is how a wrong
  idea gets retired.
- **A negative result is scoped to a sequence exactly as a mapping is, and
  the eja suite proves it rather than merely suggesting it.** Four donors
  probed the shared card -- `eja_svs_slaser`, `eja_svs_press`,
  `eja_svs_mpress`, `eja_svs_slaser_diff` -- and 52 elements were asked on
  more than one of them. **46 agree; the 6 that disagree fall along technique
  lines.** `alFree[48]`/`[49]` print `HS refoc. pulse N`/`R` on the two
  semi-LASERs and nothing on PRESS or MEGA-PRESS, which is what a sequence
  without hyperbolic-secant refocusing would do; `adFree[2]`/`[3]`/`[6]` and
  `alFree[7]` print the editing-pulse frequencies and bandwidth on MEGA-PRESS
  and nothing on the diffusion-weighted semi-LASER. So "prints nothing" is a
  fact about a (sequence, element) pair and never about an index, which is
  the `sWipMemBlock`-has-no-global-meaning rule arriving from the negative
  side. Do not carry a blind element forward as settled for a sibling.
- **A sibling sharing a card is a hypothesis, and for CMRR it was mostly
  wrong.** Round 6's largest archive put 39 widening probes into
  `cmrr_mbep2d_se`, on the premise that the third multiband sibling shares
  the card `bold` and `diff` are mapped from. **Three landed.** Twenty print
  nothing and fourteen are refused -- and that is almost exactly round 5's
  `cmrr_mbep2d_diff` result (4 clean, 18 blind, 14 refused of 40), so it is
  not a fact about SE. The CMRR EPI card is *mostly derived*, and
  `cmrr_mbep2d_bold` is the outlier that exposes more of it than its
  siblings do. Budget the next CMRR archive accordingly, and note the shape
  for other families: the sequence a table was first derived from is the one
  most likely to be unrepresentative, because it was chosen for being
  informative.

  The three that did land are worth the archive on their own --
  `FFT scale factor`, `Grad. rev. fat suppr.` and `Triggering scheme` now
  name all three siblings or two of them -- but 3 of 39 is the number to
  remember when a widening archive is proposed.
- **One element can be a master control rather than a parameter, and
  `Mapping` cannot express that either.** `sWipMemBlock.alFree[62]` on the
  eja suite moved **21 printed labels at once** -- the whole OVS and VAPOR
  block, `Enable OVS`, the eight VAPOR delays, the OVS flip angles, pulse
  durations and slab geometry. It was probed as one of the suite's five
  remaining shared elements and is plainly a preset selector or an enable
  that rewrites the block beneath it. Nothing in the table can hold that: a
  `Mapping` claims one `ascconv_key` against one printed label, and this is
  one key against twenty-one. It is the second shape after `1st Signal/Mode`
  that the table's form excludes rather than merely lacking a derivation for,
  and the two fail in opposite directions -- that one is two keys to one
  label, this is one key to many.

  The other four (`adFree[12]`, `adFree[14]`, `adFree[15]`, `alFree[59]`)
  print nothing on any of the five eja donors now probed, so the suite's
  shared card is closed: everything on it is mapped, blind, or this.
- **A refused field is the same kind of durable fact, and on some sequences
  it is most of the card.** 58 of 373 probes came back holding the template's
  own value: **13 of 24** on `rslh_ep3d_vaso` (`alFree[5..10]` and
  `alFree[14..17]`, two contiguous runs), **14 of 40** on `cmrr_mbep2d_diff`,
  **8 of 11** on `ep2d_bold_mgh`, 6 on `ZPL_RG_EPSI_SE_v1b`, 6 on
  `ZPL_RG_EPSI_FID_v1h`, 5 on `fastestmap`. Round 3 established that a
  smaller step does not rescue a refusal, so these are closed questions
  rather than ones to re-ask more gently -- and `ep2d_bold_mgh` at 8 of 11 is
  the shape worth recognising early: a sequence whose card is mostly derived
  is one where probing is nearly exhausted after a single archive, and the
  next archive is better spent elsewhere. Round 6 adds 37, including
  **14 of 39** on `cmrr_mbep2d_se` and 6 each on the two MGH SMS
  variants. Round 7 adds **8 of 11** on `ep2d_bold_MGH` -- `alFree[2]`,
  `alFree[3]`, `alFree[6]`, `alFree[11]`, `alFree[21]`, `alFree[60]`,
  `alFree[61]`, `alFree[63]`, every one returning the template's own value
  rather than a third, so refusals and not quantisation. That is the same
  8-of-11 the lower-case `ep2d_bold_mgh` returned in round 5, which is a
  second and quieter reason to read the two spellings as one card.
- **A mined ASCCONV anchor becomes evidence once a scanner accepts it.**
  `probe.mine_anchor` reads a key's predecessor out of every corpus protocol
  that carries it, which is the same fact `SPARSE_ANCHORS` records by hand,
  and it is tested by calibration: a miner that cannot recover the curated
  answers cannot be trusted about an uncurated key. It returns a *ladder*,
  because the nearest predecessor is often sparse itself and absent from the
  protocol being probed. Six assignments were created at mined positions,
  three of them at fallback rungs, and the console returned every one exactly
  where we put it -- so it does not re-sort ASCCONV on import, and three of
  those anchors have joined `SPARSE_ANCHORS` on that footing. Anchors for a
  *geometry* key must be mined from the whole corpus rather than from one
  sequence: every vNav scan sits at `dSag = 0`, which the block omits, so the
  sequence-scoped pool could not place the position probes at all.
- **One label can be composed from two assignments -- and the conclusion
  drawn from that was about the wrong side of the format.** `1st Signal/Mode`
  prints `<signal>/<mode>`: neither `sPhysioImaging.lSignal1` nor `lMethod1`
  moves it alone, and together they print `ECG/Trigger`. The enums are pinned
  -- signal 1 None, 2 ECG, 4 Pulse, 8 Ext., 16 Resp., 64 2nd Ext.; mode 2
  Trigger, 4 Gating, with `ECG/Gating` additionally printing `Gate On`/`Gate
  Off`. This entry then said there could be no mapping, because every
  `Mapping` claims exactly one `ascconv_key`.

  **`Preview` carries the whole composite as one code**, under
  `sub.0.msr.sig_mode1`, so the two-keys-one-label objection never applied
  there. It was reached from the ASCCONV side and never re-tested against the
  preview, which is the same half-of-the-format error as reading `Position`
  off a flattened scan. The question that surfaced it was someone seeing
  `~ 1st Signal/Mode: 243 | 236` in an archive diff and asking why a menu
  parameter was showing an integer: nothing decoded the code, because nothing
  claimed the label.

  `Mapping.ascconv_key` is optional now, and an empty one marks a mapping
  that **decodes and is never written**. `resolve` refuses it with a stated
  reason rather than letting `encode` fail, because patching the preview
  alone lists a number the scan will not use -- the two-places rule, which is
  exactly why this cannot be a full mapping even now.

  Two codes are landed and a third deliberately is not. 236 is `None` on 308
  paired readings and 243 is `Ext./Trigger` on the 14 in `K23EB_20210802`,
  and those same two groups read `lSignal1/lMethod1` of 1/1 and 8/2 -- which
  is `Ext.` plus `Trigger` under the pinned enums, so the composite is
  confirmed twice over, once from the console's own code and once from the
  fields it is built from. 239 appears on 3 corpus scans and its only
  candidate printout, `ECG/Retro`, is in an export with **no archive beside
  it**; the counts line up (3 against 2) and that is a value coincidence, not
  a pairing. An unlisted code decodes to nothing rather than to a guess, and
  the sweep asserts it saw both mapped names so a decode that only ever met
  `None` cannot pass quietly.

  Note which pairing found this. `K23EB_20210802` is the converted export
  that prints an asterisk after every scan name, so the first join missed all
  14 of its readings and the correspondence looked unconfirmable; it needs
  `build.match_name` on both sides, exactly as that entry says.
- **Making a `Mapping` field optional turns every sweep over the table into a
  reader of a value it was never written for, and the sweeps are in the test
  file rather than beside the table.** Giving `ascconv_key` a default of `""`
  needed three guards in `mappings.py` -- `display` reads the preview
  instead, `resolve` refuses with a reason, `is_churn` is not asked -- and
  those are the three a person writing the feature looks at, because they are
  the ones the feature needs. Four *other* sites read the field generically,
  and only one of them failed.

  `test_every_enum_choice_agrees_with_the_corpus` selected its enums as
  `m.choices and m.bit is None`, which is every enum including the
  preview-only one, and then asked the ASCCONV block for a key that by
  construction does not exist -- so it reported the mapping as disagreeing
  with the corpus on **418 readings over 261 scans**, every scan that prints
  the label. That one is the cheap failure: loud, immediate, and naming the
  mapping in its message.

  **The two duplicate-key checks are the expensive ones, because they
  passed.** `test_no_two_mappings_claim_the_same_ascconv_key` keys an entry's
  identity on `(ascconv_key, sequences, when, bit)` and
  `test_no_protocol_has_two_mappings_writing_one_key` on `(ascconv_key,
  bit)`; with one preview-only mapping both tuples stay unique and both tests
  are green. With a *second* they would pair the two on their shared empty
  key and report a collision -- between two mappings that write nothing at
  all, `resolve` refusing both. A check that inverts on the second instance
  of a thing is worse than one that fails on the first, since the first
  instance is when someone is looking. The identity of a preview-only mapping
  is its `preview_path`, and the write-race check simply has no business
  counting a mapping that never writes.

  The remaining two are the shapes worth recognising because nothing is wrong
  yet. `probe._is_mapped("")` became `True`: the empty key joined the claimed
  set, which put the empty *stem* in `stems` too, and no real ASCCONV key
  splits to an empty stem -- so nothing is skipped today and the reason it is
  safe is a fact about key spelling rather than anything the function says.
  And `build.stored_display` was saved by accident: it returns early on
  `mapping.choices`, so it never reaches the key. A keyless mapping *without*
  choices would have gone straight through it.

  This is the sibling of the round-5 widening bug -- a scoping rule enforced
  in the table and not in the thing that edits the table is enforced nowhere
  -- with the sweeps standing in for the editor. The discipline it argues for
  is mechanical: after widening a `Mapping` field, grep every reader of that
  field and ask of each one what it does with the new value, rather than
  auditing the call sites the feature happens to traverse. `grep -rn
  ascconv_key src/ tests/` less the table's own definitions is 49 lines, and
  the four that mattered are not the four a reading of the feature suggests.

  **Only the whole suite finds this, which is the concrete case for the rule
  that says to run it.** The mapping's own three tests passed, and were
  falsified three ways -- wrong code, swapped labels, writer stops refusing --
  all of which exercise the preview side the feature added and none of which
  touch a generic sweep in another part of the test file. Falsification proves
  the test you wrote works; it says nothing about the tests you did not run.
- **`clean` refuses a finding whose scan time moved, and that costs twelve
  readings across the two rounds.** The rule requires that the console
  recomputed *nothing*, which is deliberately stricter than the question
  being asked: a sequence deriving its scan time from what was written is
  the console doing its job, and `lScanTimeSec`/`lTotalScanTimeSec` are the
  two fields `Manifest.stale` already names as derived. Twelve findings were
  excluded for those two fields alone, nine distinct (key, label) pairs --
  `alFree[1]` -> `Mode. Bipolar` on the ZPL EPSI, `alFree[20]` ->
  `Imaging Dummy TRs` on `ep2d_bold_mgh`, four `Mode:`/`EPSC.` readings on
  `ZPL_RG_EPSI_FID_v1h`, and `alFree[10]` -> `Measurements` on all four eja
  donors independently -- that last one since **withdrawn as wrong**, for
  the reason the entry below gives. It is the only one of the 14 that did
  not survive, and it was agreed on by more donors than any other.

  **They needed no scanner time, and the instrument is a second property
  rather than a looser `clean`.** The worry `clean` encodes is that a
  recomputation might be what moved the printed label. That worry does not
  reach the derived scan times, and the reason is directional: a scan time is
  computed **from** the acquisition and nothing is computed from it, so a
  probe that lengthened the scan caused both the printed change and the new
  time. `Finding.attributable` is `clean` with exactly that allowance, and
  `probe.TERMINAL_DERIVED` is the pair it permits.

  Measured over rounds 4 to 6 it admits **18 findings across 14 distinct
  (key, label) pairs**, every one with a single entry in `printed` -- not
  merely in `own_printed` -- and every one storing a plain number, so none
  needed `choices` and none printed a value the console could not name. 13
  landed as new mappings and one completed an existing scope: round 5's
  `Imaging Dummy TRs` on `ep2d_bold_mgh` joins the two MGH siblings round 6
  landed, so that mapping now names all three. **Twelve of the thirteen
  stand**; the eja `Measurements` was withdrawn, and the entry below is the
  reason it is worth reading before trusting any of the others.

  `clean` is deliberately **unchanged**. Every clean finding is attributable
  and the reverse does not hold, which a test pins in both directions -- a
  second property that turned out to be a synonym for the first would be
  worth nothing. `TERMINAL_DERIVED` is also deliberately *narrower* than
  `DERIVED_KEYS`, which names `dRefSNR` and the image scale factor too:
  those are equally recomputed and not shown to be terminal, and admitting
  them changes nothing, since the scan times are the only derived keys any
  probe has moved.
- **A controlled edit shows that an element *drives* a label, not that it
  *is* it, and the eja `Measurements` is where that cost a mapping.**
  `sWipMemBlock.alFree[10]` was landed against `Measurements` on four eja
  sequences: the probe wrote 1 -> 0 on each and the printed `Measurements`
  followed, 1 -> 0, alone and with only the derived scan time recomputed.
  That is as clean as this method gets, and the mapping is **wrong**.

  `Keto MRS`'s `eja_svs_mpress_ws_rACC` holds `alFree[10] = 1` and prints
  `Measurements = 9`. The only eja element on that scan holding a 9 is
  `alFree[46]`. Checking the four donors says why nothing caught it: every
  one held `alFree[10] = 1` **and** `alFree[46] = 1`, printing 1, so the
  probe could not separate "this is the value" from "this zeroes the display
  of something else". Every donor sat on the single value where the two
  readings agree.

  This is the value-coincidence trap already recorded for `alFree[13]` and
  `alFree[17]`, met from the other side. There the risk was reading a
  mapping off a number that merely matched; here a *controlled edit*
  produced the same ambiguity, which is the more dangerous version, because
  a controlled edit is what this file treats as settling the question. The
  guard that fits is the one that caught it: **a probe donor whose element
  and its neighbours all sit at 1 distinguishes nothing**, so prefer a donor
  where the printed value is not 1, or ask a second value.

  `alFree[46]` is now a strong hypothesis and is deliberately not landed: 9
  matching 9 on one scan is a value coincidence, which is the evidence this
  file forbids mapping from. It needs a probe.

  **Round 7 ran that probe and both halves came back.** `PROBE_MEAS` put the
  two elements into one archive on a donor where they *differ* --
  `alFree[10] = 1` beside `alFree[46] = 9`, printing 9 -- so neither answer
  depends on the other. Writing `alFree[46]` 9 -> 8 moved the printed
  `Measurements` 9 -> 8 with only the derived scan times recomputed; writing
  `alFree[10]` 1 -> 2 printed **nothing at all**. So `alFree[46]` is the
  value, `alFree[10]` is blind on this sequence, and round 6's withdrawal was
  right for a better reason than the one it was made on.

  **The mapping still needed a gate, and the corpus is what said so.** Landed
  bare it would have been wrong on more scans than it was right on: six eja
  scans hold `alFree[46] = 9` and print `Measurements = 1`. The explanation is
  not a second element but the row's own *visibility* -- this `Measurements`
  is printed on the Sequence card only while the sequence runs its
  water-suppression flip-angle loop. Over 38 corpus eja scans the row is
  present on exactly the 2 printing `Debug loop type: WS FA` and absent on all
  36 printing `None`, six of which hold a stale 9. `Mapping.when` carries the
  gate as `sWipMemBlock.alFree[4] = 6`.

  `alFree[4]` is `Debug loop type` itself -- 1 is `None` on 36 scans and 6 is
  `WS FA` on 2, with nothing against. It is used as a gate and still **not
  mapped**, for the reason the entry below already gives: deleting it prints
  blank and nothing says what the blank means. A `when` clause needs the
  field to be readable, not to be a mapping.

  The general lesson is the sharper half. The first corpus check of this
  mapping read `Measurements` from whichever section came first and reported
  `alFree[10]` agreeing on 33 of 34 scans against `alFree[46]`'s 31 -- which
  would have re-landed the withdrawn mapping on the strength of a bug. The
  two rows are different parameters, exactly as the `Sequence` card entry
  says, and the disagreement vanishes when they are read per section. **A
  label that prints on two cards must be read from the card that owns it,
  and a corpus tally that outvotes a controlled edit is the tally to
  distrust.**

  One decoder consequence is worth knowing. `Finding.attributable` requires a
  single entry in `own_printed`, which is keyed by *(section, label)* -- so
  this finding, whose one label printed on `Sequence - Common` and
  `Sequence - Special` together, scores two and is not attributable. Every
  TR control in every round scores three to five the same way. The property
  is counting printed *rows* where it means printed *parameters*, so it
  under-admits any label a scan prints on more than one card; it has never
  over-admitted, which is why this has cost nothing so far.

  **What found it was the self-drive sweep**, and only once a preference
  rule made the mapping reachable. While the general `lRepetitions` mapping
  and this one both matched, `resolve` refused the ambiguous label and the
  driver wrote nothing, so the defect sat latent -- the decode path was
  already wrong, since `display` takes a mapping and never sees the
  ambiguity. A mapping that is unreachable is not thereby harmless, and the
  thing that makes it reachable will not be the thing that notices.
- **One sequence's own versions renumber the block, which until now was a
  risk rather than an observation.** `ZPL_RG_EPSI_FID_v1h` reads
  `alFree[30]` as `EPSC. Num: Slic`; `ZPL_RG_EPSI_FID_v2e` reads the same
  index as `T2Prep. Echo time`. Both were confirmed by controlled edit, one
  round apart. `Mapping.builds` exists for exactly this and the entry on it
  says a later release "is free to renumber `alFree` indices ... and nothing
  in the protocol would announce it" -- here that has happened, between two
  builds of one sequence, and the only thing separating them is that the
  version is in the binary name and so already in `sequences`. A family
  whose versions are *not* spelled apart that way would have silently
  decoded one as the other.
- **Two findings on one card, both refused, because a single transition
  cannot say what kind of parameter it is.** `NoiseSensitivityMap`'s
  `alFree[5]` and `alFree[7]` each hold 11, were each written 9, and each
  moved its own printed row from `Off` to `On` -- `Condition number` and
  `coil channel reordering`. Both are clean by every rule the decoder has.
  Neither is mapped, because 11 and 9 are not 0 and 1: the pair could be a
  two-value enum, or a number whose row displays a derived Off/On, and one
  transition does not separate those. A third value on either element
  settles it in one scan.

  The shared 11 is worth noting as a decode hazard rather than a finding:
  two elements moving `11 -> 9` and printing the same words looks exactly
  like one probe being attributed twice, and the donor really does hold 11
  in both. Check the donor before concluding a decoder is misattributing.

  **Round 7 asked the third value and killed the threshold.** `PROBE_NSM2`
  wrote both elements `11 -> 13`, on the far side of the template from round
  6's 9, and **both printed `Off` -> `On` again** -- clean and attributable
  on each. A monotone threshold cannot do that: 9 and 13 sit on opposite
  sides of 11, so no cut-off admits both and excludes 11. What is left is
  that **11 is a sentinel meaning `Off`** and the two other values are simply
  not it.

  That is a real narrowing and it is still not a mapping, which is the point
  worth keeping. `choices` is a value-to-name table, and the evidence names
  one value for `Off` against an open set for `On` -- writing it as
  `(("Off", 11), ("On", 9), ("On", 13))` would invent a vocabulary, since
  nothing says 12 or 0 is either. The corpus cannot help: `alFree[5]` and
  `alFree[7]` are `11` on both corpus scans and nothing else, so every value
  that prints `On` is one a probe put there. Two elements, two rounds, four
  probes, and the honest answer is a sentinel and an unknown alphabet.
- **A lander that dedupes on (key, label) silently narrows a scope.**
  Round 6 confirmed `alFree[20]` -> `Imaging Dummy TRs` independently on
  `ep2d_se_sms_mgh` and `ep2d_diff_mgh`, each with its own TR control --
  and the sweep keyed its new-mapping dict on the pair, so the second
  donor was dropped and the mapping landed naming one sequence. The
  evidence was *stronger* than what got written, which is the direction
  that does not announce itself: an over-claim trips a test, an
  under-claim just makes the driver refuse a sequence it has earned.
  Same tool, same class of bug as round 5's `fastestmap` over-claim, so
  treat scope as the thing to re-read after any automated landing.
- **The first successful widening of a `sWipMemBlock` mapping, and the guard
  it immediately needed.** The rule is that a mapping stays scoped to one
  sequence until a controlled toggle runs on a second; `Averaging` is the
  entry that failed that test, refused by the scanner on
  `tfl_mgh_epinav_ABCD`. Round 5 ran the toggle the other way and it passed:
  `FFT scale factor` and `Physio recording` now name `cmrr_mbep2d_diff`
  beside `cmrr_mbep2d_bold`, on a controlled edit rather than on the two
  sequences agreeing about what they already store.

  Automating that widening is where it went wrong. A sweep that widens on
  (index, label) alone extended CMRR's build-gated `Excite pulse duration`
  onto `fastestmap`, which shares the index and the label and nothing else --
  handing an unrelated binary a `CMRR_R017` gate. Widen only within a
  card-sharing *family*; anything else gets its own entry. This is the
  no-global-meaning rule being violated by the tooling written to apply it,
  which is worth noticing as a class: a scoping rule enforced in the table
  and not in the thing that edits the table is enforced nowhere.
- **`clean` tests attribution, not whether the console accepted the value.**
  It asks that exactly one printed label moved, that the write survived and
  that nothing was recomputed -- and an out-of-range write satisfies all
  three, because the row really did change and `Invalid` is a change. Four of
  round 6's 51 clean findings printed something the console does not name:
  `Grad. rev. fat suppr.` and `Triggering scheme` on `cmrr_mbep2d_se` both
  went to **`Invalid`**, `PCASL Options` to **`Choice 4`**, and
  `Debug loop type` to **blank**. So `clean` is necessary and not sufficient,
  and a landing sweep needs a second screen on the *printed* value.

  Two of the four still carry real information, which is why the screen has
  to be a judgement and not a filter. The SE readings say `1 = Disabled` and
  `1 = Standard` on that sibling, so both mappings widened and
  `Grad. rev. fat suppr.` gained the `Disabled` choice its diff-derived entry
  lacked -- the *attribution* is confirmed by the row moving, and only the
  new value is illegal. The other two are dropped: `Choice 4` is the console
  having no name for the value, and the blank is what round 5 already refused
  to interpret.
- **A sweep must not land an enum as a number, and one reading of `Invalid`
  is why.** Round 5's lander wrote four enums as plain numeric mappings,
  which would decode `3` where the card prints `Online`. Three were
  hand-written with `choices` instead and the fourth left out. The one that
  matters is `Grad. rev. fat suppr.`: the template holds 2 and prints
  `Enabled`, the probe wrote 3, and the card printed **`Invalid`** -- so 3 is
  out of range rather than a third choice, and an automatic landing would
  have written `Invalid` into the table as a value. Whether a second reading
  is a choice or an out-of-range value the console labels is a judgement no
  sweep should make, and it is only visible because the console prints
  something rather than refusing. `Debug loop type` is left unmapped for the
  neighbouring reason: it prints *blank* when the assignment goes, and
  nothing in the return says what the blank means.
- **Run several archives per trip; they are independent and scanner access is
  not.** Round 3 sent three -- a continued CMRR sweep, the ABCD vNav, and a
  46-element spectroscopy card with nothing mapped -- 106 probes over 117
  scans, all returned with nothing greyed out. Separate archives rather than
  one multi-program file, because a generated multi-program archive is
  untested and a program that fails to build takes its whole program with it.
  That also lets one archive carry real risk: the spectroscopy donor was the
  one that might have gone inconsistent on being moved into a new program,
  and the other two were unaffected by the question.

  Round 5 took it to **seven archives, 235 probes over 242 scans**, all
  returned with nothing greyed out, and that is where the per-archive TR
  control earned its place: every archive carries one probe on a parameter
  already mapped, so a card showing nothing can be read as "this sequence
  derives these" rather than as "the write path failed for this donor". All
  seven held and printed. Without it a wholly negative archive is
  uninterpretable, which is the state `ep2d_bold_mgh` came back in at 8
  refusals out of 11.
- **`outbound/probe_*/` holds each round's archives, manifests and build
  script**, gitignored like the rest of `outbound/`. The manifest is what
  decodes a return weeks later and travels with its archive, so `from_json`
  re-points at the archive beside it when the recorded path no longer
  resolves.

**Both queued leads are answered, and both are negatives.** They were
recorded here on 2026-09-26 as things the archive stores that no label
explained, and round 7 asked each one directly.

- **Bit 15 of CMRR's `alFree[0]` prints nothing.** It is set on exactly one
  corpus scan (`rfMRI_REST_MULTIECHO_MAGPHASE_PA`, `cmrr_mbep2d_bold`, build
  `R017 nxva60a/main r/91b106c1e`), in two `Frederick_P2` programs that have
  no PDF -- so nothing could name it from the corpus. `PROBE_BIT15` set the
  bit on a `cmrr_mbep2d_bold` donor (`4609 -> 37377`), the word held, and
  **no printed row moved**. The scan name suggests magnitude/phase output and
  that remains a hint rather than a label: what is established is that the
  Special card does not show this bit. It therefore stays unclaimed, and
  `test_a_flags_word_keeps_the_bits_no_label_claims` stays as it is --
  the note that mapping the bit would turn that test red on purpose is now
  moot.
- **`AutoAlign Reference` and `AutoAlign Region` are untouched**, and the
  half of that entry which *could* be checked without scanner time was, with
  the result recorded under "Coupled parameters must move together": the 71
  printed `Head` readings store the same `ucAARefMode`/`ucAARegionMode` pair
  as `---`, so there is no bare `Head` code to recover by pairing. The
  follow-up that hypothesis produced -- `ucAAMode` -- was probed in round 7
  and refuted. No export prints either `Preview` label, so both remain
  console-summary codes with no printed form.

The shape worth keeping from this pair: **a queued lead is a question, and a
question's answer is as often "nothing" as it is a mapping.** Both of these
were written as leads because a stored value had no explanation, and in both
cases the explanation is that the console does not print it. That is a
result the console direction cannot produce at all, and it costs an archive
to get -- which is the argument for writing it down here rather than
re-deriving it next round.
#### Reading an archive out

`spt archive <file.exar1>` is the reading half, where `exar`
is the writing half. `exar/inspect.py` reads the low-level facts -- the
sequence binary and its owning tree, the `Preview` map, the slice geometry, a
prescription link, the folder tree -- composing `archive`, `ascconv` and
`geometry`, and establishes nothing new about the format beyond the three
observations below. `analysis/archive_view.py` is the adapter on top of it:
`as_protocol`/`describe`/`card_view` assemble those facts into a
`model.Scan`/`model.Protocol`, the same classes a parsed PDF produces, so
`list`, `sequences` and `check` take an archive wherever they take a PDF
through `archive_view.as_protocol` without the caller knowing which.
`card_view` -- an archive's parameters under the cards a printout would show
them on -- lives here rather than in `exar/inspect.py` because it needs
`analysis/generate/mappings.py`'s `MAPPINGS` table, which is domain knowledge
about what a printed label means, not a fact about the file format. The two
used to be one module, independently re-deriving the `sequences.identify`/
`flatten.flatten_sections` call a PDF-derived scan already makes inside
`model.Scan.to_dict` -- a low-level/high-level split enforced now by
`tests/test_layering.py`, which fails if anything under `exar/`, `extract/`,
`layout/` or `profiles/` imports `analysis` again.

- **Where a stored field has a printed label, show the label.** ASCCONV is
  the protocol's ground truth; the printout is the version an operator acts
  on, and its labels are what the console lets someone change. Per the
  protocols' owner, a view meant for a person therefore names `TE 2`, not
  `alTE[1]`, and does not repeat the assignment beside it -- before this an
  archive `diff` reported every edit twice, `Remeasure: 20 | 19` and then
  `sWipMemBlock.alFree[9]: 20 | 19`. `archive_view.unlabelled_ascconv` is
  the raw section less what the cards say; a probe report writes
  `TE 2 (alTE[1])`, key second. The `archive` document's `ascconv` tree stays
  whole, because it is the record of the file, with `cards` beside it.

  Hiding a field is where a difference can be lost, so three things stay
  raw. A field whose mapping does not *apply* here: the Preview prints
  `Grad. rev. fat suppr.` on the 2016-17 HCP builds as well, and
  `alFree[25]` is verified only on CMRR R017. An `[*]` array whose elements
  disagree, since the label shows the first. And a flags word's unclaimed
  bits, as `<key> (unlabelled bits)` -- `Frederick_P2`'s multi-echo
  mag/phase scan sets bit 15 of CMRR's `alFree[0]` and no mapping names it.
  `display` carries twelve significant figures for the same reason: a label
  that stands in for an assignment must not be the lossier of the two.

  The same rule applies to *values*. `Preview` is keyed by the printed label
  but often stores a choice as a console code -- `Gradient Mode` `107` for
  `Fast`, `AutoAlign` `6148` for `Head > Brain`, about 2500 readings over the
  corpus -- so `archive_view.legible_preview` substitutes the decoded choice
  wherever a mapping has one, in the Preview section and the cards alike
  (they must agree, or the flattened view reports a conflict). It took an
  archive's diff against its own printout from 21141 to 19088 differences.
  Codes no mapping decodes remain: `AutoAlign Reference`/`Region`, and
  `AutoAlign` at `---`, which is deliberately unmapped.
- **`tree` is the command that answers "what is in this file", and its output
  has to be paste-able into the next one.** `exar/tree.py` draws the folder
  tree the way unix `tree` draws a directory. It is built by inverting
  `directory_parents` rather than by reading `directory_children` downwards,
  and that is the whole of its correctness argument: the two maps agree on
  every corpus archive, but only the upward one is what `path_of` walks and
  therefore what `--program` and `--scan` resolve against. A tree off the
  downward map could print a path no command would accept, on a file where
  nothing else disagreed. Directories and protocols are sorted by name, since
  store row order is not known to be the console's display order; a
  protocol's steps are *not*, because running order is meaningful -- that
  asymmetry is the one thing in the renderer worth a test.
- **A tree drawing read back by indentation alone passes on a broken
  renderer.** The obvious test -- re-parse the drawing, recover each line's
  depth from its prefix width, compare to the tree -- is satisfied by a
  renderer that gives *every* child the branching connector, because the
  indentation is unchanged while a trunk now runs past the last child. It was
  found by mutating the renderer rather than by reading the test, and the fix
  is to ask what the connectors mean against the drawing itself: a closing
  connector says no sibling follows, a trunk at some depth says an ancestor
  there still has one. Checking that against the *tree* instead would just
  mirror the code being checked.
- **Names contain `/`, and `examples/` never showed it.** The address
  grammar was built on "no scan or protocol name contains `/`", true of every
  shipped file and false of the whole-scanner export
  `archive/P1/Investigators20260918.exar1`, which holds `TIB/FIB ROUTINE`,
  `TIB/FIB ROUTINE METAL SUPRESSION` and `SSIP_NOEXPIRATION 6/2022`. Joined
  naively each reads as one level deeper, so the protocol was listed in
  refusals and could never be named -- found by a user's `re:` pattern
  printing it, not by any test. `paths.join` writes an in-name `/` as `\/`
  and `paths.split` inverts it exactly; **every** path string built from
  components must go through `join`, since `archive_view` stores scan paths as
  strings that `cli._path_components` splits back, and one naive join
  anywhere reintroduces the extra level. A printout's header path is the
  other spelling -- backslash-separated, so a `/` there is already part of a
  name -- and is recognized by a backslash that is not part of a `\/`
  escape. `paths.py` sits at the top of the package because `exar/` builds
  paths and may not import `analysis`. The `tree` drawing escapes too, which
  is what keeps its promise that what it prints is what `--program` accepts.
- **Reading an archive raises `sqlite3.DatabaseError`, which no caller was
  catching.** An `.exar1` is a SQLite database and a PDF is not, and several
  corpus directories hold both under one stem, so pointing a command at the
  wrong one is easy -- and it reached the terminal as a traceback saying
  "file is not a database". `cli._read_archive` converts it to a `ValueError`
  with a sentence, which every call site already caught beside `OSError`.
- **Reading an archive that does not exist used to *create* it, and the
  damage looked like corpus corruption.** `sqlite3.connect` makes an empty
  database at a path that has none, so `store.read` on a mistyped or
  wrongly-joined name left a 0-byte `.exar1` behind and then failed several
  layers up with `archive declares no branch` -- a statement about the
  contents of a file the caller had just created, and one that says nothing
  about the actual mistake.

  Inside `examples/` that is worse than a bad message. The stray is found by
  the same globs the real archives are, so the next sweep reads it and the
  symptom is a corpus archive that has gone to zero bytes. It was diagnosed
  that way on the way to writing this entry, complete with a wrong conclusion
  that a file had been lost -- the real archives were in subdirectories
  (`examples/XA60/Frederick_P2/Frederick_P2.exar1`, not
  `examples/XA60/Frederick_P2.exar1`), tracked and intact, and the bare name
  had been read off a `path.name` listing. **A listing that prints only the
  basename is the trap**, since two corpus archives genuinely differ only in
  their directory.

  `store.read` now refuses a path with no file (`FileNotFoundError`) and a
  path naming a directory (`IsADirectoryError`) -- both `OSError`, which the
  CLI already handles -- and opens the connection **read-only** through a
  `file:...?mode=ro` URI so sqlite cannot create or modify whatever it is
  given. The URI goes through `pathlib.Path.as_uri` rather than string
  concatenation, several corpus archives having spaces in their names. All 59
  corpus archives open that way, which is what makes the flag safe: `mode=ro`
  cannot open a database whose rollback journal needs recovery, so the sweep
  passing is evidence that none of them is in that state. The wrong-file-type
  message above is deliberately still reachable, and a test holds it so the
  existence guard cannot swallow it.

- **ASCCONV spells an array index two ways, and the second one is easy to miss.**
  `alTE[0]` is the usual spelling; the corpus also carries
  `sDiffusion.sFreeDiffusionData.sComment.0`, a bare digit as a path component
  -- 2214 assignments over that one key family and the only such component in
  1031 scans. A tokenizer built on the bracketed form alone parses 99.8% of the
  corpus and silently declines the rest, which is why the nesting test counts
  leaves against the flat table rather than spot-checking keys.
- **An array node is a map as well as a sequence, so its indices cannot be JSON
  list positions.** `sSliceArray.asSlice.__attribute__.size` sits beside
  `sSliceArray.asSlice[0].dThickness`; `__attribute__` is the only non-index
  member anywhere in the corpus (30029 occurrences) and a test asserts that
  rather than the code assuming it. Indices nest as decimal *string* keys,
  which also handles the sparseness -- `alTE` declares `size` 256 and defines
  twelve elements -- where a list would pad 244 nulls or close the gaps and
  renumber. The two key spaces cannot collide: a member name must start with a
  letter or an underscore.
- **`tSequenceFileName`'s prefix is the archive stating who supplied the
  sequence.** `%SiemensSeq%\gre` against `%CustomerSeq%\cmrr_mbep2d_bold`. That
  is Siemens writing it, so it has the same standing as VB17A's printed
  `SIEMENS:`/`USER:` owner and is carried into the catalog as two more
  `stock_owners`/`third_party_owners` spellings rather than translated into
  VB17A's -- an evidence line should quote what the file says. Verified over
  1031 scans in 31 archives: no binary appears under both prefixes, every
  `%SiemensSeq%` binary the catalog knows is one of its Siemens kernels, and
  every `%CustomerSeq%` binary it knows matches a third-party signature. It
  matters most where the printout is weakest -- a Numaris/X page prints the
  kernel (`epfid`) where the archive prints the sequence file
  (`cmrr_mbep2d_bold`), so on `Potpourri_P1` the archive resolves all 18 scans
  where the PDF leaves four `?`. Do not read the prefix as identifying *which*
  sequence: like `sequence_owner`, it says the sequence is not Siemens', not
  whose it is.
- **The archive has no cards, so a scan read from one prints no Special
  card.** What a page splits into Routine, Contrast and Geometry is a property
  of the page. `archive_view.scan_from_step` therefore emits one section,
  `Preview`, and `sequences.special_keys` finds nothing in it -- which is
  correct, not a gap:
  the binary and the stated owner are the two signals an archive carries, and
  they are enough. It does mean the PDF-shaped view of an archive is the
  console's ~40-parameter summary, not the several hundred a page prints, so a
  policy written against a printout mostly misses. The complete set is the
  `ascconv` tree.
- **`lTotalScanTimeSec` reproduces the printed `TA`**, exactly, on every
  corpus scan that stores one. It is absent rather than zero on the
  one-second setter scans, which is why `Potpourri_P1` totals 51:51 from the
  archive against 51:55 from the printout -- four scans the console omits.
  It is a *derived* field the console recomputes, so a protocol this package
  has patched carries a stale one until a scanner reopens it.
- **`as_protocol` must build `flat` with `flatten_sections`, not as a
  key-to-value map.** The comparison is the only consumer of that view and
  reads each entry's `value` and `conflict`, so a bare string raised
  `AttributeError` and *no* archive could be diffed at all -- for as long as
  archives have been accepted, and invisibly, since `list`, `sequences` and
  `summary` all pass `need_flat=False`. Nothing an archive produces can
  conflict, cards being a property of the page, and the test asserts that
  rather than assuming it.
- **A capability added to `_load_protocol` does not reach the subcommands'
  parsers.** Archive support was added there once and every caller inherited
  it -- including two whose parsers were never given the option that makes it
  usable. `diff` and the two `vocab` actions refused a multi-program archive
  by naming `--program`, a flag they did not define, so a backup was a dead
  end with no way out. They take two inputs, hence
  `--left-program`/`--right-program`.
  `test_every_subcommand_that_takes_an_archive_can_choose_its_program` reads
  the invariant off each subcommand's own help, so it also keeps that help
  honest: both were claiming "a PDF or JSON" while accepting archives.
- **`by_element` and `by_object` are built once per archive, and that rests
  on `instances` never being edited.** They were properties that rebuilt a
  dict over every live instance on each access, and `label_of`, `steps_of`
  and `path_of` read them once per node. On the corpus that costs nothing;
  on the 97 MB whole-scanner export it rebuilt a 31 000-entry dict 21 849
  times to choose one protocol, and a `diff` of one scan took 38 s, 28 of
  them in that loop. `Archive._index` now caches each index, which took the
  same `diff` to 8 s.

  It is safe because nothing edits `instances` after `from_container`:
  `duplicate_step` writes the `Instance` *table* and callers read the
  archive again, and `replace_content` edits an `Instance` in place, which
  the index sees because it holds the objects themselves. The cache is keyed
  on the dict's identity and size anyway, so replacing or growing it
  rebuilds rather than serving stale entries -- but **replacing an entry
  under an existing key would not be noticed**, so code that starts editing
  `instances` must clear `_indexes`. The index is a `MappingProxyType`
  because every caller now shares one: a write through it raises instead of
  corrupting every later lookup.

  Two hotspots of the same shape remain, measured on that same `diff`:
  `Archive.document` JSON-decodes a node's content on every call (34 535
  decodes, 2.4 s), and `read_ascconv` re-parses a protocol's ASCCONV block
  about 440 times per scan through `archive_view` (2.7 s of regex). Content
  documents *are* replaced on edit (`replace_content`), so a cache there
  must be keyed on the content hash, not on the node.

### Code Formatting

```bash
# Format code with black (line length: 99)
black .

# Sort imports (configured to match black)
isort .

# Spelling; config in pyproject skips examples/ and the golden snapshots,
# and allows TE and TR, which are parameter keys rather than typos
codespell

# Check specific file
black --check src/siemens_protocol/layout/sections.py
```

CI runs all three together under `shell: bash`. That is deliberate: a multi-line
`run` block uses pwsh on Windows, where a native command sets `$LASTEXITCODE`
without halting, so only the last line would decide the result.

### Building and Distribution

```bash
# Build package
python -m build

# Install locally
pip install .
```

## Important Constraints

### Code Style (NON-NEGOTIABLE)
- Write code that is clean and modular
- Prefer shorter functions/methods over longer ones
- **Every routine must have a numpydoc-style docstring** (Parameters, Returns, and any other
  relevant sections). When you modify a routine, re-read its docstring and verify it still matches
  the code — parameter names, types, defaults, return values, and raised exceptions. Fix any
  drift as part of the same change; a stale docstring is a bug.
- **Every function must have type annotations** for all arguments and for the return value
  (use `-> None` when nothing is returned). Applies to new code and to any existing function
  you touch.

### Python Version
- **Minimum**: Python 3.10
- **Maximum**: Python 3.14
- Uses modern Python features (f-strings, type hints)

### Data Formats
- Input: PDF files
- Output: json files

## Key Design Patterns

- `Design.md` says XA60 exports are scrambled CID needing OCR. Every current example
  (all three releases, 19 files) has a clean native text layer with a printable ratio
  of 1.0, so none takes the OCR path. The fallback is built and tested; exercise it
  with `--ocr always`, not by "fixing" it. Under forced OCR it recovers most but not
  all scan names — tesseract sometimes fails to read a protocol path outright.
- Version discriminators must match the exact release number (`VA30`, `VA60`), not
  `VA\d\d`. Every profile that scores at all is a detection candidate, so an
  overlapping pattern yields a *confident* wrong answer rather than an ambiguous one.
- XA30 and XA60 are both Numaris/X and share a header grammar verbatim; it lives in
  `profiles/numaris_x.py`, and each release module supplies only its discriminator.
- Every header label a release prints must be declared in `header_labels`. Each field
  takes the text up to the *next declared label*, so an undeclared one is absorbed by
  the field before it together with everything after it — a silent corruption, not an
  empty field. Spectroscopy's `VoI:` swallowed the SNR and sequence binary this way.
- Watch for labels with no preceding word boundary. VE11C prints `mmPAT:` *and*
  `mmRel. SNR:`, so neither pattern may start with `\b`. This has now bitten twice.
- The contents page is front matter *wherever it sits*: VE11C and Numaris/X lead with
  it, VB17A appends it. Detect it by its "Table of contents" heading, never by position,
  or a trailing one is read as the last scan's parameters. It is also front matter for
  *however many pages it runs*: a protocol with enough scans overruns the page and the
  rest carry entries with no heading, so the heading alone is a rule about where the
  listing starts, not where it ends. `in_contents_listing` runs it to the next header
  box, since every scan opens with one and a page without one can only continue what
  came before it. Ahead of the first scan a spill joins the front matter either way,
  which is why the two VE11C exports that spill parse correctly and this hid; on VB17A
  the spill is handed to the last scan, whose sections then include another scan's name.
- VE11C prints no version string of its own, only the scanner model, so it is identified
  by rejecting every other release. Adding a release means adding a rejection there too.
- VB17A wraps a long label onto a second line at the *same* pitch as an ordinary row,
  with the value on the first line, so no gap marks the continuation. Capitalization
  does (`lowercase_continues_label`), since these exports capitalize a label's first word.
- Batch output mirrors the input tree rather than flattening it: `examples/` holds the
  same protocol under two release folders, and flattening onto base names silently
  overwrote one with the other. Golden snapshots are keyed `<VERSION>-<stem>.json` for
  the same reason.
- Font size/weight are trustworthy only on native pages (`Row.has_font_metrics`).
  Section titles are detected by x-outdent, which survives OCR; row gaps do not.
- The label/value boundary cannot be a fraction of `x_max`, because `x_max` is a
  *maximum*. One value wide enough to overhang its column -- the sampling-table
  file name a spectroscopy sequence prints on its Special card,
  `PE Samp EPSI | SegsGS_216x108_...dat` -- pushed `value_x` right of the value
  cell itself, and then every value on that page read as label text: the first
  such row became a section title and the rest hung off it with empty values.
  This is why `columns.value_origin` measures where the values actually start
  (the densest cluster of left edges right of the labels) and caps the boundary
  there. It affected VE11C and XA60 alike -- the difference the user saw was only
  where the page break fell. The floor at `value_origin_min_ratio` is what keeps
  a repeating group's indented labels from being read as the value cell.
- A collapsed value column is invisible in a spot check, because every reading is
  still *there*, glued onto its own key. What makes it visible is the valueless
  rate: `test_a_scan_is_not_mostly_parameters_without_a_value` holds every scan
  under 15%, where the healthy worst case is 4.7% and the broken scans ran 21-30%.
- `diff` already aligns scans with `difflib` over *normalized* names, not by
  position: an inserted or deleted scan leaves the rest synced and is
  reported as such, and case, punctuation and spacing fold away first. Do not
  rebuild it. Two things it does not do -- express a move, which comes back
  as a delete plus an insert; and test a `replace` block's pairing, which it
  zips positionally, so a rename adjacent to an insertion mis-pairs and
  `Aging_SZ_SPICE`'s `dMRI_dir20_Low-b_DTI_LongTE` is paired with
  `dMRI_dir64_MGH_AP_LongTE` on position alone.
- `diff`'s exit status is `ProtocolDiff.differs`: a substantive parameter
  difference *or* a scan on one side only. A renamed scan is deliberately
  excluded -- it is matched, both spellings are in the report, and counting
  it would fail every check on a protocol whose scans were renamed between
  releases.


## Style Conventions

Key points:
- Use Black formatter with 99-character line length
- Follow NumPy docstring format — see the mandatory docstring and type-annotation rules under
  [Code Style (NON-NEGOTIABLE)](#code-style-non-negotiable)
- Keep changes focused on specific issues/features


## VERIFICATION PROTOCOL (execute before returning control)
- Re-read the full original task specification.
- For each stated requirement: test it, confirm it works, and state the evidence.  Do not self-report "done" without executing the actual check.
- For each implicit quality bar (error handling, edge cases, formatting): apply the same standard.
- If something fails: fix and re-verify from scratch. Do not patch and assume.
- After 3 full fix-verify cycles with a persistent failure, stop and report the specific blocker with your diagnosis. Do not return broken work and do not loop silently.
- Only return control when every requirement has verified evidence of passing, or you've explicitly flagged what you couldn't solve and why.


## Model Delegation for Coding Tasks

For coding tasks, use your judgement to delegate work to a subagent running an appropriately lower-power model when the task doesn't need the full capability of the current model. For example: if you are Fable, delegate suitable tasks to Opus or Sonnet subagents; if you are Opus, delegate suitable tasks to Sonnet.
   
Model tiers for ANY delegated work - Agent-tool calls and Workflow-script `agent()` calls alike. Set the `model` parameter explicitly on every call; never omit it (omission silently inherits the session model):
- `haiku` - mechanical bulk work: renames, boilerplate, format conversion, log triage
- `sonnet` - default for well-specified implementation with clear acceptance criteria
- `opus` - genuinely tricky work: concurrency, subtle algorithms, adversarial verify/judge panels, gnarly debugging
- `fable` - rare; only when independence from your own context is the point (e.g. adversarial review of your own plan or a large diff). If you want to call a Fable sub-agent because the complexity of the task warrants it, ALWAYS check with me first - never spawn one unprompted.
   
When unsure between tiers, pick the cheaper and escalate on failure.
   
   
## Dynamic workflows (Workflow tool)

Applies to ALL sessions, any model. Dynamic workflows do not need to be avoided - reach for the Workflow tool when a task has 3+ independent parallelizable subtasks or would benefit from a pipeline/judge panel. Standing rule on opt-in: if ultracode is NOT on for the session (no "ultracode" keyword, toggle, or an orchestration request in my own words), check with me first - propose the workflow in one or two sentences with the rough shape and cost, and wait for my reply; my "yes" is the opt-in. If ultracode IS on, invoke directly.

**Agent models inside workflow scripts:** every `agent()` call MUST set the `model` parameter explicitly, chosen per "Delegating to sub-agents" above - with one tightening: NEVER use `fable` agents in a dynamic workflow, not even with approval. Only `haiku`, `sonnet`, or `opus`. If a Fable review is warranted, it happens AFTER the workflow completes, as a standalone Agent-tool call (ask first, per above) - never as a workflow stage.
