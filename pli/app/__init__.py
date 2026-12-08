"""Payroll Law Intelligence (PLI) - Flask 애플리케이션 팩토리."""
import os
import sqlite3
from datetime import date

from dotenv import load_dotenv
from flask import Flask
from sqlalchemy import event
from sqlalchemy.engine import Engine

from .config import Config
from .extensions import csrf, db, login_manager

load_dotenv()


@event.listens_for(Engine, "connect")
def _on_connect(dbapi_conn, _record):
    if isinstance(dbapi_conn, sqlite3.Connection):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()
    elif type(dbapi_conn).__module__.startswith("psycopg"):
        # Supabase: 다른 앱과 테이블이 섞이지 않도록 전용 스키마(pli)를 기본 경로로 쓴다
        schema = Config.DB_SCHEMA
        cur = dbapi_conn.cursor()
        cur.execute(f'SET search_path TO "{schema}", public')
        cur.close()
        dbapi_conn.commit()  # 풀 반환 시 rollback 으로 설정이 풀리지 않게 확정


def create_app(config_object=Config):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(config_object)
    for d in (app.config["UPLOAD_DIR"], app.config["EXPORT_DIR"]):
        d.mkdir(parents=True, exist_ok=True)
    os.makedirs(app.instance_path, exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)

    from . import models  # noqa: F401

    @login_manager.user_loader
    def load_user(uid):
        return db.session.get(models.User, int(uid))

    from .views import register_blueprints
    register_blueprints(app)

    from .cli import register_cli
    register_cli(app)

    from .filters import register_filters
    register_filters(app)

    with app.app_context():
        from sqlalchemy import inspect
        from . import migrate
        fresh = not inspect(db.engine).has_table("users")
        db.create_all()
        migrate.run(fresh)
        models.install_db_extras()
        if not app.config.get("TESTING"):
            from .services.jobs import recover
            recover()
            _guard_production(app)

    from datetime import timedelta
    app.permanent_session_lifetime = timedelta(hours=int(os.environ.get("PLI_SESSION_HOURS", "8")))

    @app.context_processor
    def inject_globals():
        from flask_login import current_user
        from .services.notify import unread_count
        return {
            "today": date.today().isoformat(),
            "unread_notifications": unread_count(current_user) if current_user.is_authenticated else 0,
            "M": models,
        }

    if app.config.get("SCHEDULER") and not app.config.get("TESTING"):
        from .services.scheduler import start_scheduler
        start_scheduler(app)

    return app


def _guard_production(app):
    """운영 환경(PLI_ENV=production) 기본값 사용 차단."""
    if os.environ.get("PLI_ENV", "development").lower() != "production":
        return
    if app.config["SECRET_KEY"] in ("", "dev-only-secret-change-me"):
        raise RuntimeError("운영 환경에서는 SECRET_KEY 를 반드시 설정해야 합니다(.env).")
    app.config["SESSION_COOKIE_SECURE"] = True
