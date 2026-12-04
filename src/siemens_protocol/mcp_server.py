"""Local MCP adapter for the Siemens protocol analysis and archive APIs.

The server exposes read-only inspection tools over operator-configured input
roots and, when an output directory is configured, a two-step review/export
path for XA60 archive edits. Everything an agent needs to call a tool has to
be in the tool's schema or the server instructions -- the README is not
visible to it -- so arguments carry descriptions and the query language is a
typed model rather than an opaque object.
"""

from __future__ import annotations

import copy
import inspect
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from collections import Counter, OrderedDict
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import Annotated, Any, Callable, Literal, TypeVar
from uuid import uuid4

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field
from pymupdf import FileDataError

from . import REGISTRY, paths, publish
from .analysis import archive_view, glossary, roundtrip, validation
from .analysis.diff import diff_protocols, diff_scans, resolve_sections
from .analysis.edit import EditSession
from .analysis.links import link_sets
from .analysis.listing import build_listing
from .analysis.policy import check_protocol as run_policy
from .analysis.policy import load_policy
from .analysis.query import OPS, STATES, All, AnyOf, Not, Predicate, Query, search_files
from .analysis.sequences import default_catalog, identify_protocol, summarize
from .analysis.summary import build_summary
from .analysis.vocabulary import load_vocabulary
from .exar.archive import Archive, Program, read
from .exar.diffusion import find_diffusion
from .exar.extract import extract
from .exar.inspect import directories
from .protocol_io import load_export

LOGGER = logging.getLogger(__name__)
INPUT_SUFFIXES = {".pdf", ".exar1", ".json"}
REVIEW_SECONDS = 30 * 60
MAX_REVIEWS = 8
# Lists other than the paged one are returned up to this many entries; ask for
# one by name with ``collection`` to page through the rest.
SIDE_LIMIT = 100
# Loaded files kept in memory. A whole-scanner archive is ~100 MB on disk and
# takes seconds to read, which is the cost paging used to pay on every call.
ARCHIVE_CACHE = 2
DOCUMENT_CACHE = 8
CHOICE_LIMIT = 20

T = TypeVar("T")
ReleaseName = Literal[("auto", *REGISTRY.names())]
OperatorName = Literal[OPS]
ProgramPath = Annotated[
    list[str],
    Field(
        description=(
            "Exact program path components as inspect_archive lists them, "
            'e.g. ["Root", "Export", "Investigators", "Frederick", "Potpourri_P1"].'
        )
    ),
]
INSTRUCTIONS = """\
Tools for Siemens MR protocol exports: PDF printouts, parsed protocol JSON, and
XA .exar1 archives.

Workflow: list_inputs gives file references {"root": ALIAS, "path": RELATIVE}.
inspect_archive lists an archive's program paths; pass one as "program" in a
protocol reference. inspect_protocol's inventory gives each scan's "index"
(acquisition order) and, for archives, "step_index" (running order including
pauses); select a scan with either.

Queries (search_scans, lookup_glossary, patch selections) take name filters --
region, exam, protocol, scan, path, sequence, family, vendor -- matched
literally ignoring case, or as a regex when prefixed "re:". "where" is a
Boolean expression over displayed parameters: a predicate
{"parameter": "tr", "op": ">=", "value": "500 ms"}, or {"all": [...]},
{"any": [...]}, {"not": {...}}. Operators: = == != > >= < <= ~ (regex),
"state" with value known/missing/unknown/conflicting, and "exists" with no
value. Values with units are converted ("2 s" equals "2000 ms").

Results page their main list: each list is {"items", "total", "next_offset"}.
Pass page={"offset": next_offset} to continue and collection=NAME to page a
different list. Other lists are returned up to 100 entries.

Editing (when an output directory is configured): review_archive_change stages
a candidate and returns a review_id, a "summary" (finding counts by severity)
and a paged manifest; inspect_review pages the rest of it, e.g.
collection="serialized_semantic_validation.findings"; export_archive publishes
the exact reviewed bytes under a new name.

Offline validation reports only the package's supported checks. Scanner
acceptance needs scanner-return evidence (compare_scanner_return).
"""


class FileRef(BaseModel):
    """A file within a server-configured input root."""

    model_config = ConfigDict(extra="forbid")
    root: str = Field(description="Input root alias, as list_inputs reports it.")
    path: str = Field(description="Path relative to the root, with forward slashes.")


class ScanSelector(BaseModel):
    """Select one scan by exact name, acquisition index or archive step index.

    Every field given must match. Use an index to separate scans sharing a name.
    """

    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, description="Exact scan name.")
    index: int | None = Field(
        default=None, ge=0, description="Zero-based acquisition index from the inventory."
    )
    step_index: int | None = Field(
        default=None,
        ge=0,
        description="Zero-based running-order index including pauses (archives only).",
    )


class ProtocolRef(BaseModel):
    """A protocol export, or one exact program within an archive."""

    model_config = ConfigDict(extra="forbid")
    file: FileRef
    program: ProgramPath | None = Field(
        default=None,
        description="Program path components; required when an archive holds several.",
    )
    release: ReleaseName = Field(
        default="auto", description="PDF parser profile; 'auto' detects it."
    )
    scan: ScanSelector | None = Field(default=None, description="Narrow to one scan.")


class Page(BaseModel):
    """A window onto one list of a result."""

    model_config = ConfigDict(extra="forbid")
    offset: int = Field(default=0, ge=0, description="First item, from a previous next_offset.")
    limit: int = Field(default=20, ge=1, le=100, description="Items to return (at most 100).")


class ParameterCondition(BaseModel):
    """A condition on one displayed parameter; every occurrence must satisfy it."""

    model_config = ConfigDict(extra="forbid")
    parameter: str = Field(description="Printed label or canonical glossary name, e.g. 'tr'.")
    op: OperatorName = Field(
        default="=",
        description=(
            "Comparison; '~' is a case-insensitive regex, 'state' tests "
            f"{'/'.join(STATES)}, 'exists' takes no value."
        ),
    )
    value: str | int | float | bool | None = Field(
        default=None, description="Value, optionally with units such as '2 s' or '500 ms'."
    )


class AllConditions(BaseModel):
    """Every condition must hold."""

    model_config = ConfigDict(extra="forbid")
    all: list[Condition] = Field(description="Conditions that must all hold.")


class AnyCondition(BaseModel):
    """At least one condition must hold."""

    model_config = ConfigDict(extra="forbid")
    any: list[Condition] = Field(description="Conditions of which one must hold.")


