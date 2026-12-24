from __future__ import annotations

import os
import pathlib
from abc import ABC, abstractmethod
from contextlib import contextmanager
from typing import Iterator

from .db import DATA


class StorageError(Exception):
    pass


class AudioMissing(StorageError):
    pass


class StorageBackend(ABC):
    """Abstract object storage interface for audio and meeting assets."""

    @abstractmethod
    def save(self, key: str, data: bytes) -> None:
        """Persist bytes under the given key."""

    @abstractmethod
    def read(self, key: str) -> bytes:
        """Read bytes for the given key."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Return True if the key exists."""

    @abstractmethod
    def delete(self, key: str) -> None:
        """Delete the key if it exists."""

    @abstractmethod
    @contextmanager
    def as_local_file(self, key: str) -> Iterator[pathlib.Path]:
        """Yield a readable local file path for the key."""


class LocalStorage(StorageBackend):
    """Local filesystem storage backend."""

    def __init__(self, base_dir: pathlib.Path) -> None:
        self.base_dir = base_dir.resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _resolve(self, key: str) -> pathlib.Path:
        if not key or key in (".", "..") or any(c in key for c in "/\\:\x00"):
            raise AudioMissing("Invalid audio filename")
        clean = key.lstrip("/\\")
        target = (self.base_dir / clean).resolve()
        if target != self.base_dir and self.base_dir not in target.parents:
            raise StorageError("Invalid storage key")
        return target

    def save(self, key: str, data: bytes) -> None:
        target = self._resolve(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def read(self, key: str) -> bytes:
        with self.as_local_file(key) as path:
            return path.read_bytes()

    def exists(self, key: str) -> bool:
        return self._resolve(key).is_file()

    def delete(self, key: str) -> None:
        target = self._resolve(key)
        if target.exists() and target.is_file():
            try:
                size = target.stat().st_size
                if size > 0:
                    with target.open("r+b") as f:
                        f.write(b"\x00" * min(size, 1024 * 1024))
                        f.flush()
            except OSError:
                pass
        target.unlink(missing_ok=True)

    @contextmanager
    def as_local_file(self, key: str) -> Iterator[pathlib.Path]:
        target = self._resolve(key)
        if not target.is_file():
            raise AudioMissing("File not found")
        yield target


class S3Storage(StorageBackend):
    """Placeholder S3-compatible storage backend for future cloud deployments."""

    def __init__(self, bucket: str, region: str = "", endpoint: str = "") -> None:
        self.bucket = bucket
        self.region = region
        self.endpoint = endpoint

    def _not_implemented(self) -> None:
        raise NotImplementedError("S3 storage backend is not yet implemented; use STORAGE_BACKEND=local.")

    def save(self, key: str, data: bytes) -> None:
        self._not_implemented()

    def read(self, key: str) -> bytes:
        self._not_implemented()

    def exists(self, key: str) -> bool:
        self._not_implemented()

    def delete(self, key: str) -> None:
        self._not_implemented()

    @contextmanager
    def as_local_file(self, key: str) -> Iterator[pathlib.Path]:
        self._not_implemented()
        yield pathlib.Path(key)


def get_storage() -> StorageBackend:
    backend = os.environ.get("STORAGE_BACKEND", "local").strip().lower()
    if backend == "local":
        mount = os.getenv("AUDIO_DISK_ROOT", "").strip()
        if mount:
            root = pathlib.Path(mount)
            if not root.is_absolute() or not root.is_dir():
                raise StorageError("Audio disk root unavailable")
            return LocalStorage(root / "audio")
        return LocalStorage(DATA / "audio")
    if backend == "s3":
        return S3Storage(
            bucket=os.environ.get("S3_BUCKET", ""),
            region=os.environ.get("S3_REGION", ""),
            endpoint=os.environ.get("S3_ENDPOINT", ""),
        )
    raise StorageError(f"Unknown STORAGE_BACKEND: {backend}")
