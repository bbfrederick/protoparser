"""Local MCP adapter for the Siemens protocol analysis and archive APIs."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import time
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import Any, Literal
from uuid import uuid4

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field
from pymupdf import FileDataError

from . import REGISTRY
from .analysis import archive_view, glossary, roundtrip, validation
from .analysis.diff import diff_protocols, diff_scans, resolve_sections
from .analysis.edit import EditSession
from .analysis.links import link_sets
from .analysis.listing import build_listing
from .analysis.policy import check_protocol as run_policy
from .analysis.policy import load_policy
from .analysis.query import All, AnyOf, Not, Predicate, Query, search_files
from .analysis.sequences import default_catalog, identify_protocol, summarize
from .analysis.summary import build_summary
from .analysis.vocabulary import load_vocabulary
from .exar.archive import Archive, Program, read
from .exar.diffusion import find_diffusion
from .exar.extract import extract
from .exar.inspect import directories
from .protocol_io import load_export

INPUT_SUFFIXES = {".pdf", ".exar1", ".json"}
REVIEW_SECONDS = 30 * 60
MAX_REVIEWS = 8


class FileRef(BaseModel):
    """A file within a server-configured input root."""

    model_config = ConfigDict(extra="forbid")
    root: str
    path: str


class ScanSelector(BaseModel):
    """Select by exact name or by the zero-based index shown in inspection."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    index: int | None = Field(default=None, ge=0)
    step_index: int | None = Field(default=None, ge=0)


class ProtocolRef(BaseModel):
    """A protocol export or an exact program within an archive."""

    model_config = ConfigDict(extra="forbid")
    file: FileRef
    program: list[str] | None = None
    release: str = "auto"
    scan: ScanSelector | None = None


class Page(BaseModel):
    model_config = ConfigDict(extra="forbid")
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


def page_items(items: list, page: Page | None) -> dict:
    window = page or Page()
    end = window.offset + window.limit
    return {
        "items": items[window.offset : end],
        "total": len(items),
        "next_offset": end if end < len(items) else None,
    }


def page_lists(report: dict, page: Page | None) -> dict:
    return {
        key: page_items(value, page) if isinstance(value, list) else value
        for key, value in report.items()
    }


def relative_path(value: str) -> Path:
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


