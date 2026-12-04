"""The agent skills shipped as package data, and ``spt skill``."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from siemens_protocol import skills
from siemens_protocol.cli import main


def _frontmatter(name: str) -> dict[str, str]:
    """Read a shipped skill's frontmatter as flat key/value pairs.

    Parameters
    ----------
    name : str
        A shipped skill.

    Returns
    -------
    dict of str to str
        Each ``key: value`` line between the opening and closing ``---``.
    """
    lines = skills.files(name)[skills.ENTRY].decode("utf-8").splitlines()
    assert lines[0] == "---", f"{name}: SKILL.md must open with frontmatter"
    end = lines.index("---", 1)
    return {
        key.strip(): value.strip()
        for key, _, value in (line.partition(":") for line in lines[1:end])
    }


def test_both_skills_ship() -> None:
    assert skills.available() == ["siemens-protocol", "siemens-protocol-mcp"]


@pytest.mark.parametrize("name", skills.available())
def test_a_skill_is_named_after_its_directory_and_described(name: str) -> None:
    """Claude Code keys a skill on its frontmatter name; the copy lands under the directory's."""
    meta = _frontmatter(name)
    assert meta["name"] == name
    assert len(meta["description"]) > 100
    assert skills.description(name) == meta["description"]


@pytest.mark.parametrize("name", skills.available())
def test_a_skill_links_nowhere_relative(name: str) -> None:
    """An installed copy has no repository around it, so ``../README.md`` dangles."""
    text = skills.files(name)[skills.ENTRY].decode("utf-8")
    targets = re.findall(r"\]\(([^)]+)\)", text)
    assert targets, "the check needs a link to look at"
    assert [t for t in targets if not t.startswith(("https://", "#"))] == []


def test_the_mcp_skill_names_every_tool_the_server_offers(tmp_path: Path) -> None:
    """The skill is the agent's map of the tools; a tool missing from it is undiscoverable there."""
    pytest.importorskip("mcp")
    import anyio

    from siemens_protocol import mcp_server

    (tmp_path / "out").mkdir()
    (tmp_path / "stage").mkdir()
    server = mcp_server.create_server({"data": tmp_path}, tmp_path / "out", tmp_path / "stage")
    tools = {tool.name for tool in anyio.run(server.list_tools)}
    text = skills.files("siemens-protocol-mcp")[skills.ENTRY].decode("utf-8")
    assert len(tools) >= 15
    assert (
        sorted(
            tool
            for tool in tools
            if f"`{tool}`" not in text and tool not in skills.description("siemens-protocol-mcp")
        )
        == []
    )


def test_install_then_reinstall_writes_once(tmp_path: Path) -> None:
    first = skills.install("siemens-protocol-mcp", tmp_path)
    assert first.status == "installed" and first.path == tmp_path / "siemens-protocol-mcp"
    assert (first.path / "SKILL.md").read_bytes() == skills.files("siemens-protocol-mcp")[
        "SKILL.md"
    ]
    assert skills.install("siemens-protocol-mcp", tmp_path).status == "unchanged"


def test_a_differing_copy_is_kept_unless_forced(tmp_path: Path) -> None:
    target = skills.install("siemens-protocol-mcp", tmp_path).path
    (target / "SKILL.md").write_text("edited", encoding="utf-8")
    (target / "notes.md").write_text("mine", encoding="utf-8")
    with pytest.raises(FileExistsError, match="--force"):
        skills.install("siemens-protocol-mcp", tmp_path)
    assert (target / "SKILL.md").read_text(encoding="utf-8") == "edited"

    assert skills.install("siemens-protocol-mcp", tmp_path, force=True).status == "updated"
    assert (target / "SKILL.md").read_bytes() == skills.files("siemens-protocol-mcp")["SKILL.md"]
    assert (target / "notes.md").read_text(encoding="utf-8") == "mine"


def test_an_unknown_or_escaping_name_is_refused(tmp_path: Path) -> None:
    for name in ("nope", "../siemens-protocol", "__pycache__"):
        with pytest.raises(ValueError, match="no skill named"):
            skills.install(name, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_directory_in_the_way_is_refused(tmp_path: Path) -> None:
    (tmp_path / "siemens-protocol" / "SKILL.md").mkdir(parents=True)
    with pytest.raises(FileExistsError, match="is a directory"):
        skills.install("siemens-protocol", tmp_path, force=True)


def test_the_user_skills_directory_is_the_default() -> None:
    assert skills.default_directory() == Path.home() / ".claude" / "skills"


def test_cli_installs_every_skill_into_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["skill", "install", "--project"]) == 0
    installed = sorted(p.name for p in (tmp_path / ".claude" / "skills").iterdir())
    assert installed == skills.available()
    assert capsys.readouterr().out.count("installed: ") == 2

    assert main(["skill", "install", "--project", "nope", "siemens-protocol"]) == 1
    captured = capsys.readouterr()
    assert "no skill named 'nope'" in captured.err
    assert "unchanged: siemens-protocol ->" in captured.out


def test_cli_lists_the_skills(capsys: pytest.CaptureFixture) -> None:
    assert main(["skill", "list"]) == 0
    out = capsys.readouterr().out
    assert all(f"{name}\n" in out for name in skills.available())


def test_project_and_dest_are_exclusive(capsys: pytest.CaptureFixture) -> None:
    with pytest.raises(SystemExit):
        main(["skill", "install", "--project", "--dest", "x"])
    assert "not allowed with" in capsys.readouterr().err
