"""Payroll Law Intelligence (PLI) - Flask 애플리케이션 팩토리."""
import os
from datetime import date

from dotenv import load_dotenv
from flask import Flask
from sqlalchemy import event
from sqlalchemy.engine import Engine

from .config import Config
from .extensions import csrf, db, login_manager

load_dotenv()


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_conn, _record):
    try:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()
    except Exception:  # 다른 DB 엔진일 때
        pass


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
        db.create_all()
        if db.engine.dialect.name == "sqlite":
            models.install_sqlite_extras()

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
