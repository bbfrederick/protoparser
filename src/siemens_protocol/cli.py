"""Command line interface."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import TYPE_CHECKING, Any, Iterator, Mapping, Sequence

from . import __version__, paths, timing
from .analysis import address
from .analysis.diff import diff_protocols, diff_scans, resolve_sections
from .analysis.flatten import conflicts
from .analysis.links import link_sets
from .analysis.listing import build_listing, render_listing
from .analysis.policy import PolicyError, PolicyReport, check_protocol, load_policy
from .analysis.report import name_mismatch_note, render_protocol, render_scan, section_filter_note
from .analysis.sequences import FLAGGED, SELECTORS, STOCK, THIRD_PARTY, UNRECOGNIZED
from .analysis.sequences import check as check_catalog
from .analysis.sequences import describe, identify_protocol, load_catalog
from .analysis.sequences import render as render_sequences
from .analysis.sequences import summarize
from .analysis.summary import build_summary, render_summary
from .analysis.vocabsuggest import suggest_aliases, verify_aliases
from .analysis.vocabulary import available, check, load_vocabulary
from .debug import write_debug
from .extract import TESSERACT_ENV
from .model import Protocol
from .pipeline import (
    OCR_ALWAYS,
    OCR_AUTO,
    OCR_NEVER,
    ParseOptions,
    ParseResult,
    parse_document,
)
from .profiles import REGISTRY
from .protocol_io import load_export

if TYPE_CHECKING:  # imported for annotations only -- reading an archive is
    # a heavier import than the PDF path needs, so it stays deferred at runtime.
    from .exar.archive import Archive, Program

#: Suffixes treated as PDFs when walking a directory.
PDF_SUFFIXES = (".pdf", ".PDF")

#: A backslash that is a printout's path separator rather than the escape
#: :func:`.paths.join` writes before a ``/`` inside a name.
_PRINTED_SEPARATOR = re.compile(r"\\(?!/)")

#: Suffix identifying an XA protocol archive.
#:
#: Matched case-insensitively on the input path, which is what lets the
#: commands that query a protocol take an archive wherever they take a PDF.
EXAR_SUFFIX = ".exar1"


def add_program_option(parser: argparse.ArgumentParser) -> None:
    """Add the flag that picks one protocol out of a multi-program archive.

    Only an archive needs it. A PDF export prints one protocol, and a backup
    taken at the exam (investigator) or region (folder) level holds several,
    so a command that accepts both needs a way to say which -- and refusing to
    guess is why :func:`_select_program` raises rather than taking the first.

    Spelled both ``--program``, Siemens' word, and ``--protocol``, this
    centre's: they name one level of the tree, so both are accepted and land
    in the same ``program`` attribute.

    Parameters
    ----------
    parser : argparse.ArgumentParser
        The subcommand parser to add the flag to.

    Returns
    -------
    None
    """
    parser.add_argument(
        "--program",
        "--protocol",
        dest="program",
        metavar="NAME",
        help=(
            "which protocol (Siemens: program) of an .exar1 archive to read, "
            "needed only when it "
            "holds more than one. As much of its path as it takes to name one: "
            "a bare name usually, 'Investigators (2)/Frederick/NAME' where two "
            "share a name. Prefix with 're:' for a regular expression, each "
            "/-separated part searched for in the name at its level: "
            "'re:^CMRR' ('archive' and 'tree' keep every protocol it matches)"
        ),
    )


def add_scan_option(parser: argparse.ArgumentParser, what: str) -> None:
    """Add the flag narrowing a one-file command to a single scan.

    Every command that reads a protocol takes one, because "answer about this
    scan" is the same request whichever question is being asked -- and the
    address grammar is already shared, so a scan reached by ``diff`` is
    reached the same way here. ``diff`` declares its own per-side pair
    instead, since two inputs need a scan named for each.

    Parameters
    ----------
    parser : argparse.ArgumentParser
        The subcommand parser to add the flag to.
    what : str
        What the command does, completing "restrict the ... to one scan".

    Returns
    -------
    None
    """
    parser.add_argument(
        "--scan",
        metavar="ADDRESS",
        help=(
            f"restrict the {what} to one scan: its name, a zero-based index, "
            "or as much of its path as it takes to name one. Add '#2' for a "
            "name the protocol uses twice. Prefix with 're:' for a regular "
            "expression, each /-separated part searched for in the name at its "
            "level, to keep every scan it matches: 're:MPRAGE', 're:^T1w_'"
        ),
    )


def add_side_program_options(parser: argparse.ArgumentParser) -> None:
    """Add the per-side flags picking a protocol out of a multi-program archive.

    The two-input commands need one flag a side rather than the single
    ``--program`` the one-input commands take, for the same reason ``diff``
    already spells ``--left-scan`` and ``--right-scan``: the two inputs may be
    two backups, or one backup twice, and a lone flag cannot say which
    protocol belongs to which side.

    Each is also spelled ``--left-protocol``/``--right-protocol``, for the
    reason :func:`add_program_option` gives.

    Naming a different protocol on each side of one file is a supported
    request, not an accident -- it is how two protocols of a single backup are
    compared -- so a caller must not reuse one side's parse for the other
    without checking the programs agree as well as the paths.

    Parameters
    ----------
    parser : argparse.ArgumentParser
        The subcommand parser to add the flags to.

    Returns
    -------
    None
    """
    for side in ("left", "right"):
        parser.add_argument(
            f"--{side}-program",
            f"--{side}-protocol",
            dest=f"{side}_program",
            metavar="NAME",
            help=(
                f"which protocol to take from the {side} .exar1 archive, needed "
                "only when it holds more than one and no scan address says "
                "which. As much of its path as it takes to name one, or 're:' "
                "and a regular expression matching exactly one"
            ),
        )


def add_release_option(parser: argparse.ArgumentParser, help_text: str) -> None:
    """Add the flag that forces a Siemens release profile.

    Spelled ``--release`` because ``--version`` on the top-level command
    reports the tool's own version, and one word meaning two unrelated things
    one level apart is a trap. ``--version`` stays as a hidden alias so
    existing scripts and habits keep working.

    Parameters
    ----------
    parser : argparse.ArgumentParser
        The subcommand parser to add the flag to.
    help_text : str
        Help for the visible spelling.

    Returns
    -------
    None
    """
    choices = ["auto", *REGISTRY.names()]
    parser.add_argument(
        "--release", dest="version", default="auto", choices=choices, help=help_text
    )
    parser.add_argument(
        "--version",
        dest="version",
        default="auto",
        choices=choices,
        help=argparse.SUPPRESS,
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser.

    Returns
    -------
    argparse.ArgumentParser
        A parser for reading, querying, comparing, and editing protocol files.
    """
    parser = argparse.ArgumentParser(
        prog="spt",
        description="Parse Siemens MR protocol PDF exports into hierarchical JSON.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"spt {__version__}",
        help="show the tool's version and exit",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    mcp_cmd = sub.add_parser("mcp", help="serve protocol tools over MCP stdio")
    mcp_cmd.add_argument(
        "--root",
        action="append",
        default=[],
        metavar="NAME=DIR",
        help="expose an input directory under an alias (repeatable)",
    )
    mcp_cmd.add_argument(
        "--output-dir", metavar="DIR", help="enable archive review and export in this directory"
    )

    diffusion_cmd = sub.add_parser(
        "diffusion", help="find embedded diffusion vectors and optionally export one table as DVS"
    )
    diffusion_cmd.add_argument("input", help=".exar1 archive")
    add_program_option(diffusion_cmd)
    diffusion_cmd.add_argument("--scan", help="one scan address (add #2 for repeated names)")
    diffusion_cmd.add_argument(
        "--json", action="store_true", help="include vectors and raw codes as JSON"
    )
    diffusion_cmd.add_argument("--out", help="write the selected table as a .dvs file")
    diffusion_cmd.add_argument(
        "--coordinate-system",
        choices=["xyz", "prs"],
        help="original DVS convention for an unknown stored coordinate code",
    )
    diffusion_cmd.add_argument(
        "--normalization",
        choices=["none", "unity", "maximum"],
        help="original DVS convention for an unknown stored normalization code",
    )
    diffusion_cmd.add_argument(
        "--force", action="store_true", help="replace an existing DVS output"
    )

    validate_cmd = sub.add_parser(
        "validate", help="check archive structure and characterized XA60 semantics"
    )
    validate_cmd.add_argument("input", help=".exar1 archive to inspect without repair")
    validate_cmd.add_argument(
        "--json", action="store_true", help="print machine-readable findings and coverage"
    )
    validate_cmd.add_argument(
        "--checklist",
        action="store_true",
        help="include console-observation records for scanner testing",
    )
    add_program_option(validate_cmd)

    roundtrip_cmd = sub.add_parser(
        "roundtrip", help="compare a submitted XA60 archive with its scanner re-export"
    )
    roundtrip_cmd.add_argument("sent", help="the .exar1 archive actually submitted to the scanner")
    roundtrip_cmd.add_argument("returned", help="the scanner .exar1 re-export")
    roundtrip_cmd.add_argument(
        "--sent-program", "--sent-protocol", help="program address in the submitted archive"
    )
    roundtrip_cmd.add_argument(
        "--returned-program",
        "--returned-protocol",
        help="program address in the scanner re-export",
    )
    roundtrip_cmd.add_argument(
        "--observations", help="JSON checklist with recorded runnable/greyed_out statuses"
    )
    roundtrip_cmd.add_argument(
        "--allow-derived",
        action="store_true",
        help="permit changes to derived scan times; always report them",
    )
    roundtrip_cmd.add_argument(
        "--require-runnable",
        action="store_true",
        help="fail unless every scan has a runnable console observation",
    )
    roundtrip_cmd.add_argument(
        "--json", action="store_true", help="print full comparison and observation evidence"
    )

    for command, help_text in (
        ("patch", "strictly edit mapped parameters in an XA60 archive"),
        ("assemble", "apply an ordered XA60 assembly/edit plan"),
    ):
        edit_cmd = sub.add_parser(command, help=help_text)
        edit_cmd.add_argument("input", help="base XA60 .exar1 archive; never overwritten")
        if command == "assemble":
            edit_cmd.add_argument(
                "plan", help="JSON plan; donor paths resolve relative to this file"
            )
        else:
            for name in (
                "region",
                "exam",
                "protocol",
                "scan",
                "path",
                "sequence",
                "family",
                "vendor",
            ):
                edit_cmd.add_argument(
                    *(("--protocol", "--program") if name == "protocol" else (f"--{name}",)),
                    help=f"select {name} literally ignoring case, or use re:REGEX",
                )
            edit_cmd.add_argument(
                "--where", action="append", default=[], help="parameter predicate; repeat for AND"
            )
            edit_cmd.add_argument(
                "--any", action="store_true", help="combine --where conditions with OR"
            )
            edit_cmd.add_argument(
                "--query", help="shared JSON query, including aliases and Boolean expressions"
            )
            edit_cmd.add_argument(
                "--set",
                dest="changes",
                action="append",
                required=True,
                metavar="NAME=VALUE",
                help="mapped PDF or canonical name and displayed value; repeat",
            )
        edit_cmd.add_argument(
            "--out", help="write a new .exar1; omitted reviews changes without writing an archive"
        )
        edit_cmd.add_argument("--manifest", help="write the detailed change manifest as JSON")
        edit_cmd.add_argument(
            "--json", action="store_true", help="print the detailed manifest as JSON"
        )
        edit_cmd.add_argument(
            "--force",
            action="store_true",
            help="replace unrelated outputs; sources remain protected",
        )

    query_cmd = sub.add_parser("query", help="search scans across protocol files or directories")
    query_cmd.add_argument(
        "inputs", nargs="+", help="PDFs, exar1 archives, parsed JSON files, or directories"
    )
    for name in ("region", "exam", "protocol", "scan", "path", "sequence", "family", "vendor"):
        query_cmd.add_argument(
            *(("--protocol", "--program") if name == "protocol" else (f"--{name}",)),
            help=f"match {name} literally ignoring case, or use re:REGEX",
        )
    query_cmd.add_argument(
        "--where",
        action="append",
        default=[],
        metavar="CONDITION",
        help="parameter condition, e.g. 'TR >= 2 s' or 'TE is missing'; repeat for AND",
    )
    query_cmd.add_argument(
        "--any", action="store_true", help="combine repeated --where conditions with OR"
    )
    query_cmd.add_argument(
        "--query",
        metavar="FILE",
        help="JSON query with selectors, aliases and nested all/any/not expressions",
    )
    query_cmd.add_argument(
        "--include-unknown",
        action="store_true",
        help="include undecidable candidates, marked with matched=null",
    )
    query_cmd.add_argument(
        "--vocabulary", metavar="DIR", help="overlay directory for release parameter vocabularies"
    )
    add_release_option(query_cmd, "force a release profile for PDF inputs (default: auto)")
    query_cmd.add_argument(
        "--json", action="store_true", help="emit results, counts and input errors as JSON"
    )
    query_cmd.add_argument("--out", help="write results here instead of stdout")

    glossary_cmd = sub.add_parser(
        "glossary", help="list searchable variables and writer mappings for selected scans"
    )
    glossary_cmd.add_argument(
        "inputs", nargs="*", help="optional files or directories; omitted uses package knowledge"
    )
    for name in ("region", "exam", "protocol", "scan", "path", "sequence", "family", "vendor"):
        glossary_cmd.add_argument(
            *(("--protocol", "--program") if name == "protocol" else (f"--{name}",)),
            help=f"match {name} literally ignoring case, or use re:REGEX",
        )
    glossary_cmd.add_argument(
        "--raw", action="store_true", help="also list exact raw ASCCONV variable names"
    )
    glossary_cmd.add_argument("--vocabulary", metavar="DIR", help="release vocabulary overlays")
    add_release_option(
        glossary_cmd, "PDF profile, or catalog release (default: XA60 without files)"
    )
    glossary_cmd.add_argument("--json", action="store_true", help="emit the glossary as JSON")
    glossary_cmd.add_argument("--out", help="write results here instead of stdout")

    parse_cmd = sub.add_parser("parse", help="parse a protocol PDF, or every PDF in a directory")
    parse_cmd.add_argument("input", help="a PDF file, or a directory of PDFs")
    parse_cmd.add_argument("--out", help="write JSON here (default: alongside the input, .json)")
    add_release_option(parse_cmd, "force a Siemens release profile (default: auto)")
    add_scan_option(parse_cmd, "JSON")
    parse_cmd.add_argument(
        "--ocr",
        default=OCR_AUTO,
        choices=[OCR_AUTO, OCR_ALWAYS, OCR_NEVER],
        help="control the OCR fallback (default: auto)",
    )
    parse_cmd.add_argument("--dpi", type=int, default=300, help="rasterization DPI for OCR pages")
    parse_cmd.add_argument(
        "--tesseract",
        metavar="PATH",
        help=(
            "path to the tesseract binary for the OCR fallback. Only needed "
            "where it is installed off PATH, as the Windows installer leaves "
            f"it; the {TESSERACT_ENV} environment variable does the same"
        ),
    )
    flat = parse_cmd.add_mutually_exclusive_group()
    flat.add_argument(
        "--flatten",
        dest="flatten",
        action="store_true",
        default=True,
        help="include the flattened per-scan view (default)",
    )
    flat.add_argument(
        "--no-flatten",
        dest="flatten",
        action="store_false",
        help="omit the flattened per-scan view",
    )
    parse_cmd.add_argument(
        "--emit-debug",
        metavar="PATH",
        help="dump per-span geometry for tuning a new version",
    )
    parse_cmd.add_argument(
        "--stdout", action="store_true", help="write JSON to stdout instead of a file"
    )
    parse_cmd.add_argument("--quiet", action="store_true", help="suppress the summary")

    diff_cmd = sub.add_parser(
        "diff",
        help="compare two protocols, or two scans",
        description=(
            "Compare two protocols scan by scan, or compare two individual scans. "
            "Name a scan per side with --left-scan and --right-scan: with two "
            "inputs that compares one scan of each file, and with one input it "
            "compares two scans of that file. Naming only one side uses the same "
            "name on the other. With neither, two inputs are compared in full. "
            "A scan is named by as much of its path as it takes to name one, so "
            "a scan of an archive holding several protocols usually needs no "
            "protocol named at all; --left-program and --right-program say which "
            "where nothing else does, and naming a different one on each side of "
            "a single archive compares two of its protocols."
        ),
    )
    diff_cmd.add_argument(
        "left", help="a PDF, an .exar1 archive, or a previously parsed JSON file"
    )
    diff_cmd.add_argument(
        "right",
        nargs="?",
        help=(
            "a second PDF, .exar1 archive or JSON; omit to compare two scans "
            "within LEFT, or two of its protocols"
        ),
    )
    diff_cmd.add_argument(
        "--left-scan",
        metavar="NAME",
        help=(
            "scan to take from LEFT: its name, a zero-based index, or as much "
            "of its path as it takes to name one -- 'CMRR spectro scans/"
            "eja_svs_slaser'. Add '#2' for a name the protocol uses twice, or "
            "prefix with 're:' for a regular expression matching exactly one"
        ),
    )
    diff_cmd.add_argument(
        "--right-scan",
        metavar="NAME",
        help="scan to take from RIGHT, spelled as --left-scan is",
    )
    diff_cmd.add_argument(
        "--scan",
        action="append",
        metavar="NAME",
        help=(
            "shorthand for the pair above: give once to use the same name on "
            "both sides, or twice for the left and right scans"
        ),
    )
    add_side_program_options(diff_cmd)
    add_release_option(
        diff_cmd, "force a Siemens release profile for any PDF input (default: auto)"
    )
    diff_cmd.add_argument(
        "--exact-keys",
        action="store_true",
        help="do not match relabeled keys; compare key spellings literally",
    )
    diff_cmd.add_argument(
        "--no-vocabulary",
        action="store_true",
        help="ignore the per-release vocabularies that map renamed parameters",
    )
    diff_cmd.add_argument(
        "--vocabulary",
        metavar="DIR",
        help="a directory of vocabulary JSON files overlaying the shipped ones",
    )
    diff_cmd.add_argument(
        "--filter",
        action="append",
        dest="sections",
        metavar="SECTION",
        help=(
            "report only differences in this top-level section -- properties, "
            "routine, contrast, resolution, geometry, header and so on. Repeat "
            "the option or give a comma-separated list for several; a full "
            "section name such as 'Contrast - Common' is accepted and folded "
            "to its top level"
        ),
    )
    diff_cmd.add_argument(
        "--show-cosmetic",
        action="store_true",
        help="list relabeled, recased and reformatted differences individually",
    )
    diff_cmd.add_argument(
        "--show-identical", action="store_true", help="include scans with no differences"
    )
    diff_cmd.add_argument("--json", action="store_true", help="emit the comparison as JSON")
    diff_cmd.add_argument("--out", help="write the report here instead of stdout")

    check_cmd = sub.add_parser(
        "check",
        help="check a protocol's parameters against preferred values",
        description=(
            "Check each scan against a policy of preferred values. A rule applies "
            "only where its parameter is present, so a rule about multiband "
            "excitation stays silent on scans that never had the setting."
        ),
    )
    check_cmd.add_argument(
        "input", help="a PDF, an .exar1 archive, a parsed JSON file, or a directory of PDFs"
    )
    add_program_option(check_cmd)
    add_scan_option(check_cmd, "check")
    check_cmd.add_argument(
        "--policy",
        default="default",
        metavar="NAME",
        help="a policy name or a path to a policy JSON file (default: default)",
    )
    check_cmd.add_argument(
        "--policy-dir",
        metavar="DIR",
        help="a directory of policies searched before the shipped ones",
    )
    add_release_option(
        check_cmd, "force a Siemens release profile for any PDF input (default: auto)"
    )
    check_cmd.add_argument(
        "--warnings-ok",
        action="store_true",
        help="exit zero when only warnings were found",
    )
    check_cmd.add_argument("--json", action="store_true", help="emit the findings as JSON")
    check_cmd.add_argument("--out", help="write the report here instead of stdout")
    check_cmd.add_argument("--quiet", action="store_true", help="print only violations")

    list_cmd = sub.add_parser(
        "list",
        help="list a protocol's scans with their acquisition times",
        description=(
            "List one protocol's scans in acquisition order -- index, name, "
            "sequence and acquisition time -- and total the scan time. Times "
            "are shown as the export prints them, which differs by release; "
            "the total is normalized."
        ),
    )
    list_cmd.add_argument(
        "input", help="a PDF, an .exar1 archive, or a previously parsed JSON file"
    )
    add_program_option(list_cmd)
    add_scan_option(list_cmd, "listing")
    add_release_option(list_cmd, "force a Siemens release profile for a PDF input (default: auto)")
    list_cmd.add_argument(
        "--pauses",
        action="store_true",
        help="show the pause steps in running order, unnumbered (archives only)",
    )
    list_cmd.add_argument(
        "--link-options",
        action="store_true",
        help="show what each copy-parameter destination copies, beside its (>X) mark",
    )
    list_cmd.add_argument("--json", action="store_true", help="emit the listing as JSON")
    list_cmd.add_argument("--out", help="write the listing here instead of stdout")

    summary_cmd = sub.add_parser(
        "summary",
        help="summarize a protocol: scans, run time and the sequences it uses",
        description=(
            "Summarize one protocol in a block rather than a line per scan: "
            "how many scans it runs, how long it takes, its longest and "
            "shortest scan, and a census of the distinct sequences with the "
            "scans and time each accounts for. A scan printing no readable "
            "acquisition time is excluded from the total and counted, which "
            "is why an archive can total a few seconds under its own "
            "printout -- the console omits the field on the one-second "
            "setter scans. Run 'list' for the per-scan detail."
        ),
    )
    summary_cmd.add_argument(
        "input", help="a PDF, an .exar1 archive, or a previously parsed JSON file"
    )
    add_program_option(summary_cmd)
    add_scan_option(summary_cmd, "summary")
    add_release_option(
        summary_cmd, "force a Siemens release profile for a PDF input (default: auto)"
    )
    summary_cmd.add_argument(
        "--catalog",
        metavar="DIR",
        help="a directory of additional signature catalogs, overlaying the shipped one",
    )
    summary_cmd.add_argument("--json", action="store_true", help="emit the summary as JSON")
    summary_cmd.add_argument("--out", help="write the summary here instead of stdout")

    sequences_cmd = sub.add_parser(
        "sequences",
        help="report which scans run third-party sequences",
        description=(
            "Say which of a protocol's scans run a sequence Siemens did not "
            "supply. Siemens' own conversion handles stock sequences between "
            "releases; a third-party sequence is what has to be rebuilt and "
            "checked by hand, so this is the list of work a migration implies. "
            "A scan the catalog cannot account for is reported as unrecognized "
            "rather than guessed at in either direction."
        ),
    )
    sequences_cmd.add_argument(
        "input", help="a PDF, an .exar1 archive, or a previously parsed JSON file"
    )
    add_program_option(sequences_cmd)
    add_scan_option(sequences_cmd, "report")
    add_release_option(
        sequences_cmd, "force a Siemens release profile for a PDF input (default: auto)"
    )
    sequences_cmd.add_argument(
        "--only",
        choices=sorted(SELECTORS),
        help=(
            f"list only these scans; {FLAGGED!r} means third-party and unrecognized "
            "together, which is the rebuild list. The counts always cover every scan"
        ),
    )
    sequences_cmd.add_argument(
        "--explain",
        action="store_true",
        help="show the evidence behind each identification, and the catalog's notes",
    )
    sequences_cmd.add_argument(
        "--catalog",
        metavar="DIR",
        help="a directory of additional signature catalogs, overlaying the shipped one",
    )
    sequences_cmd.add_argument("--json", action="store_true", help="emit the findings as JSON")
    sequences_cmd.add_argument("--out", help="write the report here instead of stdout")

    vocab_cmd = sub.add_parser(
        "vocab",
        help="inspect the per-release parameter vocabularies",
        description=(
            "Vocabularies map each release's parameter labels onto shared canonical "
            "names, so a parameter the vendor renamed is still recognized as the "
            "same one. They are curated by hand: an incorrect entry hides a real "
            "difference, so 'suggest' proposes candidates with evidence rather than "
            "applying them."
        ),
    )
    vocab_action = vocab_cmd.add_subparsers(dest="vocab_command", required=True)

    vocab_list = vocab_action.add_parser("list", help="show the mappings for a release")
    vocab_list.add_argument("version", nargs="?", help="a release name; omit for all")
    vocab_list.add_argument(
        "--canonical", metavar="NAME", help="show what each release calls this canonical name"
    )
    vocab_list.add_argument("--vocabulary", metavar="DIR", help="an overlay directory")

    vocab_check = vocab_action.add_parser(
        "check", help="validate the vocabularies against each other and against real exports"
    )
    vocab_check.add_argument("--vocabulary", metavar="DIR", help="an overlay directory")
    vocab_check.add_argument(
        "--against",
        nargs=2,
        metavar=("LEFT", "RIGHT"),
        help=(
            "two exports of one protocol from different releases, to check mappings "
            "against; each may be a PDF, an .exar1 archive or JSON"
        ),
    )
    add_side_program_options(vocab_check)

    vocab_suggest = vocab_action.add_parser(
        "suggest", help="propose candidate mappings from a matched pair of exports"
    )
    vocab_suggest.add_argument(
        "left", help="an export of one release: a PDF, an .exar1 archive or JSON"
    )
    vocab_suggest.add_argument(
        "right",
        help="the same protocol from another release: a PDF, an .exar1 archive or JSON",
    )
    vocab_suggest.add_argument(
        "--min-support",
        type=int,
        default=8,
        help="ignore candidates seen in fewer scans than this (default: 8)",
    )
    add_side_program_options(vocab_suggest)
    vocab_suggest.add_argument("--vocabulary", metavar="DIR", help="an overlay directory")

    archive_cmd = sub.add_parser(
        "archive",
        help="read an XA .exar1 archive into hierarchical JSON",
        description=(
            "Read a protocol archive into JSON that can be browsed or queried. "
            "This is the reading half of the .exar1 support, where 'exar' is the "
            "writing half. The document is not a parsed printout and does not "
            "pretend to be one: it carries the console's Preview summary under "
            "each scan's printed labels, the whole ASCCONV parameter block nested "
            "by the structure its key names describe, the slice geometry, and the "
            "prescription links between scans -- which a printout does not record "
            "at all, since a linked scan prints exactly like an unlinked one."
        ),
    )
    archive_cmd.add_argument("input", help="an .exar1 archive")
    add_program_option(archive_cmd)
    add_scan_option(archive_cmd, "document")
    archive_cmd.add_argument(
        "--out", metavar="FILE", help="write the JSON here (default: alongside the archive)"
    )
    archive_cmd.add_argument(
        "--stdout", action="store_true", help="write the JSON to standard output instead"
    )
    archive_cmd.add_argument(
        "--no-ascconv",
        dest="ascconv",
        action="store_false",
        help=(
            "omit the ASCCONV parameter tree, which is the bulk of the document "
            "-- 514 to 2020 assignments a scan"
        ),
    )
    archive_cmd.add_argument(
        "--quiet", action="store_true", help="suppress the summary line on stderr"
    )

    tree_cmd = sub.add_parser(
        "tree",
        help="show an .exar1 archive's folder tree",
        description=(
            "Draw the folder tree an .exar1 archive carries, the way the unix "
            "'tree' command draws a directory. An archive is not always one "
            "protocol: a backup taken at the exam or region level holds "
            "several -- the scanner's tree is Region / Exam / Program, which "
            "this centre calls folder / investigator / protocol -- and every "
            "other command then needs --program (or --protocol) to say which. This is how to see what is in "
            "the file and by what path, and the paths it prints are exactly "
            "the addresses --program and --scan accept."
        ),
    )
    tree_cmd.add_argument("input", help="an .exar1 archive")
    add_program_option(tree_cmd)
    tree_cmd.add_argument(
        "--scans",
        action="store_true",
        help=(
            "descend into each protocol and list its steps in running order, "
            "pauses and other non-acquiring steps included"
        ),
    )
    tree_cmd.add_argument(
        "--no-counts", dest="counts", action="store_false", help="omit the summary line"
    )
    tree_cmd.add_argument("--json", action="store_true", help="emit the tree as JSON")
    tree_cmd.add_argument(
        "--out", metavar="FILE", help="write the tree here rather than to standard output"
    )

    extract_cmd = sub.add_parser(
        "extract",
        help="copy chosen protocols out of an .exar1 archive into a new one",
        description=(
            "Build a new .exar1 archive holding only the protocols named, copied "
            "from the source with their scans, links and pauses, under the same "
            "folder path. The source is only read and is never modified. This is "
            "how to take a few protocols out of a backup taken at the exam "
            "(investigator) or region (folder) level; 'tree' shows what is there "
            "and by what name."
        ),
    )
    extract_cmd.add_argument("input", help="the .exar1 archive to copy from")
    extract_cmd.add_argument(
        "--program",
        "--protocol",
        dest="programs",
        action="append",
        required=True,
        metavar="NAME",
        help=(
            "a protocol (Siemens: program) to copy; repeat for several. As much of "
            "its path as it takes to name one, or 're:' for a regular expression "
            "keeping every protocol it matches: 're:^CMRR'"
        ),
    )
    extract_cmd.add_argument("--out", required=True, help="write the new archive here")
    extract_cmd.add_argument(
        "--force", action="store_true", help="replace --out if it already exists"
    )

    exar_cmd = sub.add_parser(
        "exar",
        help="write a protocol PDF's parameters into an XA .exar1 archive",
        description=(
            "Take a template .exar1 archive and a protocol PDF, write every "
            "parameter that has a verified mapping, and report what could not "
            "be written. Only a fraction of what a protocol prints is mapped, "
            "so the result is mostly the template it started from -- the "
            "manifest says how much, and names the parameters no mapping "
            "covers so the gap is visible rather than implied. Nothing is "
            "written without --out."
        ),
    )
    exar_cmd.add_argument("archive", help="the template .exar1 archive")
    exar_cmd.add_argument("input", help="a protocol PDF, or a previously parsed JSON file")
    add_program_option(exar_cmd)
    add_release_option(exar_cmd, "force a Siemens release profile for a PDF input (default: auto)")
    exar_cmd.add_argument("--out", help="write the resulting archive here")
    exar_cmd.add_argument(
        "--force",
        action="store_true",
        help="replace an unrelated output; the template remains protected",
    )
    exar_cmd.add_argument(
        "--show", type=int, default=12, metavar="N", help="how many entries to list (default: 12)"
    )

    versions_cmd = sub.add_parser("versions", help="list the known version profiles")
    versions_cmd.set_defaults(command="versions")

    skill_cmd = sub.add_parser(
        "skill",
        help="install the Claude skills that ship with this package",
        description=(
            "The package ships agent skills describing how to use it: "
            "siemens-protocol for the spt command line and siemens-protocol-mcp "
            "for the spt mcp server. Installing copies them where Claude Code "
            "looks for skills, so they match the installed version. Run it "
            "again after upgrading."
        ),
    )
    skill_action = skill_cmd.add_subparsers(dest="skill_command", required=True)
    skill_action.add_parser("list", help="list the bundled skills")
    skill_install = skill_action.add_parser(
        "install", help="copy bundled skills into a skills directory"
    )
    skill_install.add_argument(
        "names", nargs="*", metavar="NAME", help="skills to install (default: all)"
    )
    skill_where = skill_install.add_mutually_exclusive_group()
    skill_where.add_argument(
        "--project",
        action="store_true",
        help="install into ./.claude/skills, for this project only "
        "(default: ~/.claude/skills, for every project)",
    )
    skill_where.add_argument("--dest", metavar="DIR", help="install into this skills directory")
    skill_install.add_argument(
        "--force",
        action="store_true",
        help="overwrite an installed copy that differs (files you added beside it are kept)",
    )

    gui_cmd = sub.add_parser(
        "gui",
        help="open the graphical front end in a browser",
        description=(
            "Serve the graphical front end and open it in the default browser. "
            "It is a page rather than a window because that needs no toolkit "
            "installed, and it runs these same subcommands: every form shows "
            "the command line it is about to run."
        ),
    )
    gui_cmd.add_argument(
        "--port", type=int, default=0, help="port to serve on (default: any free port)"
    )
    gui_cmd.add_argument(
        "--host",
        default="127.0.0.1",
        help=(
            "interface to bind (default: 127.0.0.1). Widening this exposes a "
            "server that runs commands as you"
        ),
    )
    gui_cmd.add_argument(
        "--dir",
        dest="cwd",
        metavar="DIR",
        help="directory commands run in, which relative paths resolve against",
    )
    gui_cmd.add_argument(
        "--no-browser",
        dest="open_browser",
        action="store_false",
        help="print the URL instead of opening a browser",
    )

    add_timings_option(parser, top_level=True)
    return parser


def _every_subparser(parser: argparse.ArgumentParser) -> Iterator[argparse.ArgumentParser]:
    """Every parser below ``parser``, at any depth.

    Parameters
    ----------
    parser : argparse.ArgumentParser
        The parser to walk.

    Yields
    ------
    argparse.ArgumentParser
        Each subcommand's parser, then its own subcommands', and so on --
        ``vocab``'s actions are a level below the rest.
    """
    for action in parser._actions:  # noqa: SLF001 -- argparse exposes no walker
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            for child in dict.fromkeys(action.choices.values()):
                yield child
                yield from _every_subparser(child)


def add_timings_option(parser: argparse.ArgumentParser, top_level: bool = False) -> None:
    """Add ``--debug-timings`` to a parser and, at the top, to every subcommand.

    It is accepted on either side of the subcommand, since a debugging flag is
    likeliest to be appended to a command line that already exists. That
    takes care: a subparser writes its own defaults over the namespace the
    top-level parser filled, so an ordinary ``False`` default there would
    silently undo ``spt --debug-timings diff ...``. The copies below the top
    therefore default to ``SUPPRESS``, which leaves the attribute alone
    unless the flag is actually given.

    Parameters
    ----------
    parser : argparse.ArgumentParser
        The parser to add the flag to.
    top_level : bool, optional
        Whether ``parser`` is the root, in which case every subcommand below
        it gets the flag as well. Default ``False``.

    Returns
    -------
    None
    """
    parser.add_argument(
        "--debug-timings",
        action="store_true",
        default=False if top_level else argparse.SUPPRESS,
        help=(
            "time the major operations (reading and parsing PDFs and archives, "
            "matching names, diffing, writing JSON and archives) and print a "
            "summary to stderr on exit"
        ),
    )
    if top_level:
        for child in _every_subparser(parser):
            add_timings_option(child)


def _inputs(target: str) -> list[str]:
    """Every PDF to parse for a given command-line target.

    Parameters
    ----------
    target : str
        A PDF path, or a directory to walk.

    Returns
    -------
    list of str
        Paths in sorted order. A single-element list for a file target.
    """
    if os.path.isdir(target):
        found = [
            os.path.join(root, name)
            for root, _dirs, files in os.walk(target)
            for name in sorted(files)
            if name.endswith(PDF_SUFFIXES) and not name.startswith(".")
        ]
        return sorted(found)
    return [target]


def _batch_relative_name(pdf: str, root: str | None) -> str:
    """The output file name for one PDF of a batch, relative to the out dir.

    The walked tree's shape is preserved rather than flattened. Flattening
    loses files outright: an ``examples/`` tree holding the same protocol
    exported from two software versions has the same base name in two
    subdirectories, and one silently overwrote the other. For a flat input
    directory this returns exactly the base name, so nothing changes there.

    Parameters
    ----------
    pdf : str
        Path of the PDF being parsed.
    root : str or None
        The directory the batch is walking. ``None`` falls back to the base
        name alone.

    Returns
    -------
    str
        A relative path ending in ``.json``, using the platform separator.
    """
    if root:
        try:
            relative = os.path.relpath(pdf, root)
        except ValueError:  # different drives on Windows
            relative = os.path.basename(pdf)
        if not relative.startswith(os.pardir):
            return os.path.splitext(relative)[0] + ".json"
    return os.path.splitext(os.path.basename(pdf))[0] + ".json"


def _output_path(pdf: str, out: str | None, batch: bool, root: str | None = None) -> str:
    """Where one file's JSON should be written.

    Parameters
    ----------
    pdf : str
        Path of the PDF being parsed.
    out : str or None
        The ``--out`` value: a file in single mode, a directory in batch mode.
    batch : bool
        Whether this run is over a directory.
    root : str or None, optional
        In batch mode, the directory being walked, so the tree's shape is
        mirrored under ``out``. Defaults to ``None``.

    Returns
    -------
    str
        The destination path. Creates the output directory in batch mode,
        including any subdirectory the mirrored tree needs.
    """
    if out and batch:
        destination = os.path.join(out, _batch_relative_name(pdf, root))
        os.makedirs(os.path.dirname(destination) or out, exist_ok=True)
        return destination
    if out:
        return out
    return os.path.splitext(pdf)[0] + ".json"


def _summarize(protocol: Protocol, path: str) -> str:
    """One-line summary of a parsed file, for the console.

    Parameters
    ----------
    protocol : Protocol
        The parsed document.
    path : str
        Where its JSON was written.

    Returns
    -------
    str
        Version, scan count, page count, OCR pages and conflict count.
    """
    n_conflicts = sum(len(conflicts(scan.to_dict()["flat"])) for scan in protocol.scans)
    parts = [
        f"{os.path.basename(protocol.source_file)}: {protocol.software_version}",
        f"{len(protocol.scans)} scans",
        f"{protocol.page_count} pages",
    ]
    if protocol.ocr_pages:
        parts.append(f"{len(protocol.ocr_pages)} OCR pages")
    if n_conflicts:
        parts.append(f"{n_conflicts} cross-section conflicts")
    return " | ".join(parts) + f" -> {path}"


def _write_outputs(
    result: ParseResult,
    args: argparse.Namespace,
    pdf: str,
    batch: bool,
    root: str | None = None,
) -> str:
    """Write one file's JSON, and its debug dump when asked for.

    Parameters
    ----------
    result : ParseResult
        The parse result to serialize.
    args : argparse.Namespace
        Parsed command-line arguments.
    pdf : str
        Path of the PDF that was parsed.
    batch : bool
        Whether this run is over a directory.
    root : str or None, optional
        In batch mode, the directory being walked. Defaults to ``None``.

    Returns
    -------
    str
        Where the JSON went, or ``"<stdout>"``.

    Raises
    ------
    OSError
        If a destination cannot be written.
    """
    with timing.timed(timing.SERIALIZE_JSON):
        payload = result.protocol.to_json(include_flat=args.flatten)
    if args.stdout and not batch:
        print(payload)
        out_path = "<stdout>"
    else:
        out_path = _output_path(pdf, args.out, batch, root)
        _write_text(out_path, payload)

    if args.emit_debug:
        debug_path = args.emit_debug
        if batch:
            os.makedirs(debug_path, exist_ok=True)
            relative = _batch_relative_name(pdf, root)
            debug_path = os.path.join(debug_path, relative[: -len(".json")] + ".debug.json")
            os.makedirs(os.path.dirname(debug_path), exist_ok=True)
        write_debug(debug_path, result)
    return out_path


def _json_text(payload: Any) -> str:
    """Serialize a document the way every JSON output here is written.

    Parameters
    ----------
    payload : Any
        A JSON-serializable document.

    Returns
    -------
    str
        Indented JSON, non-ASCII characters kept as themselves.
    """
    with timing.timed(timing.SERIALIZE_JSON):
        return json.dumps(payload, indent=2, ensure_ascii=False)


def _write_text(path: str, text: str) -> None:
    """Write a command's output to a file, with a trailing newline.

    Parameters
    ----------
    path : str
        Destination. An existing file there is replaced.
    text : str
        The output.

    Returns
    -------
    None

    Raises
    ------
    OSError
        If the file cannot be written.
    """
    with timing.timed(timing.WRITE_FILE):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")


def _write_edit_manifest(path: str, text: str, force: bool) -> None:
    """Publish a completed edit manifest without following destination symlinks.

    Parameters
    ----------
    path : str
        Already checked report destination.
    text : str
        Serialized manifest.
    force : bool
        Replace an unrelated output; otherwise create exclusively.

    Returns
    -------
    None
    """
    import tempfile
    from pathlib import Path

    from . import publish

    destination = Path(path)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{destination.name}.", dir=destination.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
        if force:
            os.replace(temporary, destination)
        else:
            publish.claim(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _run_edit(args: argparse.Namespace) -> int:
    """Run strict mapped patches or an atomic assembly plan.

    Parameters
    ----------
    args : argparse.Namespace
        Input, selectors or plan, and publication options.

    Returns
    -------
    int
        Zero on success, two on a refused or failed edit.
    """
    from dataclasses import replace
    from pathlib import Path

    from .analysis.edit import EditSession, load_plan
    from .analysis.query import All, AnyOf, Query, parse_predicate

    try:
        session = EditSession(args.input)
        if args.command == "assemble":
            plan_path = Path(args.plan)
            session.protected.add(plan_path.resolve())
            session.apply_plan(load_plan(plan_path), base_dir=plan_path.parent)
        else:
            query = Query()
            if args.query:
                session.protected.add(Path(args.query).resolve())
                query = Query.from_dict(load_plan(args.query))
            filters = {
                name: getattr(args, name)
                for name in (
                    "region",
                    "exam",
                    "protocol",
                    "scan",
                    "path",
                    "sequence",
                    "family",
                    "vendor",
                )
                if getattr(args, name) is not None
            }
            if args.where:
                conditions = tuple(parse_predicate(text) for text in args.where)
                filters["where"] = All(
                    (query.where, AnyOf(conditions) if args.any else All(conditions))
                )
            query = replace(query, **filters)
            changes = {}
            for text in args.changes:
                if "=" not in text:
                    raise ValueError("--set requires NAME=VALUE")
                name, value = (part.strip() for part in text.split("=", 1))
                if not name or not value or name in changes:
                    raise ValueError("--set needs unique nonempty names and values")
                try:
                    changes[name] = json.loads(value)
                except ValueError:
                    changes[name] = value
            session.patch(query, changes)
        # Check the report destination before publishing either output.
        if args.manifest:
            manifest_path = Path(args.manifest)
            protected = session.protected | ({Path(args.out).resolve()} if args.out else set())
            if manifest_path.resolve() in protected or any(
                manifest_path.exists() and p.exists() and os.path.samefile(manifest_path, p)
                for p in protected
            ):
                raise ValueError(
                    "manifest would overwrite a source, donor, plan, or archive output"
                )
            if manifest_path.is_dir() or (manifest_path.exists() and not args.force):
                raise ValueError(
                    "manifest already exists; use --force to replace an unrelated file"
                )
            if not manifest_path.parent.is_dir():
                raise ValueError("manifest parent directory does not exist")
        result = session.write(args.out, force=args.force) if args.out else session.manifest()
        result["dry_run"] = not bool(args.out)
        if args.manifest:
            _write_edit_manifest(args.manifest, _json_text(result), args.force)
        if args.json:
            print(_json_text(result))
        else:
            print(
                f"{'Wrote ' + args.out if args.out else 'Dry run'}: {len(result['operations'])} operation(s); archive validation passed"
            )
            for event in result["operations"]:
                print(f"  {event['op']}: {event.get('path') or event.get('program') or ''}")
                for scan in event.get("scans", []):
                    print(f"    {scan['program']}/{scan['step']}")
                    for parameter in scan["parameters"]:
                        print(
                            f"      {parameter['label']}: {parameter['previous']} -> {parameter['value']}"
                        )
                if event.get("dropped_relations"):
                    print(
                        f"    explicitly dropped {len(event['dropped_relations'])} boundary relation(s)"
                    )
            if args.manifest:
                print(f"  Manifest: {args.manifest}")
        return 0
    except (OSError, ValueError, KeyError, TypeError, re.error) as exc:
        print(f"{args.command}: {exc}", file=sys.stderr)
        return 2


def _run_query(args: argparse.Namespace) -> int:
    """Run the same collection query API available to Python callers.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed query selectors, predicates, input and output options.

    Returns
    -------
    int
        Zero for a completed search, one for failed inputs, two for invalid queries.
    """
    from dataclasses import replace

    from .analysis.query import All, AnyOf, Query, parse_predicate, render, search_files

    try:
        if args.query:
            with open(args.query, encoding="utf-8") as handle:
                query = Query.from_dict(json.load(handle))
        else:
            query = Query()
        changes = {
            name: getattr(args, name)
            for name in (
                "region",
                "exam",
                "protocol",
                "scan",
                "path",
                "sequence",
                "family",
                "vendor",
            )
            if getattr(args, name) is not None
        }
        conditions = tuple(parse_predicate(text) for text in args.where)
        if conditions:
            extra = AnyOf(conditions) if args.any else All(conditions)
            changes["where"] = All((query.where, extra))
        query = replace(query, **changes)
        report = search_files(
            args.inputs,
            query,
            release=args.version,
            include_unknown=args.include_unknown,
            vocabulary_dir=args.vocabulary,
        )
        output = _json_text(report.to_dict()) if args.json else render(report)
        if args.out:
            _write_text(args.out, output)
        else:
            print(output)
        return 1 if report.errors else 0
    except (OSError, ValueError, re.error) as exc:
        print(f"query: {exc}", file=sys.stderr)
        return 2


def _run_glossary(args: argparse.Namespace) -> int:
    """Look up known variables or inspect scan-specific writer mappings.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed inputs, selectors, and glossary output options.

    Returns
    -------
    int
        Zero for a completed inventory, one for input failures, two for invalid options.
    """
    from .analysis.glossary import glossary_files, render, sequence_glossary
    from .analysis.query import Query

    try:
        query = Query(
            **{
                name: getattr(args, name) or ""
                for name in (
                    "region",
                    "exam",
                    "protocol",
                    "scan",
                    "path",
                    "sequence",
                    "family",
                    "vendor",
                )
            }
        )
        if args.inputs:
            report = glossary_files(
                args.inputs,
                query,
                include_raw=args.raw,
                release=args.version,
                vocabulary_dir=args.vocabulary,
            )
        else:
            if args.raw:
                raise ValueError("exact raw variable names and indices require an input file")
            report = sequence_glossary(
                query,
                release=args.version,
                vocabulary_dir=args.vocabulary,
            )
        output = _json_text(report.to_dict()) if args.json else render(report)
        if args.out:
            _write_text(args.out, output)
        else:
            print(output)
        return 1 if report.errors else 0
    except (OSError, ValueError, re.error) as exc:
        print(f"glossary: {exc}", file=sys.stderr)
        return 2


def _run_gui(args: argparse.Namespace) -> int:
    """Run the ``gui`` subcommand.

    The GUI is imported here rather than at module scope so that the ordinary
    command line pays nothing for a front end it does not use.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command-line arguments.

    Returns
    -------
    int
        ``0`` once the server has stopped, ``1`` if ``--dir`` is not one.
    """
    from .gui import launch

    if args.cwd is not None and not os.path.isdir(args.cwd):
        print(f"not a directory: {args.cwd}", file=sys.stderr)
        return 1
    return launch(host=args.host, port=args.port, cwd=args.cwd, open_browser=args.open_browser)


def _list_versions() -> int:
    """Print the registered version profiles.

    Returns
    -------
    int
        Always ``0``.
    """
    for name in REGISTRY.names():
        profile = REGISTRY.get(name)
        native = "native text" if profile.native_text_expected else "OCR expected"
        print(f"{name:8s} {native}")
    return 0


def _run_skill(args: argparse.Namespace) -> int:
    """List the bundled agent skills, or install them.

    Parameters
    ----------
    args : argparse.Namespace
        ``skill_command`` (``list`` or ``install``) and, for ``install``,
        ``names``, ``project``, ``dest`` and ``force``.

    Returns
    -------
    int
        ``0`` on success, ``1`` if any skill was unknown or not installed.
    """
    from pathlib import Path

    from . import skills

    if args.skill_command == "list":
        for name in skills.available():
            print(f"{name}\n    {skills.description(name)}")
        return 0
    if args.dest:
        directory = Path(args.dest).expanduser()
    else:
        directory = skills.default_directory(Path.cwd() if args.project else None)
    status = 0
    for name in args.names or skills.available():
        try:
            outcome = skills.install(name, directory, force=args.force)
        except (OSError, ValueError) as exc:
            print(f"spt skill: {exc}", file=sys.stderr)
            status = 1
            continue
        print(f"{outcome.status}: {outcome.name} -> {outcome.path}")
    return status


def _load_protocol(
    path: str, version: str, need_flat: bool = True, program: str | None = None
) -> dict:
    """Load a protocol from a PDF, an ``.exar1`` archive, or JSON.

    Accepting JSON means a protocol can be parsed once and used many times,
    which matters because parsing dominates the runtime.

    An archive is rendered into the same shape a parsed PDF has, so the
    listing, the sequence report and the policy checker read it unchanged.
    It carries Preview, mapped card parameters and the remaining ASCCONV
    assignments. JSON input must be a parsed protocol document; the richer
    ``archive`` JSON schema is not interchangeable with that document.

    Parameters
    ----------
    path : str
        A ``.pdf`` to parse, an ``.exar1`` to read, or a ``.json`` file.
    version : str
        Version profile to force for a PDF, or ``"auto"``. Ignored for an
        archive, whose release is stated by its own baseline.
    need_flat : bool, optional
        Whether the caller reads the flattened view. Comparison and policy
        checking do; listing reads only the scan headers, so it accepts JSON
        written with ``--no-flatten``. Default ``True``.
    program : str or None, optional
        Which protocol of a multi-program archive to read. Default ``None``,
        which is unambiguous only when the archive holds one.

    Returns
    -------
    dict
        The serialized protocol.

    Raises
    ------
    ValueError
        If ``need_flat`` and a JSON input carries no flattened view, or if an
        archive holds no protocol, or holds several and ``program`` names
        none of them.
    """
    if path.lower().endswith(EXAR_SUFFIX):
        from .analysis import archive_view

        archive = _read_archive(path)
        return archive_view.as_protocol(
            archive, _select_program(archive, program, path), path, include_flat=need_flat
        )
    return load_export(path, version, need_flat=need_flat)


def _read_archive(path: str) -> "Archive":
    """Open an ``.exar1`` archive, reporting an unreadable one as a message.

    :func:`..exar.read` opens a SQLite database, so a file that is not one
    raises ``sqlite3.DatabaseError`` -- which no caller here catches, and
    which therefore reached the terminal as a traceback saying "file is not a
    database". Pointing a command at the PDF beside the archive is an easy
    mistake to make, several corpus directories holding both under one stem,
    so it is worth a sentence rather than a stack.

    Parameters
    ----------
    path : str
        The archive to open.

    Returns
    -------
    Archive
        The archive.

    Raises
    ------
    ValueError
        If the file is not a readable SQLite database. Every caller already
        catches ``ValueError`` beside ``OSError``, which is what lets this be
        added without a new branch at each of them.
    """
    import sqlite3

    from .exar import read as read_exar

    try:
        return read_exar(path)
    except sqlite3.DatabaseError as exc:
        raise ValueError(
            f"{path} is not a readable .exar1 archive ({exc}). An .exar1 file is a "
            "SQLite database; a PDF or JSON export is not one"
        ) from exc


def _program_paths(archive: "Archive") -> list[tuple[tuple[str, ...], "Program"]]:
    """Every protocol in an archive, with its full path.

    Parameters
    ----------
    archive : Archive
        The archive to enumerate.

    Returns
    -------
    list of tuple
        ``(path components, program)`` in the archive's own order.
    """
    return [(tuple(archive.path_of(p.instance)), p) for p in archive.programs]


def _choices(candidates: list[tuple[tuple[str, ...], Any]]) -> str:
    """Name the protocols a refusal should list.

    Their names where those are unique, and their full paths where they are
    not -- ``NAV_optionscan_P1_loadtest`` holds two protocols of one name
    under different directories, and listing the name twice would say nothing
    about how to tell them apart.

    Parameters
    ----------
    candidates : list of tuple
        ``(path components, payload)`` pairs.

    Returns
    -------
    str
        The choices, comma-separated.
    """
    names = [path[-1] for path, _payload in candidates]
    if len(set(names)) == len(names):
        return ", ".join(repr(name) for name in names)
    return ", ".join(repr(paths.join(path)) for path, _payload in candidates)


def _select_program(archive: "Archive", wanted: str | None, path: str) -> "Program":
    """Pick the protocol to read out of an archive.

    An archive may hold several: an export taken at the exam (investigator) or
    region (folder) level rather than at one protocol, which is what a scanner backup is. Picking
    the first would describe one protocol while looking like a reading of the
    whole file, so this refuses instead and names the choices.

    ``wanted`` is an address rather than a bare name -- as much of the
    protocol's path as it takes to name one, and no more. See
    :mod:`..address` for why the path is needed at all: two protocols of one
    archive in the corpus share a name and differ only in the directory above
    them.

    Parameters
    ----------
    archive : Archive
        The archive to choose from.
    wanted : str or None
        The protocol's address, or ``None`` to accept a lone one.
    path : str
        The archive's path, for the message.

    Returns
    -------
    Program
        The chosen protocol.

    Raises
    ------
    ValueError
        If the archive holds no protocol, if ``wanted`` names none of them or
        names several, or if it holds several and ``wanted`` is ``None``.
    """
    candidates = _program_paths(archive)
    if not candidates:
        raise ValueError(
            f"{path} holds no protocol. An archive exported from an empty folder node "
            "rather than from the protocol tree reads correctly and carries nothing"
        )
    if wanted is not None:
        return address.resolve(wanted, candidates, what="protocol", source=path)
    if len(candidates) > 1:
        raise ValueError(
            f"{path} holds {len(candidates)} protocols, so one must be named to say "
            f"which -- --program (or --protocol) here, or --left-program/--right-program "
            f"on diff and "
            f"vocab. Give as much of a path as it takes. It holds: "
            f"{_choices(candidates)}"
        )
    return candidates[0][1]


def _select_programs(archive: "Archive", wanted: str, path: str) -> list["Program"]:
    """Pick the protocols an address names, for a command that shows several.

    ``archive`` and ``tree`` already show every protocol when none is named,
    so a ``re:`` pattern naming several narrows them rather than being
    refused. A literal address still names exactly one, as in
    :func:`_select_program`.

    Parameters
    ----------
    archive : Archive
        The archive to choose from.
    wanted : str
        The protocol's address, or a ``re:`` pattern.
    path : str
        The archive's path, for the message.

    Returns
    -------
    list of Program
        The chosen protocols in the archive's order. Never empty.

    Raises
    ------
    ValueError
        If the archive holds no protocol, or ``wanted`` names none of them,
        or a literal ``wanted`` names several.
    """
    if not address.parse(wanted).pattern:
        return [_select_program(archive, wanted, path)]
    candidates = _program_paths(archive)
    return address.resolve_all(wanted, candidates, what="protocol", source=path)


def _path_components(name: str, printed: str) -> tuple[str, ...]:
    """Split a printed or stored path into address components.

    Parameters
    ----------
    name : str
        The scan's own name, which the path must end in to be usable as one.
    printed : str
        The path the document carries -- the archive's own tree, written by
        :func:`..paths.join` with ``/`` between components and ``\\/`` for
        a ``/`` inside a name, or the one a printout puts in each scan's
        header box, whose separators are backslashes.

    Returns
    -------
    tuple of str
        The components, outermost first. A release that prints no path, or
        one whose path does not end in the scan's own name, leaves the scan
        addressable by its name alone -- which is all a single-protocol
        export needs, and is better than addressing it by something the
        printout meant for its protocol.
    """
    text = str(printed or "")
    # A printout separates with backslashes and a name may hold a "/", so
    # only a backslash splits one; an archive path's only backslashes are
    # the escapes paths.join writes. Empty components are dropped, which
    # absorbs both the UNC-style root a printout leads with and the doubled
    # separator one export spells.
    if _PRINTED_SEPARATOR.search(text):
        parts = [part for part in text.split("\\") if part]
    else:
        parts = paths.split(text)
    if not parts or parts[-1] != name:
        return (name,)
    return tuple(parts)


def _scan_paths(protocol: Mapping[str, Any]) -> list[tuple[tuple[str, ...], dict]]:
    """Every scan of a loaded protocol, with its full path.

    Parameters
    ----------
    protocol : mapping
        A serialized protocol.

    Returns
    -------
    list of tuple
        ``(path components, scan)`` in acquisition order.
    """
    return [
        (_path_components(scan.get("name", ""), scan.get("path", "")), scan)
        for scan in protocol.get("scans", [])
    ]


def restrict_to_scan(protocol: Mapping[str, Any], wanted: str, source: str) -> dict:
    """Narrow a loaded protocol to the scans an address names.

    Every command that reads a protocol accepts a scan address, so each one
    can answer about a single scan rather than the whole of it -- which
    matters most where the whole of it is large: an archive's parameter tree
    runs 514 to 2020 assignments a scan. A literal address names one scan; a
    ``re:`` pattern keeps every scan it matches, in acquisition order.

    Each scan keeps its own ``index``, so a listing of one scan still says
    where in the protocol it sits rather than renumbering it to zero.

    Parameters
    ----------
    protocol : mapping
        A serialized protocol.
    wanted : str
        The scan address.
    source : str
        The file, for the message.

    Returns
    -------
    dict
        A shallow copy carrying those scans alone, and no pause steps.

    Raises
    ------
    ValueError
        If the address names no scan of this protocol, or a literal address
        names more than one.
    """
    narrowed = {**protocol, "scans": _select_scans(protocol, wanted, source)}
    # A pause is placed by the index of the scan it precedes, which the
    # scans left no longer number contiguously, so none can be placed.
    narrowed.pop("pauses", None)
    return narrowed


def _scan_over_a_directory(args: argparse.Namespace) -> str | None:
    """Refuse a scan address given against a directory of inputs.

    An address names one scan of one protocol. Applied across a walked tree
    it would either match in several files or silently in one, and neither is
    a request anyone made.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments, read for ``scan`` and ``input``.

    Returns
    -------
    str or None
        The message to print, or ``None`` when the combination is fine.
    """
    if args.scan is not None and os.path.isdir(args.input):
        return (
            "--scan names one scan of one protocol, so it cannot be given with "
            f"a directory; name a single file under {args.input} instead"
        )
    return None


def _archive_given_to_parse(path: str) -> str | None:
    """Redirect an ``.exar1`` archive given to ``parse`` to ``archive``.

    ``parse`` reads printouts, and handing it an archive otherwise reaches
    PyMuPDF, whose "Failed to open file ... as type exar1" reads like a
    corrupt file rather than the wrong subcommand. It is a redirect rather
    than a dispatch on purpose: the two commands write different documents
    -- printed cards against the stored ASCCONV tree -- and a schema that
    silently followed the input's extension would be the worse confusion.

    Parameters
    ----------
    path : str
        The ``parse`` input, a file or a directory.

    Returns
    -------
    str or None
        The message to print, or ``None`` when the input is not an archive.
        A directory is never refused, since ``parse`` walks it for PDFs only.
    """
    if os.path.isdir(path) or not path.lower().endswith(EXAR_SUFFIX):
        return None
    return (
        f"{path} is an .exar1 archive, and 'parse' reads PDF printouts; use "
        f"'spt archive {path}' to read an archive into JSON"
    )


def _restrict_parsed(protocol: "Protocol", wanted: str, source: str) -> None:
    """Narrow a freshly parsed protocol to the scans an address names.

    One scan for a literal address, every match for a ``re:`` pattern.

    Operates on the model rather than the serialized form, because ``parse``
    writes its JSON from the model and filtering afterwards would mean
    serializing the whole protocol to discard most of it.

    Parameters
    ----------
    protocol : Protocol
        The parsed protocol, modified in place.
    wanted : str
        The scan address.
    source : str
        The file, for the message.

    Returns
    -------
    None

    Raises
    ------
    ValueError
        If the address names no scan, or a literal address names more than one.
    """
    candidates = [(_path_components(scan.name, scan.path), scan) for scan in protocol.scans]
    protocol.scans = address.resolve_all(wanted, candidates, what="scan", source=source)


def _load_one(
    path: str,
    version: str,
    program: str | None,
    scan: str | None,
    need_flat: bool = False,
) -> dict:
    """Load a protocol and narrow it to the scans an address names, if any.

    The scan address is resolved before loading as well as after: it can name
    the protocol holding it, so a backup does not need its protocol named
    separately just to reach a scan the address already identifies.

    Parameters
    ----------
    path : str
        A PDF, an ``.exar1`` archive, or previously parsed JSON.
    version : str
        Release profile to force for a PDF, or ``"auto"``.
    program : str or None
        A protocol address, or ``None``.
    scan : str or None
        A scan address, or ``None`` to keep the whole protocol.
    need_flat : bool, optional
        Whether the caller reads the flattened view. Default ``False``.

    Returns
    -------
    dict
        The protocol, carrying only the addressed scans when ``scan`` was
        given.

    Raises
    ------
    OSError, ValueError
        As :func:`_load_protocol` and :func:`restrict_to_scan` do.
    """
    resolved = _archive_program(path, scan, program)
    protocol = _load_protocol(path, version, need_flat=need_flat, program=resolved)
    if scan is None:
        return dict(protocol)
    return restrict_to_scan(protocol, scan, path)


def _select_scan(protocol: Mapping[str, Any], wanted: str, label: str) -> dict:
    """Find one scan of a protocol by address or by index.

    The address is as much of the scan's path as it takes to name one -- see
    :mod:`..address`. Within a protocol already chosen, a bare name is
    usually enough; the leading components matter where a name repeats across
    protocols of a backup, and an occurrence (``name#2``) where it repeats
    inside one protocol, which 11 of one backup's 31 protocols do.

    Parameters
    ----------
    protocol : mapping
        A serialized protocol.
    wanted : str
        A scan address, or a zero-based index within the protocol.
    label : str
        Which side this is, for the error message.

    Returns
    -------
    dict
        The serialized scan.

    Raises
    ------
    ValueError
        If the address names no scan, or names more than one.
    """
    scans = list(protocol.get("scans", []))
    parsed = address.parse(wanted)
    if parsed.index is not None:
        if 0 <= parsed.index < len(scans):
            return scans[parsed.index]
        raise ValueError(
            f"{label}: no scan at index {parsed.index}; the protocol has {len(scans)}"
        )
    return address.select(parsed, _scan_paths(protocol), what="scan", source=label)


def _select_scans(protocol: Mapping[str, Any], wanted: str, label: str) -> list[dict]:
    """Find the scans of a protocol an address or index names.

    :func:`_select_scan` for a caller that can report on several: a ``re:``
    pattern keeps every scan it matches, where a literal address or an index
    still names exactly one.

    Parameters
    ----------
    protocol : mapping
        A serialized protocol.
    wanted : str
        A scan address, a ``re:`` pattern, or a zero-based index.
    label : str
        The file, for the error message.

    Returns
    -------
    list of dict
        The serialized scans in acquisition order. Never empty.

    Raises
    ------
    ValueError
        If the address names no scan, or a literal address names more than one.
    """
    parsed = address.parse(wanted)
    if not parsed.pattern:
        return [_select_scan(protocol, wanted, label)]
    return address.select_all(parsed, _scan_paths(protocol), what="scan", source=label)


def _archive_program(path: str, scan: str | None, program: str | None) -> str | None:
    """The protocol address to load a side of a comparison with.

    A no-op unless the input is an archive and a scan was named for it: a PDF
    holds one protocol, and without a scan there is nothing to resolve a
    protocol from.

    Parameters
    ----------
    path : str
        The input.
    scan : str or None
        The scan address named for this side, if any.
    program : str or None
        The protocol address named for this side, if any. It wins.

    Returns
    -------
    str or None
        The protocol address to pass to :func:`_load_protocol`.
    """
    if program is not None or scan is None or not path.lower().endswith(EXAR_SUFFIX):
        return program
    return _program_for_scan(path, scan, program)


def _program_for_scan(path: str, wanted: str, program: str | None) -> str | None:
    """Which protocol of an archive holds an addressed scan.

    A scan cannot be looked up until a protocol has been chosen, and a
    protocol cannot be chosen from a backup without being named -- so a bare
    scan address would be refused for wanting a protocol it is perfectly
    capable of identifying. This closes that circle by searching every
    protocol's scans first, which costs one extra read of the archive: 0.03 s
    on the 31-protocol backup, against the whole-file read it repeats.

    An index names no scan, so it cannot say which protocol it belongs to;
    only the components above it can, and a bare index therefore still needs
    the protocol named. That is the honest answer rather than a gap -- index
    3 of a backup means nothing until "of what" is settled.

    Parameters
    ----------
    path : str
        The archive.
    wanted : str
        The scan address.
    program : str or None
        A protocol address the caller already has, which wins.

    Returns
    -------
    str or None
        A protocol address to load with, or ``None`` to leave the choice to
        :func:`_select_program` -- a lone protocol needs no naming, and an
        ambiguous one is its refusal to make.

    Raises
    ------
    ValueError
        If the scan address names scans in more than one protocol, listing
        them, since that is the same refusal wherever it is raised. A
        ``re:`` pattern may match any number of scans, but all in one
        protocol: a command reads one protocol at a time.
    """
    if program is not None:
        return program
    archive = _read_archive(path)
    programs = _program_paths(archive)
    if len(programs) < 2:
        return None
    parsed = address.parse(wanted)
    if parsed.index is not None:
        return paths.join(parsed.parents) or None

    candidates: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    for program_path, node in programs:
        for step in node.steps:
            if step.runs_a_protocol:
                candidates.append((program_path + (step.name,), program_path))
    if not parsed.pattern:
        return paths.join(address.select(parsed, candidates, what="scan", source=path))
    holders = list(dict.fromkeys(address.select_all(parsed, candidates, what="scan", source=path)))
    if len(holders) > 1:
        listed = "\n  ".join(paths.join(holder) for holder in holders)
        raise ValueError(
            f"{path}: {parsed!s} matches scans in {len(holders)} protocols, and one is "
            f"read at a time. Name it with --program, or put its path in the pattern:"
            f"\n  {listed}"
        )
    return paths.join(holders[0])


def _same_file(left: str, right: str) -> bool:
    """Whether two command-line paths name the same file on disk.

    Compared by resolved path rather than by string, so ``./a.pdf`` and
    ``a.pdf`` are recognized as one file.

    Parameters
    ----------
    left, right : str
        Paths as given on the command line.

    Returns
    -------
    bool
        ``True`` when both resolve to the same existing file.
    """
    try:
        return os.path.samefile(left, right)
    except OSError:  # one of them does not exist; let the loader report it
        return False


def _scan_selection(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """Which scan was requested for each side, before any defaulting.

    ``None`` on a side means no scan was named for it, which is what
    distinguishes "compare the whole protocols" from "compare one scan
    against a scan of the same name".

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command-line arguments, read for ``scan``, ``left_scan`` and
        ``right_scan``.

    Returns
    -------
    tuple
        ``(left, right)``, each a scan name, an index, or ``None``.

    Raises
    ------
    ValueError
        If the two spellings are mixed, or ``--scan`` is given too often.
    """
    repeated = list(args.scan or [])
    explicit = (args.left_scan, args.right_scan)
    if repeated and any(name is not None for name in explicit):
        raise ValueError("--scan cannot be combined with --left-scan or --right-scan")
    if any(name is not None for name in explicit):
        return explicit
    if len(repeated) > 2:
        raise ValueError("--scan may be given at most twice")
    if not repeated:
        return None, None
    if len(repeated) == 1:
        return repeated[0], None
    return repeated[0], repeated[1]


def _run_list(args: argparse.Namespace) -> int:
    """Run the ``list`` subcommand.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command-line arguments.

    Returns
    -------
    int
        ``0`` on success, ``1`` when the input could not be read.
    """
    try:
        protocol = _load_one(args.input, args.version, args.program, args.scan)
    except (OSError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    rows = build_listing(protocol)
    if args.json:
        payload = {
            "source_file": protocol.get("source_file", ""),
            "software_version": protocol.get("software_version", ""),
            "scans": [row.to_dict() for row in rows],
            "total_seconds": round(sum(r.seconds for r in rows if r.seconds is not None), 3),
            "unreadable": sum(1 for r in rows if r.seconds is None),
        }
        if args.pauses:
            payload["pauses"] = list(protocol.get("pauses", []))
        sets = link_sets(protocol)
        if sets:
            payload["link_sets"] = [entry.to_dict() for entry in sets]
        text = _json_text(payload)
    else:
        text = render_listing(protocol, rows, link_options=args.link_options, pauses=args.pauses)

    if args.out:
        _write_text(args.out, text)
    else:
        print(text)
    return 0


def _run_summary(args: argparse.Namespace) -> int:
    """Run the ``summary`` subcommand.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command-line arguments.

    Returns
    -------
    int
        ``0`` on success, ``1`` when the input or the catalog could not be
        read. A protocol running third-party sequences is the expected case
        on a research protocol and is not an error.
    """
    try:
        catalog = load_catalog(args.catalog)
        protocol = _load_one(args.input, args.version, args.program, args.scan)
    except (OSError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    for problem in check_catalog(catalog):
        # Reported rather than raised, as in 'sequences': a flawed overlay
        # entry should not stop the shipped signatures from being useful.
        print(f"catalog: {problem}", file=sys.stderr)

    summary = build_summary(protocol, catalog)
    text = _json_text(summary.to_dict()) if args.json else render_summary(summary)

    if args.out:
        _write_text(args.out, text)
    else:
        print(text)
    return 0


def _run_sequences(args: argparse.Namespace) -> int:
    """Run the ``sequences`` subcommand.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command-line arguments.

    Returns
    -------
    int
        ``0`` on success, ``1`` when the input or the catalog could not be
        read. Finding third-party sequences is not a failure: they are the
        expected result on a research protocol, and making them an exit code
        would turn every such run into a scripted error.
    """
    try:
        catalog = load_catalog(args.catalog)
        protocol = _load_one(args.input, args.version, args.program, args.scan)
    except (OSError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    for problem in check_catalog(catalog):
        # Reported rather than raised: a flawed overlay entry should not stop
        # the shipped signatures from being useful.
        print(f"catalog: {problem}", file=sys.stderr)

    found = identify_protocol(protocol, catalog)
    if args.json:
        counts = summarize(found)
        payload = {
            "source_file": protocol.get("source_file", ""),
            "software_version": protocol.get("software_version", ""),
            "counts": counts,
            "families": sorted({describe(i) for i in found if i.verdict == THIRD_PARTY}),
            "scans": [
                {
                    "index": i.index,
                    "name": i.name,
                    "sequence": i.binary,
                    **i.to_dict(include_note=args.explain),
                }
                for i in found
                if i.verdict in SELECTORS.get(args.only, (THIRD_PARTY, UNRECOGNIZED, STOCK))
            ],
        }
        text = _json_text(payload)
    else:
        text = render_sequences(protocol, found, explain=args.explain, only=args.only)

    if args.out:
        _write_text(args.out, text)
    else:
        print(text)
    return 0


def _run_diff(args: argparse.Namespace) -> int:
    """Run the ``diff`` subcommand.

    Two modes, chosen by whether any scan was named. With two inputs and no
    scan named, the protocols are compared scan by scan. Naming a scan for
    either side compares single scans instead: one from each input, or two
    from the same input when only one is given. ``--left-scan`` and
    ``--right-scan`` say which side each name belongs to; ``--scan`` is the
    positional shorthand for the same thing.

    Which *protocol* each side takes from an ``.exar1`` archive is a separate
    question, since a backup holds every protocol on the scanner:
    ``--left-program`` and ``--right-program`` answer it. Naming a different
    one on each side of a single archive compares two of its protocols, which
    is why the guard on a lone input asks for a scan pair only when both
    sides want the same program, and why one side's parse is reused for the
    other only when the paths *and* the programs agree.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command-line arguments.

    Returns
    -------
    int
        ``0`` when the two sides matched, ``1`` when they differed or the
        request could not be satisfied. Comparing whole protocols, "differed"
        covers a scan present on one side only as well as a substantive
        parameter difference; comparing two named scans, only the latter can
        arise.
    """
    try:
        name_left, name_right = _scan_selection(args)
    except ValueError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    # One input names one protocol, so something has to say what the two
    # sides are. Two scans of it is the original answer; two *programs* of it
    # is the other, which a multi-program archive makes possible -- a backup
    # holds every protocol on the scanner, and comparing two of them should
    # not require exporting either one first.
    one_program = args.left_program == args.right_program
    if args.right is None and one_program and (name_left is None or name_right is None):
        print(
            "comparing within one file needs a scan for each side "
            "(--left-scan NAME --right-scan NAME), or a protocol for each side "
            "of an .exar1 archive (--left-program NAME --right-program NAME); "
            "pass a second file to compare protocols",
            file=sys.stderr,
        )
        return 1

    # A side left unnamed takes the other side's name, so naming one scan
    # compares it against its counterpart without repeating the name.
    if name_left is not None or name_right is not None:
        name_left = name_left if name_left is not None else name_right
        name_right = name_right if name_right is not None else name_left

    right_path = args.right if args.right is not None else args.left
    try:
        # A scan address can name the protocol holding it, so it is resolved
        # before loading rather than after: otherwise a backup would refuse a
        # perfectly specific address for wanting a protocol that address
        # already identifies.
        left_program = _archive_program(args.left, name_left, args.left_program)
        right_program = _archive_program(right_path, name_right, args.right_program)

        left = _load_protocol(args.left, args.version, program=left_program)
        # Naming the same file on both sides is the same request as omitting
        # the second one, so it costs one parse rather than two -- but only
        # when the same protocol is wanted from it. Two programs of one
        # backup are two different protocols, and reusing the parse would
        # compare one of them against itself.
        if _same_file(args.left, right_path) and left_program == right_program:
            right = left
        else:
            right = _load_protocol(right_path, args.version, program=right_program)
    except (OSError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    try:
        sections = resolve_sections(args.sections, left, right)
    except ValueError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    normalize = not args.exact_keys
    try:
        if name_left is not None:
            vocabularies = (None, None)
            if normalize and not args.no_vocabulary:
                vocabularies = (
                    load_vocabulary(left.get("software_version") or "", args.vocabulary),
                    load_vocabulary(right.get("software_version") or "", args.vocabulary),
                )
            scan = diff_scans(
                _select_scan(left, name_left, args.left),
                _select_scan(right, name_right, args.right or args.left),
                normalize=normalize,
                vocabulary_left=vocabularies[0],
                vocabulary_right=vocabularies[1],
                sections=sections,
            )
            payload = scan.to_dict()
            # The note leads the report here rather than sitting inside the
            # scan block: in this mode the two scans were named separately, so
            # which name belongs to which file is the first thing to state.
            note = name_mismatch_note(scan.name_left, scan.name_right)
            scoped = section_filter_note(sections)
            text = "\n".join(
                [
                    f"--- {args.left}: {scan.name_left}",
                    f"+++ {args.right or args.left}: {scan.name_right}",
                    *([note] if note is not None else []),
                    *([scoped] if scoped is not None else []),
                    "",
                    *render_scan(scan, show_cosmetic=args.show_cosmetic, note_rename=False),
                ]
            )
            differences = len(scan.substantive)
        else:
            result = diff_protocols(
                left,
                right,
                normalize=normalize,
                use_vocabulary=not args.no_vocabulary,
                extra_vocabulary_dir=args.vocabulary,
                sections=sections,
            )
            payload = result.to_dict()
            text = render_protocol(
                result,
                show_cosmetic=args.show_cosmetic,
                show_identical=args.show_identical,
                sections=sections,
            )
            # Not the parameter count alone: a protocol carrying a scan the
            # other does not have differs from it, and that scan has no
            # parameters to contribute to the count.
            differences = result.differs
    except ValueError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    if sections is not None:
        # The counts in the payload describe the filtered view, so the
        # filter travels with them.
        payload["sections"] = sections
    rendered = _json_text(payload) if args.json else text
    try:
        if args.out:
            _write_text(args.out, rendered)
        else:
            print(rendered)
    except OSError as exc:
        print(f"could not write the report: {exc}", file=sys.stderr)
        return 1

    return 1 if differences else 0


def _render_policy_report(report: PolicyReport, quiet: bool) -> str:
    """Render a policy report as text.

    Parameters
    ----------
    report : PolicyReport
        The findings for one protocol.
    quiet : bool
        Whether to omit the passing summary lines.

    Returns
    -------
    str
        The report.
    """
    lines: list[str] = []
    name = os.path.basename(report.source_file) or report.source_file
    header = f"{name} ({report.software_version}) against policy {report.policy!r}"
    lines.append(header)
    if not report.violations:
        if not quiet:
            lines.append(f"  {report.checked} readings checked, all within preference")
    else:
        by_scan: dict[tuple, list] = {}
        for violation in report.violations:
            by_scan.setdefault((violation.scan_index, violation.scan_name), []).append(violation)
        for (index, scan_name), found in sorted(by_scan.items()):
            lines.append(f"  scan {index}: {scan_name}")
            for violation in found:
                mark = "!" if violation.severity == "error" else "?"
                lines.append(
                    f"    {mark} {violation.key} = {violation.value!r} "
                    f"[{violation.section}] -- prefer {violation.expected}"
                )
                if violation.detail:
                    lines.append(f"        {violation.detail}")
                if violation.reason:
                    lines.append(f"        {violation.reason}")
    if report.unused_rules and not quiet:
        lines.append(
            "  rules that matched nothing: " + ", ".join(repr(r) for r in report.unused_rules)
        )
    if not quiet or report.violations:
        errors = len(report.errors)
        warnings = len(report.violations) - errors
        lines.append(f"  {report.checked} readings checked, {errors} errors, {warnings} warnings")
    return "\n".join(lines)


def _run_check(args: argparse.Namespace) -> int:
    """Run the ``check`` subcommand.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command-line arguments.

    Returns
    -------
    int
        ``0`` when nothing failed, ``1`` when a violation was found or an
        input could not be read. Warnings alone pass with ``--warnings-ok``.
    """
    try:
        policy = load_policy(args.policy, args.policy_dir)
    except PolicyError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    refusal = _scan_over_a_directory(args)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1

    targets = _inputs(args.input)
    if not targets:
        print(f"no PDFs found under {args.input}", file=sys.stderr)
        return 1

    reports = []
    failures = 0
    for target in targets:
        try:
            protocol = _load_one(target, args.version, args.program, args.scan, need_flat=True)
        except (OSError, ValueError) as exc:
            print(f"{exc}", file=sys.stderr)
            failures += 1
            continue
        vocabulary = load_vocabulary(protocol.get("software_version") or "")
        report = check_protocol(protocol, policy, vocabulary)
        report.source_file = report.source_file or target
        reports.append(report)

    if args.json:
        rendered = _json_text([r.to_dict() for r in reports])
    else:
        rendered = "\n\n".join(_render_policy_report(r, args.quiet) for r in reports)

    try:
        if args.out:
            _write_text(args.out, rendered)
        else:
            print(rendered)
    except OSError as exc:
        print(f"could not write the report: {exc}", file=sys.stderr)
        return 1

    errors = sum(len(r.errors) for r in reports)
    warnings = sum(len(r.violations) - len(r.errors) for r in reports)
    if failures or errors:
        return 1
    if warnings and not args.warnings_ok:
        return 1
    return 0


def _run_vocab(args: argparse.Namespace) -> int:
    """Run the ``vocab`` subcommand.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command-line arguments.

    Returns
    -------
    int
        ``0`` on success, ``1`` when a check found problems or an input could
        not be read.
    """
    extra = getattr(args, "vocabulary", None)
    if args.vocab_command == "list":
        return _vocab_list(args, extra)
    if args.vocab_command == "check":
        problems = check(available(extra), extra)
        if args.against:
            try:
                problems += verify_aliases(
                    _load_protocol(args.against[0], "auto", program=args.left_program),
                    _load_protocol(args.against[1], "auto", program=args.right_program),
                    extra,
                )
            except (OSError, ValueError) as exc:
                print(f"{exc}", file=sys.stderr)
                return 1
        for problem in problems:
            print(problem, file=sys.stderr)
        if not problems:
            print(f"{len(available(extra))} vocabularies, no problems found")
        return 1 if problems else 0
    return _vocab_suggest(args, extra)


def _vocab_list(args: argparse.Namespace, extra: str | None) -> int:
    """Print vocabulary mappings.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments, read for ``version`` and ``canonical``.
    extra : str or None
        An overlay directory.

    Returns
    -------
    int
        ``0`` on success, ``1`` if a named release has no vocabulary.
    """
    versions = [args.version] if args.version else available(extra)
    if args.version and args.version not in available(extra):
        print(
            f"no vocabulary for {args.version!r}; have {', '.join(available(extra))}",
            file=sys.stderr,
        )
        return 1

    if args.canonical:
        print(f"{args.canonical}:")
        for version in versions:
            labels = load_vocabulary(version, extra).labels(args.canonical)
            print(f"  {version:8s} {', '.join(labels) if labels else '(no mapping)'}")
        return 0

    for version in versions:
        vocabulary = load_vocabulary(version, extra)
        print(f"{version} ({len(vocabulary.aliases)} mappings)")
        for label, canonical in sorted(vocabulary.aliases.items()):
            note = vocabulary.notes.get(label, "")
            print(f"  {label:34s} -> {canonical}")
            if note:
                print(f"  {'':34s}    note: {note}")
    return 0


def _vocab_suggest(args: argparse.Namespace, extra: str | None) -> int:
    """Propose candidate vocabulary entries from a matched pair of exports.

    Candidates are printed with the evidence behind them and are never
    applied. Co-occurrence alone is weak evidence: any two parameters that
    exist in only one release and sit in the same section co-occur perfectly,
    which is how a naive pass proposes nonsense like ``Save uncombined`` ->
    ``Radial Sorting``. Read the value columns before accepting anything.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments, read for the two inputs and ``min_support``.
    extra : str or None
        An overlay directory.

    Returns
    -------
    int
        ``0`` on success, ``1`` if an input could not be read.
    """
    try:
        left = _load_protocol(args.left, "auto", program=args.left_program)
        right = _load_protocol(args.right, "auto", program=args.right_program)
    except (OSError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    candidates = suggest_aliases(left, right, min_support=args.min_support, extra_dir=extra)
    if not candidates:
        print("no candidates above the support threshold")
        return 0

    print(
        f"# candidates for {left.get('software_version')} -> "
        f"{right.get('software_version')}, strongest first."
    )
    print("# Evidence only. Check the values agree in meaning before accepting one.\n")
    for c in candidates:
        print(f"{c.left_label!r} -> {c.right_label!r}")
        print(
            f"    seen in {c.support} scans | same section {c.section_ratio:.0%} "
            f"| same value {c.value_ratio:.0%}"
        )
        print(f"    {left.get('software_version')}: {c.left_values}")
        print(f"    {right.get('software_version')}: {c.right_values}")
    return 0


def use_utf8_output() -> None:
    """Make standard output carry the characters these protocols contain.

    Values printed from a protocol routinely include multiplication signs,
    superscripts, degree and micro signs. Windows leaves a *redirected*
    stdout on the legacy code page, so a report that renders fine in a
    console raises ``UnicodeEncodeError`` the moment it is piped to a file.
    JSON output is already written as UTF-8 explicitly, so this only brings
    the human-readable output in line with it.

    Returns
    -------
    None
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:  # a replaced stream, under capture or a pipe
            continue
        try:
            reconfigure(encoding="utf-8", errors="backslashreplace")
        except (OSError, ValueError):  # pragma: no cover - depends on stream
            pass


def _archive_output_path(source: str) -> str:
    """Where an archive's JSON goes when no destination is given.

    The suffix is appended rather than replaced. ``Potpourri_P1.exar1`` and
    ``Potpourri_P1.pdf`` share a stem, and several corpus directories hold
    both, so replacing the extension the way ``parse`` does would let a
    reading of the archive silently overwrite a parse of the printout.

    Parameters
    ----------
    source : str
        Path of the archive being read.

    Returns
    -------
    str
        The output path, such as ``Potpourri_P1.exar1.json``.
    """
    return source + ".json"


def _restrict_document(document: dict, wanted: str, source: str) -> None:
    """Narrow an archive document to the scans an address names.

    This is where a scan address earns the most: the parameter tree is 514 to
    2020 assignments a scan, so a whole-archive document is mostly the scans
    nobody asked about.

    A literal address names one scan; a ``re:`` pattern keeps every step it
    matches, across as many programs as hold one. The programs holding a
    match are kept and the rest dropped, and their counts are recomputed
    rather than left describing what was removed -- a stale ``scan_count``
    beside one step would be the kind of plausible-looking wrong number
    nothing catches.

    Parameters
    ----------
    document : dict
        The document from :func:`~..analysis.archive_view.describe`, modified in place.
    wanted : str
        The scan address.
    source : str
        The archive, for the message.

    Returns
    -------
    None

    Raises
    ------
    ValueError
        If the address names no scan of the archive, or a literal address
        names more than one.
    """
    candidates = [
        (_path_components(step.get("name", ""), step.get("path", "")), (index, step))
        for index, program in enumerate(document.get("programs", []))
        for step in program.get("steps", [])
    ]
    kept: dict[int, list[dict]] = {}
    for index, step in address.resolve_all(wanted, candidates, what="scan", source=source):
        kept.setdefault(index, []).append(step)
    programs = document.get("programs", [])
    document["programs"] = [_with_steps(programs[index], steps) for index, steps in kept.items()]
    document["program_count"] = len(document["programs"])


def _with_steps(program: dict, steps: list[dict]) -> dict:
    """Cut a program of an archive document down to some of its steps.

    Parameters
    ----------
    program : dict
        One entry of the document's ``programs``, modified in place.
    steps : list of dict
        The steps to keep, in running order.

    Returns
    -------
    dict
        ``program``, carrying those steps and counts recomputed for them.
    """
    program["steps"] = steps
    program["step_count"] = len(steps)
    program["scan_count"] = sum(1 for step in steps if step.get("runs_a_protocol"))
    program["pause_count"] = len(steps) - program["scan_count"]
    return program


def _run_archive(args: argparse.Namespace) -> int:
    """Run the ``archive`` subcommand.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments carrying ``input``, ``program``, ``out``, ``stdout``,
        ``ascconv`` and ``quiet``.

    Returns
    -------
    int
        ``0`` on success, ``1`` when the archive could not be read or written.
    """
    from .analysis import archive_view

    try:
        archive = _read_archive(args.input)
    except (OSError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    document = archive_view.describe(archive, args.input, ascconv=args.ascconv)
    if args.program is not None:
        try:
            wanted = _select_programs(archive, args.program, args.input)
        except ValueError as exc:
            print(f"{exc}", file=sys.stderr)
            return 1
        # Compared by path rather than by name: two protocols of one archive
        # can share a name, and filtering on it would keep both -- which is
        # the same collision --program exists to resolve.
        chosen = {paths.join(archive.path_of(one.instance)) for one in wanted}
        document["programs"] = [p for p in document["programs"] if p["path"] in chosen]
        document["program_count"] = len(document["programs"])

    if args.scan is not None:
        try:
            _restrict_document(document, args.scan, args.input)
        except ValueError as exc:
            print(f"{exc}", file=sys.stderr)
            return 1

    text = _json_text(document)
    if args.stdout:
        print(text)
        destination = "<stdout>"
    else:
        destination = args.out or _archive_output_path(args.input)
        try:
            _write_text(destination, text)
        except OSError as exc:
            print(f"could not write {destination}: {exc}", file=sys.stderr)
            return 1

    if not args.quiet:
        print(_summarize_archive(document, destination), file=sys.stderr)
    for warning in document.get("warnings", []):
        print(f"warning: {warning}", file=sys.stderr)
    return 0


def _summarize_archive(document: Mapping, destination: str) -> str:
    """One line describing what was read out of an archive.

    Counts copy references as well as scans because they are the part of an
    archive a printout cannot carry, so a run that found some has recovered
    something no PDF of the same protocol would have shown. It counts *those*
    rather than every relation: most relations in the corpus have an empty
    kind and no payload, and calling them links made a 19-link protocol
    report 117.

    Parameters
    ----------
    document : mapping
        The document :func:`..analysis.archive_view.describe` built.
    destination : str
        Where it was written.

    Returns
    -------
    str
        The summary line.
    """
    from .exar import COPY_REFERENCE

    programs = document.get("programs", [])
    scans = sum(int(p.get("scan_count", 0)) for p in programs)
    pauses = sum(int(p.get("pause_count", 0)) for p in programs)
    links = sum(
        sum(n for kind, n in p.get("relation_counts", {}).items() if kind == COPY_REFERENCE)
        for p in programs
    )
    other = sum(sum(p.get("relation_counts", {}).values()) for p in programs) - links
    parts = [
        str(document.get("software_version") or document.get("major_version", "?")),
        f"{len(programs)} protocols" if len(programs) != 1 else "1 protocol",
        f"{scans} scans",
    ]
    if pauses:
        parts.append(f"{pauses} pauses")
    if links:
        parts.append(f"{links} copy references")
    if other:
        parts.append(f"{other} other relations")
    return f"{' | '.join(parts)} -> {destination}"


def _run_tree(args: argparse.Namespace) -> int:
    """Run the ``tree`` subcommand.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments carrying ``input``, ``program``, ``scans``,
        ``counts``, ``json`` and ``out``.

    Returns
    -------
    int
        ``0`` on success, ``1`` when the archive could not be read or the
        tree could not be written. An archive holding no protocol is not an
        error: exporting an empty folder node rather than the protocol tree
        is an export mistake and reads correctly, and saying so is exactly
        what this command is for.
    """
    from .exar import tree as exar_tree

    try:
        archive = _read_archive(args.input)
        wanted = (
            _select_programs(archive, args.program, args.input)
            if args.program is not None
            else None
        )
    except (OSError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    roots = exar_tree.build(archive, programs=wanted, scans=args.scans)
    if args.json:
        payload = {
            "source_file": args.input,
            "format": "exar1",
            "baseline": archive.baseline,
            "roots": [node.to_dict() for node in roots],
            "counts": exar_tree.tally(roots),
        }
        text = _json_text(payload)
    else:
        text = exar_tree.render(roots, counts=args.counts)

    if args.out:
        try:
            _write_text(args.out, text)
        except OSError as exc:
            print(f"could not write {args.out}: {exc}", file=sys.stderr)
            return 1
    else:
        print(text)
    return 0


def _run_diffusion(args: argparse.Namespace) -> int:
    """Inventory embedded tables or export one with explicit DVS conventions."""
    from dataclasses import asdict

    from .exar.diffusion import find_diffusion

    try:
        archive = _read_archive(args.input)
        matches = find_diffusion(archive)
        if args.program is not None:
            program = _select_program(archive, args.program, args.input)
            ids = {p.instance.element_id for s in program.steps for p in s.protocols}
            matches = [m for m in matches if m.protocol_id in ids]
        if args.scan is not None:
            matches = [
                address.resolve(
                    args.scan,
                    [(m.path, m) for m in matches],
                    what="diffusion scan",
                    source=args.input,
                )
            ]
        if not matches:
            raise ValueError(
                "no embedded free-diffusion tables found; built-in direction sets "
                "are not reconstructed from their direction count"
            )
        if args.out:
            if len(matches) != 1:
                raise ValueError(
                    "export needs one table; use --scan to choose from:\n  "
                    + "\n  ".join(address.join(m.path) for m in matches)
                )
            refusal = _extract_destination_refusal(args.input, args.out, args.force)
            if refusal:
                raise ValueError(refusal)
            if not args.out.lower().endswith(".dvs"):
                raise ValueError("diffusion output must have a .dvs extension")
            matches[0].table.write_dvs(
                args.out,
                coordinate_system=args.coordinate_system,
                normalization=args.normalization,
                overwrite=args.force,
            )
        if args.json:
            payload = []
            for match in matches:
                row = asdict(match)
                row["table"].update(
                    coordinate_system=match.table.coordinate_system,
                    normalization=match.table.normalization,
                )
                payload.append(row)
            print(_json_text(payload))
        else:
            for match in matches:
                t = match.table
                print(
                    f"{address.join(match.path)}: {len(t.vectors)} vectors; "
                    f"coordinate={t.coordinate_system or 'unknown'} (code={t.coordinate_system_code}), "
                    f"normalization={t.normalization or 'unknown'} (code={t.normalization_code}), "
                    f"diffusion mode={t.diffusion_mode_code}; "
                    f"comment={t.comment!r}"
                )
            if args.out:
                print(f"wrote {args.out}")
        return 0
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _run_exar(args: argparse.Namespace) -> int:
    """Write a PDF's mapped parameters into a template archive.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments carrying ``archive``, ``input``, ``out`` and ``show``.

    Returns
    -------
    int
        Process exit status.
    """
    from .analysis.generate import build as exar_build
    from .analysis.validation import validate as semantic_validate

    try:
        archive = _read_archive(args.archive)
        protocol = _load_protocol(args.input, getattr(args, "release", "auto"))
    except (OSError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    try:
        target = (
            _select_program(archive, args.program, args.archive)
            if args.program is not None
            else None
        )
    except ValueError as exc:
        print(f"{exc}", file=sys.stderr)
        return 1
    try:
        report = exar_build.apply_protocol(archive, protocol, target)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(report.report(limit=args.show))

    semantic = semantic_validate(archive)
    for finding in semantic.findings:
        print(
            f"{finding.severity}: {finding.scan}: {finding.parameter}: {finding.message}",
            file=sys.stderr,
        )
    if not semantic.valid:
        return 1

    if args.out:
        refusal = _extract_destination_refusal(args.archive, args.out, args.force)
        if refusal:
            print(refusal, file=sys.stderr)
            return 1
        try:
            _write_archive_atomically(archive, args.out, validate_semantics=True)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"\nwrote {args.out}")
    else:
        print("\n(no --out given, so nothing was written)")
    return 0


def _run_extract(args: argparse.Namespace) -> int:
    """Copy chosen protocols out of an archive into a new one.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments carrying ``input``, ``programs``, ``out`` and
        ``force``.

    Returns
    -------
    int
        ``0`` when the new archive was written, ``1`` when the source could not
        be read, a protocol could not be resolved, the destination is the
        source or already exists without ``--force``, or the result failed
        validation.
    """
    from .exar import extract as exar_extract
    from .exar import validate as exar_validate

    refusal = _extract_destination_refusal(args.input, args.out, args.force)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1
    try:
        source = _read_archive(args.input)
        chosen: dict[str, "Program"] = {}
        for wanted in args.programs:
            for program in _select_programs(source, wanted, args.input):
                chosen.setdefault(program.instance.element_id, program)
        result = exar_extract.extract(source, [p.instance for p in chosen.values()])
    except (OSError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1

    problems = exar_validate.problems(result)
    if problems:
        print("the extracted archive is not structurally sound:", file=sys.stderr)
        for line in problems:
            print(f"  {line}", file=sys.stderr)
        return 1
    try:
        _write_archive_atomically(result, args.out)
    except OSError as exc:
        print(f"could not write {args.out}: {exc}", file=sys.stderr)
        return 1
    print(_extract_summary(result, args.out))
    return 0


def _extract_destination_refusal(source: str, out: str, force: bool) -> str | None:
    """Say why ``extract`` must not write to ``out``, if it must not.

    Parameters
    ----------
    source : str
        The archive being copied from.
    out : str
        The requested destination.
    force : bool
        Whether replacing an existing file was asked for.

    Returns
    -------
    str or None
        The refusal, or ``None`` when writing there is fine.
    """
    if os.path.exists(out) and os.path.exists(source) and os.path.samefile(source, out):
        return f"--out names the source archive {source}, which extract never modifies"
    if os.path.isdir(out):
        return f"--out {out} is a directory; name the archive file to write"
    if os.path.exists(out) and not force:
        return f"{out} already exists; pass --force to replace it"
    return None


def _write_archive_atomically(
    archive: "Archive", path: str, *, validate_semantics: bool = False
) -> None:
    """Write an archive to a temporary file beside ``path``, then move it there.

    ``store.write`` opens whatever database is already at its path and drops
    only the tables it is about to create, so writing over an unrelated
    SQLite file would leave that file's other tables inside the result. A
    fresh file renamed into place cannot inherit anything, and a failed write
    leaves the destination as it was.

    Parameters
    ----------
    archive : Archive
        The archive to write.
    path : str
        Destination path.
    validate_semantics : bool, optional
        Require structural and supported semantic checks after serialization.
        Used by the parameter-writing route; faithful extraction remains a copy.

    Returns
    -------
    None

    Raises
    ------
    OSError
        If the temporary file cannot be created, written or moved.
    ValueError
        If serialized validation was requested and failed.
    """
    import tempfile

    directory = os.path.dirname(os.path.abspath(path))
    handle, temporary = tempfile.mkstemp(suffix=EXAR_SUFFIX, dir=directory)
    os.close(handle)
    try:
        os.remove(temporary)
        archive.write(temporary)
        if validate_semantics:
            from .analysis.validation import validate

            report = validate(_read_archive(temporary))
            if not report.valid:
                raise ValueError(
                    "serialized archive failed validation: "
                    + "; ".join(f.message for f in report.findings if f.severity == "error")
                )
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def _extract_summary(archive: "Archive", out: str) -> str:
    """Describe what ``extract`` wrote.

    Parameters
    ----------
    archive : Archive
        The extracted archive.
    out : str
        Where it was written.

    Returns
    -------
    str
        One line naming the file and the counts, then each protocol's path
        and scan count.
    """
    programs = archive.programs
    scans = sum(1 for p in programs for step in p.steps if step.runs_a_protocol)
    lines = [f"wrote {out}: {len(programs)} protocol(s), {scans} scan(s)"]
    parents = archive.directory_parents
    for program in programs:
        count = sum(1 for step in program.steps if step.runs_a_protocol)
        where = paths.join(archive.path_of(program.instance, parents))
        lines.append(f"  {where} ({count} scan(s))")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Run the command line interface.

    Parameters
    ----------
    argv : list of str or None, optional
        Arguments to parse. Defaults to ``sys.argv[1:]``.

    Returns
    -------
    int
        ``0`` on success, ``1`` if any file failed. A batch run continues
        past a failing file and reports at the end.
    """
    use_utf8_output()
    args = build_parser().parse_args(argv)
    if not args.debug_timings:
        return _dispatch(args)
    timing.enable()
    try:
        return _dispatch(args)
    finally:
        # stderr, so a --stdout JSON stream stays parseable; and in a finally,
        # since the run that fails is often the one worth timing.
        print(timing.report(), file=sys.stderr)
        timing.disable()


def _run_validation(args: argparse.Namespace) -> int:
    """Report offline archive checks and optional scanner-observation records.

    Parameters
    ----------
    args : Namespace
        Input, JSON, program, and checklist options.

    Returns
    -------
    int
        Zero when supported checks pass, one on errors or failed checks.
    """
    from .analysis.roundtrip import checklist
    from .analysis.validation import validate

    try:
        archive = _read_archive(args.input)
        program = _select_program(archive, args.program, args.input) if args.program else None
        report = validate(archive, program=program)
        output = report.to_dict()
        if args.checklist:
            output["observations"] = checklist(archive, args.program)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(output, indent=2, ensure_ascii=False))
    else:
        print(
            f"{report.protocols_checked} protocols, {report.mappings_checked} mapped-store comparisons, {report.geometries_checked} single-group geometries checked"
        )
        for finding in report.findings:
            print(
                f"{finding.severity}: {finding.program}/{finding.scan}: {finding.parameter}: {finding.message}"
            )
        print("supported checks passed" if report.valid else "validation failed")
        print("scanner acceptance is not observed; see --json for unchecked scope")
        if args.checklist:
            print(json.dumps(output["observations"], indent=2, ensure_ascii=False))
    return 0 if report.valid else 1


def _run_roundtrip(args: argparse.Namespace) -> int:
    """Compare submitted and re-exported files, retaining all evidence.

    Parameters
    ----------
    args : Namespace
        File paths, program selectors, observations, and acceptance options.

    Returns
    -------
    int
        Zero for preserved supported semantics, or confirmed runnability when
        required. One for a failed comparison, missing observation, or bad input.
    """
    from .analysis.roundtrip import compare

    try:
        observations = None
        if args.observations:
            with open(args.observations, encoding="utf-8") as stream:
                observations = json.load(stream)
            if isinstance(observations, dict):
                observations = observations.get("observations")
            if not isinstance(observations, list) or any(
                not isinstance(r, dict) for r in observations
            ):
                raise ValueError(
                    "observations must be a checklist list or an object containing observations"
                )
        report = compare(
            _read_archive(args.sent),
            _read_archive(args.returned),
            sent_program=args.sent_program,
            returned_program=args.returned_program,
            observations=observations,
            allow_derived=args.allow_derived,
        )
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(
            f"{len(report['changes'])} substantive changes, {len(report['derived'])} derived-time changes, {len(report['churn'])} save-churn changes, {len(report['preview'])} Preview changes"
        )
        for category in ("changes", "derived"):
            for item in report[category]:
                print(f"{category}: {item['path']}: {item['before']!r} -> {item['after']!r}")
        for side in ("sent", "returned"):
            for finding in report[side + "_validation"]["findings"]:
                if finding["severity"] == "error":
                    print(f"{side}: {finding['scan']}: {finding['message']}")
        print(
            "supported semantics preserved" if report["preserved"] else "round-trip checks failed"
        )
        print(
            "all scans observed runnable"
            if report["scanner_confirmed"]
            else "scanner runnability is not confirmed"
        )
    passed = report["scanner_confirmed"] if args.require_runnable else report["preserved"]
    return 0 if passed else 1


def _dispatch(args: argparse.Namespace) -> int:
    """Run the subcommand ``args`` names.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command-line arguments.

    Returns
    -------
    int
        The subcommand's exit status, as :func:`main` documents.
    """
    if args.command == "mcp":
        try:
            from .mcp_server import serve
        except ModuleNotFoundError as exc:
            if (exc.name or "").partition(".")[0] != "mcp":
                raise
            print("Install siemens-protocol[mcp] to run spt mcp.", file=sys.stderr)
            return 1
        try:
            serve(args.root, args.output_dir)
        except (OSError, ValueError) as exc:
            print(f"spt mcp: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.command == "versions":
        return _list_versions()

    if args.command == "skill":
        return _run_skill(args)

    if args.command == "diffusion":
        return _run_diffusion(args)

    if args.command == "validate":
        return _run_validation(args)

    if args.command == "roundtrip":
        return _run_roundtrip(args)

    if args.command == "query":
        return _run_query(args)

    if args.command in {"patch", "assemble"}:
        return _run_edit(args)

    if args.command == "glossary":
        return _run_glossary(args)

    if args.command == "gui":
        return _run_gui(args)

    if args.command == "diff":
        return _run_diff(args)

    if args.command == "check":
        return _run_check(args)

    if args.command == "list":
        return _run_list(args)

    if args.command == "summary":
        return _run_summary(args)

    if args.command == "archive":
        return _run_archive(args)

    if args.command == "tree":
        return _run_tree(args)

    if args.command == "exar":
        return _run_exar(args)

    if args.command == "extract":
        return _run_extract(args)

    if args.command == "sequences":
        return _run_sequences(args)

    if args.command == "vocab":
        return _run_vocab(args)

    redirect = _archive_given_to_parse(args.input)
    if redirect is not None:
        print(redirect, file=sys.stderr)
        return 1

    targets = _inputs(args.input)
    if not targets:
        print(f"no PDFs found under {args.input}", file=sys.stderr)
        return 1
    refusal = _scan_over_a_directory(args)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1

    batch = os.path.isdir(args.input)

    options = ParseOptions(
        version=args.version,
        ocr=args.ocr,
        dpi=args.dpi,
        tesseract=args.tesseract,
        include_flat=args.flatten,
        debug=bool(args.emit_debug),
    )

    failures = 0
    for pdf in targets:
        try:
            result = parse_document(pdf, options)
        except Exception as exc:  # keep a batch run going past one bad file
            failures += 1
            print(f"{pdf}: {exc}", file=sys.stderr)
            if not batch:
                return 1
            continue

        if args.scan is not None:
            try:
                _restrict_parsed(result.protocol, args.scan, pdf)
            except ValueError as exc:
                print(f"{exc}", file=sys.stderr)
                return 1

        try:
            out_path = _write_outputs(result, args, pdf, batch, args.input if batch else None)
        except OSError as exc:
            failures += 1
            print(f"could not write output for {pdf}: {exc}", file=sys.stderr)
            if not batch:
                return 1
            continue

        if not args.quiet:
            print(_summarize(result.protocol, out_path), file=sys.stderr)
        for warning in result.protocol.warnings:
            print(f"  warning: {warning}", file=sys.stderr)

    return 1 if failures else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
