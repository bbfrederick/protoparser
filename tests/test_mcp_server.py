"""Wire-level tests for the optional local MCP adapter."""

from __future__ import annotations

import json
import os
import shutil
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from conftest import find_example, find_exar, requires_exar

pytest.importorskip("mcp")

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def run_client(root: Path, check, output: Path | None = None) -> None:
    """Launch the actual CLI over stdio using the test interpreter."""
    args = [
        "-c",
        "from siemens_protocol.cli import main; raise SystemExit(main())",
        "mcp",
        "--root",
        f"data={root}",
    ]
    if output is not None:
        args.extend(["--output-dir", str(output)])
    source = Path(__file__).resolve().parents[1] / "src"
    params = StdioServerParameters(
        command=sys.executable, args=args, env={**os.environ, "PYTHONPATH": str(source)}
    )

    async def run():
        with anyio.fail_after(60):
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer) as client:
                    await client.initialize()
                    await check(client)

    anyio.run(run)


async def call(client: ClientSession, name: str, **arguments) -> dict:
    """Assert that a tool returned successful structured content."""
    result = await client.call_tool(name, arguments)
    assert not result.isError, result.content
    assert result.structuredContent is not None
    return result.structuredContent


def test_discovery_and_file_boundary(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"outside")
    invalid_paths = ["../outside.pdf", str(outside), "broken.pdf"]
    try:
        (root / "escape.pdf").symlink_to(outside)
    except OSError:
        if os.name != "nt":
            raise
    else:
        invalid_paths.append("escape.pdf")
    (root / "broken.pdf").write_bytes(b"broken")
    (root / "other.pdf").write_bytes(b"broken")

    async def check(client):
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert "export_archive" not in tools
        assert tools["inspect_protocol"].outputSchema is not None
        assert tools["inspect_protocol"].annotations.readOnlyHint
        assert (await call(client, "list_profiles"))["profiles"]
        listing = await call(client, "list_inputs", page={"limit": 1})
        assert listing["files"] == {
            "items": [{"root": "data", "path": "broken.pdf"}],
            "next_offset": 1,
            "total": 2,
        }
        errors = await call(
            client,
            "search_scans",
            files=[{"root": "data", "path": path} for path in invalid_paths],
        )
        assert errors["errors"]["total"] == len(invalid_paths)
        result = await client.call_tool(
            "inspect_protocol", {"protocol": {"file": {"root": "data", "path": "broken.pdf"}}}
        )
        assert result.isError
        assert str(root) not in str(result.content)

    run_client(root, check)


def test_pdf_and_parsed_json_use_the_same_protocol_view(tmp_path: Path) -> None:
    from siemens_protocol import parse_document

    source = tmp_path / "protocol.pdf"
    shutil.copyfile(find_example("R01StressDyn.pdf", "XA60"), source)
    parsed = parse_document(str(source)).protocol.to_dict()
    (tmp_path / "parsed.json").write_text(json.dumps(parsed), encoding="utf-8")
    pdf = {"file": {"root": "data", "path": source.name}}
    saved = {"file": {"root": "data", "path": "parsed.json"}}

    async def check(client):
        summary = await call(client, "inspect_protocol", protocol=pdf, view="summary")
        assert summary["scan_count"] == len(parsed["scans"])
        diff = await call(client, "compare_protocols", left=pdf, right=saved)
        assert diff["substantive_count"] == diff["unmatched_count"] == 0

    run_client(tmp_path, check)


