"""What a tool call gives, whichever tool it was, and the images and PDFs in it."""

from dataclasses import dataclass, field
from typing import Any, Literal

from protean import config
from protean.providers.adapter import PDF


@dataclass(frozen=True)
class Outcome:
    text: str
    status: Literal["ok", "error", "interrupted"]
    exit_code: int | None = None
    media: tuple[tuple[str, bytes], ...] = ()  # each one's type and bytes
    detail: dict[str, Any] = field(
        default_factory=dict
    )  # the job or instance it was about


def media_type(data: bytes | bytearray) -> str | None:
    """The image or PDF type the bytes begin like, or None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return PDF
    return None


def size(count: int) -> str:
    return (
        f"{max(1, round(count / 1024))} KB"
        if count < 1_000_000
        else f"{count / 1e6:.1f} MB"
    )


def attached(kind: str, data: bytes, takes: frozenset[str]) -> tuple[str, bool]:
    """What the result says of an image or PDF, and whether the model is to be given it."""
    pdf = kind == PDF
    name = "PDF" if pdf else {"image/webp": "WebP"}.get(kind, kind[6:].upper())
    what = "a PDF" if pdf else f"a {name} image"
    if kind not in takes:
        cannot = "read PDFs" if pdf else "view images"
        return f"This is {what}; you can't {cannot}.", False
    if len(data) > config.MEDIA_LIMIT:
        limit = size(config.MEDIA_LIMIT)
        return (
            f"This is {what} of {size(len(data))}, over {limit}: make it smaller first.",
            False,
        )
    said = (
        f"PDF attached ({size(len(data))})"
        if pdf
        else f"Image attached ({name}, {size(len(data))})"
    )
    return said, True
