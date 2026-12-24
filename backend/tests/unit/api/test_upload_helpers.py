from __future__ import annotations

import pytest

from app.api.services.uploads import safe_filename, upload_kind


@pytest.mark.parametrize(
    ("ext", "kind"),
    [
        (".fit", "activity_import"),
        (".gpx", "activity_import"),
        (".tcx", "activity_import"),
        (".csv", "activity_import"),
        (".zip", "activity_import"),
        (".pdf", "document"),
        (".png", "document"),
        (".jpg", "document"),
        (".jpeg", "document"),
        (".txt", "document"),
        (".exe", None),
        ("", None),
    ],
)
def test_upload_kind(ext: str, kind: str | None) -> None:
    assert upload_kind(ext) == kind


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("run.fit", "run.fit"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\export.zip", "export.zip"),
        ("bad\x00name.txt", "bad_name.txt"),
        ("", "upload"),
    ],
)
def test_safe_filename(raw: str, expected: str) -> None:
    assert safe_filename(raw) == expected


def test_safe_filename_truncates_keeping_extension() -> None:
    name = safe_filename("a" * 400 + ".pdf")
    assert len(name) == 255
    assert name.endswith(".pdf")
