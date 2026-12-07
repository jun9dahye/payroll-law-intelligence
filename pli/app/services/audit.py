"""감사 로그 기록 (INSERT ONLY)."""
import json

from flask import has_request_context, request
from flask_login import current_user

from ..extensions import db
from ..models import AuditLog


def _dump(v):
    if v is None:
        return None
    return json.dumps(v, ensure_ascii=False, default=str)


def log(action, entity, entity_id=None, before=None, after=None, actor_id=None):
    """세션에 감사 로그를 추가한다. 호출자 트랜잭션과 함께 커밋된다."""
    if actor_id is None and has_request_context() and current_user and current_user.is_authenticated:
        actor_id = current_user.id
    ip = request.remote_addr if has_request_context() else None
    db.session.add(AuditLog(actor_id=actor_id, action=action, entity=entity, entity_id=entity_id,
                            before_json=_dump(before), after_json=_dump(after), ip=ip))
