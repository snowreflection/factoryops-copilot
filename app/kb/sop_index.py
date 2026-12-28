"""Pure-stdlib CJK bigram + English/code FTS5 indexing & BM25 retrieval for SOP docs.

Why pure-stdlib CJK bigram tokenization instead of external NLP packages?
SQLite's built-in FTS5 `unicode61` tokenizer splits ASCII words cleanly, but treats
contiguous Chinese characters as one long token unless pre-segmented. By generating
overlapping Chinese 2-grams (e.g. "回流焊温区" -> "回流 流焊 焊温 温区") together with
normalized English/equipment codes (e.g. `thermal_drift`, `l_sz_02`, `oee`, `mttr`),
we achieve accurate bilingual BM25 search with zero third-party dependencies and 100%
offline determinism.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.db.connection import get_ro_connection, get_rw_connection

# Regex splitting text into contiguous CJK runs vs ASCII alphanumeric/code tokens.
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_TOKEN_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_\-]*")

# High-frequency Chinese question filler bigrams excluded from query expansion
# so OR-based BM25 queries focus on domain terms rather than conversational words.
_QUERY_STOP_TOKENS: frozenset[str] = frozenset(
    {
        "什么",
        "为什",
        "什么原",
        "如何",
        "怎么",
        "怎样",
        "请问",
        "可以",
        "一下",
        "哪些",
        "哪个",
        "是否",
        "应该",
        "需要",
        "进行",
        "我们",
        "帮我",
        "看看",
        "查看",
        "分析",
        "为什么",
    }
)


def tokenize_bilingual(text: str) -> list[str]:
    """Tokenize mixed Chinese + English/code text into deterministic FTS5 search tokens.

    - Contiguous CJK characters -> overlapping 2-grams (single char kept if len==1).
    - ASCII/code tokens -> lowercased original (with `-` mapped to `_` so FTS5 keeps
      codes like `l-sz-02` / `sop-01` intact) PLUS individual hyphen/underscore parts.
    """
    if not text:
        return []

    tokens: list[str] = []

    # 1. Extract ASCII/domain codes (OEE, MTTR, THERMAL_DRIFT, EQ-SZ02-RF1, L-SZ-02)
    for match in _ASCII_TOKEN_RE.finditer(text):
        raw = match.group(0).lower()
        normalized = raw.replace("-", "_")
        tokens.append(normalized)
        # Also emit sub-parts if hyphenated or underscored (e.g. thermal_drift -> thermal, drift)
        if "_" in normalized:
            for part in normalized.split("_"):
                if len(part) >= 2:
                    tokens.append(part)

    # 2. Extract CJK bigrams for Chinese substring & compound-word recall
    for match in _CJK_RUN_RE.finditer(text):
        run = match.group(0)
        if len(run) == 1:
            tokens.append(run)
        else:
            for idx in range(len(run) - 1):
                tokens.append(run[idx : idx + 2])

    return tokens


def _to_fts_token_string(text: str) -> str:
    """Serialize bilingual tokens into space-separated text for FTS5 `search_tokens`."""
    return " ".join(tokenize_bilingual(text))


def _parse_sop_markdown(md_path: Path) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Parse YAML-style frontmatter metadata and `## ` sections from an SOP markdown file."""
    raw = md_path.read_text(encoding="utf-8").strip()
    meta: dict[str, str] = {
        "doc_id": md_path.stem.split("_")[0].upper(),
        "title": md_path.stem,
        "category": "General",
        "tags": "",
    }

    body = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            header_block, body = parts[1], parts[2].strip()
            for line in header_block.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    key = k.strip().lower()
                    val = v.strip().strip('"').strip("'")
                    if key in meta and val:
                        meta[key] = val

    # Split markdown body strictly on `## ` headings so the top title/disclaimer preamble
    # does not create a tiny low-information stub section that skews BM25 length normalization.
    sections: list[tuple[str, str]] = []
    current_title: str | None = None
    current_lines: list[str] = []

    for line in body.splitlines():
        if line.startswith("# ") and not line.startswith("## "):
            if meta["title"] == md_path.stem:
                meta["title"] = line[2:].strip()
            continue
        if line.startswith("## "):
            if current_title is not None and current_lines:
                content_text = "\n".join(current_lines).strip()
                if content_text:
                    sections.append((current_title, content_text))
            current_title = line[3:].strip()
            current_lines = []
        elif current_title is not None:
            current_lines.append(line)

    if current_title is not None and current_lines:
        content_text = "\n".join(current_lines).strip()
        if content_text:
            sections.append((current_title, content_text))

    if not sections:
        sections.append(("正文", body))

    return meta, sections


