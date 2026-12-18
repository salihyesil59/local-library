"""Text of the library's files: PDF pages (pypdfium2), Word documents (.docx, standard library only) and plain text."""

from __future__ import annotations

import posixpath
import threading
import zipfile
from pathlib import Path

# PDFium is not thread-safe, not even with a file per thread: one call at a time in this process
_PDFIUM = threading.Lock()


class Pdf:
    """An open PDF file, for a `with` block: `len(pdf)` pages, `pdf.text(n)` of page n (from 1) and its `title`. The
    lock is held for one page at a time, so a page can be read while another thread indexes a long book."""

    def __init__(self, path: str | Path):
        with _PDFIUM:
            import pypdfium2  # on first use: a keyword search does not need it

            self._doc = pypdfium2.PdfDocument(path)
            self._pages = len(self._doc)
            self.title = self._doc.get_metadata_value("Title")

    def __enter__(self) -> Pdf:
        return self

    def __exit__(self, *exc) -> None:
        with _PDFIUM:
            self._doc.close()

    def __len__(self) -> int:
        return self._pages

    def text(self, page_no: int) -> str:
        with _PDFIUM:
            page = self._doc[page_no - 1]
            try:
                textpage = page.get_textpage()
                try:
                    text = textpage.get_text_range()
                finally:
                    textpage.close()
            finally:
                page.close()
        # PDFium writes a hyphen at a line end and the line break as U+FFFE: without it the word is whole again
        return text.replace("\r\n", "\n").replace("\ufffe", "")


# Elements of a Word document that are not its text: paragraph properties (they hold tab stops, also named "tab"),
# text that a tracked change moved elsewhere, and the second copy of a text box for old versions of Word
_NOT_TEXT = {"pPr", "moveFrom", "Fallback"}


def _name(element) -> str:
    """The tag without its namespace (Word has two of them, "transitional" and "strict")."""
    return element.tag.rsplit("}", 1)[-1]


def _parts(element, name: str) -> list:
    """The rows of a table or the cells of a row, also inside content controls, but not those of a nested table."""
    out = []
    for child in element:
        if _name(child) == name:
            out.append(child)
        elif _name(child) not in _NOT_TEXT:
            out += _parts(child, name)
    return out


def _blocks(element) -> list[str]:
    """The paragraphs and tables inside an element, in reading order; a table row is one line, its cells split by |."""
    out = []
    for child in element:
        name = _name(child)
        if name == "p":
            out.append(_paragraph(child))
        elif name == "tbl":
            rows = [[" ".join(" ".join(_blocks(c)).split()) for c in _parts(row, "tc")] for row in _parts(child, "tr")]
            out.append("\n".join(" | ".join(row) for row in rows if any(row)))
        elif name not in _NOT_TEXT:
            out += _blocks(child)
    return [block for block in out if block.strip()]


def _paragraph(element) -> str:
    out = ""
    for child in element:
        name = _name(child)
        if name == "t":
            out += child.text or ""
        elif name == "tab":
            out += "\t"
        elif name in ("br", "cr"):
            out += "\n"
        elif name == "noBreakHyphen":
            out += "-"
        elif name == "txbxContent":
            out += "\n" + "\n".join(_blocks(child)) + "\n"
        elif name not in _NOT_TEXT:
            out += _paragraph(child)
    return out


def docx_text(path: Path) -> str:
    """The paragraphs and tables of a Word document, separated by blank lines."""
    import xml.etree.ElementTree as ET  # on first use: a keyword search does not need it

    with zipfile.ZipFile(path) as archive:
        # the main part is usually word/document.xml, but the relationships of the package decide
        relationships = ET.fromstring(archive.read("_rels/.rels"))
        main = next(r.get("Target") for r in relationships if r.get("Type", "").endswith("/officeDocument"))
        root = ET.fromstring(archive.read(posixpath.normpath(main.lstrip("/"))))
    return "\n\n".join(_blocks(root))


def file_text(path: Path) -> str:
    """The text of a library file that has no pages (everything but PDF)."""
    if path.suffix.lower() == ".docx":
        return docx_text(path)
    return path.read_text(encoding="utf-8", errors="replace")
