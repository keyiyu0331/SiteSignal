"""Extract the study protocol from the public pilot clinical study report.

The protocol (H2Q-MC-LZZT) is Appendix 1 of the report, PDF pages 153-250. The text
is extracted locally and cached; it is not committed to this repository.
"""
from __future__ import annotations

import re
from pathlib import Path

from sitesignal.data.load import csr_pdf, default_cache_dir

FIRST_PAGE, LAST_PAGE = 153, 250
_FOOTER = re.compile(r"Xanomeline \(LY246708\).*?Document Page \d+", re.S)


def protocol_text(cache_dir: Path | None = None) -> str:
    cache_dir = cache_dir or default_cache_dir()
    out = cache_dir / "protocol_lzzt.txt"
    if not out.exists():
        import logging
        from pypdf import PdfReader
        logging.getLogger("pypdf").setLevel(logging.ERROR)
        reader = PdfReader(str(csr_pdf(cache_dir)))
        pages = [reader.pages[i].extract_text() or "" for i in range(FIRST_PAGE - 1, LAST_PAGE)]
        text = "\n".join(_FOOTER.sub("", p) for p in pages)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
    return out.read_text()


def normalize(s: str) -> str:
    """Compare text ignoring layout: whitespace, quote styles, hyphenation, case."""
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = re.sub(r"-\s*\n\s*", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def quote_in_protocol(quote: str, protocol: str) -> bool:
    q = normalize(quote)
    return bool(q) and q in normalize(protocol)
