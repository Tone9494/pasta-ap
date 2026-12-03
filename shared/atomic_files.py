"""Publish complete files through a temporary file in the target directory."""

from contextlib import contextmanager
import os
from pathlib import Path
from typing import BinaryIO, Iterator, TextIO
from uuid import uuid4


@contextmanager
def atomic_write(target: Path, *, binary: bool = False) -> Iterator[BinaryIO | TextIO]:
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.part")
    try:
        with temporary.open("xb" if binary else "x", encoding=None if binary else "utf-8") as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
