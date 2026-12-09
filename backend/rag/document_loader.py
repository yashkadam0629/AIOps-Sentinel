"""Load and split PDF, TXT and Markdown documents.

Uploads are untrusted: type is checked by extension AND content signature, size is
capped, and text is only ever stored and retrieved, never executed or rendered as HTML.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import PurePath

from backend.utils.exceptions import ValidationFailedError

ALLOWED = {".pdf": "application/pdf", ".txt": "text/plain", ".md": "text/markdown", ".markdown": "text/markdown"}
CHUNK_SIZE = 800
CHUNK_OVERLAP = 120


@dataclass
class LoadedPage:
    text: str
    page: int | None  # 1-based for PDFs, None for text files


@dataclass
class Chunk:
    text: str
    index: int
    page: int | None
    heading: str | None = None


def detect_type(filename: str, data: bytes) -> str:
    """Return the MIME type or raise if the file is not an allowed, well-formed document."""
    suffix = PurePath(filename).suffix.lower()
    if suffix not in ALLOWED:
        raise ValidationFailedError(f"Unsupported file type {suffix or '(none)'}; upload PDF, TXT or Markdown")
    if not data:
        raise ValidationFailedError("File is empty")
    if suffix == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise ValidationFailedError("File has a .pdf extension but is not a PDF")
    else:
        if b"\x00" in data[:4096]:
            raise ValidationFailedError("Text file contains binary data")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationFailedError("Text file must be UTF-8 encoded") from exc
    return ALLOWED[suffix]


def load_pages(filename: str, data: bytes) -> list[LoadedPage]:
    mime = detect_type(filename, data)
    if mime == "application/pdf":
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError

        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                raise ValidationFailedError("Encrypted PDFs are not supported")
            pages = [LoadedPage(text=(p.extract_text() or "").strip(), page=i + 1) for i, p in enumerate(reader.pages)]
        except PdfReadError as exc:
            raise ValidationFailedError(f"Could not read PDF: {exc}") from exc
        pages = [p for p in pages if p.text]
        if not pages:
            raise ValidationFailedError("No extractable text in PDF (scanned images are not supported)")
        return pages
    return [LoadedPage(text=data.decode("utf-8").replace("\r\n", "\n"), page=None)]


def split_pages(pages: list[LoadedPage], markdown: bool) -> list[Chunk]:
    from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

    splitter = RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP,
                                              separators=["\n\n", "\n", ". ", " ", ""])
    chunks: list[Chunk] = []
    for page in pages:
        sections: list[tuple[str | None, str]]
        if markdown:
            md = MarkdownHeaderTextSplitter(headers_to_split_on=[("#", "h1"), ("##", "h2"), ("###", "h3")],
                                            strip_headers=False)
            sections = [(d.metadata.get("h3") or d.metadata.get("h2") or d.metadata.get("h1"), d.page_content)
                        for d in md.split_text(page.text)]
        else:
            sections = [(None, page.text)]
        for heading, text in sections:
            for piece in splitter.split_text(text):
                piece = piece.strip()
                if len(piece) >= 20:
                    chunks.append(Chunk(text=piece, index=len(chunks), page=page.page, heading=heading))
    return chunks


def title_from(filename: str, pages: list[LoadedPage]) -> str:
    for line in pages[0].text.splitlines():
        line = line.strip().lstrip("#").strip()
        if 3 <= len(line) <= 150:
            return line
    return PurePath(filename).stem.replace("_", " ").replace("-", " ").title()