class Inputs:
    def __init__(self, roots: dict[str, Path]) -> None:
        self.roots = roots

    def resolve(self, ref: FileRef, suffixes: set[str] = INPUT_SUFFIXES) -> Path:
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
        """Replace local root paths embedded by package reports and error messages."""
        if isinstance(value, str):
            for alias, root in sorted(self.roots.items(), key=lambda pair: -len(str(pair[1]))):
                for prefix in {str(root) + os.sep, root.as_posix() + "/"}:
                    value = value.replace(prefix, alias + "/")
            return value
        if isinstance(value, dict):
            return {key: self.clean(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.clean(item) for item in value]
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value

    def archive(self, ref: FileRef) -> Archive:
        return read(str(self.resolve(ref, {".exar1"})))

    def protocol(self, ref: ProtocolRef) -> dict:
        path = self.resolve(ref.file)
        label = f"{ref.file.root}/{ref.file.path}"
        if path.suffix.lower() == ".exar1":
            archive = read(str(path))
            program = select_program(archive, ref.program)
            document = archive_view.as_protocol(archive, program, label)
            step_indices = (i for i, step in enumerate(program.steps) if step.runs_a_protocol)
            for scan, step_index in zip(document["scans"], step_indices):
                scan["step_index"] = step_index
            return document
        if ref.program is not None:
            raise ToolError("Program paths apply to .exar1 archives.")
        document = load_export(str(path), ref.release, need_flat=False)
        document["source_file"] = label
        return document


def program_rows(archive: Archive) -> list[tuple[tuple[str, ...], Program]]:
    return [(tuple(archive.path_of(program.instance)), program) for program in archive.programs]


def select_program(archive: Archive, path: list[str] | None) -> Program:
    rows = program_rows(archive)
    matches = [
        program for components, program in rows if path is None or tuple(path) == components
    ]
    if len(matches) == 1:
        return matches[0]
    choices = json.dumps([components for components, _ in rows[:20]], ensure_ascii=False)
    raise ToolError(f"Select one exact program path. Choices: {choices}. See inspect_archive.")


def select_scan(protocol: dict, selector: ScanSelector) -> dict:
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
    raise ToolError(f"Select one scan by index. Choices: {choices[:20]}")


def require_flat(document: dict) -> None:
    if any("flat" not in scan for scan in document["scans"]):
        raise ToolError("This operation needs the flattened view. Parse the original PDF again.")


@dataclass
class Review:
    staged: Path
    digest: str
    manifest: dict
    expires: float


def digest_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def create_server(
    roots: dict[str, Path], output: Path | None = None, staging: Path | None = None
) -> FastMCP:
    """Create a server with operator-approved roots and an optional private staging directory."""
    if (output is None) != (staging is None):
        raise ValueError("Output and staging directories must be configured together.")
    inputs = Inputs(roots)
    reviews: dict[str, Review] = {}
    server = FastMCP(
        "siemens-protocol",
        instructions=(
            "Discover local files with list_inputs, then inspect or compare protocol exports. "
            "File references use a configured root alias and relative path. "
            "Offline validation reports the package's supported checks. "
            "Use scanner-return evidence to assess scanner acceptance."
        ),
    )

    def tool(*, read_only: bool = True):
        return server.tool(
            annotations=ToolAnnotations(
                readOnlyHint=read_only, destructiveHint=False, openWorldHint=False
            ),
            structured_output=True,
        )

    # Tool handlers are async with synchronous package calls and no suspension points.
    # One request owns parser state and review state at a time in this stdio process.
    def execute(operation, *args, **kwargs):
        try:
            return inputs.clean(operation(*args, **kwargs))
        except ToolError:
            raise
        except (
            ValueError,
            TypeError,
            KeyError,
            re.error,
            sqlite3.DatabaseError,
            FileDataError,
        ) as exc:
            raise ToolError(inputs.clean(str(exc))) from None
        except OSError as exc:
            raise ToolError(
                exc.strerror or "Could not read or write the requested file."
            ) from None

    @tool()
    async def list_inputs(root: str | None = None, page: Page | None = None) -> dict[str, Any]:
        """List discoverable PDF and archive input references. Named parsed JSON is also supported."""
        if root is not None and root not in roots:
            raise ToolError("Unknown input root.")
        names = sorted(roots) if root is None else [root]
        return {
            "roots": names,
            "files": page_items([ref for name in names for ref in inputs.discover(name)], page),
        }

    @tool()
    async def list_profiles() -> dict[str, Any]:
        """List the supported PDF parser profiles."""
        return {
            "profiles": [
                {"name": name, "native_text_expected": REGISTRY.get(name).native_text_expected}
                for name in REGISTRY.names()
            ]
        }

    @tool()
    async def inspect_archive(file: FileRef, page: Page | None = None) -> dict[str, Any]:
        """List archive program paths and step counts. Pass an exact path to inspect_protocol."""

        def inspect() -> dict:
            archive = inputs.archive(file)
            return {
                "baseline": archive.baseline,
                "major_version": archive.major_version,
                "directories": page_items(directories(archive, archive.directory_parents), page),
                "programs": page_items(
                    [
                        {"path": path, "steps": len(program.steps)}
                        for path, program in program_rows(archive)
                    ],
                    page,
                ),
            }

        return execute(inspect)

    @tool()
    async def inspect_protocol(
        protocol: ProtocolRef,
        view: Literal["inventory", "summary", "sequences", "parameters"] = "inventory",
        page: Page | None = None,
    ) -> dict[str, Any]:
        """Inspect acquisition order, pauses, links, sequence identification, or scan parameters."""

        def inspect() -> dict:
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
                return page_lists(
                    {
                        "software_version": document.get("software_version"),
                        "scans": [
                            {**row.to_dict(), **step_positions.get(row.index, {})} for row in rows
                        ],
                        "pauses": document.get("pauses", []),
                        "links": document.get("links", []),
                        "copy_links_available": "links" in document,
                        "warnings": document.get("warnings", []),
                        "link_sets": [link.to_dict() for link in link_sets(document)],
                    },
                    page,
                )
            if view == "summary":
                return page_lists(build_summary(document).to_dict(), page)
            if view == "sequences":
                found = identify_protocol(document, default_catalog())
                return {
                    "counts": summarize(found),
                    "scans": page_items(
                        [
                            {
                                "index": item.index,
                                "name": item.name,
                                "sequence": item.binary,
                                **item.to_dict(include_note=True),
                            }
                            for item in found
                        ],
                        page,
                    ),
                }
            if scan is None:
                raise ToolError("Choose a scan from the inventory to view its parameters.")
            return page_lists(
                {
                    **scan,
                    "sections": [
                        {"name": section, "parameter": key, "value": value}
                        for section, values in scan.get("sections", {}).items()
                        for key, value in values.items()
                    ],
                    "flat": [{"key": key, **value} for key, value in scan.get("flat", {}).items()],
                },
                page,
            )

        return execute(inspect)

    @tool()
    async def search_scans(
        files: list[FileRef],
        query: dict[str, Any] | None = None,
        release: str = "auto",
        include_unknown: bool = False,
        page: Page | None = None,
    ) -> dict[str, Any]:
        """Search explicit files with a package Query object, including Boolean where expressions."""

        def search() -> dict:
            selection = Query.from_dict(query if query is not None else {})
            paths, errors = [], []
            for ref in files:
                try:
                    paths.append(inputs.resolve(ref))
                except ToolError as exc:
                    errors.append({"source_file": f"{ref.root}/{ref.path}", "error": str(exc)})
            report = search_files(
                paths, selection, release=release, include_unknown=include_unknown
            )
            return page_lists({**report.to_dict(), "errors": errors + report.errors}, page)

        return execute(search)

    @tool()
    async def lookup_glossary(
        query: dict[str, Any] | None = None,
        files: list[FileRef] | None = None,
        release: str = "auto",
        include_raw: bool = False,
        page: Page | None = None,
    ) -> dict[str, Any]:
        """Look up cataloged controls or inventory controls and mappings in selected file scans."""

        def lookup() -> dict:
            selection = Query.from_dict(query if query is not None else {})
            if files is None:
                report = glossary.sequence_glossary(selection, release=release)
            else:
                report = glossary.glossary_files(
                    [inputs.resolve(ref) for ref in files],
                    selection,
                    release=release,
                    include_raw=include_raw,
                )
            return page_lists(report.to_dict(), page)

        return execute(lookup)

    @tool()
    async def compare_protocols(
        left: ProtocolRef,
        right: ProtocolRef,
        sections: list[str] | None = None,
        exact_keys: bool = False,
        page: Page | None = None,
    ) -> dict[str, Any]:
        """Compare two protocols or two selected scans using the package's diff rules."""

        def compare() -> dict:
            a = inputs.protocol(left)
            b = (
                a
                if left.file == right.file
                and left.program == right.program
                and (left.release == right.release)
                else inputs.protocol(right)
            )
            require_flat(a)
            require_flat(b)
            selected_sections = resolve_sections(sections, a, b)
            if left.scan is not None or right.scan is not None:
                lscan = select_scan(a, left.scan or right.scan)
                rscan = select_scan(b, right.scan or left.scan)
                result = diff_scans(
                    lscan,
                    rscan,
                    normalize=not exact_keys,
                    sections=selected_sections,
                    vocabulary_left=(
                        None if exact_keys else load_vocabulary(a.get("software_version") or "")
                    ),
                    vocabulary_right=(
                        None if exact_keys else load_vocabulary(b.get("software_version") or "")
                    ),
                )
            else:
                result = diff_protocols(a, b, normalize=not exact_keys, sections=selected_sections)
            return page_lists(result.to_dict(), page)

        return execute(compare)

    @tool()
    async def compare_archives(
        left: FileRef, right: FileRef, page: Page | None = None
    ) -> dict[str, Any]:
        """Compare archive inventories by exact program path and summarize matched protocol diffs."""

        def compare() -> dict:
            a, b = inputs.archive(left), inputs.archive(right)
            old, new = program_rows(a), program_rows(b)
            counts_a, counts_b = Counter(path for path, _ in old), Counter(path for path, _ in new)
            by_a, by_b = dict(old), dict(new)
            result = page_items(sorted(by_a.keys() | by_b.keys()), page)
            rows = []
            for path in result["items"]:
                row = {"path": path}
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

        return execute(compare)

    @tool()
    async def check_protocol(
        protocol: ProtocolRef, policy: FileRef | None = None, page: Page | None = None
    ) -> dict[str, Any]:
        """Check displayed protocol values against the bundled or an explicitly selected policy."""

        def check() -> dict:
            document = inputs.protocol(protocol)
            if protocol.scan:
                document = {**document, "scans": [select_scan(document, protocol.scan)]}
            require_flat(document)
            rules = (
                load_policy(str(inputs.resolve(policy, {".json"}))) if policy else load_policy()
            )
            vocabulary = load_vocabulary(document.get("software_version") or "")
            return page_lists(run_policy(document, rules, vocabulary).to_dict(), page)

        return execute(check)

    @tool()
    async def validate_archive(
        file: FileRef,
        program: list[str] | None = None,
        checklist: bool = False,
        page: Page | None = None,
    ) -> dict[str, Any]:
        """Run offline archive validation and optionally generate a scanner observation checklist."""

        def validate_archive_report() -> dict:
            archive = inputs.archive(file)
            selected = select_program(archive, program) if program is not None else None
            report = validation.validate(archive, program=selected).to_dict()
            if checklist:
                report["observations"] = roundtrip.checklist(archive, selected)
            return page_lists(report, page)

        return execute(validate_archive_report)

    @tool()
    async def compare_scanner_return(
        sent: FileRef,
        returned: FileRef,
        sent_program: list[str] | None = None,
        returned_program: list[str] | None = None,
        observations: list[dict[str, Any]] | None = None,
        allow_derived: bool = False,
        page: Page | None = None,
    ) -> dict[str, Any]:
        """Compare the submitted candidate with a scanner re-export and optional observations."""

        def compare() -> dict:
            a, b = inputs.archive(sent), inputs.archive(returned)
            report = roundtrip.compare(
                a,
                b,
                sent_program=select_program(a, sent_program),
                returned_program=select_program(b, returned_program),
                observations=observations,
                allow_derived=allow_derived,
            )
            for key in ("sent_validation", "returned_validation"):
                report[key] = page_lists(report[key], page)
            return page_lists(report, page)

        return execute(compare)

    @tool()
    async def inspect_diffusion(
        file: FileRef, program: list[str] | None = None, page: Page | None = None
    ) -> dict[str, Any]:
        """Read embedded free-diffusion tables and their characterized conventions."""

        def inspect() -> dict:
            archive = inputs.archive(file)
            matches = find_diffusion(archive)
            if program is not None:
                selected = select_program(archive, program)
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

        return execute(inspect)

    def expire_reviews() -> None:
        now = time.monotonic()
        for review_id, review in list(reviews.items()):
            if review.expires <= now:
                review.staged.unlink(missing_ok=True)
                del reviews[review_id]

    if output is not None and staging is not None:

        @tool(read_only=False)
        async def review_archive_change(
            file: FileRef,
            change: PatchChange | AssemblyChange | ExtractChange,
        ) -> dict[str, Any]:
            """Stage a validated XA60 candidate and return its manifest, SHA-256, and review ID."""

            def review_change() -> dict:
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
                    "manifest": manifest,
                    "expires_in_seconds": REVIEW_SECONDS,
                }

            return execute(review_change)

        @tool(read_only=False)
        async def export_archive(review_id: str, filename: str) -> dict[str, Any]:
            """Publish the exact staged archive under a new .exar1 basename."""

            def export() -> dict:
                expire_reviews()
                review = reviews.get(review_id)
                if review is None:
                    raise ToolError("Review ID is unknown, expired, or already exported.")
                target = relative_path(filename)
                if target.name != filename or target.suffix.lower() != ".exar1":
                    raise ToolError("Specify a new .exar1 basename.")
                if digest_file(review.staged) != review.digest:
                    raise ToolError("The staged archive changed. Create a new review.")
                try:
                    os.link(review.staged, output / target)
                except FileExistsError:
                    raise ToolError("That output already exists. Choose a new filename.") from None
                del reviews[review_id]
                # Publication already succeeded. The staging directory owns any leftover link.
                try:
                    review.staged.unlink()
                except OSError:
                    pass
                return {"filename": filename, "sha256": review.digest, "manifest": review.manifest}

            return execute(export)

    return server


class PatchChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["patch"]
    query: dict[str, Any]
    changes: dict[str, Any]


class AssemblyChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["assemble"]
    sources: dict[str, FileRef] = Field(default_factory=dict)
    operations: list[dict[str, Any]]


class ExtractChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["extract"]
    programs: list[list[str]] = Field(min_length=1)


def patch_selection(payload: dict) -> Query:
    query = Query.from_dict(payload)
    if not (query.scan or query.sequence or query.family or query.vendor or query.path):
        # All and AnyOf can nest. An empty All (even when nested) is not a selector.
        def has_predicate(expression) -> bool:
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
            raise ToolError("Patch requires an explicit scan selector or parameter predicate.")
    return query


def stage_change(
    inputs: Inputs,
    file: FileRef,
    change: PatchChange | AssemblyChange | ExtractChange,
    candidate: Path,
) -> dict:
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
            session.patch(patch_selection(change.query), change.changes)
        else:
            for operation in change.operations:
                if operation.get("op") == "patch":
                    patch_selection(operation.get("query", {}))
            donors = {alias: inputs.archive(ref) for alias, ref in change.sources.items()}
            session.apply_plan({"operations": change.operations}, sources=donors)
        manifest = session.write(candidate)
        del manifest["output"]
        if isinstance(change, AssemblyChange):
            manifest["donors"] = {alias: ref.model_dump() for alias, ref in change.sources.items()}
    manifest["scanner_acceptance"] = "unobserved"
    return manifest


def serve(root_args: list[str], output_arg: str | None) -> None:
    """Run the stdio server for the lifetime of its client."""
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
