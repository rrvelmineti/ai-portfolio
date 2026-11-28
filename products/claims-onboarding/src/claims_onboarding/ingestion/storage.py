"""Where encrypted raw files live, behind one small interface.

- ``LocalStore``: a folder (development and tests).
- ``S3Store``: any S3-compatible bucket (MinIO in docker-compose; the hosted store is
  still open, see ADR 0011).

Only ciphertext is ever written; object keys are random UUIDs, never filenames.
Configured by ``CLAIMS_STORAGE`` = ``local`` (``CLAIMS_STORAGE_DIR``) or ``s3``
(``CLAIMS_S3_BUCKET``, optional ``CLAIMS_S3_ENDPOINT_URL``; credentials from the
standard AWS variables).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

from ai_platform_common.config import get_env

_KEY = re.compile(r"[a-z0-9-]+/[0-9a-f-]{36}\.bin")


class ObjectStore(Protocol):
    def put(self, key: str, data: bytes) -> None: ...

    def get(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None: ...


def _checked(key: str) -> str:
    if not _KEY.fullmatch(key):
        raise ValueError("invalid object key")
    return key


class LocalStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        return self.root / _checked(key)

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


class S3Store:
    def __init__(self, bucket: str, client: Any) -> None:  # noqa: ANN401 - a boto3 S3 client
        self.bucket = bucket
        self.client = client

    def put(self, key: str, data: bytes) -> None:
        self.client.put_object(
            Bucket=self.bucket, Key=_checked(key), Body=data, ContentType="application/octet-stream"
        )

    def get(self, key: str) -> bytes:
        body: bytes = self.client.get_object(Bucket=self.bucket, Key=_checked(key))["Body"].read()
        return body

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=_checked(key))


def store_from_env(environ: Mapping[str, str] | None = None) -> ObjectStore:
    kind = (get_env("CLAIMS_STORAGE", environ) or "local").lower()
    if kind == "local":
        return LocalStore(get_env("CLAIMS_STORAGE_DIR", environ) or ".claims-store")
    if kind == "s3":
        import boto3

        bucket = get_env("CLAIMS_S3_BUCKET", environ)
        if not bucket:
            raise ValueError("CLAIMS_S3_BUCKET is not set")
        client = boto3.client("s3", endpoint_url=get_env("CLAIMS_S3_ENDPOINT_URL", environ))
        return S3Store(bucket, client)
    raise ValueError("CLAIMS_STORAGE must be 'local' or 's3'")