class NotCondition(BaseModel):
    """Negate a condition; an unknown result stays unknown."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    negated: Condition = Field(alias="not", description="The condition to negate.")


Condition = ParameterCondition | AllConditions | AnyCondition | NotCondition


class QueryModel(BaseModel):
    """Select scans by hierarchy, name, sequence identity and parameter values.

    Name filters match literally ignoring case, or as a regex prefixed ``re:``.
    All given filters and ``where`` must hold together.
    """

    model_config = ConfigDict(extra="forbid")
    region: str | None = Field(default=None, description="Region (top-level folder) name.")
    exam: str | None = Field(default=None, description="Exam (investigator folder) name.")
    protocol: str | None = Field(
        default=None, description="Protocol (program) name, or trailing folder/protocol path."
    )
    scan: str | None = Field(default=None, description="Scan name.")
    path: str | None = Field(default=None, description="Full slash-joined scan path.")
    sequence: str | None = Field(default=None, description="Sequence binary, e.g. 'epfid'.")
    family: str | None = Field(default=None, description="Sequence family from the catalog.")
    vendor: str | None = Field(default=None, description="Sequence vendor, e.g. 'CMRR'.")
    where: Condition | None = Field(default=None, description="Boolean parameter expression.")
    aliases: dict[str, str] | None = Field(
        default=None, description="Extra parameter-name aliases, alias -> canonical name."
    )

    def to_query(self) -> Query:
        """Convert to the package's validated query.

        Returns
        -------
        Query
            The same selection as a :class:`~.analysis.query.Query`.

        Raises
        ------
        ValueError
            If the package rejects the expression.
        """
        return Query.from_dict(self.model_dump(by_alias=True, exclude_none=True))


for _model in (AllConditions, AnyCondition, NotCondition, QueryModel):
    _model.model_rebuild()


def to_query(model: QueryModel | None) -> Query:
    """Convert an optional query model, treating absence as "every scan".

    Parameters
    ----------
    model : QueryModel or None
        The query an agent sent, if any.

    Returns
    -------
    Query
        The validated package query.
    """
    return model.to_query() if model is not None else Query()


def page_items(items: list, page: Page | None) -> dict[str, Any]:
    """Cut one window out of a list.

    Parameters
    ----------
    items : list
        The whole collection.
    page : Page or None
        The window; the first default-sized page when omitted.

    Returns
    -------
    dict
        ``items`` in the window, the ``total`` and ``next_offset`` (``None`` at
        the end).
    """
    window = page or Page()
    end = window.offset + window.limit
    return {
        "items": items[window.offset : end],
        "total": len(items),
        "next_offset": end if end < len(items) else None,
    }


def collection_names(report: dict, nested: tuple[str, ...] = ()) -> list[str]:
    """Name every list a report holds, as ``collection`` accepts them.

    Parameters
    ----------
    report : dict
        A tool result before paging.
    nested : tuple of str, optional
        Keys of sub-reports whose lists are named ``<key>.<list>``.

    Returns
    -------
    list of str
        Collection names in report order.
    """
    names = []
    for key, value in report.items():
        if isinstance(value, list):
            names.append(key)
        elif key in nested and isinstance(value, dict):
            names.extend(f"{key}.{name}" for name in collection_names(value))
    return names


def page_report(
    report: dict,
    page: Page | None,
    collection: str | None,
    default: str,
    nested: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Page one list of a report and bound the others.

    A single window applied to every list made a page of scans also page
    away the warnings, so only the chosen collection follows ``page``.

    Parameters
    ----------
    report : dict
        A tool result before paging.
    page : Page or None
        Window for the chosen collection.
    collection : str or None
        The list to page; ``default`` when omitted.
    default : str
        The tool's main list.
    nested : tuple of str, optional
        Keys of sub-reports whose lists may be chosen as ``<key>.<list>``.

    Returns
    -------
    dict
        The report with every list replaced by ``{items, total, next_offset}``.

    Raises
    ------
    ToolError
        If ``collection`` names no list in this result.
    """
    chosen = collection or default
    names = collection_names(report, nested)
    if collection is not None and chosen not in names:
        raise ToolError(f"Unknown collection {chosen!r}. This result has: {', '.join(names)}.")
    side = Page(limit=SIDE_LIMIT)

    def walk(value: dict, prefix: str) -> dict:
        """Wrap the lists of ``value``, recursing into the nested sub-reports."""
        out = {}
        for key, item in value.items():
            name = prefix + key
            if isinstance(item, list):
                out[key] = page_items(item, page if name == chosen else side)
            elif not prefix and key in nested and isinstance(item, dict):
                out[key] = walk(item, name + ".")
            else:
                out[key] = item
        return out

    return walk(report, "")


def relative_path(value: str) -> Path:
    """Accept only a plain relative path that cannot leave its root.

    Parameters
    ----------
    value : str
        The path an agent sent.

    Returns
    -------
    Path
        The path, unchanged.

    Raises
    ------
    ToolError
        If the path is empty, absolute, drive-anchored, climbs with ``..``, uses
        backslashes or holds a NUL.
    """
    path = Path(value)
    windows_path = PureWindowsPath(value)
    if (
        not path.parts
        or path.is_absolute()
        or windows_path.anchor
        or ".." in path.parts
        or ".." in windows_path.parts
        or "\\" in value
        or "\0" in value
    ):
        raise ToolError("Use a root-relative path with forward slashes.")
    return path


def describe(function: Callable) -> str:
    """The agent-facing part of a numpydoc docstring.

    Parameters
    ----------
    function : callable
        A tool handler.

    Returns
    -------
    str
        The summary and extended description, without the numpydoc sections,
        which the argument schema already carries.
    """
    text = inspect.cleandoc(function.__doc__ or "")
    return re.split(r"\n\n(?:Parameters|Returns|Raises)\n-+\n", text)[0]


