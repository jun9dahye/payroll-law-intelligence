"""기존 Supabase 마이그레이션 대비 모델 변경분(델타) SQL 생성. 기존 데이터는 지우지 않는다.

사용:
    supabase migration new <이름>
    python scripts/make_supabase_delta.py supabase/migrations/<그 파일>.sql

생성 내용 (모두 멱등: 다시 적용해도 오류 없이 넘어간다)
- 새 테이블: CREATE TABLE IF NOT EXISTS + 색인 + RLS
- 기존 테이블의 새 컬럼: ALTER TABLE ... ADD COLUMN IF NOT EXISTS (NOT NULL 은 기본값이 있을 때만)
- 컬럼 타입 확장(varchar 길이 증가): ALTER COLUMN TYPE
- 바뀐 CHECK 제약(상태값 추가 등): DROP CONSTRAINT IF EXISTS → ADD CONSTRAINT
  (새 값 목록은 기존 값을 모두 포함하도록 모델에서 유지하므로 기존 행이 위반되지 않는다)
"""
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import CheckConstraint, MetaData  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.schema import CreateIndex, CreateTable  # noqa: E402

from app import models  # noqa: E402,F401
from app.extensions import db  # noqa: E402

SCHEMA = os.environ.get("PLI_DB_SCHEMA", "pli")
DIALECT = postgresql.dialect()


def existing_state(sql):
    """기존 마이그레이션 SQL → {테이블: {컬럼: 정의 문자열}}, {제약명: CHECK 본문}."""
    tables, checks = {}, {}
    for m in re.finditer(rf"CREATE TABLE(?: IF NOT EXISTS)? {SCHEMA}\.(\w+) \((.*?)\n\);", sql, re.S):
        cols = {}
        for line in m.group(2).split("\n"):
            line = line.strip().rstrip(",").strip()
            cm = re.match(r"CONSTRAINT (\w+) CHECK \((.*)\)$", line)
            if cm:
                checks[cm.group(1)] = cm.group(2)
            elif line and not line.startswith(("CONSTRAINT", "PRIMARY KEY", "FOREIGN KEY", "UNIQUE")):
                name = line.split(" ", 1)[0]
                cols[name] = line
        tables[m.group(1)] = cols
    for m in re.finditer(rf"ALTER TABLE {SCHEMA}\.(\w+) ADD COLUMN IF NOT EXISTS (\w+) (.*?);", sql):
        tables.setdefault(m.group(1), {})[m.group(2)] = f"{m.group(2)} {m.group(3)}"
    for m in re.finditer(r"ADD CONSTRAINT (\w+) CHECK \((.*)\);", sql):
        checks[m.group(1)] = m.group(2)
    return tables, checks


def _varchar_len(defn):
    m = re.search(r"VARCHAR\((\d+)\)", defn or "")
    return int(m.group(1)) if m else None


def build_delta(sql):
    tables, checks = existing_state(sql)
    md = MetaData()
    for t in db.metadata.sorted_tables:
        t.to_metadata(md, schema=SCHEMA)
    out = ["-- PLI v2 델타 마이그레이션 (scripts/make_supabase_delta.py 로 생성)",
           "-- 기존 테이블·데이터는 삭제하지 않는다. 새 테이블/컬럼 추가와 제약 확장만 수행.", ""]
    new_tables = []
    for t in md.sorted_tables:
        if t.name not in tables:
            ddl = str(CreateTable(t).compile(dialect=DIALECT)).strip()
            out.append(ddl.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1) + ";")
            for ix in sorted(t.indexes, key=lambda i: i.name or ""):
                out.append(str(CreateIndex(ix).compile(dialect=DIALECT)).strip()
                           .replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)
                           .replace("CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", 1) + ";")
            out.append("")
            new_tables.append(t.name)
            continue
        have = tables[t.name]
        for c in t.columns:
            ctype = c.type.compile(dialect=DIALECT)
            if c.name not in have:
                default = ""
                if c.server_default is not None:
                    default = f" DEFAULT {c.server_default.arg}"
                elif c.default is not None and getattr(c.default, "is_scalar", False):
                    v = c.default.arg
                    default = f" DEFAULT {v}" if isinstance(v, (int, float)) else f" DEFAULT '{v}'"
                nn = " NOT NULL" if (not c.nullable and default) else ""
                out.append(f"ALTER TABLE {SCHEMA}.{t.name} ADD COLUMN IF NOT EXISTS {c.name} {ctype}{default}{nn};")
                if c.foreign_keys:
                    fk = next(iter(c.foreign_keys))
                    out.append(f"DO $$ BEGIN ALTER TABLE {SCHEMA}.{t.name} ADD CONSTRAINT fk_{t.name}_{c.name} "
                               f"FOREIGN KEY ({c.name}) REFERENCES {SCHEMA}.{fk.column.table.name} ({fk.column.name}); "
                               f"EXCEPTION WHEN duplicate_object THEN NULL; END $$;")
            else:
                old_len, new_len = _varchar_len(have[c.name]), _varchar_len(ctype)
                if old_len and new_len and new_len > old_len:
                    out.append(f"ALTER TABLE {SCHEMA}.{t.name} ALTER COLUMN {c.name} TYPE {ctype};")
        for ix in sorted(t.indexes, key=lambda i: i.name or ""):
            if any(col.name not in have for col in ix.columns):
                out.append(str(CreateIndex(ix).compile(dialect=DIALECT)).strip()
                           .replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)
                           .replace("CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", 1) + ";")
        for con in t.constraints:
            if isinstance(con, CheckConstraint) and con.name:
                body = str(con.sqltext.compile(dialect=DIALECT, compile_kwargs={"literal_binds": True}))
                if checks.get(con.name) != body:
                    out.append(f"ALTER TABLE {SCHEMA}.{t.name} DROP CONSTRAINT IF EXISTS {con.name};")
                    out.append(f"ALTER TABLE {SCHEMA}.{t.name} ADD CONSTRAINT {con.name} CHECK ({body});")
    out.append("")
    out.append("-- RLS: 새 테이블도 정책 없음 = anon/authenticated 접근 불가")
    for name in new_tables:
        out.append(f"alter table {SCHEMA}.{name} enable row level security;")
    out.append(f"revoke all on all tables in schema {SCHEMA} from anon, authenticated;")
    out.append(f"revoke all on all sequences in schema {SCHEMA} from anon, authenticated;")
    return "\n".join(out) + "\n", new_tables


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/make_supabase_delta.py <migration.sql>")
    target = Path(sys.argv[1]).resolve()
    prev = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "supabase" / "migrations").glob("*.sql"))
                     if p.resolve() != target)
    sql, new_tables = build_delta(prev)
    target.write_text(sql, encoding="utf-8")
    print(f"written: {target} (new tables: {len(new_tables)})")
