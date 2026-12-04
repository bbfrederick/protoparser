"""Shared loading of exported PDF and parsed protocol JSON documents."""

from __future__ import annotations

import json

from .pipeline import ParseOptions, parse_document


def load_export(path: str, version: str, *, need_flat: bool = True) -> dict:
    """Read a PDF export or a parsed protocol JSON document.

    Parameters
    ----------
    path : str
        A ``.pdf`` printout or a ``.json`` document ``spt parse`` wrote.
    version : str
        PDF parser profile, or ``"auto"`` to detect it. Ignored for JSON.
    need_flat : bool, optional
        Require JSON scans to carry the flattened view. PDFs always do.

    Returns
    -------
    dict
        The protocol document, with a ``scans`` list.

    Raises
    ------
    ValueError
        If the JSON is archive JSON, is not a protocol document, or lacks the
        flattened view when ``need_flat`` is set.
    OSError
        If the file cannot be read.
    """
    if path.lower().endswith(".json"):
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        if isinstance(payload, dict) and (
            "programs" in payload or payload.get("format") == "exar1"
        ):
            raise ValueError(
                f"{path}: archive JSON is not a parsed protocol document. "
                "Use the original .exar1 file instead, with --program to select "
                "a protocol (--left-program/--right-program for diff)."
            )
        if not isinstance(payload, dict) or not isinstance(payload.get("scans"), list):
            raise ValueError(f"{path}: expected a parsed protocol JSON object with a scans list")
        if any(not isinstance(scan, dict) for scan in payload["scans"]):
            raise ValueError(f"{path}: every entry in scans must be a scan object")
        if need_flat:
            for scan in payload.get("scans", []):
                if "flat" not in scan:
                    raise ValueError(
                        f"{path} was written with --no-flatten; "
                        "this command needs the flattened view"
                    )
        return payload
    result = parse_document(path, ParseOptions(version=version))
    return result.protocol.to_dict(include_flat=True)
