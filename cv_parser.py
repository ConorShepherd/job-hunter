"""Extract plain text from a CV PDF."""
from __future__ import annotations

import io
import logging
import subprocess
import sys
from pathlib import Path
from typing import BinaryIO, Optional, Union

from pypdf import PdfReader

ISOLATED_TIMEOUT_SECONDS = 20  # a free host may give a tenth of a CPU
ISOLATED_MAX_CHARS = 40_000  # about 15 dense pages; the CV is re-sent to Claude with every scoring batch
ISOLATED_MEMORY_BYTES = 256 * 1024 * 1024


class CVParseError(RuntimeError):
    pass


def extract_text(pdf: Union[str, BinaryIO], max_chars: Optional[int] = None) -> str:
    name = f"'{pdf}'" if isinstance(pdf, str) else "the file"
    try:
        reader = PdfReader(pdf)
    except Exception as exc:
        raise CVParseError(f"Could not open {name} as a PDF: {exc}") from exc

    pages: list[str] = []
    length = 0
    for page in reader.pages:
        pages.append(page.extract_text() or "")
        length += len(pages[-1])
        if max_chars is not None and length > max_chars:
            raise CVParseError("That CV is too long. Try a version under about 15 pages.")
    text = "\n".join(pages).strip()
    if not text:
        raise CVParseError(f"No extractable text found in {name} (it may be a scanned/image-only PDF).")
    return text


def extract_text_isolated(pdf_bytes: bytes) -> str:
    """Parse a stranger's PDF in a separate, limited process.

    A crafted PDF can take unbounded time or memory, and a thread cannot be
    stopped, so a server must not parse uploads in its own process. The length
    limit applies inside the child, before the text reaches this process.
    """
    try:
        done = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            input=pdf_bytes,
            stdout=subprocess.PIPE,  # bounded by ISOLATED_MAX_CHARS
            stderr=subprocess.DEVNULL,  # not bounded, and can quote the CV
            timeout=ISOLATED_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise CVParseError("That PDF took too long to read. Try exporting it again as a simpler PDF.") from None
    if done.returncode == 2:
        raise CVParseError(done.stdout.decode("utf-8", "replace").strip())
    if done.returncode != 0:
        raise CVParseError("That PDF could not be read. Try exporting it again.")
    return done.stdout.decode("utf-8", "replace")


def _isolated_main() -> None:
    logging.disable(logging.CRITICAL)  # pypdf logs malformed values in full, however large
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (ISOLATED_MEMORY_BYTES, ISOLATED_MEMORY_BYTES))
    except (ImportError, ValueError, OSError):
        pass  # not available on Windows or macOS; the time limit still applies
    try:
        text = extract_text(io.BytesIO(sys.stdin.buffer.read()), max_chars=ISOLATED_MAX_CHARS)
    except CVParseError as exc:
        sys.stdout.buffer.write(str(exc)[:500].encode("utf-8", "replace"))
        sys.exit(2)
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))


if __name__ == "__main__":
    _isolated_main()
