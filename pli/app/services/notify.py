"""시스템 내 알림: 시행 D-30/14/7, 급여 지급 D-5, 조치 기한 경과."""
from datetime import date

from ..extensions import db
from ..models import ActionItem, AppMeta, LawAmendment, Notification, User
from .dates import days_until


def unread_count(user):
    return Notification.query.filter_by(user_id=user.id, is_read=0).count()


def _add(user_id, typ, msg, link, key):
    if Notification.query.filter_by(user_id=user_id, dedup_key=key).first():
        return 0
    db.session.add(Notification(user_id=user_id, type=typ, message=msg[:300], link=link, dedup_key=key))
    return 1


def generate(today=None):
    today = today or date.today()
    n = 0
    staff = User.query.filter(User.role.in_(("ADMIN", "CONSULTANT", "REVIEWER")), User.is_active_flag == 1).all()
    for am in LawAmendment.query.filter(LawAmendment.effective_on >= today.isoformat()).all():
        left = days_until(am.effective_on, today)
        for mark in (30, 14, 7):
            if left == mark or (mark == 7 and 0 <= left < 7):
                for u in staff:
                    n += _add(u.id, "EFFECTIVE", f"[시행 D-{left}] {am.title} ({am.effective_on})",
                              f"/laws/{am.id}", f"eff-{am.id}-{mark}")
    open_actions = ActionItem.query.filter(ActionItem.status != "VERIFIED").all()
    for a in open_actions:
        uid = a.assignee_id
        if not uid:
            continue
        pay = a.impact.first_pay_date
        left = days_until(pay, today)
        if left is not None and 0 <= left <= 5 and a.impact.verdict in ("CHANGE_REQUIRED", "NEEDS_EXPERT"):
            n += _add(uid, "PAYDAY", f"[급여 D-{left}] {a.client.name} · {a.impact.change_item.description} 미조치",
                      f"/actions/{a.id}", f"pay-{a.id}")
        dl = days_until(a.due_on, today)
        if dl is not None and dl < 0:
            n += _add(uid, "OVERDUE", f"[기한 경과 {-dl}일] {a.client.name} · {a.impact.change_item.description}",
                      f"/actions/{a.id}", f"overdue-{a.id}-{a.due_on}")
    meta = db.session.get(AppMeta, "notify_last_run") or AppMeta(key="notify_last_run")
    meta.value = today.isoformat()
    db.session.add(meta)
    db.session.commit()
    return n


def generate_if_due():
    meta = db.session.get(AppMeta, "notify_last_run")
    if not meta or meta.value != date.today().isoformat():
        return generate()
    return 0