def index_sop_documents(db_path: Path, sop_dir: Path) -> int:
    """Idempotently rebuild `sop_sections` and `sop_sections_fts` from markdown files."""
    sop_path = Path(sop_dir)
    md_files = sorted(sop_path.glob("SOP-*.md"))
    if not md_files:
        raise FileNotFoundError(f"No SOP-*.md files found in {sop_path}")

    section_rows: list[tuple[str, str, str, str, str, str, str, str]] = []
    fts_rows: list[tuple[str, str, str, str, str, str, str]] = []

    for md_file in md_files:
        meta, sections = _parse_sop_markdown(md_file)
        doc_id = meta["doc_id"]
        doc_title = meta["title"]
        category = meta["category"]
        tags = meta["tags"]
        source_file = md_file.name

        for idx, (sec_title, content) in enumerate(sections, start=1):
            section_id = f"{doc_id}-S{idx:02d}"
            section_rows.append(
                (section_id, doc_id, doc_title, sec_title, category, tags, content, source_file)
            )
            # Weight title and tags by repeating them once in `search_tokens`.
            searchable_blob = f"{doc_id} {doc_title} {doc_title} {sec_title} {tags} {tags} {content}"
            fts_tokens = _to_fts_token_string(searchable_blob)
            fts_rows.append(
                (section_id, doc_id, doc_title, sec_title, tags, content, fts_tokens)
            )

    with get_rw_connection(db_path) as conn:
        conn.execute("DELETE FROM sop_sections;")
        conn.execute("DELETE FROM sop_sections_fts;")
        conn.executemany(
            """
            INSERT INTO sop_sections (
                section_id, doc_id, doc_title, section_title, category, tags, content, source_file
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            section_rows,
        )
        conn.executemany(
            """
            INSERT INTO sop_sections_fts (
                section_id, doc_id, doc_title, section_title, tags, content, search_tokens
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            fts_rows,
        )

    return len(section_rows)


def _build_fts_match_expression(query: str) -> str:
    """Convert raw user query into a safe quoted FTS5 OR-query expression."""
    raw_tokens = tokenize_bilingual(query)
    # Deduplicate preserving order while skipping conversational stop bigrams.
    seen: set[str] = set()
    kept: list[str] = []
    for tok in raw_tokens:
        if tok in seen or tok in _QUERY_STOP_TOKENS:
            continue
        seen.add(tok)
        kept.append(tok)

    if not kept:
        kept = list(dict.fromkeys(raw_tokens))
    if not kept:
        return ""

    # Cap to 28 unique tokens to keep FTS5 MATCH expression fast and bounded.
    escaped = ['"' + tok.replace('"', '""') + '"' for tok in kept[:28]]
    return " OR ".join(escaped)


def _clean_snippet_text(content: str) -> str:
    """Normalize markdown bullets and whitespace so SOP excerpts read cleanly in UI lists."""
    cleaned_lines: list[str] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Remove leading unordered markdown bullet markers (`- `, `* `, `+ `)
        line = re.sub(r"^[-*+]\s+", "", line)
        cleaned_lines.append(line)
    return re.sub(r"\s+", " ", " ".join(cleaned_lines)).strip()


def _build_snippet(content: str, query_tokens: list[str], max_len: int = 240) -> str:
    """Extract a clean, boundary-aligned excerpt centered near the first matched token."""
    compact = _clean_snippet_text(content)
    if len(compact) <= max_len:
        return compact

    lower_compact = compact.lower()
    hit_pos = -1
    for tok in query_tokens:
        if len(tok) < 2 or tok in _QUERY_STOP_TOKENS:
            continue
        pos = lower_compact.find(tok.replace("_", "-"))
        if pos == -1:
            pos = lower_compact.find(tok)
        if pos != -1:
            hit_pos = pos
            break

    # Start cleanly from index 0 whenever the match is near the beginning (avoids mid-word `…用设备`)
    if hit_pos == -1 or hit_pos < 80:
        start = 0
    else:
        raw_start = max(0, hit_pos - 60)
        # Snap forward to a natural clause/sentence boundary so we never slice mid-word
        boundary_chars = "。！？；，、.!? \t"
        snap = -1
        for idx in range(raw_start, hit_pos):
            if compact[idx] in boundary_chars:
                snap = idx + 1
                break
        start = snap if (snap != -1 and snap <= hit_pos) else raw_start
        while start < len(compact) and compact[start].isspace():
            start += 1

    end = min(len(compact), start + max_len)
    # Avoid cutting an ASCII identifier/number in half at the trailing edge
    if end < len(compact) and compact[end - 1].isascii() and compact[end - 1].isalnum():
        while end > start + max_len // 2 and compact[end - 1].isascii() and compact[end - 1].isalnum():
            end -= 1

    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(compact) else ""
    return f"{prefix}{compact[start:end].strip()}{suffix}"


def search_sop(
    db_path: Path,
    query: str,
    top_k: int = 4,
    category: str | None = None,
) -> list[dict[str, Any]]:
    """Search indexed SOP sections using SQLite FTS5 BM25 ranking."""
    match_expr = _build_fts_match_expression(query)
    if not match_expr:
        return []

    k = max(1, min(int(top_k), 12))
    cat_filter = category.strip() if isinstance(category, str) and category.strip() else None
    query_tokens = tokenize_bilingual(query)

    # Column weights for bm25():
    # (section_id=0, doc_id=2.5, doc_title=4.0, section_title=3.0, tags=3.5, content=1.0, search_tokens=1.5)
    sql = """
        SELECT
            s.section_id,
            s.doc_id,
            s.doc_title,
            s.section_title,
            s.category,
            s.tags,
            s.content,
            s.source_file,
            bm25(sop_sections_fts, 0.0, 2.5, 4.0, 3.0, 3.5, 1.0, 1.5) AS raw_bm25
        FROM sop_sections_fts
        JOIN sop_sections s ON s.section_id = sop_sections_fts.section_id
        WHERE sop_sections_fts MATCH :match_expr
          AND (:category IS NULL OR s.category = :category)
        ORDER BY raw_bm25 ASC, s.section_id ASC
        LIMIT :top_k
    """

    with get_ro_connection(db_path) as conn:
        rows = conn.execute(
            sql,
            {"match_expr": match_expr, "category": cat_filter, "top_k": k},
        ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        # SQLite FTS5 bm25() returns negative scores where more negative = stronger match.
        score = round(abs(float(row["raw_bm25"])), 4)
        content = str(row["content"])
        results.append(
            {
                "section_id": str(row["section_id"]),
                "doc_id": str(row["doc_id"]),
                "doc_title": str(row["doc_title"]),
                "section_title": str(row["section_title"]),
                "category": str(row["category"]),
                "tags": str(row["tags"]),
                "snippet": _build_snippet(content, query_tokens),
                "content": content,
                "score": score,
                "source_file": str(row["source_file"]),
            }
        )
    return results


def list_sops(db_path: Path) -> list[dict[str, Any]]:
    """Return all indexed SOP documents grouped with their section outlines."""
    with get_ro_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT section_id, doc_id, doc_title, section_title, category, tags, content, source_file
            FROM sop_sections
            ORDER BY doc_id ASC, section_id ASC
            """
        ).fetchall()

    docs: dict[str, dict[str, Any]] = {}
    for row in rows:
        doc_id = str(row["doc_id"])
        if doc_id not in docs:
            docs[doc_id] = {
                "doc_id": doc_id,
                "doc_title": str(row["doc_title"]),
                "category": str(row["category"]),
                "tags": [t.strip() for t in str(row["tags"]).split(",") if t.strip()],
                "source_file": str(row["source_file"]),
                "section_count": 0,
                "sections": [],
            }
        docs[doc_id]["sections"].append(
            {
                "section_id": str(row["section_id"]),
                "section_title": str(row["section_title"]),
                "content": str(row["content"]),
            }
        )
        docs[doc_id]["section_count"] += 1

    return list(docs.values())
