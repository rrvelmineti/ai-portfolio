"""Ingestion (Spec 1 Phase 3a; ADR 0011): a client's file in, safely, encrypted, parsed.

- ``crypto``: envelope encryption (per-file data keys wrapped by ``CLAIMS_FILE_KEYS``) and
  per-tenant HMAC row hashes (``CLAIMS_HASH_KEYS``).
- ``storage``: where encrypted raw files live (local folder or S3-compatible).
- ``sources``: the ``FileSource`` interface (upload now; SFTP and watch folders in 3b).
- ``safety``: checks before anything is parsed (size, extension, content, name, zip bomb).
- ``parse``: encoding, delimiter, header offset, footer and sheet detection; overrides.
- ``pipeline``: intake -> report -> a ``received`` file with encrypted rows, or a rejection.
- ``retention``: deletes raw files after the retention period (audited).
"""
