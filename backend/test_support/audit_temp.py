"""Temporary audit folders for tests, all inside one folder per test run, removed afterwards.

Each test application gets its own audit folder. They are created under a single run folder in
the system temporary directory, and that one folder is removed when the test session ends,
whether the tests passed or not. An exit handler covers a session that never got that far.
A process that is killed outright runs neither and leaves its run folder behind.
"""

import atexit
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

RUN_PREFIX = "nexora-test-run-"
_REPARSE_POINT = 0x400  # Windows junctions and symbolic links


def _is_link(path: Path) -> bool:
    info = os.lstat(path)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT)


def nexora_folders(base: Path | None = None) -> set[str]:
    """Names of this project's folders directly inside the temporary directory."""
    root = Path(base or tempfile.gettempdir())
    return {p.name for p in root.iterdir() if p.name.startswith("nexora") and p.is_dir()}


class AuditTemp:
    def __init__(self, base: Path | None = None) -> None:
        self._base = base
        self.root: Path | None = None

    @property
    def base(self) -> Path:
        return Path(self._base or tempfile.gettempdir())

    def new_dir(self) -> Path:
        """A path for one application's audit log. Its parent exists, the folder itself not yet."""
        if self.root is None:
            self.root = Path(tempfile.mkdtemp(prefix=RUN_PREFIX, dir=self.base))
            atexit.register(self._remove_at_exit)
        return Path(tempfile.mkdtemp(prefix="app-", dir=self.root)) / "audit"

    def remove(self) -> None:
        """Remove the run folder and nothing else. Safe to call more than once."""
        root = self.root
        if root is None:
            return
        if not os.path.lexists(root):
            self.root = None
            return
        # Never remove anything but a real folder of our own, directly inside the temporary folder.
        if root.parent != self.base or not root.name.startswith(RUN_PREFIX) or _is_link(root):
            raise PermissionError(f"refusing to remove an unexpected folder: {root.name}")
        shutil.rmtree(root)  # does not follow links or junctions inside the folder
        self.root = None

    def _remove_at_exit(self) -> None:
        try:
            self.remove()
        except OSError as error:
            print(f"temporary audit folder not removed: {type(error).__name__}", file=sys.stderr)


shared = AuditTemp()
