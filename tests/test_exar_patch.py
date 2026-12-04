"""Tests for writing a printed parameter back into an ``.exar1`` protocol.

The acceptance test this file is built around is not a round-trip: it is
whether the patcher, told to make the change the console made, produces the
values the console produced. ``Potpourri_changed.exar1`` is the same export
re-saved with TR altered on five scans, so it is a recorded answer key for one
parameter, and reproducing it end to end exercises the preview map, the
ASCCONV block, the unit scale, the re-hashing and the container rewiring at
once.

The rest of the file guards the ways a patcher fails quietly: writing one of
the two locations, writing a value into a protocol that has no such field,
guessing at an ambiguous label, or re-addressing content that it never
actually changed.
"""

from __future__ import annotations

import collections
import json
import math
import os
import pathlib
import re
import subprocess
import sys
from unittest import mock

import pytest

from conftest import (  # noqa: F401
    EXAR_PROTOCOL_FILES,
    PARAMCHECK_IDS,
    PARAMCHECK_PAIRS,
    UNTRUSTWORTHY_SCANS,
    find_exar,
    find_pdf,
    protocol_archive_path,
    requires_exar,
    requires_paramcheck,
)
from siemens_protocol.analysis.generate import build, mappings
from siemens_protocol.exar import ascconv, envelope
from siemens_protocol.exar import inspect as ins
from siemens_protocol.exar import read
from siemens_protocol.exar.archive import Protocol
from siemens_protocol.pipeline import parse_document

#: The parameter the reference pair records a controlled edit for.
CONTROLLED = "TR"


def _changed_steps(source: str, target: str) -> dict[str, dict[str, float]]:
    """Derive the console's own edit from the reference pair.

    Parameters
    ----------
    source : str
        Path to the unmodified archive.
    target : str
        Path to the re-saved, modified archive.

    Returns
    -------
    dict
        Step name to the requested change, for every step whose TR moved.
    """
    before, after = read(source), read(target)
    wanted: dict[str, dict[str, float]] = {}
    for one, other in zip(before.steps, after.steps):
        was = one.protocol.by_label(CONTROLLED)[0].value
        now = other.protocol.by_label(CONTROLLED)[0].value
        if was != now:
            wanted[one.name] = {CONTROLLED: now}
    return wanted


# --------------------------------------------------------------------------
# The answer key: reproducing the console's own edit
# --------------------------------------------------------------------------


@requires_exar
def test_patching_reproduces_the_console_edit(tmp_path: pathlib.Path) -> None:
    """Told to make the console's change, the patcher writes what it wrote.

    Both storage locations are compared for every scan, changed and unchanged
    alike, so a patch that edited the wrong protocol fails here too.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Destination for the patched archive.

    Returns
    -------
    None
    """
    source = find_exar("Potpourri_P2.exar1")
    target = find_exar("Potpourri_P2_changed.exar1")
    wanted = _changed_steps(source, target)
    assert wanted, "the reference pair records no TR change to reproduce"

    archive = read(source)
    manifest = mappings.apply(archive, wanted)
    assert manifest.complete, manifest.report()
    assert len(manifest.applied) == len(wanted)

    written = tmp_path / "patched.exar1"
    archive.write(str(written))

    ours, theirs = read(str(written)), read(target)
    for one, other in zip(ours.steps, theirs.steps):
        assert one.name == other.name
        assert (
            one.protocol.by_label(CONTROLLED)[0].value
            == other.protocol.by_label(CONTROLLED)[0].value
        ), f"preview TR differs on {one.name}"
        assert ascconv.read_ascconv(one.protocol.xprotocol, "alTR[0]") == ascconv.read_ascconv(
            other.protocol.xprotocol, "alTR[0]"
        ), f"ASCCONV alTR[0] differs on {one.name}"


@requires_exar
def test_patching_reproduces_the_multi_parameter_console_edit(tmp_path: pathlib.Path) -> None:
    """The P1 pair is an answer key for every mapping at once.

    Potpourri_P1_changed is the same export re-saved after changing many
    parameters across five scans, Special card included. Spacing edits requiring
    calculated slice positions are explicitly refused; asking for the remaining
    UI values and comparing every mapped assignment -- at every
    array index -- exercises scope, arrays, units, the derived basis, re-hashing
    and the container rewiring together.

    FOV Phase is compared to within the console's own rounding rather than
    exactly: it is quantised to a ratio the hardware can realise and printed to
    a tenth of a percent, so a percentage cannot reconstruct the millimetres it
    came from. Everything else must match byte for byte.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Destination for the patched archive.

    Returns
    -------
    None
    """
    source = find_exar("Potpourri_P1.exar1")
    target = find_exar("Potpourri_P1_changed.exar1")
    before, after = read(source), read(target)

    wanted: dict[str, dict[str, object]] = {}
    for one, other in zip(before.steps, after.steps):
        asked: dict[str, object] = {}
        for mapping in mappings.MAPPINGS:
            if not mappings.applies_to(mapping, one.protocol):
                continue
            if mapping.preview_path is not None:
                was = one.protocol.preview.get(mapping.preview_path)
                now = other.protocol.preview.get(mapping.preview_path)
                if was is not None and now is not None and was.value != now.value:
                    asked[mapping.label] = now.value
                continue
            was_raw = ascconv.read_ascconv(one.protocol.xprotocol, mapping.ascconv_key)
            now_raw = ascconv.read_ascconv(other.protocol.xprotocol, mapping.ascconv_key)
            if mapping.bit is not None:
                was_on = bool(int(was_raw or 0) >> mapping.bit & 1)
                now_on = bool(int(now_raw or 0) >> mapping.bit & 1)
                if was_on != now_on:
                    asked[mapping.label] = now_on
                continue
            if was_raw is not None and now_raw is not None and was_raw != now_raw:
                # A mapping with no preview side is read from the ASCCONV
                # block, which holds the *stored* number. Asking for it
                # verbatim only worked while every such mapping was a Special
                # card flag at scale 1; TE 2 stores microseconds, so the
                # request has to be turned back into what the card displays
                # or the patcher scales an already-scaled value.
                asked[mapping.label] = float(now_raw) / mapping.scale - mapping.offset
        if asked:
            wanted[one.name] = asked
    assert wanted, "the reference pair records no mapped change to reproduce"

    # These requests require writes to calculated positions, which the supported
    # writer now refuses. Test that refusal first, then retain the answer-key
    # check for all other UI controls rather than relaxing their equality.
    unsafe = {
        "localizer_64ch_uncombined": "Slice Thickness",
        "Minn_CMRR_2.3mm_S8_rest_6min": "Slice Thickness",
    }
    for name, label in unsafe.items():
        step = next(s for s in before.steps if s.name == name)
        document, applied, skipped = mappings.patch_document(step.protocol, wanted[name], name)
        assert not applied and skipped and document == step.protocol.document
        assert label in wanted[name]
        del wanted[name][label]

    archive = read(source)
    manifest = mappings.apply(archive, wanted)
    assert manifest.complete, manifest.report()
    written = tmp_path / "patched.exar1"
    archive.write(str(written))

    ours = read(str(written))
    exact = approximate = 0
    for one, other in zip(ours.steps, after.steps):
        for mapping in mappings.MAPPINGS:
            if mapping.label == unsafe.get(one.name):
                continue
            if mapping.read_only:
                # Derived by the console from other parameters, so a patched
                # protocol differs here by design: it recomputed
                # sKSpace.lPhaseEncodingLines when the base and phase
                # resolution moved, as it recomputes the scan times. Read
                # from a card, never written to one.
                continue
            if not mappings.applies_to(mapping, other.protocol):
                continue
            for key, _index in ascconv.expand(mapping.ascconv_key, other.protocol.xprotocol):
                got = ascconv.read_ascconv(one.protocol.xprotocol, key)
                want = ascconv.read_ascconv(other.protocol.xprotocol, key)
                if got is None or want is None:
                    continue
                if mapping.bit is not None:
                    # Compare the bit this mapping claims, not the whole word.
                    # The console also sets flags no shipped mapping covers --
                    # this export toggled "Echoes in separate series", which no
                    # option scan has pinned -- and those share the word.
                    mine = int(got) >> mapping.bit & 1
                    theirs = int(want) >> mapping.bit & 1
                    assert mine == theirs, f"{one.name} {key} bit {mapping.bit}"
                    exact += 1
                    continue
                if got == want:
                    exact += 1
                    continue
                assert mapping.basis is not None, f"{one.name} {key}: {got} != {want}"
                assert abs(float(got) - float(want)) <= 5e-4 * max(1.0, abs(float(want)))
                approximate += 1
    assert exact > 1000, f"only {exact} assignments compared"
    assert approximate, "the quantised parameter was not exercised"


#: Archives whose scans are one sequence repeated with a single Special-card
#: option changed each time. They are what pins the WIP indices, the enum
#: values and the flag bits, none of which can be read off a single export.
OPTION_SCANS = (
    "CMRR_optionscan_P1",
    "MEMPRAGE_optionscan_P1",
    "NAV_optionscan_P1",
)

#: Units the card prints beside a value and the protocol does not store.
UNIT_SUFFIX = re.compile(r"\s*(ms|TRs|deg|Hz|%)$")


def _printed(scan: dict) -> dict[str, object]:
    """Flatten one parsed scan to ``{parameter: printed value}``.

    Parameters
    ----------
    scan : dict
        One entry of a parsed protocol's ``scans``.

    Returns
    -------
    dict
        Every parameter the scan prints, keyed by name.
    """
    return {
        key: (item.get("value") if isinstance(item, dict) else item)
        for key, item in (scan.get("flat") or {}).items()
    }


