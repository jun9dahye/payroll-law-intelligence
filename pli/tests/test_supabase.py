"""Supabase(PostgreSQL) 설정 점검: 마이그레이션-모델 일치, URL 변환."""
import importlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_migration_covers_every_model_table():
    from app.extensions import db
    sql = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "supabase" / "migrations").glob("*.sql")))
    for t in db.metadata.sorted_tables:
        assert (f"CREATE TABLE pli.{t.name} (" in sql or f"CREATE TABLE IF NOT EXISTS pli.{t.name} (" in sql), t.name
        for c in t.columns:
            assert (f"\t{c.name} " in sql or f"ALTER TABLE pli.{t.name} ADD COLUMN IF NOT EXISTS {c.name} " in sql), \
                f"{t.name}.{c.name} 이 마이그레이션에 없음 — 새 마이그레이션 필요"
    for con in ("ck_amend_stage", "ck_impact_verdict", "ck_action_status"):  # 확장된 상태값 반영 확인
        assert f"ADD CONSTRAINT {con} CHECK" in sql, con
    assert "audit_no_update_delete" in sql and "enable row level security" in sql


def test_database_url_conversion(monkeypatch):
    from app import config
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host:5432/postgres")
    assert config._database_url() == "postgresql+psycopg://u:p@host:5432/postgres"
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@host/db")
    assert config._database_url().startswith("postgresql+psycopg://")
    monkeypatch.delenv("DATABASE_URL")
    assert config._database_url().startswith("sqlite:///")
    importlib.reload(config)
