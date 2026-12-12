"""``documents`` MCP server: search and read project documents with page citations."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from interlock_tools.corpus import load_corpus
from interlock_tools.serving import build_app, serve

server = MCPServer(
    "documents",
    instructions="Search and read project documents. Every passage carries doc_id and page.",
)
_CORPUS = load_corpus()


@server.tool()
def search_documents(query: str, project: str, limit: int = 5) -> list[dict[str, Any]]:
    """Keyword search over a project's documents. Returns doc_id, title, page and snippet."""
    terms = [t for t in query.lower().split() if len(t) > 2]
    hits: list[tuple[int, dict[str, Any]]] = []
    for doc in _CORPUS.values():
        if doc.project != project.upper():
            continue
        for page_no, page in enumerate(doc.pages, start=1):
            lowered = page.lower()
            score = sum(lowered.count(t) for t in terms) + sum(
                3 for t in terms if t in doc.title.lower()
            )
            if score:
                first = min((lowered.find(t) for t in terms if t in lowered), default=0)
                snippet = page[max(0, first - 80) : first + 160].replace("\n", " ").strip()
                hits.append(
                    (
                        score,
                        {
                            "doc_id": doc.doc_id,
                            "title": doc.title,
                            "type": doc.doc_type,
                            "page": page_no,
                            "snippet": snippet,
                        },
                    )
                )
    hits.sort(key=lambda h: h[0], reverse=True)
    return [h[1] for h in hits[: max(1, min(limit, 20))]]


@server.tool()
def read_document(doc_id: str, project: str) -> dict[str, Any]:
    """Read a whole document. Pages are returned with numbers for citation."""
    doc = _CORPUS.get(doc_id)
    if doc is None or doc.project != project.upper():
        # Same answer for "missing" and "other project": no existence oracle.
        raise ValueError(f"document {doc_id!r} not found in project {project!r}")
    return {
        "doc_id": doc.doc_id,
        "title": doc.title,
        "type": doc.doc_type,
        "project": doc.project,
        "pages": [{"page": i, "text": t} for i, t in enumerate(doc.pages, start=1)],
    }


app = build_app(server)


def main() -> None:
    serve(app, default_port=9101)


if __name__ == "__main__":
    main()
