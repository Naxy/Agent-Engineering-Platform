"""A local OS lock shared by cooperating workspace writers."""

import errno
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


MUTATION_LOCK_NAME = "AEPMUTEX.LCK"


class WorkspaceMutationBusy(RuntimeError):
    """The workspace is locked by another writer or reconciliation attempt."""


@contextmanager
def workspace_mutation(root: Path) -> Iterator[None]:
    """Try the workspace lock without blocking. The OS releases it on process exit."""
    path = root / MUTATION_LOCK_NAME
    if os.path.lexists(path):
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("workspace lock must be a regular non-reparse file")

    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("workspace lock must be a regular file with one link")
        try:
            if os.name == "nt":
                # Windows permits byte-range locks beyond EOF.
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                raise WorkspaceMutationBusy(f"workspace mutation lock is busy: {root}") from exc
            raise
        yield
    finally:
        os.close(fd)
