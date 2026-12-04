"""Agent skills shipped with the package, and installing them.

Each subdirectory here is one skill -- a ``SKILL.md`` with YAML frontmatter,
plus any files it refers to -- in the layout Claude Code reads from a skills
directory. They ship as package data so that the skill an agent reads always
describes the installed version of the tools: a skill copied from the
repository by hand drifts the moment the package is upgraded.

Installing copies a skill's files into ``<skills dir>/<name>/``. It never
deletes anything: an existing installation that differs is refused unless
``force`` is given, and then only the shipped files are overwritten, so a
note someone added beside them survives a reinstall.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # importlib.resources.abc is 3.11+; the package supports 3.10
    from importlib.resources.abc import Traversable

#: The file that makes a directory a skill.
ENTRY = "SKILL.md"


@dataclass(frozen=True)
class Installed:
    """What installing one skill did.

    Attributes
    ----------
    name : str
        The skill.
    path : Path
        Its directory under the skills directory.
    status : str
        ``installed`` (new), ``updated`` (overwritten with ``force``) or
        ``unchanged`` (already identical; nothing written).
    """

    name: str
    path: Path
    status: str


def _root() -> Traversable:
    """The directory holding the shipped skills.

    Returns
    -------
    Traversable
        This package's resource root.
    """
    return resources.files(__package__)


def available() -> list[str]:
    """Name every shipped skill.

    Returns
    -------
    list of str
        Directory names holding a ``SKILL.md``, sorted.
    """
    return sorted(
        entry.name
        for entry in _root().iterdir()
        if entry.is_dir() and entry.joinpath(ENTRY).is_file()
    )


def description(name: str) -> str:
    """Read a skill's one-line ``description`` from its frontmatter.

    Parameters
    ----------
    name : str
        A shipped skill.

    Returns
    -------
    str
        The description, or an empty string if the frontmatter has none.
    """
    text = _root().joinpath(name, ENTRY).read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, _, value = line.partition(":")
        if key.strip() == "description":
            return value.strip()
    return ""


def files(name: str) -> dict[str, bytes]:
    """Read every file of one shipped skill.

    Parameters
    ----------
    name : str
        A shipped skill.

    Returns
    -------
    dict of str to bytes
        Contents keyed by ``/``-separated path relative to the skill.

    Raises
    ------
    ValueError
        If no shipped skill has that name.
    """
    if name not in available():
        raise ValueError(f"no skill named {name!r}; shipped: {', '.join(available())}")
    found: dict[str, bytes] = {}

    def walk(node: Traversable, prefix: str) -> None:
        """Collect the files under ``node``."""
        for entry in node.iterdir():
            if entry.name == "__pycache__":
                continue
            if entry.is_dir():
                walk(entry, f"{prefix}{entry.name}/")
            else:
                found[prefix + entry.name] = entry.read_bytes()

    walk(_root().joinpath(name), "")
    return found


def default_directory(project: Path | None = None) -> Path:
    """Where Claude Code reads skills from.

    Parameters
    ----------
    project : Path or None, optional
        A project directory, whose ``.claude/skills`` is used. The user's
        own skills directory when omitted.

    Returns
    -------
    Path
        The skills directory, which need not exist yet.
    """
    base = project if project is not None else Path.home()
    return base / ".claude" / "skills"


def install(name: str, directory: Path, force: bool = False) -> Installed:
    """Copy one shipped skill into a skills directory.

    Parameters
    ----------
    name : str
        A shipped skill.
    directory : Path
        The skills directory; the skill lands in ``directory / name``.
    force : bool, optional
        Overwrite an installation whose files differ from the shipped ones.

    Returns
    -------
    Installed
        Where it went and what was done.

    Raises
    ------
    ValueError
        If no shipped skill has that name.
    FileExistsError
        If an installed file differs from the shipped one and ``force`` is
        not set, or a shipped file's path is occupied by a directory.
    """
    shipped = files(name)
    target = directory / name
    existing = {
        relative: (target / relative).read_bytes()
        for relative in shipped
        if (target / relative).is_file()
    }
    if existing == shipped:
        return Installed(name, target, "unchanged")
    for relative in shipped:
        if (target / relative).is_dir():
            raise FileExistsError(f"{target / relative} is a directory")
    # A file already identical to the shipped one is not a conflict, so an
    # interrupted install is completed rather than refused.
    if any(existing[relative] != shipped[relative] for relative in existing) and not force:
        raise FileExistsError(
            f"{target} holds a different version of {name}; pass --force to overwrite it"
        )
    for relative, content in shipped.items():
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return Installed(name, target, "updated" if existing else "installed")
