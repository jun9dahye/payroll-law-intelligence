"""권한 검사 헬퍼: 역할 + 고객사 배정 기반 접근 제어."""
from functools import wraps

from flask import abort, request
from flask_login import current_user, login_required

from .extensions import db
from .models import Client, ClientAssignment


def role_required(*roles):
    def deco(fn):
        @wraps(fn)
        @login_required
        def wrapper(*a, **kw):
            if not current_user.has_role(*roles):
                from .services.audit import log
                log("DENIED", request.endpoint or "?", None, after={"path": request.path})
                db.session.commit()
                abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco


def sees_all_clients(user):
    return user.has_role("ADMIN", "REVIEWER", "VIEWER")


def visible_client_ids(user):
    if sees_all_clients(user):
        return None  # 제한 없음
    rows = db.session.query(ClientAssignment.client_id).filter_by(user_id=user.id).all()
    return {r[0] for r in rows}


def visible_clients_query(user):
    q = Client.query.filter(Client.is_active == 1)
    ids = visible_client_ids(user)
    if ids is not None:
        q = q.filter(Client.id.in_(ids or {-1}))
    return q.order_by(Client.name)


def can_access_client(user, client_id):
    ids = visible_client_ids(user)
    return ids is None or client_id in ids


def can_edit_client(user, client_id):
    if user.has_role("ADMIN"):
        return True
    if user.has_role("CONSULTANT"):
        return can_access_client(user, client_id)
    return False


def require_client(client_id, edit=False):
    """고객사 접근 검사. 비배정 고객사 접근 시 403 + 감사 로그."""
    client = db.session.get(Client, client_id) or abort(404)
    ok = can_edit_client(current_user, client_id) if edit else can_access_client(current_user, client_id)
    if not ok:
        from .services.audit import log
        log("DENIED", "client", client_id, after={"path": request.path, "edit": edit})
        db.session.commit()
        abort(403)
    return client