@requires_exar
def test_review_and_publish_archive(tmp_path: Path) -> None:
    root, output = tmp_path / "inputs", tmp_path / "outputs"
    root.mkdir()
    output.mkdir()
    source = root / "original.exar1"
    shutil.copyfile(find_exar("Potpourri_P1.exar1"), source)
    original = sha256(source.read_bytes()).hexdigest()
    file = {"root": "data", "path": source.name}

    async def check(client):
        inventory = await call(client, "inspect_archive", file=file)
        path = inventory["programs"]["items"][0]["path"]
        protocol = {"file": file, "program": path}
        scans = await call(client, "inspect_protocol", protocol=protocol)
        index = scans["scans"]["items"][0]["step_index"]
        parameters = await call(
            client,
            "inspect_protocol",
            protocol={**protocol, "scan": {"step_index": index}},
            view="parameters",
            page={"limit": 1},
        )
        assert parameters["sections"]["total"] > 1
        assert len(parameters["sections"]["items"]) == 1
        assert "flat" not in parameters
        diff = await call(client, "compare_protocols", left=protocol, right=protocol)
        assert diff["substantive_count"] == 0
        assert (await call(client, "validate_archive", file=file, program=path, checklist=True))[
            "observations"
        ]["items"]

        refused = await client.call_tool(
            "review_archive_change",
            {"file": file, "change": {"kind": "patch", "query": {}, "changes": {"tr": "2 s"}}},
        )
        assert refused.isError

        search = await call(
            client,
            "search_scans",
            files=[file],
            query={"where": {"parameter": "tr", "op": ">=", "value": "500 ms"}},
        )
        assert search["match_count"] > 0
        assert not search["errors"]["items"]
        assert await call(client, "lookup_glossary", query={"sequence": "cmrr_mbep2d_bold"})
        comparison = await call(client, "compare_archives", left=file, right=file)
        assert comparison["programs"]["items"][0]["status"] == "matched"
        returned = await call(
            client,
            "compare_scanner_return",
            sent=file,
            returned=file,
            sent_program=path,
            returned_program=path,
        )
        assert returned["preserved"] and not returned["scanner_confirmed"]
        assert await call(client, "check_protocol", protocol=protocol)
        assert await call(client, "inspect_diffusion", file=file)

        changes = [
            {
                "kind": "patch",
                "query": {"scan": "Minn_CMRR_2.3mm_S8_rest_6min"},
                "changes": {"tr": "2 s"},
            },
            {
                "kind": "assemble",
                "sources": {"donor": file},
                "operations": [
                    {
                        "op": "copy_protocol",
                        "source": "donor",
                        "protocol": path[-1],
                        "parent": path[:-1],
                        "name": "MCP copy",
                    }
                ],
            },
            {"kind": "extract", "programs": [path]},
        ]
        for change in changes:
            review = await call(client, "review_archive_change", file=file, change=change)
            assert review["manifest"]["scanner_acceptance"] == "unobserved"
            assert review["summary"]["valid"] is True
            assert review["summary"]["structural_problems"] == 0
            findings = await call(
                client,
                "inspect_review",
                review_id=review["review_id"],
                collection="serialized_semantic_validation.findings",
            )
            total = sum(review["summary"]["findings_by_severity"].values())
            assert (
                findings["manifest"]["serialized_semantic_validation"]["findings"]["total"]
                == total
            )
            filename = change["kind"] + ".exar1"
            occupied = output / "occupied.exar1"
            occupied.write_bytes(b"occupied")
            refused = await client.call_tool(
                "export_archive", {"review_id": review["review_id"], "filename": occupied.name}
            )
            assert refused.isError
            assert occupied.read_bytes() == b"occupied"
            published = await call(
                client, "export_archive", review_id=review["review_id"], filename=filename
            )
            assert published["sha256"] == review["sha256"]
            assert published["summary"] == review["summary"]
            assert sha256((output / filename).read_bytes()).hexdigest() == review["sha256"]
            reused = await client.call_tool(
                "export_archive", {"review_id": review["review_id"], "filename": "reused.exar1"}
            )
            assert reused.isError

    run_client(root, check, output)
    assert original == sha256(source.read_bytes()).hexdigest()


