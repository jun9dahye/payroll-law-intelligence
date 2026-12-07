"""RAG 키워드 검색 (SQLite FTS5 · BM25).

조문·고시·행정해석을 조/항 단위로 색인하고, AI 호출 시 근거 후보를 찾는다.
"""
import re

from sqlalchemy import text

from ..extensions import db


def index_article(article):
    db.session.execute(text("DELETE FROM rag_fts WHERE source_type='LAW' AND source_id=:i"),
                       {"i": str(article.id)})
    body = f"{article.amendment.title} {article.article_ref}\n{article.text_after or article.text_before}"
    db.session.execute(text("INSERT INTO rag_fts(text, article_ref, source_type, source_id) "
                            "VALUES (:t, :r, 'LAW', :i)"),
                       {"t": body, "r": article.article_ref, "i": str(article.id)})


def search(query, k=5):
    terms = [t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", query or "")][:12]
    if not terms:
        return []
    match = " OR ".join(f'"{t}"' for t in terms)
    rows = db.session.execute(
        text("SELECT source_id, article_ref, text, bm25(rag_fts) AS score FROM rag_fts "
             "WHERE rag_fts MATCH :q ORDER BY score LIMIT :k"), {"q": match, "k": k}).fetchall()
    return [{"article_id": int(r[0]), "article_ref": r[1], "text": r[2], "score": r[3]} for r in rows]
