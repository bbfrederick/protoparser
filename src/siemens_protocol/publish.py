"""Publishing a finished file under a name nobody else holds.

Every writer here builds its output beside the destination and then claims
the destination exclusively, so a check-then-write race can never replace
someone else's file. A hard link is the cheapest exclusive claim, and it is
not available everywhere: exFAT, FAT32 and many network shares refuse
``os.link`` with ``EPERM`` or ``ENOTSUP``. Failing there would make the tool
unusable on the USB sticks archives are carried to a scanner on, so a refused
link falls back to copying into a file opened with ``"xb"`` -- the same
exclusive guarantee, at the cost of a second copy of the bytes.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

BLOCK = 1024 * 1024


def claim(source: str | Path, target: str | Path) -> None:
    """Publish ``source`` at ``target``, never replacing an existing file.

    Parameters
    ----------
    source : str or Path
        The finished file. It is left in place either way.
    target : str or Path
        The destination, on the same filesystem as ``source`` for a link.

    Returns
    -------
    None

    Raises
    ------
    FileExistsError
        If ``target`` already exists; it is left untouched.
    OSError
        If neither a link nor an exclusive copy could be made. A partial
        copy is removed before the error propagates.
    """
    try:
        os.link(source, target)
        return
    except FileExistsError:
        raise
    except OSError:
        pass
    with open(source, "rb") as stream:
        # Opened before the try so a FileExistsError never unlinks a file
        # that belongs to someone else.
        sink = open(target, "xb")
        try:
            with sink:
                shutil.copyfileobj(stream, sink, BLOCK)
                sink.flush()
                os.fsync(sink.fileno())
        except BaseException:
            Path(target).unlink(missing_ok=True)
            raise
