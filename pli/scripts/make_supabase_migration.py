"""SQLAlchemy 모델 → Supabase(PostgreSQL) 마이그레이션 SQL 생성.

사용:
    supabase migration new <이름>          # 빈 파일 생성 (CLI 가 파일명을 정한다)
    python scripts/make_supabase_migration.py supabase/migrations/<그 파일>.sql

- 모든 테이블을 전용 스키마(기본 pli)에 만든다. 같은 프로젝트의 public 스키마(다른 앱)와 섞이지 않는다.
- 감사 로그 INSERT ONLY 트리거와 RAG 전문 검색 색인을 함께 만든다.
- RLS 를 켜고 anon/authenticated 권한을 막는다. 앱은 DB 소유자 계정으로 직접 접속한다.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import MetaData  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.schema import CreateIndex, CreateTable  # noqa: E402

from app import models  # noqa: E402,F401  (모델 등록)
from app.extensions import db  # noqa: E402

SCHEMA = os.environ.get("PLI_DB_SCHEMA", "pli")


def build_sql():
    dialect = postgresql.dialect()
    md = MetaData()
    for t in db.metadata.sorted_tables:
        t.to_metadata(md, schema=SCHEMA)
    tables = md.sorted_tables

    out = [
        "-- Payroll Law Intelligence (PLI) 스키마",
        "-- scripts/make_supabase_migration.py 로 생성. 모델을 바꾸면 새 마이그레이션을 만들 것.",
        f"create schema if not exists {SCHEMA};",
        f"revoke all on schema {SCHEMA} from public, anon, authenticated;",
        "",
    ]
    for t in tables:
        out.append(str(CreateTable(t).compile(dialect=dialect)).strip() + ";")
        for ix in sorted(t.indexes, key=lambda i: i.name or ""):
            out.append(str(CreateIndex(ix).compile(dialect=dialect)).strip() + ";")
        out.append("")

    out.append(f"set search_path to {SCHEMA};")
    for ddl in models.POSTGRES_DDL:
        if ddl.startswith("DROP TRIGGER IF EXISTS"):
            continue  # 새 스키마라 불필요
        out.append(ddl.strip() + ";")
    out.append("")

    out.append("-- RLS: 정책 없음 = anon/authenticated 접근 불가 (pli 스키마는 Data API 에도 노출하지 않음)")
    for name in [t.name for t in tables] + ["rag_fts"]:
        out.append(f"alter table {SCHEMA}.{name} enable row level security;")
    out.append(f"revoke all on all tables in schema {SCHEMA} from anon, authenticated;")
    out.append(f"revoke all on all sequences in schema {SCHEMA} from anon, authenticated;")
    out.append("reset search_path;")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/make_supabase_migration.py <migration.sql>")
    Path(sys.argv[1]).write_text(build_sql(), encoding="utf-8")
    print(f"written: {sys.argv[1]}")