class Inputs:
    """Resolve file references within the configured roots, with a read cache.

    Parameters
    ----------
    roots : dict of str to Path
        Root alias to resolved directory.
    hidden : dict of str to Path, optional
        Further private directories to redact from messages, label to path.
    """

    def __init__(self, roots: dict[str, Path], hidden: dict[str, Path] | None = None) -> None:
        """Hold the roots and empty caches; see the class docstring."""
        self.roots = roots
        self.redactions = {**roots, **(hidden or {})}
        self._archives: OrderedDict[tuple, Archive] = OrderedDict()
        self._documents: OrderedDict[tuple, dict] = OrderedDict()
        self._rows: dict[int, tuple[Archive, list]] = {}

    def resolve(self, ref: FileRef, suffixes: set[str] = INPUT_SUFFIXES) -> Path:
        """Resolve a reference to a regular file inside its root.

        Parameters
        ----------
        ref : FileRef
            The reference.
        suffixes : set of str, optional
            Accepted lower-case suffixes.

        Returns
        -------
        Path
            The resolved file.

        Raises
        ------
        ToolError
            If the root is unknown, the file is missing, escapes its root
            through a link, or has an unaccepted suffix.
        """
        root = self.roots.get(ref.root)
        if root is None:
            raise ToolError("Unknown input root. Use list_inputs to discover configured roots.")
        candidate = root / relative_path(ref.path)
        try:
            path = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ToolError(f"File unavailable in input root: {ref.root}/{ref.path}") from None
        if not path.is_relative_to(root) or not path.is_file():
            raise ToolError(f"Expected a regular file within input root: {ref.root}/{ref.path}")
        if path.suffix.lower() not in suffixes or candidate.suffix.lower() != path.suffix.lower():
            raise ToolError(f"Unsupported file type: {ref.root}/{ref.path}")
        return path

    def discover(self, root_name: str) -> list[dict]:
        """List the PDFs and archives under one root.

        Parameters
        ----------
        root_name : str
            A configured root alias.

        Returns
        -------
        list of dict
            File references, sorted by path. Links leaving the root are omitted.
        """
        root = self.roots[root_name]
        found = []
        for directory, _, files in os.walk(root, followlinks=False):
            for name in files:
                path = Path(directory, name)
                if path.suffix.lower() not in {".pdf", ".exar1"}:
                    continue
                ref = FileRef(root=root_name, path=path.relative_to(root).as_posix())
                try:
                    self.resolve(ref)
                except ToolError:
                    continue
                found.append(ref.model_dump())
        return sorted(found, key=lambda ref: ref["path"])

    def clean(self, value: Any) -> Any:
        """Redact local directories and make a result JSON-safe.

        Parameters
        ----------
        value : Any
            A result or message, possibly nested.

        Returns
        -------
        Any
            The same structure with root paths replaced by their alias and
            non-finite floats replaced by ``None``.
        """
        if isinstance(value, str):
            ordered = sorted(self.redactions.items(), key=lambda pair: -len(str(pair[1])))
            for alias, root in ordered:
                for prefix in {str(root) + os.sep, root.as_posix() + "/"}:
                    value = value.replace(prefix, alias + "/")
                value = re.sub(re.escape(str(root)) + r"(?![\w.-])", alias, value)
            return value
        if isinstance(value, dict):
            return {key: self.clean(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.clean(item) for item in value]
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value

    @staticmethod
    def _remember(cache: OrderedDict, key: tuple, size: int, load: Callable[[], T]) -> T:
        """Return a cached value or load and keep it, least recently used first out.

        Parameters
        ----------
        cache : OrderedDict
            The cache to consult.
        key : tuple
            Full key, including the file's identity.
        size : int
            Entries to keep.
        load : callable
            Produces the value on a miss.

        Returns
        -------
        object
            The cached or freshly loaded value.
        """
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        value = load()
        cache[key] = value
        while len(cache) > size:
            cache.popitem(last=False)
        return value

    @staticmethod
    def _identity(path: Path) -> tuple:
        """Key a file on its path, modification time and size.

        Parameters
        ----------
        path : Path
            A resolved file.

        Returns
        -------
        tuple
            Changes whenever the file is replaced or rewritten.
        """
        stat = path.stat()
        return (str(path), stat.st_mtime_ns, stat.st_size)

    def archive(self, ref: FileRef) -> Archive:
        """Read an archive for inspection, reusing a recent read.

        The returned archive is shared: read it, never edit it. Anything that
        edits must call :func:`~.exar.archive.read` itself.

        Parameters
        ----------
        ref : FileRef
            An ``.exar1`` reference.

        Returns
        -------
        Archive
            The parsed archive.
        """
        path = self.resolve(ref, {".exar1"})
        return self._remember(
            self._archives, self._identity(path), ARCHIVE_CACHE, lambda: read(str(path))
        )

    def programs(self, archive: Archive) -> list[tuple[tuple[str, ...], Program]]:
        """Program paths of a cached archive, computed once per read.

        :attr:`~.exar.archive.Archive.programs` rebuilds every program's
        running order on each access, which is seconds on a whole-scanner
        export, so the rows are kept beside the archive they came from.

        Parameters
        ----------
        archive : Archive
            An archive returned by :meth:`archive`.

        Returns
        -------
        list of tuple
            ``(components, program)`` in store order.
        """
        held = self._rows.get(id(archive))
        if held is not None and held[0] is archive:
            return held[1]
        live = {id(value) for value in self._archives.values()}
        for key in [key for key in self._rows if key not in live]:
            del self._rows[key]
        rows = program_rows(archive)
        self._rows[id(archive)] = (archive, rows)
        return rows

    def protocol(self, ref: ProtocolRef) -> dict:
        """Load a protocol document from a PDF, parsed JSON or an archive program.

        Parameters
        ----------
        ref : ProtocolRef
            The file, the program within an archive, and the PDF release.

        Returns
        -------
        dict
            A private copy of the document; archive scans carry ``step_index``.

        Raises
        ------
        ToolError
            If a program is given for a non-archive, or names no single program.
        """
        path = self.resolve(ref.file)
        label = f"{ref.file.root}/{ref.file.path}"
        is_archive = path.suffix.lower() == ".exar1"
        if not is_archive and ref.program is not None:
            raise ToolError("Program paths apply to .exar1 archives.")

        def load() -> dict:
            """Read the document from disk."""
            if is_archive:
                archive = self.archive(ref.file)
                program = select_program(archive, ref.program, self.programs(archive))
                document = archive_view.as_protocol(archive, program, label)
                step_indices = (i for i, step in enumerate(program.steps) if step.runs_a_protocol)
                for scan, step_index in zip(document["scans"], step_indices):
                    scan["step_index"] = step_index
                return document
            document = load_export(str(path), ref.release, need_flat=False)
            document["source_file"] = label
            return document

        program = tuple(ref.program) if ref.program is not None else None
        key = (*self._identity(path), program, None if is_archive else ref.release)
        # Tools build new dicts from the document, but a shared object handed out
        # is one accidental assignment away from corrupting every later call.
        return copy.deepcopy(self._remember(self._documents, key, DOCUMENT_CACHE, load))


def program_rows(archive: Archive) -> list[tuple[tuple[str, ...], Program]]:
    """Pair each program with its path components.

    Parameters
    ----------
    archive : Archive
        The archive.

    Returns
    -------
    list of tuple
        ``(components, program)`` in store order.
    """
    return [(tuple(archive.path_of(program.instance)), program) for program in archive.programs]


def select_program(
    archive: Archive,
    path: list[str] | None,
    rows: list[tuple[tuple[str, ...], Program]] | None = None,
) -> Program:
    """Require one program, by exact path when the archive holds several.

    Parameters
    ----------
    archive : Archive
        The archive.
    path : list of str or None
        Exact path components, or ``None`` for a sole program.
    rows : list of tuple or None, optional
        Precomputed :func:`program_rows`; computed when omitted.

    Returns
    -------
    Program
        The selected program.

    Raises
    ------
    ToolError
        If nothing or more than one program matches. The message lists the
        programs whose last component matches the request first, since that is
        usually the near miss.
    """
    rows = program_rows(archive) if rows is None else rows
    matches = [
        program for components, program in rows if path is None or tuple(path) == components
    ]
    if len(matches) == 1:
        return matches[0]
    choices = [components for components, _ in rows]
    if path:
        wanted = path[-1].casefold()
        choices.sort(key=lambda components: components[-1].casefold() != wanted)
    shown = json.dumps(choices[:CHOICE_LIMIT], ensure_ascii=False)
    more = (
        f" ({len(choices) - CHOICE_LIMIT} more; use inspect_archive with match to find one)"
        if len(choices) > CHOICE_LIMIT
        else ""
    )
    raise ToolError(f"Select one exact program path. Choices: {shown}{more}.")


def select_scan(protocol: dict, selector: ScanSelector) -> dict:
    """Require exactly one scan matching every given selector field.

    Parameters
    ----------
    protocol : dict
        A loaded protocol document.
    selector : ScanSelector
        Name and/or indices.

    Returns
    -------
    dict
        The scan.

    Raises
    ------
    ToolError
        If no field is given, or the selector matches zero or several scans.
    """
    if selector.index is None and selector.step_index is None and not selector.name:
        raise ToolError("Specify a scan name or index.")
    scans = protocol["scans"]
    matches = [
        scan
        for scan in scans
        if (selector.index is None or selector.index == scan.get("index"))
        and (selector.step_index is None or selector.step_index == scan.get("step_index"))
        and (selector.name is None or selector.name == scan.get("name"))
    ]
    if len(matches) == 1:
        return matches[0]
    choices = [{"index": scan.get("index"), "name": scan.get("name")} for scan in matches or scans]
    raise ToolError(f"Select one scan by index. Choices: {choices[:CHOICE_LIMIT]}")


def require_flat(document: dict) -> None:
    """Refuse a document written without the flattened per-key view.

    Parameters
    ----------
    document : dict
        A loaded protocol document.

    Raises
    ------
    ToolError
        If any scan lacks ``flat``.
    """
    if any("flat" not in scan for scan in document["scans"]):
        raise ToolError("This operation needs the flattened view. Parse the original PDF again.")


def section_matches(name: str, wanted: str) -> bool:
    """Whether a printed section is the requested card or a page of it.

    Parameters
    ----------
    name : str
        A printed section title, e.g. ``Geometry - Common``.
    wanted : str
        The request, e.g. ``geometry`` or ``Geometry - Common``.

    Returns
    -------
    bool
        True on a case-insensitive exact match or a ``<wanted> - `` prefix.
    """
    name, wanted = name.casefold(), wanted.strip().casefold()
    return name == wanted or name.startswith(wanted + " - ")


def parameter_view(
    scan: dict, sections: list[str] | None, parameter: str | None, include_flat: bool
) -> dict:
    """One scan's parameters as rows, optionally narrowed.

    Parameters
    ----------
    scan : dict
        The selected scan.
    sections : list of str or None
        Cards or pages to keep.
    parameter : str or None
        Case-insensitive substring a parameter name must contain.
    include_flat : bool
        Whether to add the flattened per-key view, which repeats most rows.

    Returns
    -------
    dict
        Scan identity, ``available_sections``, ``sections`` rows and, on
        request, ``flat`` rows.

    Raises
    ------
    ToolError
        If a requested section matches nothing this scan prints.
    """
    printed = scan.get("sections", {})
    for wanted in sections or ():
        if not any(section_matches(name, wanted) for name in printed):
            raise ToolError(
                f"No section {wanted!r} in this scan. Available: {', '.join(printed)}."
            )
    needle = (parameter or "").casefold()

    def keep(section: str | None, key: str) -> bool:
        """Whether a row passes the section and name filters."""
        in_section = (
            section is None
            or not sections
            or any(section_matches(section, wanted) for wanted in sections)
        )
        return in_section and needle in key.casefold()

    view = {key: value for key, value in scan.items() if key not in {"sections", "flat"}}
    view["available_sections"] = list(printed)
    view["sections"] = [
        {"name": section, "parameter": key, "value": value}
        for section, values in printed.items()
        for key, value in values.items()
        if keep(section, key)
    ]
    if include_flat:
        view["flat"] = [
            {"key": key, **value} for key, value in scan.get("flat", {}).items() if keep(None, key)
        ]
    return view


@dataclass
class Review:
    """A staged candidate awaiting export."""

    staged: Path
    digest: str
    manifest: dict
    expires: float


def digest_file(path: Path) -> str:
    """SHA-256 of a file, read in blocks.

    Parameters
    ----------
    path : Path
        The file.

    Returns
    -------
    str
        Lower-case hex digest.
    """
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


REVIEW_REPORTS = ("semantic_validation", "serialized_semantic_validation")


def manifest_summary(manifest: dict) -> dict[str, Any]:
    """Condense a review manifest to what decides whether to export it.

    Parameters
    ----------
    manifest : dict
        A patch, assembly or extraction manifest.

    Returns
    -------
    dict
        ``valid``, finding counts by severity from the serialized candidate's
        semantic validation (the bytes that would be exported), the number of
        operations and of structural problems, and scanner acceptance.
    """
    report = manifest.get("serialized_semantic_validation") or manifest.get(
        "semantic_validation", {}
    )
    severities = Counter(finding["severity"] for finding in report.get("findings", []))
    structural = manifest.get("validation", []) + manifest.get("serialized_validation", [])
    return {
        "valid": report.get("valid"),
        "findings_by_severity": dict(sorted(severities.items())),
        "operations": len(manifest.get("operations", [])),
        "structural_problems": len(structural),
        "scanner_acceptance": manifest.get("scanner_acceptance"),
    }


def page_manifest(manifest: dict, page: Page | None, collection: str | None) -> dict[str, Any]:
    """Page one list of a review manifest and bound the rest.

    Parameters
    ----------
    manifest : dict
        A patch, assembly or extraction manifest.
    page : Page or None
        Window for the chosen list.
    collection : str or None
        The list to page, e.g. ``serialized_semantic_validation.findings``;
        ``operations`` for an edit and ``programs`` for an extraction.

    Returns
    -------
    dict
        The manifest with every list wrapped as ``{items, total, next_offset}``.
    """
    default = "operations" if "operations" in manifest else "programs"
    nested = tuple(key for key in REVIEW_REPORTS if key in manifest)
    return page_report(manifest, page, collection, default, nested)


EXPECTED_ERRORS = (ValueError, TypeError, KeyError, re.error, sqlite3.DatabaseError, FileDataError)

Collection = Annotated[
    str | None,
    Field(
        description="Which list of the result 'page' applies to; the tool's main list if omitted."
    ),
]
PageArg = Annotated[Page | None, Field(description="Window onto the paged list.")]
QueryArg = Annotated[
    QueryModel | None, Field(description="Scan selection; every scan when omitted.")
]
FilesArg = Annotated[list[FileRef], Field(description="Files to read, from list_inputs.")]
ReleaseArg = Annotated[ReleaseName, Field(description="PDF parser profile; 'auto' detects it.")]


def create_server(
    roots: dict[str, Path], output: Path | None = None, staging: Path | None = None
) -> FastMCP:
    """Create a server over operator-approved roots.

    Parameters
    ----------
    roots : dict of str to Path
        Input root alias to resolved directory.
    output : Path or None, optional
        Directory exports are published to; enables the write tools.
    staging : Path or None, optional
        Private directory on the same filesystem as ``output`` for staged
        candidates. Given together with ``output``.

    Returns
    -------
    FastMCP
        The configured server, not yet running.

    Raises
    ------
    ValueError
        If only one of ``output`` and ``staging`` is given.
    """
    if (output is None) != (staging is None):
        raise ValueError("Output and staging directories must be configured together.")
    hidden = {"<output>": output, "<staging>": staging} if output and staging else {}
    inputs = Inputs(roots, hidden)
    reviews: dict[str, Review] = {}
    server = FastMCP("siemens-protocol", instructions=INSTRUCTIONS)

    def tool(*, read_only: bool = True) -> Callable[[Callable], Callable]:
        """Register a handler with its docstring summary as the description.

        Parameters
        ----------
        read_only : bool, optional
            Whether the tool leaves every file untouched.

        Returns
        -------
        callable
            Decorator registering the handler and returning it unchanged.
        """

        def register(function: Callable) -> Callable:
            """Register ``function`` as a tool and return it."""
            server.tool(
                description=describe(function),
                annotations=ToolAnnotations(
                    readOnlyHint=read_only,
                    destructiveHint=False,
                    idempotentHint=read_only,
                    openWorldHint=False,
                ),
                structured_output=True,
            )(function)
            return function

        return register

    # Package calls are synchronous and can take seconds, so they run on a worker
    # thread to keep the event loop answering pings and cancellations. The lock keeps
    # one body at a time, because the read cache and review state are shared.
    busy = threading.Lock()

    def guarded(operation: Callable[[], dict]) -> dict:
        """Run a handler body under the server lock, redacting its result.

        Parameters
        ----------
        operation : callable
            The handler body.

        Returns
        -------
        dict
            Its result, with local directories redacted.
        """
        with busy:
            return inputs.clean(operation())

    async def execute(operation: Callable[[], dict]) -> dict:
        """Run a handler body off the event loop and redact every failure.

        Parameters
        ----------
        operation : callable
            The handler body.

        Returns
        -------
        dict
            Its result, with local directories redacted.

        Raises
        ------
        ToolError
            For any failure. Unexpected exceptions are logged with their
            traceback to stderr; the agent gets only a redacted message, since
            FastMCP would otherwise forward ``str(exc)`` unredacted.
        """
        try:
            return await anyio.to_thread.run_sync(guarded, operation)
        except ToolError as exc:
            raise ToolError(inputs.clean(str(exc))) from None
        except EXPECTED_ERRORS as exc:
            raise ToolError(inputs.clean(str(exc))) from None
        except OSError as exc:
            raise ToolError(
                exc.strerror or "Could not read or write the requested file."
            ) from None
        except Exception as exc:
            LOGGER.exception("unexpected tool failure")
            raise ToolError(
                inputs.clean(f"Internal error ({type(exc).__name__}): {exc}")
            ) from None

    @tool()
    async def list_inputs(
        root: Annotated[str | None, Field(description="Limit to one root alias.")] = None,
        page: PageArg = None,
    ) -> dict[str, Any]:
        """List discoverable PDF and archive references under the input roots.

        Parsed protocol JSON and policy files are not listed but can be named
        explicitly by path.

        Parameters
        ----------
        root : str or None
            One root alias, or every root.
        page : Page or None
            Window onto the file list.

        Returns
        -------
        dict
            Root aliases and the paged file references.
        """

        def listing() -> dict:
            """List every file under the requested roots."""
            if root is not None and root not in roots:
                raise ToolError("Unknown input root.")
            names = sorted(roots) if root is None else [root]
            files = [ref for name in names for ref in inputs.discover(name)]
            return {"roots": names, "files": page_items(files, page)}

        return await execute(listing)

    @tool()
    async def list_profiles() -> dict[str, Any]:
        """List the supported PDF parser profiles (releases).

        Returns
        -------
        dict
            Each profile's name and whether it expects a native text layer.
        """
        return await execute(
            lambda: {
                "profiles": [
                    {"name": name, "native_text_expected": REGISTRY.get(name).native_text_expected}
                    for name in REGISTRY.names()
                ]
            }
        )

    @tool()
    async def inspect_archive(
        file: FileRef,
        match: Annotated[
            str | None,
            Field(
                description="Case-insensitive substring a program or directory path must contain."
            ),
        ] = None,
        collection: Collection = None,
        page: PageArg = None,
    ) -> dict[str, Any]:
        """List an archive's program paths and step counts, and its directories.

        Pass a program's exact path to inspect_protocol. Lists: programs
        (default), directories.

        Parameters
        ----------
        file : FileRef
            An ``.exar1`` archive.
        match : str or None
            Filter on the slash-joined path.
        collection : str or None
            ``programs`` or ``directories``.
        page : Page or None
            Window onto the chosen list.

        Returns
        -------
        dict
            Baseline, release, and the paged lists.
        """

        def inspect_body() -> dict:
            """Read the archive and filter its paths."""
            archive = inputs.archive(file)
            needle = (match or "").casefold()
            programs = [
                {"path": list(path), "steps": len(program.steps)}
                for path, program in inputs.programs(archive)
                if needle in paths.join(path).casefold()
            ]
            folders = [
                entry
                for entry in directories(archive, archive.directory_parents)
                if needle in entry["path"].casefold()
            ]
            report = {
                "baseline": archive.baseline,
                "major_version": archive.major_version,
                "programs": programs,
                "directories": folders,
            }
            return page_report(report, page, collection, "programs")

        return await execute(inspect_body)

    @tool()
    async def inspect_protocol(
        protocol: ProtocolRef,
        view: Annotated[
            Literal["inventory", "summary", "sequences", "parameters"],
            Field(
                description=(
                    "inventory: scans in order with pauses and links; summary: totals; "
                    "sequences: identification per scan; parameters: one scan's values "
                    "(needs protocol.scan)."
                )
            ),
        ] = "inventory",
        sections: Annotated[
            list[str] | None,
            Field(description="parameters view: cards or pages to keep, e.g. ['Geometry']."),
        ] = None,
        parameter: Annotated[
            str | None,
            Field(description="parameters view: substring a parameter name must contain."),
        ] = None,
        include_flat: Annotated[
            bool,
            Field(description="parameters view: add the flattened per-key view with conflicts."),
        ] = False,
        collection: Collection = None,
        page: PageArg = None,
    ) -> dict[str, Any]:
        """Inspect acquisition order, pauses, links, sequence identification, or scan parameters.

        Main lists by view: inventory -> scans (also pauses, links, warnings,
        link_sets); summary -> sequences; sequences -> scans; parameters ->
        sections (also flat when requested).

        Parameters
        ----------
        protocol : ProtocolRef
            The protocol, and a scan for the parameters view.
        view : str
            What to report.
        sections : list of str or None
            Parameters view: cards to keep.
        parameter : str or None
            Parameters view: name filter.
        include_flat : bool
            Parameters view: add the flattened view.
        collection : str or None
            The list ``page`` applies to.
        page : Page or None
            Window onto that list.

        Returns
        -------
        dict
            The requested view with paged lists.
        """

        def inspect_body() -> dict:
            """Load the protocol and build the requested view."""
            if view != "parameters" and (sections or parameter or include_flat):
                raise ToolError(
                    "sections, parameter and include_flat apply to the parameters view."
                )
            document = inputs.protocol(protocol)
            scan = select_scan(document, protocol.scan) if protocol.scan else None
            if scan is not None and view not in {"parameters", "inventory"}:
                raise ToolError("Use parameters or inventory with a scan selector.")
            if view == "inventory":
                rows = build_listing(document)
                if scan is not None:
                    rows = [row for row in rows if row.index == scan.get("index")]
                step_positions = {
                    entry["index"]: {"step_index": entry["step_index"]}
                    for entry in document["scans"]
                    if "step_index" in entry
                }
                report = {
                    "software_version": document.get("software_version"),
                    "scans": [
                        {**row.to_dict(), **step_positions.get(row.index, {})} for row in rows
                    ],
                    "pauses": document.get("pauses", []),
                    "links": document.get("links", []),
                    "copy_links_available": "links" in document,
                    "warnings": document.get("warnings", []),
                    "link_sets": [link.to_dict() for link in link_sets(document)],
                }
                return page_report(report, page, collection, "scans")
            if view == "summary":
                return page_report(
                    build_summary(document).to_dict(), page, collection, "sequences"
                )
            if view == "sequences":
                found = identify_protocol(document, default_catalog())
                report = {
                    "counts": summarize(found),
                    "scans": [
                        {
                            "index": item.index,
                            "name": item.name,
                            "sequence": item.binary,
                            **item.to_dict(include_note=True),
                        }
                        for item in found
                    ],
                }
                return page_report(report, page, collection, "scans")
            if scan is None:
                raise ToolError("Choose a scan from the inventory to view its parameters.")
            report = parameter_view(scan, sections, parameter, include_flat)
            return page_report(report, page, collection, "sections")

        return await execute(inspect_body)

    @tool()
    async def search_scans(
        files: FilesArg,
        query: QueryArg = None,
        release: ReleaseArg = "auto",
        include_unknown: Annotated[
            bool,
            Field(description="Also return scans where the condition could not be decided."),
        ] = False,
        collection: Collection = None,
        page: PageArg = None,
    ) -> dict[str, Any]:
        """Find scans across files by name filters and parameter conditions.

        Every program of an archive is searched. Lists: matches (default),
        errors, warnings.

        Parameters
        ----------
        files : list of FileRef
            Files to search.
        query : QueryModel or None
            The selection.
        release : str
            PDF parser profile.
        include_unknown : bool
            Include undecidable scans.
        collection : str or None
            The list ``page`` applies to.
        page : Page or None
            Window onto that list.

        Returns
        -------
        dict
            Matches with evidence, counts, and per-file errors.
        """

        def search() -> dict:
            """Resolve the files and run the search."""
            selection = to_query(query)
            found, errors = [], []
            for ref in files:
                try:
                    found.append(inputs.resolve(ref))
                except ToolError as exc:
                    errors.append({"source_file": f"{ref.root}/{ref.path}", "error": str(exc)})
            report = search_files(
                found, selection, release=release, include_unknown=include_unknown
            )
            return page_report(
                {**report.to_dict(), "errors": errors + report.errors},
                page,
                collection,
                "matches",
            )

        return await execute(search)

    @tool()
    async def lookup_glossary(
        query: QueryArg = None,
        files: Annotated[
            list[FileRef] | None,
            Field(description="Inventory controls in these files instead of the catalog."),
        ] = None,
        release: ReleaseArg = "auto",
        include_raw: Annotated[
            bool, Field(description="With files: include unmapped raw ASCCONV keys.")
        ] = False,
        collection: Collection = None,
        page: PageArg = None,
    ) -> dict[str, Any]:
        """Look up the controls a sequence exposes and how each maps to stored fields.

        Without files, reads the bundled catalog; with files, inventories the
        selected scans. Lists: parameters (default), sequences, errors,
        warnings.

        Parameters
        ----------
        query : QueryModel or None
            Which sequences or scans.
        files : list of FileRef or None
            Files to inventory.
        release : str
            PDF parser profile.
        include_raw : bool
            Include raw keys.
        collection : str or None
            The list ``page`` applies to.
        page : Page or None
            Window onto that list.

        Returns
        -------
        dict
            Sequences, parameters and counts.
        """

        def lookup() -> dict:
            """Read the catalog or inventory the files."""
            selection = to_query(query)
            if files is None:
                report = glossary.sequence_glossary(selection, release=release)
            else:
                report = glossary.glossary_files(
                    [inputs.resolve(ref) for ref in files],
                    selection,
                    release=release,
                    include_raw=include_raw,
                )
            return page_report(report.to_dict(), page, collection, "parameters")

        return await execute(lookup)

    @tool()
    async def compare_protocols(
        left: ProtocolRef,
        right: ProtocolRef,
        sections: Annotated[
            list[str] | None, Field(description="Compare only these cards, e.g. ['Routine'].")
        ] = None,
        exact_keys: Annotated[
            bool,
            Field(description="Compare printed keys literally instead of across releases."),
        ] = False,
        collection: Collection = None,
        page: PageArg = None,
    ) -> dict[str, Any]:
        """Compare two protocols, or two scans when either side selects one.

        Scans are aligned by normalized name. Lists: scans (default for
        protocols), parameters (default for scans), header, scans_only_left,
        scans_only_right, execution_differences, warnings.

        Parameters
        ----------
        left, right : ProtocolRef
            The two sides; a scan on one side applies to both if the other
            gives none.
        sections : list of str or None
            Card filter.
        exact_keys : bool
            Disable cross-release key normalization.
        collection : str or None
            The list ``page`` applies to.
        page : Page or None
            Window onto that list.

        Returns
        -------
        dict
            The difference report.
        """

        def compare() -> dict:
            """Load both sides and diff them."""
            a, b = inputs.protocol(left), inputs.protocol(right)
            require_flat(a)
            require_flat(b)
            selected_sections = resolve_sections(sections, a, b)
            if left.scan is None and right.scan is None:
                result = diff_protocols(a, b, normalize=not exact_keys, sections=selected_sections)
                return page_report(result.to_dict(), page, collection, "scans")
            lscan = select_scan(a, left.scan or right.scan)
            rscan = select_scan(b, right.scan or left.scan)
            vocabularies = {
                f"vocabulary_{side}": (
                    None if exact_keys else load_vocabulary(doc.get("software_version") or "")
                )
                for side, doc in (("left", a), ("right", b))
            }
            result = diff_scans(
                lscan,
                rscan,
                normalize=not exact_keys,
                sections=selected_sections,
                **vocabularies,
            )
            return page_report(result.to_dict(), page, collection, "parameters")

        return await execute(compare)

    @tool()
    async def compare_archives(
        left: FileRef, right: FileRef, page: PageArg = None
    ) -> dict[str, Any]:
        """Compare two archives' programs by exact path and say which changed.

        Use compare_protocols on a changed path for the details.

        Parameters
        ----------
        left, right : FileRef
            The two archives.
        page : Page or None
            Window onto the program list.

        Returns
        -------
        dict
            Both baselines and each program's status: matched, changed, added,
            removed or ambiguous.
        """

        def compare() -> dict:
            """Read both archives and classify each program path."""
            a, b = inputs.archive(left), inputs.archive(right)
            old, new = inputs.programs(a), inputs.programs(b)
            counts_a, counts_b = Counter(path for path, _ in old), Counter(path for path, _ in new)
            by_a, by_b = dict(old), dict(new)
            result = page_items(sorted(by_a.keys() | by_b.keys()), page)
            rows = []
            for path in result["items"]:
                row = {"path": list(path)}
                if counts_a[path] > 1 or counts_b[path] > 1:
                    row["status"] = "ambiguous"
                elif path not in by_b:
                    row["status"] = "removed"
                elif path not in by_a:
                    row["status"] = "added"
                else:
                    before = archive_view.as_protocol(a, by_a[path], "")
                    after = archive_view.as_protocol(b, by_b[path], "")
                    difference = diff_protocols(before, after)
                    row["status"] = "changed" if difference.differs else "matched"
                rows.append(row)
            return {
                "left_baseline": a.baseline,
                "right_baseline": b.baseline,
                "programs": {**result, "items": rows},
            }

        return await execute(compare)

    @tool()
    async def check_protocol(
        protocol: ProtocolRef,
        policy: Annotated[
            FileRef | None,
            Field(
                description="A policy JSON file in an input root; the bundled policy if omitted."
            ),
        ] = None,
        collection: Collection = None,
        page: PageArg = None,
    ) -> dict[str, Any]:
        """Check displayed protocol values against a policy.

        Lists: violations (default), unused_rules.

        Parameters
        ----------
        protocol : ProtocolRef
            The protocol, optionally narrowed to one scan.
        policy : FileRef or None
            Custom policy.
        collection : str or None
            The list ``page`` applies to.
        page : Page or None
            Window onto that list.

        Returns
        -------
        dict
            Violations and rules that matched nothing.
        """

        def check() -> dict:
            """Load the protocol and policy and check them."""
            document = inputs.protocol(protocol)
            if protocol.scan:
                document = {**document, "scans": [select_scan(document, protocol.scan)]}
            require_flat(document)
            rules = (
                load_policy(str(inputs.resolve(policy, {".json"}))) if policy else load_policy()
            )
            vocabulary = load_vocabulary(document.get("software_version") or "")
            report = run_policy(document, rules, vocabulary).to_dict()
            return page_report(report, page, collection, "violations")

        return await execute(check)

    @tool()
    async def validate_archive(
        file: FileRef,
        program: Annotated[
            ProgramPath | None,
            Field(description="Validate one program; the whole file if omitted."),
        ] = None,
        checklist: Annotated[
            bool, Field(description="Add blank scanner observation records for the program.")
        ] = False,
        collection: Collection = None,
        page: PageArg = None,
    ) -> dict[str, Any]:
        """Run offline archive validation, optionally with a scanner observation checklist.

        Fill each observation's status after a scanner trial and pass the
        records to compare_scanner_return. Lists: findings (default), unchecked,
        observations.

        Parameters
        ----------
        file : FileRef
            The archive.
        program : list of str or None
            One program.
        checklist : bool
            Add observation records.
        collection : str or None
            The list ``page`` applies to.
        page : Page or None
            Window onto that list.

        Returns
        -------
        dict
            Validation findings and coverage.
        """

        def validate_body() -> dict:
            """Validate the archive and add the checklist on request."""
            archive = inputs.archive(file)
            selected = (
                select_program(archive, program, inputs.programs(archive))
                if program is not None
                else None
            )
            report = validation.validate(archive, program=selected).to_dict()
            if checklist:
                report["observations"] = roundtrip.checklist(archive, selected)
            return page_report(report, page, collection, "findings")

        return await execute(validate_body)

    @tool()
    async def compare_scanner_return(
        sent: Annotated[FileRef, Field(description="The archive submitted to the scanner.")],
        returned: Annotated[FileRef, Field(description="The scanner's re-export of it.")],
        sent_program: Annotated[ProgramPath | None, Field(description="Program in sent.")] = None,
        returned_program: Annotated[
            ProgramPath | None, Field(description="Program in returned.")
        ] = None,
        observations: Annotated[
            list[dict[str, Any]] | None,
            Field(
                description=(
                    "Records from validate_archive(checklist=true), unchanged except "
                    "'status': runnable, greyed_out or not_tested, as seen on the console."
                )
            ),
        ] = None,
        allow_derived: Annotated[
            bool,
            Field(description="Accept differences the console derives, such as scan times."),
        ] = False,
        collection: Collection = None,
        page: PageArg = None,
    ) -> dict[str, Any]:
        """Compare a submitted archive with the scanner's re-export and console observations.

        Lists: changes (default), churn, derived, preview, observations, and
        sent_validation.findings / returned_validation.findings.

        Parameters
        ----------
        sent, returned : FileRef
            The two archives.
        sent_program, returned_program : list of str or None
            Programs, when either archive holds several.
        observations : list of dict or None
            Completed checklist records.
        allow_derived : bool
            Treat derived differences as preserved.
        collection : str or None
            The list ``page`` applies to.
        page : Page or None
            Window onto that list.

        Returns
        -------
        dict
            Preservation verdict, differences by kind, and both validations.
        """

        def compare() -> dict:
            """Read both archives and compare them."""
            a, b = inputs.archive(sent), inputs.archive(returned)
            report = roundtrip.compare(
                a,
                b,
                sent_program=select_program(a, sent_program, inputs.programs(a)),
                returned_program=select_program(b, returned_program, inputs.programs(b)),
                observations=observations,
                allow_derived=allow_derived,
            )
            nested = ("sent_validation", "returned_validation")
            return page_report(report, page, collection, "changes", nested)

        return await execute(compare)

    @tool()
    async def inspect_diffusion(
        file: FileRef,
        program: Annotated[ProgramPath | None, Field(description="Limit to one program.")] = None,
        page: PageArg = None,
    ) -> dict[str, Any]:
        """Read embedded free-diffusion vector tables and their characterized conventions.

        Parameters
        ----------
        file : FileRef
            The archive.
        program : list of str or None
            One program.
        page : Page or None
            Window onto the tables.

        Returns
        -------
        dict
            The paged tables.
        """

        def inspect_body() -> dict:
            """Find the diffusion tables, narrowed to a program on request."""
            archive = inputs.archive(file)
            matches = find_diffusion(archive)
            if program is not None:
                selected = select_program(archive, program, inputs.programs(archive))
                ids = {p.instance.element_id for step in selected.steps for p in step.protocols}
                matches = [match for match in matches if match.protocol_id in ids]
            result = page_items(matches, page)
            rows = []
            for match in result["items"]:
                row = asdict(match)
                row["table"].update(
                    coordinate_system=match.table.coordinate_system,
                    normalization=match.table.normalization,
                )
                rows.append(row)
            return {"tables": {**result, "items": rows}}

        return await execute(inspect_body)

    def expire_reviews() -> None:
        """Drop reviews past their deadline and delete their staged files."""
        now = time.monotonic()
        for review_id, review in list(reviews.items()):
            if review.expires <= now:
                review.staged.unlink(missing_ok=True)
                del reviews[review_id]

    if output is not None and staging is not None:

        @tool(read_only=False)
        async def review_archive_change(
            file: Annotated[FileRef, Field(description="The XA60 archive to start from.")],
            change: Annotated[
                PatchChange | AssemblyChange | ExtractChange,
                Field(discriminator="kind", description="The edit, chosen by kind."),
            ],
            collection: Collection = None,
            page: PageArg = None,
        ) -> dict[str, Any]:
            """Stage a validated XA60 candidate and return its summary, manifest, SHA-256 and review ID.

            Nothing is published: pass the review ID to export_archive after
            checking the manifest, and to inspect_review to page through it.
            The source archive is never modified.

            Parameters
            ----------
            file : FileRef
                The source archive.
            change : PatchChange or AssemblyChange or ExtractChange
                The edit.
            collection : str or None
                The manifest list to page; operations or programs if omitted.
            page : Page or None
                Window onto that list.

            Returns
            -------
            dict
                Review ID, digest, summary, paged manifest and seconds until expiry.
            """

            def review_change() -> dict:
                """Stage the candidate and record the review."""
                expire_reviews()
                if len(reviews) >= MAX_REVIEWS:
                    raise ToolError(
                        "Eight reviews are active. Export a candidate or wait for expiry."
                    )
                review_id = uuid4().hex
                candidate = staging / f"{review_id}.exar1"
                try:
                    manifest = stage_change(inputs, file, change, candidate)
                    digest = digest_file(candidate)
                except BaseException:
                    candidate.unlink(missing_ok=True)
                    raise
                reviews[review_id] = Review(
                    candidate, digest, manifest, time.monotonic() + REVIEW_SECONDS
                )
                return {
                    "review_id": review_id,
                    "sha256": digest,
                    "summary": manifest_summary(manifest),
                    "manifest": page_manifest(manifest, page, collection),
                    "expires_in_seconds": REVIEW_SECONDS,
                }

            return await execute(review_change)

        @tool()
        async def inspect_review(
            review_id: Annotated[str, Field(description="From review_archive_change.")],
            collection: Collection = None,
            page: PageArg = None,
        ) -> dict[str, Any]:
            """Page through a staged candidate's manifest without changing anything.

            Parameters
            ----------
            review_id : str
                An unexpired, unexported review.
            collection : str or None
                The manifest list to page, e.g.
                ``serialized_semantic_validation.findings``.
            page : Page or None
                Window onto that list.

            Returns
            -------
            dict
                Review ID, digest, summary, paged manifest and seconds until expiry.
            """

            def inspect_body() -> dict:
                """Look the review up and page its manifest."""
                expire_reviews()
                review = reviews.get(review_id)
                if review is None:
                    raise ToolError("Review ID is unknown, expired, or already exported.")
                return {
                    "review_id": review_id,
                    "sha256": review.digest,
                    "summary": manifest_summary(review.manifest),
                    "manifest": page_manifest(review.manifest, page, collection),
                    "expires_in_seconds": max(0, round(review.expires - time.monotonic())),
                }

            return await execute(inspect_body)

        @tool(read_only=False)
        async def export_archive(
            review_id: Annotated[str, Field(description="From review_archive_change.")],
            filename: Annotated[
                str, Field(description="New .exar1 basename; an existing file is never replaced.")
            ],
        ) -> dict[str, Any]:
            """Publish the exact staged archive to the output directory under a new name.

            Parameters
            ----------
            review_id : str
                An unexpired, unexported review.
            filename : str
                The output basename.

            Returns
            -------
            dict
                The filename, digest and manifest summary.
            """

            def export() -> dict:
                """Claim the output name and verify the published bytes."""
                expire_reviews()
                review = reviews.get(review_id)
                if review is None:
                    raise ToolError("Review ID is unknown, expired, or already exported.")
                target = relative_path(filename)
                if target.name != filename or target.suffix.lower() != ".exar1":
                    raise ToolError("Specify a new .exar1 basename.")
                if digest_file(review.staged) != review.digest:
                    raise ToolError("The staged archive changed. Create a new review.")
                published = output / target
                try:
                    publish.claim(review.staged, published)
                except FileExistsError:
                    raise ToolError("That output already exists. Choose a new filename.") from None
                if digest_file(published) != review.digest:
                    # Only reachable through the copy fallback; the name is ours to remove.
                    published.unlink(missing_ok=True)
                    raise ToolError("The exported copy did not match the review. Try again.")
                del reviews[review_id]
                # Publication already succeeded. The staging directory owns any leftover link.
                try:
                    review.staged.unlink()
                except OSError:
                    pass
                return {
                    "filename": filename,
                    "sha256": review.digest,
                    "summary": manifest_summary(review.manifest),
                }

            return await execute(export)

    return server


EDIT_OPERATIONS = """\
Ordered edit operations, each an object with "op" and these fields:
copy_protocol {source, protocol, parent, name};
assemble {source, protocol, parent, name, donors, external_links};
insert {program, donors, position, external_links}; move {program, step, position};
delete {program, steps, external_links}; pause {program, name, position};
rename {program, step, name};
link {program, source, target, group, copy_phase_encoding, copy_steps,
ignore_last_step, ignore_measurements}; unlink {program, source, target, group};
patch {query, changes}. "source" names a key of "sources"; donors are
[{"source", "program", "scans": [...]}]; parent is a list of folder names."""


class PatchChange(BaseModel):
    """Write mapped parameter values into the selected scans."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["patch"]
    query: QueryModel = Field(
        description="Scans to edit; must name scans or carry a parameter condition."
    )
    changes: dict[str, Any] = Field(
        description="Printed label or glossary name -> displayed value, e.g. {'tr': '2 s'}."
    )


class AssemblyChange(BaseModel):
    """Run an ordered edit plan, optionally importing from donor archives."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["assemble"]
    sources: dict[str, FileRef] = Field(
        default_factory=dict, description="Donor alias -> archive reference."
    )
    operations: list[dict[str, Any]] = Field(description=EDIT_OPERATIONS)


class ExtractChange(BaseModel):
    """Copy chosen programs into a new archive."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["extract"]
    programs: list[list[str]] = Field(
        min_length=1, description="Exact program paths to keep, as inspect_archive lists them."
    )


def patch_selection(query: Query) -> Query:
    """Refuse a patch that would select every scan by omission.

    Parameters
    ----------
    query : Query
        The validated selection.

    Returns
    -------
    Query
        The same query.

    Raises
    ------
    ToolError
        If the query names no scan, path, sequence, family or vendor and has
        no parameter predicate. Region, exam and protocol alone select whole
        folders and are deliberately not enough.
    """
    if query.scan or query.sequence or query.family or query.vendor or query.path:
        return query

    # All and AnyOf can nest. An empty All (even when nested) is not a selector.
    def has_predicate(expression: Any) -> bool:
        """Whether every branch of ``expression`` holds a parameter predicate."""
        if isinstance(expression, Predicate):
            return True
        if isinstance(expression, Not):
            return has_predicate(expression.condition)
        if isinstance(expression, (All, AnyOf)):
            return bool(expression.conditions) and all(
                has_predicate(child) for child in expression.conditions
            )
        return False

    if not has_predicate(query.where):
        raise ToolError(
            "Patch requires scan, path, sequence, family or vendor, or a parameter condition; "
            "region, exam and protocol alone would edit whole folders."
        )
    return query


def stage_change(
    inputs: Inputs,
    file: FileRef,
    change: PatchChange | AssemblyChange | ExtractChange,
    candidate: Path,
) -> dict:
    """Apply a change to a fresh read of the archive and write the candidate.

    Edits mutate the archive they are given, so this never uses the shared
    read cache.

    Parameters
    ----------
    inputs : Inputs
        Root resolution.
    file : FileRef
        The source archive.
    change : PatchChange or AssemblyChange or ExtractChange
        The edit.
    candidate : Path
        Where to write the staged archive.

    Returns
    -------
    dict
        The manifest, marked ``scanner_acceptance: unobserved``.

    Raises
    ------
    ToolError
        If the archive is not XA60 or the extraction fails validation.
    """
    path = inputs.resolve(file, {".exar1"})
    archive = read(str(path))
    if archive.major_version != "VA60A":
        raise ToolError("Archive review currently supports XA60 (VA60A) only.")
    if isinstance(change, ExtractChange):
        selected = {}
        for components in change.programs:
            program = select_program(archive, components)
            selected[program.instance.element_id] = program.instance
        extracted = extract(archive, selected.values())
        extracted.write(str(candidate))
        report = validation.validate(read(str(candidate)))
        if not report.valid:
            raise ToolError("The serialized extraction failed offline validation.")
        manifest = {
            "source": f"{file.root}/{file.path}",
            "programs": change.programs,
            "serialized_semantic_validation": report.to_dict(),
        }
    else:
        session = EditSession(archive, source_path=path)
        if isinstance(change, PatchChange):
            session.patch(patch_selection(change.query.to_query()), change.changes)
        else:
            for operation in change.operations:
                if operation.get("op") == "patch":
                    patch_selection(Query.from_dict(operation.get("query", {})))
            donors = {
                alias: read(str(inputs.resolve(ref, {".exar1"})))
                for alias, ref in change.sources.items()
            }
            session.apply_plan({"operations": change.operations}, sources=donors)
        manifest = session.write(candidate)
        del manifest["output"]
        if isinstance(change, AssemblyChange):
            manifest["donors"] = {alias: ref.model_dump() for alias, ref in change.sources.items()}
    manifest["scanner_acceptance"] = "unobserved"
    return manifest


def serve(root_args: list[str], output_arg: str | None) -> None:
    """Run the stdio server for the lifetime of its client.

    Parameters
    ----------
    root_args : list of str
        ``NAME=DIR`` input roots.
    output_arg : str or None
        Output directory enabling review and export.

    Raises
    ------
    ValueError
        If a root is malformed, repeated or not a directory, or the output
        directory is missing or overlaps an input root.
    """
    roots = {}
    for argument in root_args:
        alias, separator, directory = argument.partition("=")
        if not separator or not directory or not re.fullmatch(r"[A-Za-z0-9_-]+", alias):
            raise ValueError("Each --root must use NAME=DIR with a simple alias.")
        if alias in roots:
            raise ValueError(f"Duplicate input root alias: {alias}")
        root = Path(directory).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"Input root {alias} must be a directory.")
        roots[alias] = root
    if output_arg is None:
        create_server(roots).run(transport="stdio")
        return
    output = Path(output_arg).expanduser().resolve(strict=True)
    if not output.is_dir():
        raise ValueError("The output directory must already exist.")
    if any(output.is_relative_to(root) or root.is_relative_to(output) for root in roots.values()):
        raise ValueError("The output directory must be disjoint from the input roots.")
    with TemporaryDirectory(prefix=".spt-mcp-", dir=output) as directory:
        create_server(roots, output, Path(directory)).run(transport="stdio")
