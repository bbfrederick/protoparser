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
        assert parameters["flat"]["total"] > 1
        assert len(parameters["flat"]["items"]) == 1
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
