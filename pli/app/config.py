import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _database_url():
    """DATABASE_URL 이 없으면 로컬 SQLite. Supabase(PostgreSQL) URL 은 psycopg3 드라이버로 맞춘다."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        return f"sqlite:///{(BASE_DIR / 'instance' / 'pli.db').as_posix()}"
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-secret-change-me")
    SQLALCHEMY_DATABASE_URI = _database_url()
    DB_SCHEMA = os.environ.get("PLI_DB_SCHEMA", "pli")
    SQLALCHEMY_ENGINE_OPTIONS = (
        {"connect_args": {"timeout": 5}} if SQLALCHEMY_DATABASE_URI.startswith("sqlite")
        else {"pool_pre_ping": True, "pool_recycle": 300, "pool_size": 5, "max_overflow": 5,
              "connect_args": {"connect_timeout": 10, "sslmode": "require"}}
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    UPLOAD_DIR = BASE_DIR / "uploads"
    EXPORT_DIR = BASE_DIR / "exports"
    MAX_CONTENT_LENGTH = 20 * 1024 * 1024  # 20MB
    ALLOWED_UPLOADS = {".xlsx", ".pdf", ".docx", ".png", ".jpg", ".jpeg"}
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    WTF_CSRF_TIME_LIMIT = None

    AI_MODE = os.environ.get("PLI_AI_MODE", "auto")  # auto | claude | offline
    AI_MODEL = os.environ.get("PLI_AI_MODEL", "claude-opus-5-5")
    AI_EFFORT = os.environ.get("PLI_AI_EFFORT", "medium")
    AI_CONFIDENCE_MIN = 0.7
    LAW_API_OC = os.environ.get("LAW_API_OC", "")
    SCHEDULER = os.environ.get("PLI_SCHEDULER", "0") == "1"
    LOGIN_MAX_FAIL = 5


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False
    AI_MODE = "offline"
    SCHEDULER = False
