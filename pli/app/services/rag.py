"""RAG 키워드 검색.

조문·고시·행정해석을 조/항 단위로 rag_fts 에 색인하고, AI 호출 시 근거 후보를 찾는다.
- SQLite: FTS5 가상 테이블 + BM25 (점수가 낮을수록 관련도 높음)
- PostgreSQL(Supabase): tsvector(simple) + GIN 색인 + ts_rank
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
    # 한글·영문·숫자 2자 이상만 남겨 질의 문법 주입을 막는다
    terms = [t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", query or "")][:12]
    if not terms:
        return []
    if db.engine.dialect.name == "postgresql":
        sql = ("SELECT source_id, article_ref, text, ts_rank(tsv, q) AS score "
               "FROM rag_fts, to_tsquery('simple', :q) q WHERE tsv @@ q ORDER BY score DESC LIMIT :k")
        match = " | ".join(f"{t}:*" for t in terms)
    else:
        sql = ("SELECT source_id, article_ref, text, bm25(rag_fts) AS score FROM rag_fts "
               "WHERE rag_fts MATCH :q ORDER BY score LIMIT :k")
        match = " OR ".join(f'"{t}"' for t in terms)
    rows = db.session.execute(text(sql), {"q": match, "k": k}).fetchall()
    return [{"article_id": int(r[0]), "article_ref": r[1], "text": r[2], "score": float(r[3])} for r in rows]