@requires_exar
@pytest.mark.parametrize("name", OPTION_SCANS)
def test_replaying_every_single_option_toggle_matches_the_console(name: str) -> None:
    """Each option scan is dozens of one-change answer keys in one file.

    Every scan after the first in a sequence group differs from the group's
    baseline by one Special-card option, so asking the patcher for that one
    label and comparing what it wrote against what the console wrote tests the
    index, the encoding and the sparse-array behaviour at once. A flag is
    compared at its own bit rather than by the whole word, since the console
    also sets flags no shipped mapping covers and they share that word.

    Parameters
    ----------
    name : str
        Base name of the option-scan pair.

    Returns
    -------
    None
    """
    archive = read(find_exar(f"{name}.exar1"))
    printed = json.loads(
        subprocess.run(
            [
                sys.executable,
                "-m",
                "siemens_protocol.cli",
                "parse",
                find_pdf(f"{name}.pdf"),
                "--stdout",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )["scans"]
    assert len(printed) == len(archive.steps)

    groups: dict[str, list[int]] = {}
    for position, step in enumerate(archive.steps):
        groups.setdefault(ascconv.sequence_of(step.protocol), []).append(position)

    replayed = 0
    for positions in groups.values():
        first = positions[0]
        baseline = archive.steps[first].protocol
        was = _printed(printed[first])
        for position in positions[1:]:
            now = _printed(printed[position])
            asked = {}
            for label, value in now.items():
                if was.get(label) == value:
                    continue
                mapping, _reason = mappings.resolve(baseline, label)
                if mapping is not None:
                    asked[label] = UNIT_SUFFIX.sub("", str(value)).strip()
            if not asked:
                continue
            replayed += 1
            document, _applied, skipped = mappings.patch_document(baseline, asked)
            assert not skipped, [s.reason for s in skipped]
            target = archive.steps[position].protocol.xprotocol
            for label in asked:
                mapping, _reason = mappings.resolve(baseline, label)
                assert mapping is not None
                for key, _index in ascconv.expand(mapping.ascconv_key, target):
                    ours = ascconv.read_ascconv(document["Data"], key)
                    theirs = ascconv.read_ascconv(target, key)
                    if mapping.bit is not None:
                        assert (int(ours or 0) >> mapping.bit & 1) == (
                            int(theirs or 0) >> mapping.bit & 1
                        ), f"scan {position}: {label} at {key} bit {mapping.bit}"
                    else:
                        assert ours == theirs, f"scan {position}: {label} at {key}"
    assert replayed >= 5, f"{name} exercised only {replayed} toggles"


@requires_exar
def test_a_patch_writes_both_locations_not_just_the_preview() -> None:
    """The preview and the ASCCONV block move together.

    Writing only the preview is the failure that looks most like success: the
    console lists the new number and the scan runs the old one.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P2.exar1"))
    step = archive.steps[0]
    before = ascconv.read_ascconv(step.protocol.xprotocol, "alTR[0]")
    document, applied, skipped = mappings.patch_document(step.protocol, {"TR": 1234.0})
    assert not skipped and len(applied) == 1
    assert document["Preview"]["sub.0.msr.tr.0"]["Value"] == 1234.0
    assert ascconv.read_ascconv(document["Data"], "alTR[0]") == "1234000"
    assert before != "1234000", "the fixture already held the value under test"


# --------------------------------------------------------------------------
# Units, formatting and layout
# --------------------------------------------------------------------------


@requires_exar
def test_the_millisecond_to_microsecond_scale_is_applied() -> None:
    """A preview value in ms becomes an ASCCONV value in us.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P2.exar1"))
    document, applied, _ = mappings.patch_document(archive.steps[0].protocol, {"TR": 2000.0})
    assert applied[0].value == 2000.0
    assert ascconv.read_ascconv(document["Data"], "alTR[0]") == "2000000"


def test_an_integer_literal_stays_an_integer() -> None:
    """Formatting follows the literal already in place, not the Python type.

    Returns
    -------
    None
    """
    assert ascconv.format_like(2000000.0, "650000") == "2000000"
    assert ascconv.format_like(90.0, "80.0") == "90.0"


def test_rewriting_an_assignment_preserves_its_separator() -> None:
    """The tab-space layout around ``=`` survives an edit.

    Numaris/X flips between ``\\t = \\t`` and ``  =  `` on its own between
    saves, so normalizing here would add churn unrelated to the edit and make
    a later diff harder to read.

    Returns
    -------
    None
    """
    text = "### ASCCONV BEGIN ###\nalTR[0]\t = \t650000\n### ASCCONV END ###\n"
    assert ascconv.write_ascconv(text, "alTR[0]", "651000") == text.replace("650000", "651000")
    spaced = text.replace("\t = \t", "  =  ")
    assert ascconv.write_ascconv(spaced, "alTR[0]", "651000") == spaced.replace("650000", "651000")


def test_only_the_named_assignment_is_rewritten() -> None:
    """A key that is a prefix of another is not confused with it.

    Returns
    -------
    None
    """
    text = "### ASCCONV BEGIN ###\nalTR[0]\t = \t100\nalTR[01]\t = \t200\n### ASCCONV END ###\n"
    result = ascconv.write_ascconv(text, "alTR[0]", "999")
    assert "alTR[0]\t = \t999" in result
    assert "alTR[01]\t = \t200" in result


def test_an_assignment_outside_the_ascconv_block_is_left_alone() -> None:
    """Only the ASCCONV block is edited, not the XProtocol tree above it.

    Returns
    -------
    None
    """
    text = "alTR[0]  = 1\n### ASCCONV BEGIN ###\nalTR[0]\t = \t650000\n### ASCCONV END ###\n"
    result = ascconv.write_ascconv(text, "alTR[0]", "42")
    assert result.startswith("alTR[0]  = 1\n")
    assert "\t = \t42" in result


# --------------------------------------------------------------------------
# Refusing rather than guessing
# --------------------------------------------------------------------------


@requires_exar
def test_an_unmapped_label_is_reported_not_written() -> None:
    """A parameter the PDF prints but no mapping covers is skipped by name.

    ``Bandwidth`` is the live example: the PDF prints it on every scan and no
    controlled edit has pinned where it is stored, so the request must surface
    rather than be guessed at.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P2.exar1"))
    _, applied, skipped = mappings.patch_document(archive.steps[0].protocol, {"Bandwidth": 2000.0})
    assert not applied
    assert len(skipped) == 1
    assert (
        "no verified mapping" in skipped[0].reason
        or "printed by this protocol" in skipped[0].reason
    )


@requires_exar
def test_a_request_for_a_missing_step_is_skipped_with_a_reason() -> None:
    """Naming a step the archive does not hold does not fail silently.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P2.exar1"))
    manifest = mappings.apply(archive, {"no_such_scan": {"TR": 100.0}})
    assert not manifest.complete
    assert manifest.skipped[0].reason == "no such step in archive"


@requires_exar
def test_a_protocol_without_the_field_is_skipped_not_invented() -> None:
    """A mapping whose preview path this protocol lacks is refused.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P2.exar1"))
    lacking = [s for s in archive.steps if "sub.0.msr.ips" not in s.protocol.preview]
    if not lacking:
        pytest.skip("every protocol in this archive carries sub.0.msr.ips")
    _, applied, skipped = mappings.patch_document(lacking[0].protocol, {"Slices per Slab": 9})
    assert not applied
    assert "no sub.0.msr.ips" in skipped[0].reason


@requires_exar
def test_a_choice_the_sequence_shows_for_an_absent_element_is_not_rewritten() -> None:
    """Asking for the default of an unset element writes nothing.

    A ``sWipMemBlock`` array omits an element nobody has set, and the sequence
    then supplies its own default -- which need not be the choice stored as
    zero. The navigator setter in ``allcustomer_20260909`` prints
    ``Protocol filename: Generic`` with no ``alFree[1]`` at all, while every
    setter in the corpus that stores a value stores 1 for Generic. So the two
    states display the same thing, and writing the number into the second
    would change bytes without changing the card.

    The write itself must still happen when the protocol holds a *different*
    choice, which is the other half of this test: absence is a second spelling
    of Generic, not a licence to skip the mapping.

    Returns
    -------
    None
    """
    default = next(
        s
        for s in read(find_exar("allcustomer_20260909.exar1")).steps
        if s.name == "ep_moco_nav_set_ABCD"
    )
    assert ascconv.read_ascconv(default.protocol.xprotocol, "sWipMemBlock.alFree[1]") is None
    document, applied, skipped = mappings.patch_document(
        default.protocol, {"Protocol filename": "Generic"}
    )
    assert not skipped
    assert [(a.ascconv_previous, a.ascconv_value) for a in applied] == [("(absent)", "(absent)")]
    assert document["Data"] == default.protocol.xprotocol

    other = next(
        s
        for s in read(find_exar("Potpourri_P1.exar1")).steps
        if s.name == "ABCD_T2w_SPC_vNav_setter"
    )
    _, applied, skipped = mappings.patch_document(other.protocol, {"Protocol filename": "Generic"})
    assert not skipped
    assert [(a.ascconv_previous, a.ascconv_value) for a in applied] == [("3", "1")]


# --------------------------------------------------------------------------
# The container: re-addressing, and leaving untouched content alone
# --------------------------------------------------------------------------


@requires_exar
def test_a_patch_re_addresses_only_the_protocol_it_touched(tmp_path: pathlib.Path) -> None:
    """Editing one scan leaves every other content blob at its old hash.

    Content is deduplicated by hash, so repointing by hash rather than by
    instance id would edit protocols the caller never named.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Destination for the patched archive.

    Returns
    -------
    None
    """
    path = find_exar("Potpourri_P2.exar1")
    archive = read(path)
    name = archive.steps[0].name
    before = {s.name: s.protocol.instance.content_hash for s in archive.steps}

    mappings.apply(archive, {name: {"TR": 1234.0}})
    after = {s.name: s.protocol.instance.content_hash for s in archive.steps}

    assert after[name] != before[name]
    moved = [n for n in before if after[n] != before[n]]
    assert moved == [name], f"unrelated protocols were re-addressed: {moved}"


@requires_exar
def test_a_run_that_writes_nothing_leaves_the_archive_alone(tmp_path: pathlib.Path) -> None:
    """A wholly skipped request re-addresses no content at all.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P2.exar1"))
    before = {s.name: s.protocol.instance.content_hash for s in archive.steps}
    manifest = mappings.apply(archive, {archive.steps[0].name: {"Nonexistent Parameter": 1}})
    assert not manifest.applied
    after = {s.name: s.protocol.instance.content_hash for s in archive.steps}
    assert after == before


@requires_exar
def test_the_patched_archive_survives_a_write_and_read(tmp_path: pathlib.Path) -> None:
    """A patched archive reads back with the same tree and the new value.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Destination for the patched archive.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P2.exar1"))
    name = archive.steps[3].name
    mappings.apply(archive, {name: {"TR": 1750.0}})
    written = tmp_path / "patched.exar1"
    archive.write(str(written))

    back = read(str(written))
    assert [s.name for s in back.steps] == [s.name for s in archive.steps]
    found = {s.name: s for s in back.steps}[name]
    assert found.protocol.by_label("TR")[0].value == 1750.0
    assert ascconv.read_ascconv(found.protocol.xprotocol, "alTR[0]") == "1750000"


# --------------------------------------------------------------------------
# The manifest
# --------------------------------------------------------------------------


@requires_exar
def test_the_manifest_counts_what_it_did_not_write() -> None:
    """Inherited values are counted, because they are the standing risk.

    A patched protocol keeps whatever the source archive said for every
    parameter no request named, and a manifest that reported only successes
    would hide that.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P2.exar1"))
    name = archive.steps[0].name
    manifest = mappings.apply(archive, {name: {"TR": 900.0}})
    assert manifest.inherited > 0
    assert "inherited" in manifest.report()


@requires_exar
def test_the_manifest_names_the_values_the_console_would_recompute() -> None:
    """Scan time follows TR on the console and does not here.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P2.exar1"))
    manifest = mappings.apply(archive, {archive.steps[0].name: {"TR": 900.0}})
    assert "lScanTimeSec" in manifest.stale
    assert "not recomputed" in manifest.report()


# --------------------------------------------------------------------------
# The mapping table itself
# --------------------------------------------------------------------------


#: Archives a scanner returned after loading a patched copy of their source.
#: Each ``Tnn`` scan carries one value this package wrote; the scanner kept
#: every one, which is the only evidence that the write path is acceptable to
#: a loader rather than merely consistent with other exports.
ROUND_TRIPPED = (
    ("CMRR_optionscan_P1.exar1", "CMRR_optionscan_P1_loadtest.exar1"),
    ("NAV_optionscan_P1.exar1", "NAV_optionscan_P1_loadtest.exar1"),
    ("MEMPRAGE_optionscan_P1.exar1", "MEMPRAGE_optionscan_P1_loadtest.exar1"),
)


@requires_exar
@pytest.mark.parametrize("source,returned", ROUND_TRIPPED, ids=[r for _s, r in ROUND_TRIPPED])
def test_a_patched_protocol_survives_a_real_scanner_load(source: str, returned: str) -> None:
    """Nothing was dropped, and what changed is only what a mapping writes.

    The returned archive is the source after this package changed one mapped
    parameter per scan and a scanner loaded and re-exported it. A scan the
    loader rejected would be missing; a value it overrode or normalised would
    show up as an ASCCONV difference no mapping accounts for.

    Parameters
    ----------
    source : str
        The archive the test scans were built from.
    returned : str
        What the scanner wrote back.

    Returns
    -------
    None
    """
    before, after = read(find_exar(source)), read(find_exar(returned))
    # A return may hold the protocol more than once: the console disambiguates
    # a repeated import by name, and NAV_optionscan_P1_loadtest came back with
    # two copies of its program under Investigators and Investigators (2).
    # Each copy has to match the source, so every one is compared rather than
    # the archive's flattened step list, which would just be twice as long.
    returned_programs = after.programs or [None]
    for program in returned_programs:
        held = program.steps if program is not None else after.steps
        assert len(held) == len(before.steps), "the loader dropped a scan"

    changed = touched = 0
    for original, result in zip(before.steps, returned_programs[0].steps):
        writable = {
            key
            for mapping in mappings.MAPPINGS
            if mappings.applies_to(mapping, result.protocol)
            for key, _index in ascconv.expand(mapping.ascconv_key, result.protocol.xprotocol)
        }
        differing = _ascconv_differences(original.protocol.xprotocol, result.protocol.xprotocol)
        if not differing:
            continue
        touched += 1
        stray = differing - writable
        assert not stray, f"{result.name}: the scanner changed {sorted(stray)[:4]}"
        changed += len(differing)
    assert touched, f"{returned} is identical to its source; nothing was exercised"
    assert changed >= touched, "expected at least one field per changed scan"


def _ascconv_differences(one: str, other: str) -> set[str]:
    """Return the ASCCONV keys whose values differ between two protocols.

    Parameters
    ----------
    one, other : str
        XProtocol texts to compare.

    Returns
    -------
    set of str
        Keys present in one and not the other, or holding different literals.
    """

    def table(text: str) -> dict[str, str]:
        start, end = ascconv.ascconv_bounds(text)
        if start < 0:
            return {}
        found = re.finditer(
            r"^[ \t]*([A-Za-z_][\w\[\].]*)[ \t]*=[ \t]*(.*?)[ \t]*$", text[start:end], re.M
        )
        return {m.group(1): m.group(2) for m in found}

    a, b = table(one), table(other)
    return {k for k in set(a) | set(b) if a.get(k) != b.get(k)}


#: The scan in ``driver_loadtest`` whose slice array went to the scanner
#: without being recomputed, because the archive predates
#: :func:`build.recentre`. Pinned by name so the exception below cannot widen
#: to cover a scan that starts differing for some other reason.
PREDATES_RECENTRE = "Minn_CMRR_2.3mm_S8_rest_6min"

#: Labels whose mappings were derived *after* this archive was sent to the
#: scanner, so the return cannot attest to them. A scanner return is a
#: physical record of what was written on one day: it says the loader kept
#: those values, and it is silent about every value written since. Excluding
#: them is not a weakening of the check -- the alternative reading, that the
#: scanner discarded them, is refuted by the shape of the difference, which is
#: absence rather than disagreement (``alFree[31]`` is not present at all, and
#: ``alFree[0]`` differs by exactly 2**29 and nothing else).
#:
#: Pinned by label rather than by key so the next mapping onto an already
#: written key is not silently excused too, and asserted non-empty and
#: *live* below, so an entry that stops being written fails here instead of
#: going on excusing a real difference -- the same guard ``PREDATES_RECENTRE``
#: carries. Retiring one means sending a fresh build to a scanner.
#:
#: ``FFT scale factor`` joined the table from probe run 2, which is months
#: after this archive was built, so the driver now writes a value the
#: scanner was never given -- it returned ``adFree[0]`` at the template's
#: 1.0 while the driver would today write the printed 0.99. That is the
#: ordinary shape of this set rather than a new kind of exception, and the
#: mapping itself rests on a controlled edit in a later return.
PREDATES_MAPPINGS = frozenset(
    {
        "Echoes in separate series",
        "FFT scale factor",
        "Physio recording",
        "Triggering scheme",
    }
)


@requires_exar
def test_current_driver_retains_historical_values_and_refuses_geometry_batches() -> None:
    """Compare the remaining writes with a historical return without claiming runnability.

    ``driver_loadtest`` is ``Potpourri_P1`` driven by the
    ``Potpourri_P1_changed`` printout and then loaded and re-exported by a
    scanner. The answer-key comparison shows the driver agrees with the
    console's own edit of the same protocol. Today's writer refuses the two
    batches requiring calculated slice positions, so it no longer reproduces
    the historical submission. This comparison checks only the remaining
    written values, not acceptance of the newly built archive. Presence in
    an export alone does not establish that a scan was runnable.

    The written values are recomputed rather than pinned, so a mapping that
    changes fails against the scanner instead of against a stale literal.

    Returns
    -------
    None
    """
    template_path = find_exar("Potpourri_P1.exar1")
    pdf = os.path.join(os.path.dirname(template_path), "Potpourri_P1_changed.pdf")
    if not os.path.exists(pdf):
        pytest.skip("Potpourri_P1_changed.pdf is not beside the template")
    returned = read(find_exar("driver_loadtest.exar1"))

    before = {step.name: step.protocol.xprotocol for step in read(template_path).steps}
    built = read(template_path)
    # Drive with the table as it stood when this archive was sent -- see
    # PREDATES_MAPPINGS. Withholding those mappings rather than skipping their
    # keys is what keeps `sWipMemBlock.alFree[0]` in the comparison: fifteen
    # mappings share that one word, and dropping the key would stop checking
    # the fourteen the scanner really did vouch for.
    era = tuple(m for m in mappings.MAPPINGS if m.label not in PREDATES_MAPPINGS)
    assert len(era) == len(mappings.MAPPINGS) - len(PREDATES_MAPPINGS), (
        "PREDATES_MAPPINGS names a label the table no longer carries: "
        f"{sorted(PREDATES_MAPPINGS - {m.label for m in mappings.MAPPINGS})}"
    )
    with mock.patch.object(mappings, "MAPPINGS", era):
        report = build.apply_protocol(
            built, parse_document(pdf).protocol.to_dict(include_flat=True)
        )
    assert report.applied, "the driver wrote nothing, so there is nothing to check"
    unsafe = {"localizer_64ch_uncombined", "Minn_CMRR_2.3mm_S8_rest_6min"}
    for name in unsafe:
        assert any(s.step == name and s.label == "Slice Thickness" for s in report.skipped)
        assert not any(a.step == name for a in report.applied)
        assert next(s for s in built.steps if s.name == name).protocol.xprotocol == before[name]

    assert [step.name for step in returned.steps] == list(before), "the loader dropped a scan"

    was = {name: _ascconv(text) for name, text in before.items()}
    ours = {step.name: _ascconv(step.protocol.xprotocol) for step in built.steps}
    theirs = {step.name: _ascconv(step.protocol.xprotocol) for step in returned.steps}

    # A flag word takes several labels and an array mapping takes one key per
    # element, so expand each record into the assignments it really touched.
    written = {
        (one.step, key)
        for one in report.applied
        for key, _index in (
            ascconv.expand(one.ascconv_key.split(" x")[0], before[one.step])
            or [(one.ascconv_key, None)]
        )
    }
    inert = sorted(k for k in written if ours[k[0]].get(k[1]) == was[k[0]].get(k[1]))
    lost = [
        (scan, key, ours[scan].get(key), theirs[scan].get(key))
        for scan, key in sorted(written)
        if ours[scan].get(key) != theirs[scan].get(key)
    ]
    assert not inert, f"these writes left the template alone, so agreement is vacuous: {inert[:4]}"
    assert not lost, f"the scanner did not keep what the driver wrote: {lost[:4]}"
    expected = {
        "T1_MEMPRAGE_1.0mm_p4_vNav": {
            *(f"alTE[{i}]" for i in range(4)),
            *(f"sWipMemBlock.alFree[{i}]" for i in (1, 6, 7, 8, 9, 10, 15)),
            "sWipMemBlock.adFree[2]",
            "sWipMemBlock.adFree[3]",
        },
        "rfMRI REST ME PA XA60": {*(f"alTE[{i}]" for i in range(4)), "sWipMemBlock.alFree[0]"},
        "can_neuromelanin": {"sWipMemBlock.alFree[0]", "sWipMemBlock.alFree[1]"},
    }
    assert written == {(scan, key) for scan, keys in expected.items() for key in keys}


@requires_exar
def test_the_scanner_only_moved_fields_the_driver_left_to_the_template() -> None:
    """Compare the actual historical submission, not a reconstruction by today's writer.

    Today's writer refuses edits needing calculated slice positions. The saved
    submission predates that rule, and the scanner faithfully returned its
    inconsistent array. Keeping both files makes the evidence reproducible
    without disabling the current safeguards or guessing which mappings existed.

    Returns
    -------
    None
    """
    from siemens_protocol.analysis.roundtrip import compare

    submitted = pathlib.Path(__file__).parent / "fixtures" / "driver_submitted.exar1"
    report = compare(submitted, find_exar("driver_loadtest.exar1"))
    assert report["coverage"]["protocols"] == 18
    assert len(report["changes"]) == 17
    assert len(report["derived"]) == 3
    assert any(d["path"].endswith("/sequence_stamp") for d in report["changes"])
    assert not report["preserved"], "scanner import must not excuse the known geometry defect"
    assert report["comparison_performed"]
    # The old submission also carried orphan content rows. They remain an
    # explicit structural failure; they do not prevent comparing live scans.
    errors = [f for f in report["returned_validation"]["findings"] if f["severity"] == "error"]
    assert len(errors) == 1 and errors[0]["scan"] == PREDATES_RECENTRE
    assert "3.15 mm" in errors[0]["message"]


@requires_exar
def test_re_encoding_a_returned_archive_reproduces_the_scanner_bytes() -> None:
    """The scanner's own output round-trips through our serializer exactly.

    These archives were written by the console after loading protocols this
    package had edited, so they are the closest thing to an authoritative
    sample of what our writer must produce. Every content blob must re-encode
    to its stored bytes and hash back to its stored address.

    Returns
    -------
    None
    """
    archive = read(find_exar("CMRR_optionscan_P1_loadtest.exar1"))
    checked = 0
    for digest, content in archive.contents.items():
        again = envelope.dumps(content.decode())
        assert again == content.payload, f"{content.kind} does not re-encode byte for byte"
        rebuilt = envelope.Envelope(content_type=content.content_type, payload=again)
        assert rebuilt.hash == digest
        checked += 1
    assert checked > 20, f"only {checked} blobs compared"


@requires_exar
def test_every_shipped_mapping_agrees_with_the_corpus(protocol_archive_path: str) -> None:
    """Each mapping's stored value matches its displayed one, in every protocol.

    This re-derives the evidence the table rests on rather than trusting it: a
    wrong scale, key or basis shows up as a disagreement. Array targets are
    checked at every index, not just the first, since a mapping that wrote one
    slice and left the rest is exactly the bug this catches.

    Parameters
    ----------
    protocol_archive_path : str
        One archive from the corpus that carries protocols.

    Returns
    -------
    None
    """
    archive = read(protocol_archive_path)
    checked = 0
    for step in archive.steps:
        if not step.runs_a_protocol:
            continue
        protocol = step.protocol
        for mapping in mappings.MAPPINGS:
            if mapping.preview_path is None or not mappings.applies_to(mapping, protocol):
                continue
            entry = protocol.preview.get(mapping.preview_path)
            if entry is None or not isinstance(entry.value, (int, float)):
                continue
            for key, index in ascconv.expand(mapping.ascconv_key, protocol.xprotocol):
                literal = ascconv.read_ascconv(protocol.xprotocol, key)
                if literal is None:
                    continue
                want = float(entry.value) * mapping.scale
                if mapping.basis is not None:
                    basis = ascconv.read_ascconv(
                        protocol.xprotocol, mapping.basis.replace("[*]", f"[{index}]")
                    )
                    if basis is None:
                        continue
                    want *= float(basis)
                checked += 1
                # FOV Phase is quantised by the console and printed rounded to a
                # tenth of a percent, so it agrees to within that rounding and
                # not exactly. Everything else is exact.
                tolerance = 2e-3 if mapping.basis is not None else 1e-6
                assert abs(float(literal) - want) <= tolerance * max(1.0, abs(want)), (
                    f"{step.name}: {mapping.label} shows {entry.value} but "
                    f"{key}={literal}, wanted {want}"
                )
    assert checked, "no mapping was exercised by this archive"


@requires_exar
def test_a_sequence_specific_mapping_is_refused_on_another_sequence() -> None:
    """``sWipMemBlock`` indices mean different things per sequence.

    ``alFree[0]`` is MT Flip Angle on ``can_neuromelanin`` and a packed word of
    checkbox flags on CMRR's multiband sequences, so a table that wrote it
    without regard to the sequence would put a flip angle into CMRR's flags.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P1.exar1"))
    steps = {s.name: s for s in archive.steps}
    cmrr = steps["Minn_CMRR_2.3mm_S8_rest_6min"].protocol
    neuro = steps["can_neuromelanin"].protocol
    assert ascconv.sequence_of(cmrr) == "cmrr_mbep2d_bold"
    assert ascconv.sequence_of(neuro) == "can_neuromelanin"

    found, _ = mappings.resolve(neuro, "MT Flip Angle")
    assert found is not None and found.ascconv_key == "sWipMemBlock.alFree[0]"

    refused, reason = mappings.resolve(cmrr, "MT Flip Angle")
    assert refused is None
    assert "cmrr_mbep2d_bold" in reason


@requires_exar
def test_an_array_target_writes_every_slice_not_only_the_first() -> None:
    """FOV Read and Slice Thickness are replicated across the slice array.

    Writing element zero alone leaves the others at the old value, which loads,
    lists correctly in the console, and is wrong.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P1.exar1"))
    step = {s.name: s for s in archive.steps}["Minn_CMRR_2.3mm_S8_rest_6min"]
    targets = ascconv.expand("sSliceArray.asSlice[*].dReadoutFOV", step.protocol.xprotocol)
    assert len(targets) > 1, "this fixture should have a multi-slice array"

    document, applied, skipped = mappings.patch_document(step.protocol, {"FOV Read": 199.0})
    assert not skipped and len(applied) == 1
    written = {ascconv.read_ascconv(document["Data"], key) for key, _ in targets}
    assert written == {"199.0"}, f"not every slice was written: {sorted(written)}"


@requires_exar
def test_a_derived_target_is_scaled_by_its_basis() -> None:
    """FOV Phase is stored as millimetres, not as the percentage displayed.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P1.exar1"))
    step = {s.name: s for s in archive.steps}["Minn_CMRR_2.3mm_S8_rest_6min"]
    document, applied, skipped = mappings.patch_document(
        step.protocol, {"FOV Read": 200.0, "FOV Phase": 50.0}
    )
    assert not skipped and len(applied) == 2
    assert ascconv.read_ascconv(document["Data"], "sSliceArray.asSlice[0].dReadoutFOV") == "200.0"
    assert ascconv.read_ascconv(document["Data"], "sSliceArray.asSlice[0].dPhaseFOV") == "100.0"


@requires_exar
def test_a_special_card_mapping_writes_ascconv_with_no_preview_side() -> None:
    """Nothing on the Special card appears in ``Preview``.

    The console lists only common parameters, so these mappings have no preview
    entry to keep in sync and must not invent one.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P1.exar1"))
    step = {s.name: s for s in archive.steps}["can_neuromelanin"]
    assert not step.protocol.by_label("MT Flip Angle")

    before = dict(step.protocol.document["Preview"])
    document, applied, skipped = mappings.patch_document(step.protocol, {"MT Flip Angle": 355})
    assert not skipped and len(applied) == 1
    assert ascconv.read_ascconv(document["Data"], "sWipMemBlock.alFree[0]") == "355"
    assert document["Preview"] == before, "an ASCCONV-only mapping touched the preview"


def test_a_float_is_written_the_way_the_console_writes_one() -> None:
    """Doubles carry twelve significant figures, not Python's full repr.

    A freshly computed value otherwise arrives with its binary tail attached --
    ``201.26200000000003`` where the console would write ``201.262``.

    Returns
    -------
    None
    """
    assert ascconv.format_like(201.26200000000003, "207.0") == "201.262"
    assert ascconv.format_like(1.0, "2.0") == "1.0"
    assert ascconv.format_like(2000000.0, "650000") == "2000000"


@requires_exar
def test_the_sequence_build_stamp_is_stable_where_the_guid_beside_it_is_not() -> None:
    """CMRR records which binary wrote a protocol; the GUID in front does not.

    ``sWipMemBlock.tFree`` was first taken for pure per-export churn because
    its leading GUID is regenerated on every save. The rest of it is not churn:
    it names the sequence build, and normalising the field away would discard
    the only thing in the protocol that says which binary produced it.

    Returns
    -------
    None
    """
    archive = read(find_exar("CMRR_optionscan_P1.exar1"))
    stamps, guids = set(), set()
    for step in archive.steps:
        if not step.runs_a_protocol:
            continue
        if not ascconv.sequence_of(step.protocol).startswith("cmrr_"):
            continue
        raw = ascconv.read_ascconv(step.protocol.xprotocol, "sWipMemBlock.tFree")
        guids.add(raw.strip('"').split("||")[0])
        stamps.add(ascconv.sequence_stamp(step.protocol))
    assert len(guids) > 1, "the GUID prefix should differ between saves"
    # One stamp per binary: the BOLD, SE and diffusion sequences were built
    # minutes apart from one commit.
    assert 1 <= len(stamps) <= 3, sorted(stamps)
    assert all(s.startswith("Sequence: R") for s in stamps), sorted(stamps)


@requires_exar
def test_the_build_stamp_survives_an_edit_and_a_round_trip(tmp_path: pathlib.Path) -> None:
    """Patching a protocol must not disturb which build is recorded.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Destination for the patched archive.

    Returns
    -------
    None
    """
    archive = read(find_exar("CMRR_optionscan_P1.exar1"))
    step = next(s for s in archive.steps if ascconv.sequence_of(s.protocol).startswith("cmrr_"))
    before = ascconv.sequence_stamp(step.protocol)
    assert before

    document, applied, skipped = mappings.patch_document(step.protocol, {"MB dual kernel": True})
    assert not skipped and applied
    archive.replace_content(step.protocol.instance, document)
    written = tmp_path / "patched.exar1"
    archive.write(str(written))

    back = {s.name: s for s in read(str(written)).steps}[step.name]
    assert ascconv.sequence_stamp(back.protocol) == before


@requires_exar
@pytest.mark.parametrize(
    "sequence,shape",
    [("cmrr_mbep2d_bold", "Sequence: R"), ("tfl_mgh_epinav_ABCD", ".prot")],
)
def test_what_tfree_holds_depends_on_the_sequence(sequence: str, shape: str) -> None:
    """``tFree`` is sequence-private free text, like the rest of sWipMemBlock.

    CMRR writes a build stamp behind a GUID; the ABCD navigators write a
    protocol file name with no GUID; ``tfl_mgh_multiecho`` writes nothing.
    Reading it as one kind of value across sequences would be wrong the same
    way reading ``alFree[0]`` as one parameter is.

    Parameters
    ----------
    sequence : str
        The sequence to look at.
    shape : str
        Text the stamp must contain for that sequence.

    Returns
    -------
    None
    """
    for name in ("CMRR_optionscan_P1.exar1", "NAV_optionscan_P1.exar1"):
        archive = read(find_exar(name))
        for step in archive.steps:
            if ascconv.sequence_of(step.protocol) == sequence:
                assert shape in ascconv.sequence_stamp(step.protocol)
                return
    pytest.skip(f"no {sequence} scan available")


def test_a_sequence_that_writes_no_stamp_yields_an_empty_string() -> None:
    """An absent ``tFree`` is a legitimate state, not an error.

    Returns
    -------
    None
    """

    class Bare:
        xprotocol = "### ASCCONV BEGIN ###\nalTR[0]\t = \t100\n### ASCCONV END ###\n"

    assert ascconv.sequence_stamp(Bare()) == ""


def test_every_mapping_records_how_it_was_established() -> None:
    """No mapping ships without stating its evidence.

    The table was derived from a corpus, not from documentation, and the
    difference between a controlled edit and mere agreement is what a later
    reader needs in order to know which entries to trust.

    Returns
    -------
    None
    """
    for mapping in mappings.MAPPINGS:
        assert mapping.evidence.strip()
        assert mapping.scale > 0
        assert mapping.label.strip()
        # sWipMemBlock is scratch memory with no global meaning, so anything
        # reaching into it must say which sequences it is true of.
        if "sWipMemBlock" in mapping.ascconv_key:
            assert mapping.is_sequence_specific, f"{mapping.label} must name its sequences"


def test_no_two_mappings_claim_the_same_ascconv_key() -> None:
    """Distinct entries are distinguished by more than their target.

    Two mappings may share a key when their conditions are disjoint -- slice
    thickness writes ``dThickness`` on both 2D and 3D acquisitions, meaning
    different things -- so the identity of an entry is the target together with
    the scope it applies in.

    A preview-only mapping's target is its ``preview_path``: keying it on the
    empty ``ascconv_key`` instead would let one such entry pass and report the
    second as a duplicate of the first, which is the opposite of what this
    check is for.

    Returns
    -------
    None
    """
    identity = [
        (m.ascconv_key or m.preview_path, m.sequences, m.when, m.at_least, m.bit)
        for m in mappings.MAPPINGS
    ]
    assert len(identity) == len(set(identity))


@requires_exar
def test_no_protocol_has_two_mappings_writing_one_key(protocol_archive_path: str) -> None:
    """The safety property the entry-level check only approximates.

    Sharing a key is fine while the conditions are disjoint, and fine for
    checkboxes packed into one word -- fourteen CMRR options live in
    ``alFree[0]`` and touch a bit each. What would race is two mappings in
    scope for one protocol writing the same *whole* assignment.

    A mapping with no ``ascconv_key`` writes nothing -- ``resolve`` refuses it
    -- so it cannot race with anything and is left out. Counting it would pair
    two such mappings on their shared empty key and call it a collision.

    Parameters
    ----------
    protocol_archive_path : str
        One archive from the corpus that carries protocols.

    Returns
    -------
    None
    """
    archive = read(protocol_archive_path)
    for step in archive.steps:
        if not step.runs_a_protocol:
            continue
        protocol = step.protocol
        keys = [
            (m.ascconv_key, m.bit)
            for m in mappings.MAPPINGS
            if m.ascconv_key and mappings.applies_to(m, protocol)
        ]
        assert len(keys) == len(set(keys)), (
            f"{step.name} ({ascconv.sequence_of(protocol)}) has two mappings "
            f"writing one key: {sorted(k for k in keys if keys.count(k) > 1)}"
        )


@requires_exar
def test_slice_thickness_follows_the_acquisition_dimension() -> None:
    """On a 3D acquisition ``dThickness`` is the slab, not the slice.

    Writing the displayed thickness straight into it would put 1.0 where the
    protocol holds 176.0 -- a protocol that loads and is badly wrong.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P1.exar1"))
    steps = {s.name: s for s in archive.steps}
    flat = steps["Minn_CMRR_2.3mm_S8_rest_6min"].protocol
    slab = steps["ABCD_T1w_MPR_vNav"].protocol
    assert ascconv.read_ascconv(flat.xprotocol, "sKSpace.ucDimension") == "2"
    assert ascconv.read_ascconv(slab.xprotocol, "sKSpace.ucDimension") == "4"

    two_d, _ = mappings.resolve(flat, "Slice Thickness")
    three_d, _ = mappings.resolve(slab, "Slice Thickness")
    assert two_d is not None and two_d.basis is None
    assert three_d is not None and three_d.basis == "sKSpace.lImagesPerSlab"

    partitions = float(ascconv.read_ascconv(slab.xprotocol, "sKSpace.lImagesPerSlab"))
    document, applied, skipped = mappings.patch_document(slab, {"Slice Thickness": 1.25})
    assert not skipped and len(applied) == 1
    written = float(ascconv.read_ascconv(document["Data"], "sSliceArray.asSlice[0].dThickness"))
    assert written == 1.25 * partitions


@requires_exar
def test_every_build_gated_mapping_still_applies_across_the_corpus() -> None:
    """The gate must be a no-op on what is already verified.

    A guard that silently stops writing the parameters the option scans
    pinned would be worse than none, so this asserts the corpus still
    resolves every gated mapping. It is the half that keeps the gate honest;
    the next test is the half that proves it fires.

    Returns
    -------
    None
    """
    gated = [m for m in mappings.MAPPINGS if m.builds]
    assert gated, "nothing is build-gated, so this test asserts nothing"
    checked = 0
    for path, _version in EXAR_PROTOCOL_FILES:
        for step in read(path).steps:
            if not step.runs_a_protocol:
                continue
            for mapping in gated:
                if ascconv.sequence_of(step.protocol) not in mapping.sequences:
                    continue
                found, why = mappings.resolve(step.protocol, mapping.label)
                assert found is mapping, f"{step.name}: {mapping.label} refused -- {why}"
                checked += 1
    assert checked > 100, f"only {checked} gated resolutions exercised"


@requires_exar
def test_a_later_sequence_build_refuses_a_bit_mapping() -> None:
    """A renumbered flags word must refuse rather than write the wrong option.

    ``sWipMemBlock`` is sequence-private, so a later release may pack the
    same card differently and nothing in the protocol announces it -- the
    value would simply land in another option. The corpus holds one CMRR
    build for the mapped sequences, so the mismatch is staged by rewriting
    the stamp and nothing else, which is what isolates the gate from every
    other reason a mapping can be out of scope.

    Returns
    -------
    None
    """
    archive = read(find_exar("CMRR_optionscan_P1.exar1"))
    step = next(
        s
        for s in archive.steps
        if s.runs_a_protocol and ascconv.sequence_of(s.protocol) == "cmrr_mbep2d_bold"
    )
    assert mappings.resolve(step.protocol, "Single-band images")[0] is not None

    document = dict(step.protocol.document)
    document["Data"] = step.protocol.xprotocol.replace(
        "R017 nxva60a/main r/91b106c1e", "R018 nxva60a/main r/0000000"
    )
    later = Protocol(instance=step.protocol.instance, document=document)
    assert ascconv.sequence_of(later) == ascconv.sequence_of(step.protocol)

    found, why = mappings.resolve(later, "Single-band images")
    assert found is None
    assert "R018" in why and "R017" in why, why
    # The reason must not blame the sequence, which matches perfectly.
    assert "but this protocol runs" not in why, why
    # Only the packed card is gated; a parameter in its own field is not.
    assert mappings.resolve(later, "TR")[0] is not None


# --------------------------------------------------------------------------
# The option scans: one console option varied per copy
# --------------------------------------------------------------------------

#: Values the console recomputes from whatever actually changed, so a copy
#: that moves one of these has not necessarily changed it.
FOLLOWS = {
    "TA",
    "Rel. SNR",
    "SAR",
    "Scan Time",
    "Total Scan Time",
    "Delay in TR",
    "Voxel size",
    "PAT",
    "Reference lines PE",
    "Slices per Slab",
}

#: Fields the console rewrites on every save, or recomputes.
OPTION_CHURN = re.compile(
    r"tCheckUUID|tFree|lFinalMatrixSize|ScanTimeSec|dRefSNR|"
    r"dOverallImageScaleFactor|sIR\.adFree"
)


def _ascconv(text: str) -> dict[str, str]:
    """Return the ASCCONV block as ``{key: literal}``.

    Parameters
    ----------
    text : str
        XProtocol text.

    Returns
    -------
    dict
        One entry per assignment.
    """
    low, high = ascconv.ascconv_bounds(text)
    pairs = (line.partition("=") for line in text[low:high].splitlines()[1:])
    return {k.strip(): v.strip() for k, sep, v in pairs if sep}


def _printed(scan: dict) -> dict[str, object]:
    """Flatten one parsed scan to ``{label: printed value}``.

    Parameters
    ----------
    scan : dict
        One entry of a parsed protocol's ``scans``.

    Returns
    -------
    dict
        The first printing of each label.
    """
    out: dict[str, object] = {}
    for _title, params in scan.get("sections", {}).items():
        for key, value in params.items():
            out.setdefault(key.strip(), value)
    return out


def _modal(records: list[dict]) -> dict:
    """Return the most common value of every key across ``records``.

    Parameters
    ----------
    records : list of dict
        The copies to summarise.

    Returns
    -------
    dict
        The baseline each copy is compared against.
    """
    keys = set().union(*records)
    return {k: collections.Counter(r.get(k) for r in records).most_common(1)[0][0] for k in keys}


def _option_scan(archive_path: str, pdf_path: str) -> tuple:
    """Pair a scan's printed parameters with its protocol, and find the baseline.

    Copies are paired by name when names are unique on both sides and by
    position otherwise: one export still carries 24 scans sharing a name, and
    resolving that by name silently addresses the wrong scan.

    Parameters
    ----------
    archive_path : str
        The option-scan archive.
    pdf_path : str
        Its PDF export.

    Returns
    -------
    tuple
        ``(pairs, prints, blocks, baseline index)``.
    """
    scans = parse_document(pdf_path).protocol.to_dict()["scans"]
    steps = read(archive_path).steps
    counts = collections.Counter(s["name"] for s in scans)
    if max(counts.values()) == 1 and len({s.name for s in steps}) == len(steps):
        by_name = {s["name"]: s for s in scans}
        pairs = [(by_name[s.name], s) for s in steps if s.name in by_name]
    else:
        pairs = list(zip(scans, steps))
    pairs = [
        (p, s)
        for p, s in pairs
        if s.runs_a_protocol and ascconv.sequence_of(s.protocol) == "cmrr_mbep2d_bold"
    ]
    prints = [_printed(p) for p, _ in pairs]
    blocks = [_ascconv(s.protocol.xprotocol) for _, s in pairs]
    keys = set().union(*blocks)
    modal = _modal(blocks)
    apart = [sum(1 for k in keys if block.get(k) != modal.get(k)) for block in blocks]
    # A replay needs a copy that carries no edit of its own. "Closest to the
    # modal block" is not that: extravals holds five perturbations and no
    # untouched copy, so the nearest one still differs somewhere and every
    # replay off it inherits that difference. Report the absence instead.
    baseline = apart.index(0) if 0 in apart else None
    return pairs, prints, blocks, baseline


@requires_paramcheck
@pytest.mark.parametrize("archive_path,pdf_path", PARAMCHECK_PAIRS, ids=PARAMCHECK_IDS)
def test_each_option_scan_pairs_with_its_own_export(archive_path: str, pdf_path: str) -> None:
    """The PDF beside an archive must be an export *of* it.

    Names agreeing is not enough. An earlier round of these files had the
    archives shifted one place against the PDFs while every name still
    matched its own file, and deriving a mapping through that would attach a
    real label to the wrong field -- well-formed, plausible and wrong. Every
    scan's printed values are therefore checked against the archive's own
    ``Preview``, which is the console listing the same protocol.

    Parameters
    ----------
    archive_path : str
        The option-scan archive.
    pdf_path : str
        Its PDF export.

    Returns
    -------
    None
    """
    pairs, _prints, _blocks, _baseline = _option_scan(archive_path, pdf_path)
    assert pairs, "no copies paired at all"
    checked = 0
    for scan, step in pairs:
        printed_values = _printed(scan)
        for entry in step.protocol.preview.values():
            label = entry.label.strip()
            if label not in printed_values or entry.value is None:
                continue
            shown = build.printed_value(printed_values[label])
            try:
                same = abs(float(shown) - float(entry.value)) < 1e-3
            except (TypeError, ValueError):
                continue
            checked += 1
            assert same, f"{step.name}: {label} prints {shown!r}, preview holds {entry.value!r}"
    assert checked > 50, f"only {checked} values compared; the pairing is barely checked"


@requires_paramcheck
def test_every_derived_option_replays_into_the_console_result() -> None:
    """Applying a printed change must reproduce the copy the console wrote.

    This is what the derived mappings rest on. Each option scan holds one
    baseline and a copy per option, so applying the copy's printed value to
    the baseline should produce that copy's protocol -- every field, not just
    the one aimed at. A mapping with the wrong scale, the wrong spelling or a
    missing second location fails here.

    Returns
    -------
    None
    """
    labels = {m.label for m in mappings.MAPPINGS}
    replayed, refused, differing = 0, [], []
    unclaimed: set[str] = set()
    contributing = 0
    for archive_path, pdf_path in PARAMCHECK_PAIRS:
        pairs, prints, blocks, baseline = _option_scan(archive_path, pdf_path)
        if baseline is None:
            continue
        contributing += 1
        base = pairs[baseline][1].protocol
        printed_base, ascconv_base = _modal(prints), _modal(blocks)
        for index, (printed_now, block) in enumerate(zip(prints, blocks)):
            if index == baseline:
                continue
            moved = {
                k
                for k in set(printed_now) | set(printed_base)
                if printed_now.get(k) != printed_base.get(k) and k not in FOLLOWS
            }
            if len(moved) != 1:
                continue
            label = next(iter(moved))
            if label not in labels:
                continue
            value = build.printed_value(printed_now.get(label))
            document, applied, skipped = mappings.patch_document(base, {label: value})
            if skipped:
                refused.append((label, skipped[0].reason))
                continue
            assert applied
            got = _ascconv(document["Data"])
            diff = {
                k
                for k in set(got) | set(block)
                if got.get(k) != block.get(k) and not OPTION_CHURN.search(k)
            }
            replayed += 1
            # A mapping answers for the fields it writes. One copy varies a
            # second option beyond the one it prints -- executionopts E05
            # moves sAngio.ucUseTimingDelay as well as the workflow flag --
            # so a residual difference is only a failure when it lands on a
            # field some mapping claims.
            claimed = {
                key
                for m in mappings.MAPPINGS
                for key, _index in ascconv.expand(m.ascconv_key, base.xprotocol)
            }
            blamed = diff & claimed
            if blamed:
                differing.append((label, sorted(blamed)[:3]))
            unclaimed.update(diff - claimed)
    assert replayed > 25, f"only {replayed} options replayed; this proves little"
    assert contributing >= 6, f"only {contributing} option scans had a usable baseline"
    assert not differing, f"replay wrote the wrong value into a mapped field: {differing}"
    # Whatever is left must be named, not merely counted, or the replay passes
    # by declaring its failures out of scope. Both are the console moving a
    # second field for a copy that prints one change: executionopts E05 sets a
    # timing-delay flag beside the workflow one, and a geometry copy sets
    # Laterality beside the rotation it prints.
    #
    # The Hamming width is the same case as the two sRawFilter fields below,
    # and run 2 settled it the same way: the console writes lWidthPercent
    # beside ucOn, and a probe writing the width beneath that switch printed
    # exactly what the switch alone prints and nothing more.
    #
    # The two sRawFilter fields are a third case and a better-understood one:
    # switching the raw filter on, the console writes ucMode and lSlope_256
    # beside ucOn, so a replay of its edit moves all three while the mapping
    # claims one. That partial write is safe rather than merely tolerated --
    # probe run 1 created ucOn alone, with no ucMode and no slope at all, and
    # the scanner loaded it and printed "Raw Filter On". The same run wrote
    # each of the other two beside an absent ucOn and neither changed
    # anything printed, so they are the filter's shape and ucOn is its switch.
    expected_extra = {
        "sAngio.ucUseTimingDelay",
        "sAAInitialOffset.Laterality",
        "sRawFilter.ucMode",
        "sRawFilter.lSlope_256",
        "sHammingFilter.lWidthPercent",
    }
    assert unclaimed <= expected_extra, (
        "replay left fields no mapping claims and none expected: "
        f"{sorted(unclaimed - expected_extra)}"
    )
    # One refusal is expected and correct: AutoAlign printed as "---" moves
    # ucAARegionMode as well as ucAARefMode, and writing half of a coupled
    # pair is worse than declining.
    # Refusals are allowed only where declining is the designed answer.
    # AutoAlign stores 1 for both "---" and "Head", so that code is not a
    # function of this field alone and is left out of the choices on purpose;
    # writing it would need ucAARegionMode as well.
    unexpected = [one for one in refused if one[0] != "AutoAlign"]
    assert not unexpected, f"replay refused something it should have written: {unexpected}"


@requires_exar
def test_an_archive_and_the_pdf_beside_it_name_the_same_protocol() -> None:
    """A program's own label must match the protocol the PDF prints.

    The scanner's tree is Region / Exam / Program, and the Program *is* the
    protocol -- so an archive states its own name and the PDF prints it in
    every scan's path. Comparing the two is one string against one string and
    catches a class of error that agreeing scan names does not: the corpus
    holds an archive whose program is named ``CHR-MDD`` shipped under a
    ``31P CSI`` file name, sharing two scan names with the PDF beside it.
    That pair is pinned here rather than quietly tolerated, because anything
    treating those files as versions of one protocol compares unrelated data.

    Returns
    -------
    None
    """
    # This was one for a while: a CHR-MDD export shipped under a 31P file
    # name. It has been replaced, so nothing should mismatch now -- kept as a
    # set so a future one is named rather than blanket tolerated.
    known_bad: set[str] = set()
    checked, mismatched = 0, set()
    for path, _version in EXAR_PROTOCOL_FILES:
        pdf = os.path.splitext(path)[0] + ".pdf"
        if not os.path.exists(pdf):
            continue
        named = {p.name for p in read(path).programs}
        printed = {
            scan["path"].rsplit("\\", 2)[-2]
            for scan in parse_document(pdf).protocol.to_dict()["scans"]
            if scan.get("path")
        }
        checked += 1
        if not named & printed:
            mismatched.add(os.path.basename(path))
    assert checked > 10, f"only {checked} pairs compared; this proves little"
    assert (
        mismatched == known_bad
    ), f"archive/PDF pairs naming different protocols changed: {sorted(mismatched)}"


@requires_paramcheck
def test_every_enum_choice_agrees_with_the_corpus() -> None:
    """A choice must match what the printout shows beside its stored code.

    The option scans are console-authored, so a printed label sitting beside a
    stored number is that sequence's own encoding. Checking every choice
    against every scan that prints it turns a table derived from a handful of
    toggles into one the whole corpus agrees with, and it fails on the case
    that matters: a code repurposed between builds, or a choice transcribed
    against the wrong number.

    Archives we wrote are excluded. A ``*_loadtest`` file came back from a
    scanner, but the parameter sets in it are ones this tool invented, and the
    console's display of a coupled value there reads *our* combination rather
    than reporting its encoding -- ``ABCD navigator`` shows ``Off`` against a
    stored 2 in two such scans, because the navigator was switched off by a
    different field.

    An absent assignment has two legitimate readings and no others. A sparse
    array leaves out an element holding zero, so absence is zero; and where
    the sequence supplies a default for an element nobody set, absence is the
    choice ``Mapping.absent_choice`` names -- ``Protocol filename`` shows
    ``Generic`` that way, which is stored as ``1`` whenever it is stored.

    A mapping with no ``ascconv_key`` is outside this sweep entirely, not an
    absent assignment: it reads its code from ``Preview`` because no single
    assignment holds the label, so asking the ASCCONV block for one finds
    nothing on every scan and reports the whole mapping as disagreeing.
    ``test_the_composite_signal_mode_agrees_with_every_printout_that_names_it``
    is the same check on the side those mappings do carry.

    Returns
    -------
    None
    """
    enums = [m for m in mappings.MAPPINGS if m.choices and m.bit is None and m.ascconv_key]
    checked, wrong = 0, []
    for path, _version in EXAR_PROTOCOL_FILES + [(a, "XA60") for a, _p in PARAMCHECK_PAIRS]:
        pdf = os.path.splitext(path)[0] + ".pdf"
        if not os.path.exists(pdf) or "loadtest" in os.path.basename(path):
            continue
        scans = collections.defaultdict(list)
        for scan in parse_document(pdf).protocol.to_dict()["scans"]:
            scans[scan["name"]].append(scan)
        for step in read(path).steps:
            held = scans.get(step.name)
            if not step.runs_a_protocol or not held or len(held) != 1:
                continue
            if step.name in UNTRUSTWORTHY_SCANS:
                continue
            shown_by_label = _printed(held[0])
            for mapping in enums:
                if not mappings.applies_to(mapping, step.protocol):
                    continue
                shown = shown_by_label.get(mapping.label)
                if shown is None:
                    continue
                wanted = dict(mapping.choices).get(str(build.printed_value(shown)))
                if wanted is None:
                    continue
                targets = ascconv.expand(mapping.ascconv_key, step.protocol.xprotocol)
                stored = (
                    ascconv.read_ascconv(step.protocol.xprotocol, targets[0][0])
                    if targets
                    else None
                )
                checked += 1
                if stored is None:
                    # A sparse array omits an element holding zero, so an
                    # absent assignment reads as zero -- and, where the
                    # sequence supplies a default instead, as the choice
                    # `absent_choice` names. Both are legitimate; anything
                    # else is a table that disagrees with the console.
                    if wanted != 0 and not mappings.displays_when_absent(mapping, float(wanted)):
                        wrong.append(f"{step.name}: {mapping.label}={shown!r} stored nothing")
                    continue
                if int(str(stored), 0) != wanted:
                    wrong.append(f"{step.name}: {mapping.label}={shown!r} stored {stored}")
    assert checked > 500, f"only {checked} choices compared; this proves little"
    assert not wrong, f"choices disagree with the corpus: {wrong[:5]}"


@requires_paramcheck
def test_the_slice_array_is_a_function_of_its_group_parameters() -> None:
    """Every slice position follows from six group quantities.

    The geometry cards look like a twelve-field cascade because one console
    option moves six to twelve ``sSliceArray.asSlice[]`` fields at once. None
    of them is independent: the array is an arithmetic progression along the
    slice normal, centred on the isocentre, with a step of
    ``thickness * (1 + distance factor)``.

    Asserted across the whole corpus rather than one scan, because a single
    protocol cannot tell the two factors apart -- at a distance factor of
    zero, ``step`` and ``thickness`` are the same number, and the rule looked
    established for some time on exactly that evidence. ``extravals`` varies
    them separately, which is what makes the product the claim rather than
    either factor alone.

    Returns
    -------
    None
    """
    axes = ("dSag", "dCor", "dTra")
    checked, factors = 0, set()
    centres: list[list[float]] = []
    for archive_path, _pdf in PARAMCHECK_PAIRS:
        for step in read(archive_path).steps:
            if not step.runs_a_protocol:
                continue
            text = step.protocol.xprotocol

            def value(key: str, fallback: float | None = None) -> float | None:
                found = ascconv.read_ascconv(text, key)
                return float(found) if found is not None else fallback

            count = value("sSliceArray.lSize")
            thickness = value("sSliceArray.asSlice[0].dThickness")
            if not count or count < 3 or not thickness:
                continue
            count = int(count)
            spread = value("sGroupArray.asGroup[0].dDistFact", 0.0)
            if value("sGroupArray.asGroup[1].nSize") is not None:
                continue  # several slice groups: the corpus never varies one
            positions = [
                [value(f"sSliceArray.asSlice[{n}].sPosition.{a}", 0.0) for a in axes]
                for n in range(count)
            ]
            normal = [value(f"sSliceArray.asSlice[0].sNormal.{a}", 0.0) for a in axes]
            centre = [sum(p[k] for p in positions) / count for k in range(3)]
            expected_step = thickness * (1.0 + spread)
            factors.add(round(spread, 3))
            for n, position in enumerate(positions):
                offset = (n - (count - 1) / 2) * expected_step
                predicted = [centre[k] + normal[k] * offset for k in range(3)]
                apart = math.dist(predicted, position)
                assert apart < 5e-3, (
                    f"{os.path.basename(archive_path)}/{step.name} slice {n}: "
                    f"predicted {predicted} but stored {position}"
                )
            checked += 1
            if os.path.basename(archive_path).startswith("extravals") and (
                ascconv.sequence_of(step.protocol) == "cmrr_mbep2d_bold"
            ):
                # Only the repeated copies. The localizer beside them sits
                # off isocentre and belongs to no perturbation series.
                centres.append(centre)
    assert checked > 40, f"only {checked} scans exercised the formula"
    assert factors >= {0.0, 0.2, 0.5}, f"distance factor barely varied: {sorted(factors)}"
    # Those five copies vary only the count and the spacing, so the group
    # centre must not move: the array re-centres rather than growing from
    # slice zero, which is what makes the six inputs sufficient on their own.
    # Stated over that one set rather than the corpus, because the centre is
    # itself a free parameter -- geomopts/G04 translates the group on purpose.
    assert len(centres) > 10, f"extravals gave only {len(centres)} slice groups"
    assert all(
        math.dist(one, centres[0]) < 5e-3 for one in centres
    ), f"the group centre moved when only count and spacing changed: {centres}"


#: Printed orientations this formula covers: transversal-primary, with
#: optional sagittal and coronal tilts, plus the three cardinal planes. A
#: coronal- or sagittal-primary double oblique needs its own form, and the
#: corpus holds exactly one, on a scan excluded for other reasons.
_CARDINAL = {
    "Transversal": (0.0, 0.0, 1.0),
    "Sagittal": (1.0, 0.0, 0.0),
    "Coronal": (0.0, 1.0, 0.0),
}


def _normal_from_printed(
    orientation: str, swap: bool = False
) -> tuple[float, float, float] | None:
    """Predict the slice normal from the orientation a printout names.

    Parameters
    ----------
    orientation : str
        The printed orientation, for example ``T > S15.0 > C10.0``.
    swap : bool, optional
        Compose the two tilts in the other order. Only a test of whether a
        given scan *could* tell the orders apart uses this; the established
        form is the default.

    Returns
    -------
    tuple of float or None
        The unit normal as ``(dSag, dCor, dTra)``, or ``None`` when the
        orientation is not transversal-primary and so outside this form.
    """
    text = orientation.strip()
    if text in _CARDINAL:
        return _CARDINAL[text]
    if not text.startswith("T"):
        return None
    angles = dict(re.findall(r"([SC])(-?\d+\.?\d*)", text))
    sag = math.radians(float(angles.get("S", 0.0)))
    cor = math.radians(float(angles.get("C", 0.0)))
    if swap:
        return (
            -math.sin(sag),
            -math.sin(cor) * math.cos(sag),
            math.cos(sag) * math.cos(cor),
        )
    return (
        -math.sin(sag) * math.cos(cor),
        -math.sin(cor),
        math.cos(sag) * math.cos(cor),
    )


@requires_exar
def test_the_slice_normal_follows_from_the_printed_orientation() -> None:
    """The sixth formula input is derivable rather than stored-only.

    ``Orientation`` prints a primary plane and up to two tilts, and the
    stored normal is exactly ``(-sin S cos C, -sin C, cos S cos C)``. The
    composition order is the part a single tilt cannot show, since one angle
    at a time fits either order -- it rests on ``extravals`` X08, the corpus's
    one double oblique, with 445 scans agreeing overall.

    ``SPECIAL_ACC`` is excluded: its protocol is the wrong sequence, and it is
    the only scan whose printed orientation disagrees with its stored normal,
    which is a symptom of that rather than of this formula.

    Single-voxel spectroscopy is excluded too, on the same grounds as the
    printed ``Position``: what such a scan prints is its *volume of interest*,
    a different object from the slice group. Of the 21 in the corpus, 10 print
    ``Coronal`` against a stored transversal normal and the other 11 print
    ``Transversal``, which matches only because ``(0, 0, 1)`` is what an
    unused slice normal already holds. Not one of them is evidence for this
    formula, and keeping the agreeing half while dropping the rest would be
    counting a coincidence as a confirmation.

    The tolerance follows the *printed* precision rather than being a fixed
    number. Angles are printed to a tenth of a degree, so a scan whose true
    tilt is off that grid predicts a normal up to ``radians(0.05)`` per angle
    away from the stored one -- 8.7e-4, which a flat 2e-4 bound treated as a
    failure. `tgse_asl` at ``T > C7.0 > S0.8`` sits 5.9e-4 out for exactly
    that reason and is the only one of 421 comparisons above 2e-4; every
    other agrees to 1.4e-6 or better.

    Widening cannot hide a wrong composition order, which is what the bound
    is protecting. On `extravals` X08, ``T > S15.0 > C10.0``, the two orders
    differ by 7.1e-3, four times the allowance at two tilts. What the slack
    does cost is `tgse_asl` itself as evidence: with tilts of 7 and 0.8
    degrees its two orders differ by 1.0e-4, *below* the allowance, so that
    scan could never have settled the order either way. X08 remains the only
    scan that can, which is what the note in CLAUDE.md already says.

    Returns
    -------
    None
    """
    axes = ("dSag", "dCor", "dTra")
    pairs = [(a, "") for a, _p in PARAMCHECK_PAIRS] + list(EXAR_PROTOCOL_FILES)
    agreed, obliques, discriminating = 0, 0, 0
    for path, _rest in pairs:
        pdf = os.path.splitext(path)[0] + ".pdf"
        if not os.path.exists(pdf):
            continue
        # Drop names that are not unique before joining. `Keto MRS` prints
        # five scans called `fastestmap`, and a {name: printed} dict keeps
        # only the last, and then pairs every stored copy with it -- which is
        # how a printed `Coronal` came to be compared against a different
        # scan's transversal normal. Repeating a name is ordinary: an option
        # scan runs thirty copies of one sequence and `Keto MRS` prints
        # `fastestmap` five times, so the copies are paired in running order,
        # which both sides preserve.
        archive = read(path)
        shown_all = parse_document(pdf).protocol.to_dict()["scans"]
        for step, scan in build.pair_scans(archive.steps, shown_all):
            if step.name == "SPECIAL_ACC":
                continue
            header = scan["header"]
            if header.get("voi_mm") and not header.get("voxel_size_mm"):
                continue
            shown = _printed(scan)
            text = step.protocol.xprotocol
            if ascconv.read_ascconv(text, "sSliceArray.asSlice[0].sNormal.dTra") is None:
                continue
            wanted = _normal_from_printed(str(shown.get("Orientation", "")))
            if wanted is None:
                continue
            stored = [
                float(ascconv.read_ascconv(text, f"sSliceArray.asSlice[0].sNormal.{a}") or 0.0)
                for a in axes
            ]
            # Half a printed step per tilt, plus room for the stored value's
            # own rounding on a cardinal orientation.
            tilts = str(shown.get("Orientation", "")).count(">")
            allowed = 2e-5 + math.radians(0.05) * tilts
            assert math.dist(stored, wanted) < allowed, (
                f"{os.path.basename(path)}/{step.name}: printed "
                f"{shown.get('Orientation')!r} predicts {wanted} but stored {stored}"
            )
            agreed += 1
            if tilts > 1:
                obliques += 1
                other = _normal_from_printed(str(shown.get("Orientation", "")), swap=True)
                if other is not None and math.dist(wanted, other) > allowed:
                    discriminating += 1
    assert agreed > 250, f"only {agreed} scans compared"
    assert obliques, "no double-oblique scan, so the composition order is unexercised"
    # A double oblique only settles the order if its tilts are large enough
    # for the two orders to differ by more than the printed precision allows.
    # tgse_asl's are not, so its presence must not be read as evidence.
    assert discriminating, (
        "every double oblique has tilts too small to separate the two "
        "composition orders, so the order is unexercised"
    )


#: Individual writes to tolerate when an archive is driven from its own
#: printout, as ``archive -> {"scan: label"}``. An empty set means every write
#: in that archive is excused; anything else names them one by one, so a
#: *different* write in the same archive still fails rather than hiding behind
#: a file-level exemption.
#:
#: Every entry is the printout and the storage legitimately disagreeing, not a
#: mapping being wrong. Two mechanisms account for all of them: the console
#: quantises a value to something the hardware can realise and prints the
#: rounded result -- ``FOV Phase`` as a ratio of the read FOV, ``Distance
#: Factor`` in thirty-seconds -- and a spectroscopy scan prints a different
#: quantity under ``FOV Phase`` altogether.
SELF_DRIVE_EXCEPTIONS: dict[str, set[str]] = {
    # Returned from a scanner: an off-grid value is stored faithfully and
    # displayed snapped, so MT Flip Angle 371 prints as 370 and driving the
    # archive from that printout writes the snapped number back.
    "Potpourri_P1_loadtest.exar1": set(),
    "Potpourri_P2_loadtest.exar1": set(),
    "CMRR_optionscan_P1_loadtest.exar1": set(),
    "NAV_optionscan_P1_loadtest.exar1": set(),
    # A spectroscopy scan prints 400 under "FOV Phase" where the stored ratio
    # is 100% of a 400 mm read FOV -- the label carries a different quantity
    # there, which is the same trap as the printed Position.
    "31P CSI 20230503 NOE.exar1": set(),
    # BEAT prints a distance factor of -22 % against a stored -0.21875, seven
    # thirty-seconds: the console quantises it and prints the rounded result,
    # the same mechanism FOV Phase shows. It is also the corpus's only
    # negative distance factor, so its slices overlap.
    "CORPUS_CONSISTENT.exar1": {"BEAT: Distance Factor"},
}

#: Labels that name a *volume of interest* on a chemical-shift imaging scan
#: rather than a slice geometry, so the printed number is not the quantity
#: the mapping stores and driving the scan from its own printout writes.
#: Already recorded for `31P CSI`'s ``FOV Phase``; the scanner returns show
#: it across nine CSI and EPSI kernels and on ``Slice Thickness`` too.
VOI_LABELS = frozenset({"FOV Phase", "Slice Thickness"})

#: The kernels that print those labels as VoI dimensions. Named rather than
#: matched on a substring: ``EPSI`` and ``csi`` share no spelling, and a rule
#: written to cover both by pattern would quietly excuse anything.
VOI_KERNELS = frozenset(
    {
        "ZPL_RG_EPSI_SE_v1b",
        "ZPL_RG_EPSI_FID_v1h",
        "ZPL_RG_EPSI_FID_v2e",
        "csi_fid",
        "csi_se",
        "csi_slaser",
        "csi_st",
        "eja_csi_fid",
        "eja_csi_laser",
        "eja_csi_mslaser",
        "eja_csi_press",
        "eja_csi_slaser",
    }
)


def _is_voi_dimension(step: object, label: str) -> bool:
    """Whether this write is a CSI scan's VoI printed under a slice label.

    Parameters
    ----------
    step : Step or None
        The step the write landed on, or ``None`` if it cannot be resolved.
    label : str
        The printed label written.

    Returns
    -------
    bool
        True when the label names a volume of interest rather than a slice.
    """
    if step is None or label not in VOI_LABELS:
        return False
    try:
        kernel = ins.sequence_file(step.protocol).rsplit("\\", 1)[-1]
    except Exception:
        return False
    return kernel in VOI_KERNELS


def _self_drive_pairs() -> list[tuple[str, str]]:
    """Every archive/PDF pair the self-drive invariant applies to.

    A pair is in when the archive carries protocols, its printout sits beside
    it, and it is not one of the wholly excluded names -- an empty entry in
    ``SELF_DRIVE_EXCEPTIONS`` means the pair legitimately disagrees about
    everything and nothing can be asserted of it.

    Computed at import so the sweep can be one test case per pair rather than
    one test over every pair: xdist distributes whole tests, so a loop here
    pins the whole corpus to a single worker.

    Returns
    -------
    list of tuple of str
        ``(archive path, printout path)``, in corpus order.
    """
    pairs = []
    for path, _version in EXAR_PROTOCOL_FILES:
        pdf = os.path.splitext(path)[0] + ".pdf"
        allowed = SELF_DRIVE_EXCEPTIONS.get(os.path.basename(path))
        if os.path.exists(pdf) and not (allowed is not None and not allowed):
            pairs.append((path, pdf))
    return pairs


SELF_DRIVE_PAIRS = _self_drive_pairs()
SELF_DRIVE_IDS = [os.path.basename(one) for one, _pdf in SELF_DRIVE_PAIRS]


@requires_exar
def test_the_self_drive_sweep_still_covers_the_corpus() -> None:
    """The non-vacuity half of the sweep, which parametrizing moved out here.

    The sweep used to count the pairs it drove and assert it had driven at
    least ten, which is what stopped it passing on a corpus that had quietly
    stopped being discoverable. One test case per pair cannot make that claim
    -- an empty parameter set is reported as a skip, and zero cases passing
    reads exactly like every case passing -- so the count is asserted here
    instead, against the same list the cases are generated from.

    Returns
    -------
    None
    """
    assert (
        len(SELF_DRIVE_PAIRS) >= 10
    ), f"only {len(SELF_DRIVE_PAIRS)} self-drivable pairs discovered; this proves little"


@requires_exar
@pytest.mark.parametrize(("archive_file", "pdf_file"), SELF_DRIVE_PAIRS, ids=SELF_DRIVE_IDS)
def test_driving_a_console_archive_from_its_own_pdf_writes_nothing(
    archive_file: str, pdf_file: str
) -> None:
    """A self-drive must be a no-op on every console-authored pair.

    The single-archive version of this check has been here for a while and it
    is the strongest one available offline: it exercises units, scales, the
    derived basis, sparse arrays and change detection at once, and a mapping
    that writes when asked to reproduce what is already there is wrong about
    something. Sweeping every pair is what found `Table Position` writing a
    sign flip on the nineteen scans holding -32: a printed coordinate is a
    magnitude beside a direction letter, and the mapping was reading only the
    number. It now reads the letter through `Mapping.sign_from`.

    "Console-authored" is a claim about the *printout*, not the protocol.
    `driver_loadtest` is an archive this package built, and its PDF is still
    the console's own export of what the scanner stored -- so the invariant
    holds there too, and it is the one pair that exercises it on a protocol
    we wrote rather than one we only read.

    One case per pair, because this is the slowest test in the suite and
    xdist distributes whole tests: as one loop it held a single worker for
    ~400 s while the others idled, and no ``-n`` could help. Pairing is
    asserted rather than skipped past -- the loop this replaces moved on
    silently when a printout stopped matching its archive, which is the one
    way a pair could leave the sweep without saying so.

    Parameters
    ----------
    archive_file : str
        One archive holding protocols, with a printout beside it.
    pdf_file : str
        That archive's own printed export.

    Returns
    -------
    None
    """
    name = os.path.basename(archive_file)
    allowed = SELF_DRIVE_EXCEPTIONS.get(name) or set()
    archive = read(archive_file)
    report = build.apply_protocol(archive, parse_document(pdf_file).protocol.to_dict())
    assert report.matched, f"{name} no longer pairs with its own printout"
    steps = {one.name: one for one in archive.steps}
    written = [
        one
        for one in report.applied
        if build._moved(one)
        and f"{one.step}: {one.label}" not in allowed
        and not _is_voi_dimension(steps.get(one.step), one.label)
    ]
    assert not written, (
        f"driving {name} from its own PDF wrote values: "
        f"{[f'{o.step}: {o.label}' for o in written[:3]]}"
    )


def _self_drive_exception_pairs() -> list[tuple[str, str]]:
    """The named self-drive exceptions that are actually present.

    Returns
    -------
    list of tuple of str
        ``(archive path, printout path)`` for each exception with a printout.
    """
    pairs = []
    for path, _version in EXAR_PROTOCOL_FILES:
        pdf = os.path.splitext(path)[0] + ".pdf"
        if os.path.basename(path) in SELF_DRIVE_EXCEPTIONS and os.path.exists(pdf):
            pairs.append((path, pdf))
    return pairs


EXCEPTION_PAIRS = _self_drive_exception_pairs()
EXCEPTION_IDS = [os.path.basename(one) for one, _pdf in EXCEPTION_PAIRS]


@requires_exar
def test_the_named_exceptions_are_present_to_be_checked() -> None:
    """The non-vacuity half of the check below, for the reason given there.

    Returns
    -------
    None
    """
    assert (
        len(EXCEPTION_PAIRS) >= 4
    ), f"only {len(EXCEPTION_PAIRS)} of the named exceptions are present"


@requires_exar
@pytest.mark.parametrize(("archive_file", "pdf_file"), EXCEPTION_PAIRS, ids=EXCEPTION_IDS)
def test_a_self_drive_exception_is_still_an_exception(archive_file: str, pdf_file: str) -> None:
    """Each named exception must still write something.

    An exception that has stopped being one is a mapping that improved, and
    leaving it listed would hide the next real offender behind it.

    Parameters
    ----------
    archive_file : str
        One archive named in ``SELF_DRIVE_EXCEPTIONS``.
    pdf_file : str
        That archive's own printed export.

    Returns
    -------
    None
    """
    parsed = parse_document(pdf_file).protocol.to_dict()
    # Driven per program: a printout covers one protocol, and an archive
    # holding the same one twice would otherwise double every scan name
    # and be refused wholesale by the repeated-name guard.
    moved = 0
    for index, _program in enumerate(read(archive_file).programs):
        archive = read(archive_file)
        report = build.apply_protocol(archive, parsed, archive.programs[index])
        moved += len([one for one in report.applied if build._moved(one)])
    assert moved, (
        f"{os.path.basename(archive_file)} no longer writes anything; "
        "drop it from SELF_DRIVE_EXCEPTIONS"
    )


@requires_exar
def test_a_printed_direction_letter_decides_the_sign() -> None:
    """A coordinate prints as a magnitude and a letter, never as a signed number.

    Siemens shows ``F32`` for a protocol holding ``-32``, and on a two-column
    card the letter lands in a field of its own. Reading the number alone is
    reading a magnitude, which is what once wrote a sign flip onto every scan
    whose table position is negative.

    Returns
    -------
    None
    """
    mapping = next(one for one in mappings.MAPPINGS if one.label == "Table Position")
    assert mapping.sign_from, "Table Position no longer reads its direction letter"

    agree, letters = 0, collections.Counter()
    for path, _version in EXAR_PROTOCOL_FILES:
        pdf = os.path.splitext(path)[0] + ".pdf"
        if not os.path.exists(pdf):
            continue
        archive = read(path)
        scans = {
            build.match_name(scan["name"]): scan
            for scan in parse_document(pdf).protocol.to_dict()["scans"]
        }
        for program in archive.programs:
            for step in program.steps:
                if not step.runs_a_protocol:
                    continue
                scan = scans.get(build.match_name(step.name))
                stored = ascconv.read_ascconv(step.protocol.xprotocol, mapping.ascconv_key)
                if scan is None or stored is None:
                    continue
                printed = _printed(scan)
                if mapping.label not in printed:
                    continue
                wanted = build.apply_direction(
                    build.printed_value(printed[mapping.label]),
                    printed.get(mapping.sign_from),
                    mapping,
                )
                if wanted is None:
                    continue
                letters[printed.get(mapping.sign_from)] += 1
                assert abs(wanted - float(stored)) < 0.5, (
                    f"{step.name}: printed {printed[mapping.label]!r} "
                    f"{printed.get(mapping.sign_from)!r} against stored {stored}"
                )
                agree += 1
    assert agree > 250, f"only {agree} coordinates compared"
    # Not vacuous: the negative half of the axis has to actually appear, or
    # every letter could be read as positive and this would still pass.
    assert letters["F"] > 10, f"no negative direction exercised: {dict(letters)}"


def test_a_direction_letter_that_is_neither_is_refused() -> None:
    """An unknown letter must not be read as positive by default.

    Returns
    -------
    None
    """
    mapping = next(one for one in mappings.MAPPINGS if one.label == "Table Position")
    assert build.apply_direction(32, "F", mapping) == -32.0
    assert build.apply_direction(32, "H", mapping) == 32.0
    for unusable in (None, "", "X", "posterior"):
        assert build.apply_direction(32, unusable, mapping) is None, unusable


@requires_exar
def test_a_label_mapped_for_another_sequence_is_named_not_buried() -> None:
    """A refusal with a reason must not read as a parameter nothing knows.

    ``inherited`` counts everything the driver could not write, which puts a
    label one derivation away from working beside forty that nothing has ever
    looked at. `Averaging` is the case: it is mapped for ``tfl_mgh_multiecho``
    and printed by ``tfl_mgh_epinav_ABCD``, whose protocol the driver
    therefore leaves alone -- correctly, because a ``sWipMemBlock`` index
    means whatever its own sequence says it means. The manifest's job is to
    say where the next mapping is worth deriving, and that is exactly what
    this entry says.

    Returns
    -------
    None
    """
    template = find_exar("Potpourri_P1.exar1")
    pdf = os.path.join(os.path.dirname(template), "Potpourri_P1_changed.pdf")
    if not os.path.exists(pdf):
        pytest.skip("Potpourri_P1_changed.pdf is not beside the template")
    archive = read(template)
    report = build.apply_protocol(archive, parse_document(pdf).protocol.to_dict(include_flat=True))

    assert report.out_of_scope, "no label was reported as mapped elsewhere"
    assert set(report.out_of_scope) <= set(report.inherited), (
        "a label counted as out of scope must also be counted as inherited, "
        "or the coverage arithmetic stops adding up"
    )
    for label in report.out_of_scope:
        assert report.reasons.get(label), f"{label} was flagged with no reason"
    rendered = report.report(limit=40)
    assert "already mapped for another sequence or build" in rendered
    for label in report.out_of_scope:
        assert label in rendered


@requires_exar
def test_covered_elsewhere_asks_the_table_and_not_the_prose() -> None:
    """The classification must follow the mappings, not a reason string.

    Returns
    -------
    None
    """
    archive = read(find_exar("Potpourri_P1.exar1"))
    steps = {step.name: step for step in archive.steps}
    navigator = steps["T1_MEMPRAGE_1.0mm_p4_vNav"].protocol

    # Mapped, but derived from a different sequence in the same family.
    assert build.covered_elsewhere(navigator, "Averaging")
    assert mappings.resolve(navigator, "Averaging")[0] is None
    # Mapped and in scope here, so not "elsewhere".
    assert not build.covered_elsewhere(navigator, "TR")
    assert mappings.resolve(navigator, "TR")[0] is not None
    # Printed by the protocol and mapped by nothing at all.
    assert not build.covered_elsewhere(navigator, "Inline Movie")
    # Case and surrounding space must not decide it.
    assert build.covered_elsewhere(navigator, "  averaging ")


def test_a_mapping_may_carry_a_preview_path_and_no_ascconv_key() -> None:
    """Some parameters are not held by one assignment, and can still be read.

    `1st Signal/Mode` prints ``<signal>/<mode>`` and the protocol composes it
    from ``sPhysioImaging.lSignal1`` and ``lMethod1``, so no single ASCCONV key
    carries it -- which is why this file recorded it as unmappable. That is
    true of the ASCCONV side only: ``Preview`` keeps the whole composite as one
    code, so the label decodes from there.

    Returns
    -------
    None
    """
    preview_only = mappings.Mapping(
        label="X", evidence="stub", preview_path="sub.0.msr.x", choices=(("A", 1),)
    )

    assert preview_only.ascconv_key == "", "an empty key is what marks it preview-only"


@requires_exar
def test_a_preview_only_mapping_decodes_but_is_never_written(
    protocol_archive_path: str,
) -> None:
    """It must read, and the writer must decline it with a reason.

    Patching the preview alone lists a number the scan will not use -- this
    format keeps a value in two places -- so a mapping with no ASCCONV key is
    refused by ``resolve`` rather than left to fail inside ``encode``, where a
    caller would get a traceback instead of a manifest line.

    Returns
    -------
    None
    """
    mapping = next(m for m in mappings.MAPPINGS if m.label == "1st Signal/Mode")
    assert not mapping.ascconv_key and mapping.preview_path

    for step in read(protocol_archive_path).steps:
        if not step.runs_a_protocol:
            continue
        shown = mappings.display(mapping, step.protocol)
        assert shown is None or shown in {name for name, _ in mapping.choices}

        chosen, reason = mappings.resolve(step.protocol, "1st Signal/Mode")
        assert chosen is None, "a preview-only mapping must never be handed to the writer"
        assert "not held by one ASCCONV assignment" in reason


@requires_exar
def test_the_composite_signal_mode_agrees_with_every_printout_that_names_it() -> None:
    """The decode is checked against the card, not against the code it read.

    This is the pairing the mapping rests on, kept as a sweep so a third code
    arriving later fails here rather than decoding to nothing in silence. It
    also guards the composition: the two ASCCONV fields it is built from must
    agree with the printed string under the enums pinned for them.

    Returns
    -------
    None
    """
    mapping = next(m for m in mappings.MAPPINGS if m.label == "1st Signal/Mode")
    compared, names = 0, set()
    for path, _version in EXAR_PROTOCOL_FILES:
        pdf = os.path.splitext(path)[0] + ".pdf"
        if not os.path.exists(pdf):
            continue
        stored: dict[str, list] = {}
        for step in read(path).steps:
            if step.runs_a_protocol:
                stored.setdefault(build.match_name(step.name), []).append(step.protocol)
        for scan in parse_document(pdf).protocol.scans:
            entry = scan.to_dict()
            found = stored.get(build.match_name(entry["name"]))
            if not found or len(found) != 1:
                continue
            for params in entry["sections"].values():
                printed = params.get("1st Signal/Mode")
                if printed is None:
                    continue
                shown = mappings.display(mapping, found[0])
                if shown is None:
                    continue
                assert shown == str(
                    printed
                ), f"{entry['name']}: decoded {shown!r}, card printed {printed!r}"
                compared += 1
                names.add(str(printed))

    # Not vacuous: the sweep has to see both mapped codes, or a decode that
    # only ever meets `None` would pass while saying nothing.
    assert compared > 300, f"only {compared} comparisons"
    assert names == {"None", "Ext./Trigger"}, names
