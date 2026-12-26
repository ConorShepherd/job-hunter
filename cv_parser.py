"""Extract plain text from a CV PDF."""
from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path
from typing import BinaryIO, Union

from pypdf import PdfReader

ISOLATED_TIMEOUT_SECONDS = 20
ISOLATED_MEMORY_BYTES = 512 * 1024 * 1024


class CVParseError(RuntimeError):
    pass


def extract_text(pdf: Union[str, BinaryIO]) -> str:
    name = f"'{pdf}'" if isinstance(pdf, str) else "the file"
    try:
        reader = PdfReader(pdf)
    except Exception as exc:
        raise CVParseError(f"Could not open {name} as a PDF: {exc}") from exc

    text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    if not text:
        raise CVParseError(f"No extractable text found in {name} (it may be a scanned/image-only PDF).")
    return text


def extract_text_isolated(pdf_bytes: bytes) -> str:
    """Parse a stranger's PDF in a separate, limited process.

    A crafted PDF can take unbounded time or memory, and a thread cannot be
    stopped, so a server must not parse uploads in its own process.
    """
    try:
        done = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())],
            input=pdf_bytes,
            capture_output=True,
            timeout=ISOLATED_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise CVParseError("That PDF took too long to read. Try exporting it again as a simpler PDF.") from None
    if done.returncode == 2:
        raise CVParseError(done.stderr.decode("utf-8", "replace").strip())
    if done.returncode != 0:
        raise CVParseError("That PDF could not be read. Try exporting it again.")
    return done.stdout.decode("utf-8", "replace")


def _isolated_main() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (ISOLATED_MEMORY_BYTES, ISOLATED_MEMORY_BYTES))
    except (ImportError, ValueError, OSError):
        pass  # not available on Windows or macOS; the time limit still applies
    try:
        text = extract_text(io.BytesIO(sys.stdin.buffer.read()))
    except CVParseError as exc:
        sys.stderr.write(str(exc))
        sys.exit(2)
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))


if __name__ == "__main__":
    _isolated_main()
