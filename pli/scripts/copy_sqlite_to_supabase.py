"""로컬 SQLite(instance/pli.db) 데이터를 Supabase(PostgreSQL) pli 스키마로 옮긴다.

사용 (pli 폴더에서, .env 에 DATABASE_URL 설정 후):
    python scripts/copy_sqlite_to_supabase.py            # 점검만(대상 상태·건수 출력, 쓰지 않음)
    python scripts/copy_sqlite_to_supabase.py --apply    # 실제 복사

안전장치
- 대상 pli 스키마에 업무 데이터가 이미 있으면 중단한다(덮어쓰기·삭제하지 않음).
  앱 시작 시 자동 생성되는 메타 행(app_meta, collect_sources, jobs)만 비우고 원본 값으로 채운다.
- 전체를 한 트랜잭션으로 넣는다. 중간에 실패하면 아무것도 남지 않는다.
- id 시퀀스를 원본 최댓값으로 맞추고, 조문 검색 색인(rag_fts)도 옮긴다.
- 접속 정보(비밀번호)는 화면·파일에 출력하지 않는다.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, func, select, text  # noqa: E402

AUTO_TABLES = {"app_meta", "collect_sources", "jobs"}  # 앱 시작 시 생길 수 있는 행


def main(apply):
    if not os.environ.get("DATABASE_URL") and not (ROOT / ".env").exists():
        sys.exit("DATABASE_URL 이 없습니다. pli/.env 에 Supabase 접속 주소를 넣으세요.")
    from app import create_app
    from app.extensions import db
    app = create_app()
    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
        sys.exit("DATABASE_URL 이 설정되지 않아 대상이 SQLite 입니다. pli/.env 에 DATABASE_URL 을 넣으세요.")
    src_path = ROOT / "instance" / "pli.db"
    src = create_engine(f"sqlite:///{src_path}")
    with app.app_context():
        tables = db.metadata.sorted_tables
        plan, blockers = [], []
        with src.connect() as s:
            for t in tables:
                n_src = s.execute(select(func.count()).select_from(t)).scalar()
                n_dst = db.session.execute(select(func.count()).select_from(t)).scalar()
                plan.append((t, n_src, n_dst))
                if n_dst and t.name not in AUTO_TABLES:
                    blockers.append(f"{t.name}({n_dst}행)")
            n_rag = s.execute(text("SELECT count(*) FROM rag_fts")).scalar()
        print(f"원본: {src_path.name} · 대상: PostgreSQL 스키마 {app.config['DB_SCHEMA']}")
        print(f"복사 대상 테이블 {sum(1 for p in plan if p[1])}개, 행 {sum(p[1] for p in plan):,}개, 검색 색인 {n_rag:,}개")
        if blockers:
            sys.exit("대상에 이미 업무 데이터가 있어 중단합니다(덮어쓰지 않음): " + ", ".join(blockers))
        if not apply:
            print("점검만 했습니다. 실제 복사는 --apply 를 붙여 실행하세요.")
            return
        try:
            with src.connect() as s:
                for t, n_src, n_dst in plan:
                    if n_dst:
                        db.session.execute(t.delete())
                    if not n_src:
                        continue
                    order = [c for c in t.primary_key.columns]
                    rows = [dict(r._mapping) for r in s.execute(select(t).order_by(*order))]
                    for i in range(0, len(rows), 500):
                        db.session.execute(t.insert(), rows[i:i + 500])
                # rag_fts (PostgreSQL 은 id·tsv 가 자동 생성)
                db.session.execute(text("DELETE FROM rag_fts"))
                rag = [dict(r._mapping) for r in s.execute(
                    text("SELECT text, article_ref, source_type, source_id FROM rag_fts"))]
                for i in range(0, len(rag), 500):
                    db.session.execute(text("INSERT INTO rag_fts(text, article_ref, source_type, source_id) "
                                            "VALUES (:text, :article_ref, :source_type, :source_id)"), rag[i:i + 500])
            # 시퀀스 맞추기
            for t, n_src, _ in plan:
                pk = list(t.primary_key.columns)
                if len(pk) == 1 and pk[0].name == "id" and pk[0].autoincrement in (True, "auto"):
                    db.session.execute(text(
                        f"SELECT setval(pg_get_serial_sequence('{t.name}', 'id'), "
                        f"COALESCE((SELECT max(id) FROM {t.name}), 1), (SELECT max(id) FROM {t.name}) IS NOT NULL)"))
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        # 검증
        bad = []
        for t, n_src, _ in plan:
            n = db.session.execute(select(func.count()).select_from(t)).scalar()
            if n != n_src:
                bad.append(f"{t.name}: 원본 {n_src} ≠ 대상 {n}")
        n = db.session.execute(text("SELECT count(*) FROM rag_fts")).scalar()
        if n != n_rag:
            bad.append(f"rag_fts: 원본 {n_rag} ≠ 대상 {n}")
        print("복사 완료. 건수 검증: " + ("모두 일치" if not bad else "불일치 → " + "; ".join(bad)))


if __name__ == "__main__":
    os.environ.setdefault("PLI_SCHEDULER", "0")  # 복사 중 스케줄러가 돌지 않도록
    main("--apply" in sys.argv)
