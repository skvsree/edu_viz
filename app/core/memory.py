"""Process-memory helpers for the AI pipeline.

pypdf's parsed object model plus the extracted page text costs several times
the PDF's size, and glibc keeps those arenas after the objects are freed, so
without an explicit trim a long bulk run leaves the process at its high-water
mark until it restarts.
"""
from __future__ import annotations

import ctypes
import gc


def release_memory() -> None:
    """Give finished-generation memory back to the OS."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass
