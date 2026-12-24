"""Hardened XML parsing for uploaded GPX/TCX (no DTDs, no entities, no external refs)."""

from __future__ import annotations

from xml.etree.ElementTree import Element

from defusedxml import DefusedXmlException  # type: ignore[import-untyped]
from defusedxml.ElementTree import (  # type: ignore[import-untyped]
    ParseError,
    fromstring,
)

from app.ingest.errors import IngestError


def safe_xml(data: bytes) -> Element:
    try:
        root: Element = fromstring(
            data, forbid_dtd=True, forbid_entities=True, forbid_external=True
        )
    except DefusedXmlException as exc:
        raise IngestError("XML with DTD/entities is not accepted") from exc
    except (ParseError, ValueError) as exc:
        raise IngestError("malformed XML") from exc
    return root


def local(tag: str) -> str:
    """`{namespace}name` -> `name`."""
    return tag.rsplit("}", 1)[-1]
