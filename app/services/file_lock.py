from __future__ import annotations

import os
import time
from pathlib import Path


class FileLockTimeout(RuntimeError):
    pass


class FileLock:
    """Small cross-process lock based on an exclusive lock file."""

    def __init__(self, path: str | Path, timeout: float = 30.0, stale_after: float = 300.0):
        self.path = Path(path)
        self.timeout = max(0.1, float(timeout))
        self.stale_after = max(1.0, float(stale_after))

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.close(fd)
                return
            except FileExistsError:
                self._remove_if_stale()
                if time.monotonic() >= deadline:
                    raise FileLockTimeout(f"无法获取文件锁：{self.path}")
                time.sleep(0.05)

    def release(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def _remove_if_stale(self) -> None:
        try:
            age = time.time() - self.path.stat().st_mtime
            if age > self.stale_after:
                self.path.unlink()
        except FileNotFoundError:
            pass