def test_review_expiry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An expired review cannot publish its staged bytes."""
    from siemens_protocol import mcp_server

    staging = tmp_path / "stage"
    staging.mkdir()

    def stage_candidate(inputs, file, change, candidate):
        candidate.write_bytes(b"reviewed")
        return {"scanner_acceptance": "unobserved"}

    monkeypatch.setattr(mcp_server, "REVIEW_SECONDS", 0)
    monkeypatch.setattr(mcp_server, "stage_change", stage_candidate)
    server = mcp_server.create_server({}, tmp_path, staging)

    async def check():
        _, result = await server.call_tool(
            "review_archive_change",
            {
                "file": {"root": "data", "path": "test.exar1"},
                "change": {"kind": "extract", "programs": [["Protocol"]]},
            },
        )
        assert list(staging.iterdir())
        with pytest.raises(mcp_server.ToolError, match="expired"):
            await server.call_tool(
                "export_archive", {"review_id": result["review_id"], "filename": "expired.exar1"}
            )
        assert not list(staging.iterdir())
        assert not (tmp_path / "expired.exar1").exists()

    anyio.run(check)


def test_concurrent_exports_exclusively_claim_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from siemens_protocol import mcp_server

    staging = tmp_path / "stage"
    staging.mkdir()

    def stage_candidate(inputs, file, change, candidate):
        candidate.write_text(file.path, encoding="utf-8")
        return {}

    monkeypatch.setattr(mcp_server, "stage_change", stage_candidate)
    server = mcp_server.create_server({}, tmp_path, staging)

    async def check():
        outcomes = []

        async def export(review_id):
            try:
                _, result = await server.call_tool(
                    "export_archive", {"review_id": review_id, "filename": "candidate.exar1"}
                )
            except mcp_server.ToolError as exc:
                assert "already exists" in str(exc)
            else:
                outcomes.append(result)

        ids = []
        for name in ("first.exar1", "second.exar1"):
            _, result = await server.call_tool(
                "review_archive_change",
                {
                    "file": {"root": "data", "path": name},
                    "change": {"kind": "extract", "programs": [["Protocol"]]},
                },
            )
            ids.append(result["review_id"])
        async with anyio.create_task_group() as tasks:
            for review_id in ids:
                tasks.start_soon(export, review_id)
        assert len(outcomes) == 1
        archive = tmp_path / "candidate.exar1"
        assert sha256(archive.read_bytes()).hexdigest() == outcomes[0]["sha256"]
        assert len(list(staging.iterdir())) == 1

    anyio.run(check)


def _staged_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manifest: dict):
    """A server whose reviews stage fixed bytes and return ``manifest``."""
    from siemens_protocol import mcp_server

    staging = tmp_path / "stage"
    staging.mkdir()

    def stage_candidate(inputs, file, change, candidate):
        candidate.write_bytes(b"reviewed bytes")
        return manifest

    monkeypatch.setattr(mcp_server, "stage_change", stage_candidate)
    return mcp_server.create_server({}, tmp_path, staging)


REVIEW_REQUEST = {
    "file": {"root": "data", "path": "test.exar1"},
    "change": {"kind": "extract", "programs": [["Protocol"]]},
}


def test_a_review_manifest_is_summarized_and_paged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A large manifest arrives as counts plus one window, the rest via inspect_review."""
    from siemens_protocol import mcp_server

    findings = [{"severity": "warning", "message": f"w{i}"} for i in range(150)]
    findings.append({"severity": "error", "message": "e"})
    manifest = {
        "operations": [{"op": "patch", "n": i} for i in range(30)],
        "validation": [],
        "semantic_validation": {"valid": True, "findings": findings[:3]},
        "serialized_semantic_validation": {"valid": False, "findings": findings},
        "scanner_acceptance": "unobserved",
    }
    server = _staged_review(tmp_path, monkeypatch, manifest)

    async def check():
        _, review = await server.call_tool(
            "review_archive_change", {**REVIEW_REQUEST, "page": {"limit": 5}}
        )
        # The summary counts the serialized candidate, which is what would be exported.
        assert review["summary"] == {
            "valid": False,
            "findings_by_severity": {"error": 1, "warning": 150},
            "operations": 30,
            "structural_problems": 0,
            "scanner_acceptance": "unobserved",
        }
        operations = review["manifest"]["operations"]
        assert (len(operations["items"]), operations["total"], operations["next_offset"]) == (
            5,
            30,
            5,
        )
        side = review["manifest"]["serialized_semantic_validation"]["findings"]
        assert len(side["items"]) == mcp_server.SIDE_LIMIT and side["total"] == 151

        _, rest = await server.call_tool(
            "inspect_review",
            {
                "review_id": review["review_id"],
                "collection": "serialized_semantic_validation.findings",
                "page": {"offset": 150},
            },
        )
        assert rest["manifest"]["serialized_semantic_validation"]["findings"]["items"] == [
            findings[150]
        ]
        assert rest["sha256"] == review["sha256"]
        with pytest.raises(mcp_server.ToolError, match="Unknown collection"):
            await server.call_tool(
                "inspect_review", {"review_id": review["review_id"], "collection": "nope"}
            )
        _, published = await server.call_tool(
            "export_archive", {"review_id": review["review_id"], "filename": "out.exar1"}
        )
        assert "manifest" not in published and published["summary"] == review["summary"]
        with pytest.raises(mcp_server.ToolError, match="already exported"):
            await server.call_tool("inspect_review", {"review_id": review["review_id"]})

    anyio.run(check)


