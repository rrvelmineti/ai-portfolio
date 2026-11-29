"""Where incoming files come from. Every source hands the same ``IncomingFile`` to the
ingestion pipeline, so SFTP drops and S3 watch folders (Phase 3b) only add a source."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RemoteObject:
    """One file waiting on a remote source (ADR 0016)."""

    name: str  # validated: no separators, no "..", no control characters
    size: int
    version: str  # SFTP: the modification time in seconds; S3: the ETag
    path: str  # the full remote path or key, always inside the configured folder/prefix


@dataclass(frozen=True)
class IncomingFile:
    filename: str  # as the sender named it (checked before use)
    data: bytes
    source: str  # "upload" | "sftp" | "s3"
    received_by: uuid.UUID | None  # the uploading user; None for automated sources
    remote: RemoteObject | None = None  # set by SFTP/S3 sources


class FileSource(Protocol):
    name: str

    def fetch(self) -> Iterator[IncomingFile]:
        """Files waiting to be ingested."""
        ...


class UploadSource:
    """One file an analyst uploaded over HTTP."""

    name = "upload"

    def __init__(self, filename: str, data: bytes, user_id: uuid.UUID) -> None:
        self._file = IncomingFile(filename, data, self.name, user_id)

    def fetch(self) -> Iterator[IncomingFile]:
        yield self._file
