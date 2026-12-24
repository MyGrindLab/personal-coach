"""Text extraction from uploaded health documents (design 7): PDF → pypdf text, pages without
text → their embedded images through vision; images → vision; text files as is.
"""

from __future__ import annotations

import asyncio
import io
from dataclasses import dataclass
from pathlib import PurePath

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.llm.base import LLMClient, Purpose

MAX_TEXT_CHARS = 60_000
MAX_VISION_IMAGES = 8
MIN_PAGE_TEXT_CHARS = 25
IMAGE_EXTENSIONS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
TEXT_EXTENSIONS = {".txt", ".md", ".csv"}


class UnsupportedDocument(ValueError):
    """Not a PDF, image, or text file, or the PDF can't be read."""


@dataclass(frozen=True, slots=True)
class PdfPage:
    text: str
    images: tuple[tuple[bytes, str], ...]  # (data, mime) for pages without enough text


def kind_of(filename: str, mime: str) -> str:
    """`pdf` | `image` | `text`, from the MIME type, falling back to the extension."""
    ext = PurePath(filename).suffix.lower()
    if mime == "application/pdf" or ext == ".pdf":
        return "pdf"
    if mime.startswith("image/") or ext in IMAGE_EXTENSIONS:
        return "image"
    if mime.startswith("text/") or ext in TEXT_EXTENSIONS:
        return "text"
    raise UnsupportedDocument(f"unsupported document type: {ext or mime}")


def decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _image_mime(name: str) -> str:
    return IMAGE_EXTENSIONS.get(PurePath(name).suffix.lower(), "image/png")


def read_pdf(data: bytes) -> list[PdfPage]:
    """Synchronous; run in a thread. Pages with little text carry their embedded images."""
    try:
        reader = PdfReader(io.BytesIO(data))
        pages: list[PdfPage] = []
        for page in reader.pages:
            text = (page.extract_text() or "").strip()
            images: tuple[tuple[bytes, str], ...] = ()
            if len(text) < MIN_PAGE_TEXT_CHARS:
                images = tuple((img.data, _image_mime(img.name)) for img in page.images)
            pages.append(PdfPage(text=text, images=images))
        return pages
    except (PyPdfError, ValueError, KeyError, TypeError) as exc:
        raise UnsupportedDocument(f"unreadable pdf ({type(exc).__name__})") from exc


async def extract_text(data: bytes, *, filename: str, mime: str, llm: LLMClient) -> str:
    """Plain text of the document, capped at MAX_TEXT_CHARS. Vision calls use DOC_EXTRACT."""
    kind = kind_of(filename, mime)
    if kind == "text":
        return decode_text(data)[:MAX_TEXT_CHARS]
    if kind == "image":
        image_mime = mime if mime.startswith("image/") else _image_mime(filename)
        return (await llm.image_to_text(data, image_mime, purpose=Purpose.DOC_EXTRACT))[
            :MAX_TEXT_CHARS
        ]
    pages = await asyncio.to_thread(read_pdf, data)
    parts: list[str] = []
    budget = MAX_VISION_IMAGES
    for page in pages:
        if page.text:
            parts.append(page.text)
        for image, image_mime in page.images:
            if budget <= 0:
                break
            budget -= 1
            parts.append(await llm.image_to_text(image, image_mime, purpose=Purpose.DOC_EXTRACT))
    return "\n\n".join(p for p in parts if p.strip())[:MAX_TEXT_CHARS]