def _refuse_links(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make hard links fail the way exFAT and many network shares do."""
    from siemens_protocol import publish

    def refuse(source, target):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(publish.os, "link", refuse)


def test_claim_copies_exclusively_when_links_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from siemens_protocol import publish

    _refuse_links(monkeypatch)
    source = tmp_path / "source.bin"
    source.write_bytes(b"x" * (3 * publish.BLOCK + 7))
    publish.claim(source, tmp_path / "copy.bin")
    assert (tmp_path / "copy.bin").read_bytes() == source.read_bytes()
    assert (tmp_path / "copy.bin").stat().st_nlink == 1

    occupied = tmp_path / "occupied.bin"
    occupied.write_bytes(b"theirs")
    with pytest.raises(FileExistsError):
        publish.claim(source, occupied)
    assert occupied.read_bytes() == b"theirs"

    def fail_midway(stream, sink, length):
        sink.write(stream.read(10))
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(publish.shutil, "copyfileobj", fail_midway)
    with pytest.raises(OSError, match="No space"):
        publish.claim(source, tmp_path / "partial.bin")
    assert not (tmp_path / "partial.bin").exists()
    assert source.exists()


def test_export_falls_back_to_a_copy_where_links_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from siemens_protocol import mcp_server

    server = _staged_review(tmp_path, monkeypatch, {"scanner_acceptance": "unobserved"})
    _refuse_links(monkeypatch)

    async def check():
        _, review = await server.call_tool("review_archive_change", REVIEW_REQUEST)
        (tmp_path / "occupied.exar1").write_bytes(b"theirs")
        with pytest.raises(mcp_server.ToolError, match="already exists"):
            await server.call_tool(
                "export_archive", {"review_id": review["review_id"], "filename": "occupied.exar1"}
            )
        assert (tmp_path / "occupied.exar1").read_bytes() == b"theirs"
        _, published = await server.call_tool(
            "export_archive", {"review_id": review["review_id"], "filename": "out.exar1"}
        )
        out = tmp_path / "out.exar1"
        assert published["sha256"] == review["sha256"] == sha256(out.read_bytes()).hexdigest()
        assert not list((tmp_path / "stage").iterdir())

    anyio.run(check)


def test_slow_tools_leave_the_event_loop_free_and_run_one_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A blocking body used to stall pings and cancellations for its whole duration."""
    import threading
    import time

    from siemens_protocol import mcp_server

    running, overlaps = [], []
    guard = threading.Lock()

    def slow_summary(document):
        with guard:
            running.append(1)
            overlaps.append(len(running))
        time.sleep(0.5)
        with guard:
            running.pop()
        raise ValueError("done")

    (tmp_path / "parsed.json").write_text(json.dumps({"scans": []}), encoding="utf-8")
    monkeypatch.setattr(mcp_server, "build_summary", slow_summary)
    server = mcp_server.create_server({"data": tmp_path})
    arguments = {"protocol": {"file": {"root": "data", "path": "parsed.json"}}, "view": "summary"}

    async def check():
        ticks = 0
        finished = anyio.Event()

        async def tick():
            nonlocal ticks
            while not finished.is_set():
                ticks += 1
                await anyio.sleep(0.02)

        async def slow():
            with pytest.raises(mcp_server.ToolError, match="done"):
                await server.call_tool("inspect_protocol", arguments)

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(tick)
            async with anyio.create_task_group() as calls:
                calls.start_soon(slow)
                calls.start_soon(slow)
            finished.set()
        # Two half-second bodies, serialized: about fifty ticks if the loop is free.
        assert ticks >= 20
        assert overlaps == [1, 1]

    anyio.run(check)


def _schema_has_description(schema: dict, defs: dict) -> bool:
    """Whether a property schema, or the model it references, is described."""
    if "description" in schema:
        return True
    refs = [schema.get("$ref")] + [item.get("$ref") for item in schema.get("anyOf", [])]
    return any(ref and "description" in defs[ref.rsplit("/", 1)[-1]] for ref in refs)


def test_every_tool_argument_is_described_for_an_agent(tmp_path: Path) -> None:
    """The schema is all an agent sees, so no argument may be a bare title."""
    from typing import get_args

    from siemens_protocol import mcp_server
    from siemens_protocol.analysis.query import OPS

    server = mcp_server.create_server({"data": tmp_path}, tmp_path / "out", tmp_path / "stage")

    async def check():
        tools = await server.list_tools()
        assert {tool.name for tool in tools} >= {"review_archive_change", "export_archive"}
        for tool in tools:
            assert tool.description and "Parameters\n" not in tool.description, tool.name
            defs = tool.inputSchema.get("$defs", {})
            for name, schema in tool.inputSchema.get("properties", {}).items():
                assert _schema_has_description(schema, defs), (tool.name, name)
            for model, definition in defs.items():
                for name, schema in definition.get("properties", {}).items():
                    described = name == "kind" or _schema_has_description(schema, defs)
                    assert described, (tool.name, model, name)
        search = next(tool for tool in tools if tool.name == "search_scans")
        defs = search.inputSchema["$defs"]
        assert set(defs["QueryModel"]["properties"]) >= {"scan", "sequence", "where"}
        assert set(defs["ParameterCondition"]["properties"]["op"]["enum"]) == set(OPS)

    anyio.run(check)
    assert set(get_args(mcp_server.OperatorName)) == set(OPS)


def test_query_model_matches_the_package_query() -> None:
    """A typed query converts to exactly what the package reads from JSON."""
    from siemens_protocol.analysis.query import Query
    from siemens_protocol.mcp_server import QueryModel

    payload = {
        "scan": "re:^Minn",
        "where": {
            "all": [
                {"parameter": "tr", "op": ">=", "value": "500 ms"},
                {"not": {"parameter": "te", "op": "state", "value": "missing"}},
                {"any": [{"parameter": "tr", "op": "exists"}]},
            ]
        },
    }
    assert QueryModel.model_validate(payload).to_query() == Query.from_dict(payload)
    with pytest.raises(ValueError, match="use region, exam"):
        Query.from_dict({"bogus": 1})


def test_only_the_chosen_collection_is_paged() -> None:
    """Paging scans must not page away the warnings beside them."""
    from siemens_protocol.mcp_server import SIDE_LIMIT, Page, ToolError, page_report

    report = {
        "scans": list(range(30)),
        "warnings": list(range(5)),
        "validation": {"findings": list(range(SIDE_LIMIT + 50)), "valid": True},
        "count": 3,
    }
    default = page_report(report, Page(offset=20), None, "scans", ("validation",))
    assert default["scans"]["items"] == list(range(20, 30))
    assert default["warnings"] == {"items": list(range(5)), "total": 5, "next_offset": None}
    assert default["validation"]["findings"]["next_offset"] == SIDE_LIMIT
    assert default["count"] == 3
    nested = page_report(
        report, Page(offset=SIDE_LIMIT), "validation.findings", "scans", ("validation",)
    )
    assert nested["validation"]["findings"]["items"] == list(range(SIDE_LIMIT, SIDE_LIMIT + 20))
    assert nested["scans"]["items"] == list(range(30))
    with pytest.raises(ToolError, match="scans, warnings, validation.findings"):
        page_report(report, None, "bogus", "scans", ("validation",))


def test_a_near_miss_program_path_is_offered_first() -> None:
    """With hundreds of programs, the matching protocol name must lead the choices."""
    from siemens_protocol.mcp_server import CHOICE_LIMIT, ToolError, select_program

    rows = [(("Root", f"Exam{i}", f"Protocol{i}"), object()) for i in range(CHOICE_LIMIT + 5)]
    with pytest.raises(ToolError) as caught:
        select_program(None, ["Root", "Wrong", f"Protocol{CHOICE_LIMIT + 3}"], rows)
    message = str(caught.value)
    assert message.index(f"Protocol{CHOICE_LIMIT + 3}") < message.index("Protocol0")
    assert "5 more" in message


def test_patch_refuses_folder_only_selection() -> None:
    """Region, exam or protocol alone would edit every scan beneath them."""
    from siemens_protocol.analysis.query import Query
    from siemens_protocol.mcp_server import ToolError, patch_selection

    with pytest.raises(ToolError, match="whole folders"):
        patch_selection(Query(protocol="Potpourri_P1"))
    assert patch_selection(Query(scan="localizer")).scan == "localizer"


def test_unexpected_errors_are_redacted_and_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """FastMCP forwards str(exc) of anything a tool lets escape, local paths included."""
    from siemens_protocol import mcp_server

    (tmp_path / "parsed.json").write_text(json.dumps({"scans": []}), encoding="utf-8")

    def explode(document):
        raise RuntimeError(f"cannot summarize {tmp_path}/parsed.json")

    monkeypatch.setattr(mcp_server, "build_summary", explode)
    server = mcp_server.create_server({"data": tmp_path})
    protocol = {"file": {"root": "data", "path": "parsed.json"}}

    async def check():
        with pytest.raises(mcp_server.ToolError) as caught:
            await server.call_tool("inspect_protocol", {"protocol": protocol, "view": "summary"})
        assert str(tmp_path) not in str(caught.value)
        assert "RuntimeError" in str(caught.value) and "data/parsed.json" in str(caught.value)

    anyio.run(check)
    assert any("unexpected tool failure" in record.message for record in caplog.records)


@requires_exar
def test_reads_are_cached_until_the_file_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paging must not re-read the archive, and a rewritten file must not be served stale."""
    from siemens_protocol import mcp_server

    source = tmp_path / "original.exar1"
    shutil.copyfile(find_exar("Potpourri_P1.exar1"), source)
    reads = []
    real_read = mcp_server.read
    monkeypatch.setattr(mcp_server, "read", lambda path: reads.append(path) or real_read(path))
    server = mcp_server.create_server({"data": tmp_path})
    file = {"root": "data", "path": source.name}

    async def check():
        _, listing = await server.call_tool("inspect_archive", {"file": file})
        protocol = {"file": file, "program": listing["programs"]["items"][0]["path"]}
        for offset in (0, 5, 10):
            await server.call_tool(
                "inspect_protocol", {"protocol": protocol, "page": {"offset": offset, "limit": 5}}
            )
        assert len(reads) == 1
        stat = source.stat()
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        await server.call_tool("inspect_protocol", {"protocol": protocol})
        assert len(reads) == 2

    anyio.run(check)


@requires_exar
def test_cached_documents_are_private_copies(tmp_path: Path) -> None:
    """A caller editing its document must not change what the next call sees."""
    from siemens_protocol.mcp_server import FileRef, Inputs, ProtocolRef

    shutil.copyfile(find_exar("Potpourri_P1.exar1"), tmp_path / "a.exar1")
    inputs = Inputs({"data": tmp_path})
    ref = ProtocolRef(file=FileRef(root="data", path="a.exar1"))
    first = inputs.protocol(ref)
    first["scans"][0]["name"] = "changed"
    assert inputs.protocol(ref)["scans"][0]["name"] != "changed"


@requires_exar
def test_the_parameters_view_filters_by_section_and_name(tmp_path: Path) -> None:
    """One scan prints hundreds of rows; an agent should not page through all of them."""
    from siemens_protocol import mcp_server

    shutil.copyfile(find_exar("Potpourri_P1.exar1"), tmp_path / "a.exar1")
    server = mcp_server.create_server({"data": tmp_path})
    protocol = {"file": {"root": "data", "path": "a.exar1"}, "scan": {"index": 1}}

    async def view(**arguments) -> dict:
        _, result = await server.call_tool(
            "inspect_protocol", {"protocol": protocol, "view": "parameters", **arguments}
        )
        return result

    async def check():
        everything = await view(page={"limit": 100})
        assert "flat" not in everything
        routine = await view(sections=["routine"], page={"limit": 100})
        assert 0 < routine["sections"]["total"] < everything["sections"]["total"]
        assert {row["name"] for row in routine["sections"]["items"]} == {"Routine"}
        named = await view(parameter="TR")
        assert named["sections"]["items"]
        assert all("tr" in row["parameter"].casefold() for row in named["sections"]["items"])
        flat = await view(include_flat=True, collection="flat", page={"limit": 1})
        assert flat["flat"]["total"] > 1 and len(flat["flat"]["items"]) == 1
        with pytest.raises(mcp_server.ToolError, match="No section 'Nowhere'"):
            await view(sections=["Nowhere"])
        with pytest.raises(mcp_server.ToolError, match="parameters view"):
            await server.call_tool(
                "inspect_protocol",
                {"protocol": {"file": protocol["file"]}, "view": "summary", "parameter": "TR"},
            )

    anyio.run(check)
