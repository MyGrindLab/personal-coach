"""Ingest errors. Messages are stored on the job and may reach the user: no file content in them."""

from __future__ import annotations


class IngestError(Exception):
    """The file can't be imported (corrupt, unsupported, unsafe). Not retried."""


class UnsupportedFile(IngestError):
    pass


class ArchiveLimitExceeded(IngestError):
    """Zip-bomb guard: too many entries, too large, or a suspicious compression ratio."""
