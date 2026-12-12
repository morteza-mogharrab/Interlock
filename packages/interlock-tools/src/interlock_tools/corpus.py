"""Loads the synthetic document corpus (data/<tenant>/documents/*.md).

Each file has a small front-matter block and ``<!-- page N -->`` markers, so answers can
cite a document and page the way engineers cite drawings and reports.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

PAGE_MARK = re.compile(r"<!--\s*page\s+(\d+)\s*-->")


@dataclass(frozen=True)
class Document:
    doc_id: str
    project: str
    title: str
    doc_type: str
    pages: tuple[str, ...]

    def text(self) -> str:
        return "\n".join(self.pages)


def _parse(path: Path) -> Document:
    raw = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body = raw
    if raw.startswith("---"):
        header, _, body = raw[3:].partition("\n---")
        for line in header.strip().splitlines():
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()
    parts = PAGE_MARK.split(body)
    # split -> [before, n1, text1, n2, text2, ...]
    pages = tuple(parts[i + 1].strip() for i in range(1, len(parts), 2)) or (body.strip(),)
    return Document(
        doc_id=meta.get("doc_id", path.stem),
        project=meta.get("project", "").upper(),
        title=meta.get("title", path.stem),
        doc_type=meta.get("type", "document"),
        pages=pages,
    )


def data_dir() -> Path:
    return Path(os.getenv("INTERLOCK_DATA_DIR", Path.cwd() / "data" / "aurora"))


def load_corpus(root: Path | None = None) -> dict[str, Document]:
    folder = (root or data_dir()) / "documents"
    docs = [_parse(p) for p in sorted(folder.glob("*.md"))]
    return {d.doc_id: d for d in docs}
