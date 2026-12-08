"""스키마 마이그레이션 (기존 데이터 보존).

- 새 테이블: create_all 이 만든다.
- 새 컬럼: 모델과 DB를 비교해 ALTER TABLE ADD COLUMN (SQLite·PostgreSQL 공통).
- CHECK 제약 변경(진행 단계·판정·조치 상태 확장):
    SQLite  → 공식 12단계 절차로 테이블 재작성 (새 테이블 생성 → 복사 → 교체), 외래키 검사
    Postgres → DROP CONSTRAINT / ADD CONSTRAINT
- 적용 버전은 app_meta.schema_version 에 기록한다. Supabase 는 같은 내용을
  supabase/migrations 파일로도 관리한다 (scripts/make_supabase_migration.py --delta).
"""
import logging

from sqlalchemy import MetaData, inspect, text
from sqlalchemy.schema import CheckConstraint, CreateIndex, CreateTable

from .extensions import db

LATEST = 2
REBUILD_TABLES = ("law_amendments", "impact_results", "action_items")  # v2: CHECK 허용값 확장
log = logging.getLogger("pli.migrate")


def _meta_get():
    from .models import AppMeta
    row = db.session.get(AppMeta, "schema_version")
    return int(row.value) if row and row.value else None


def _meta_set(v):
    from .models import AppMeta
    row = db.session.get(AppMeta, "schema_version") or AppMeta(key="schema_version")
    row.value = str(v)
    db.session.add(row)
    db.session.commit()


def missing_columns():
    """[(table, column)] 모델에는 있고 DB에는 없는 컬럼."""
    insp = inspect(db.engine)
    out = []
    for t in db.metadata.sorted_tables:
        if not insp.has_table(t.name):
            continue
        have = {c["name"] for c in insp.get_columns(t.name)}
        out += [(t, c) for c in t.columns if c.name not in have]
    return out


def add_missing_columns():
    dialect = db.engine.dialect
    added = []
    for t, c in missing_columns():
        ctype = c.type.compile(dialect=dialect)
        default = ""
        if c.default is not None and getattr(c.default, "is_scalar", False):
            v = c.default.arg
            default = f" DEFAULT {v}" if isinstance(v, (int, float)) else f" DEFAULT '{v}'"
        ine = " IF NOT EXISTS" if dialect.name == "postgresql" else ""
        db.session.execute(text(f'ALTER TABLE "{t.name}" ADD COLUMN{ine} "{c.name}" {ctype}{default}'))
        added.append(f"{t.name}.{c.name}")
    db.session.commit()
    return added


def _rebuild_sqlite(table):
    """SQLite: 새 정의로 테이블을 다시 만들고 데이터를 옮긴다 (https://sqlite.org/lang_altertable.html 12단계)."""
    tmp = f"_new_{table.name}"
    md = MetaData()  # 외래키 대상 해석을 위해 다른 테이블 정의도 함께 복사
    for other in db.metadata.sorted_tables:
        if other.name != table.name:
            other.to_metadata(md)
    new_t = table.to_metadata(md, name=tmp)
    have = [c["name"] for c in inspect(db.engine).get_columns(table.name)]
    cols = ", ".join(f'"{c.name}"' for c in table.columns if c.name in have)
    raw = db.engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("PRAGMA foreign_keys=OFF")
        cur.execute("BEGIN")
        cur.execute(str(CreateTable(new_t).compile(dialect=db.engine.dialect)))
        cur.execute(f'INSERT INTO "{tmp}" ({cols}) SELECT {cols} FROM "{table.name}"')
        cur.execute(f'DROP TABLE "{table.name}"')
        cur.execute(f'ALTER TABLE "{tmp}" RENAME TO "{table.name}"')
        for ix in table.indexes:
            cur.execute(str(CreateIndex(ix).compile(dialect=db.engine.dialect)))
        bad = cur.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"외래키 검사 실패: {bad[:3]}")
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        cur = raw.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        raw.close()


def _replace_checks_pg(table):
    for con in table.constraints:
        if isinstance(con, CheckConstraint) and con.name:
            sql = str(con.sqltext.compile(dialect=db.engine.dialect, compile_kwargs={"literal_binds": True}))
            db.session.execute(text(f'ALTER TABLE "{table.name}" DROP CONSTRAINT IF EXISTS "{con.name}"'))
            db.session.execute(text(f'ALTER TABLE "{table.name}" ADD CONSTRAINT "{con.name}" CHECK ({sql})'))
    db.session.commit()


def upgrade_to_2():
    added = add_missing_columns()
    for name in REBUILD_TABLES:
        t = db.metadata.tables[name]
        if db.engine.dialect.name == "sqlite":
            _rebuild_sqlite(t)
        elif db.engine.dialect.name == "postgresql":
            _replace_checks_pg(t)
    return added


def run(fresh):
    """create_all 직후 호출. fresh=True 면 최신 스키마로 새로 만든 DB."""
    if fresh:
        _meta_set(LATEST)
        return []
    cur = _meta_get() or 1
    done = []
    if cur < 2:
        done += upgrade_to_2()
        _meta_set(2)
        log.warning("PLI 스키마를 v2 로 올렸습니다: 추가 컬럼 %d개, CHECK 확장 %s", len(done), REBUILD_TABLES)
    else:
        done += add_missing_columns()  # 안전장치: 이후 추가된 컬럼
    return done
