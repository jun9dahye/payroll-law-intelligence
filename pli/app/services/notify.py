"""시스템 내 알림.

유형: 신규 법령, 담당 고객사 영향, 시행 D-30/14/7/1, 급여 마감·지급 임박, 검토 요청·반려, 기한 초과,
ERP 변경 오류, 재검토, 수집 결과. 중복은 (사용자, dedup_key) 고유 제약으로 막고, 사용자가 유형별 수신을 끌 수 있다.
외부(메일·메신저) 발송은 하지 않는다.
"""
import calendar
from datetime import date

from ..extensions import db
from ..models import ActionItem, AppMeta, Client, LawAmendment, Notification, NotificationPref, User
from .dates import days_until

EFFECTIVE_MARKS = (30, 14, 7, 1)
OPEN_STATES_EXCLUDE = ("VERIFIED",)


def unread_count(user):
    return Notification.query.filter_by(user_id=user.id, is_read=0).count()


def enabled(user_id, typ):
    p = db.session.get(NotificationPref, (user_id, typ))
    return p is None or bool(p.enabled)


def add(user_id, typ, msg, link, key):
    """알림 1건 추가. 수신 거부 유형이거나 이미 같은 키가 있으면 0."""
    if not user_id or not enabled(user_id, typ):
        return 0
    if Notification.query.filter_by(user_id=user_id, dedup_key=key[:120]).first():
        return 0
    for obj in db.session.new:  # 같은 트랜잭션에서 아직 flush 전인 중복
        if isinstance(obj, Notification) and obj.user_id == user_id and obj.dedup_key == key[:120]:
            return 0
    db.session.add(Notification(user_id=user_id, type=typ, message=msg[:300], link=link, dedup_key=key[:120]))
    return 1


def staff():
    return User.query.filter(User.role.in_(("ADMIN", "CONSULTANT", "REVIEWER")), User.is_active_flag == 1).all()


def reviewers():
    return User.query.filter(User.role.in_(("ADMIN", "REVIEWER")), User.is_active_flag == 1).all()


def close_date(client, today):
    if not client.close_day:
        return None
    day = min(client.close_day, calendar.monthrange(today.year, today.month)[1])
    d = date(today.year, today.month, day)
    if d < today:
        y, m = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        d = date(y, m, min(client.close_day, calendar.monthrange(y, m)[1]))
    return d


def generate(today=None):
    today = today or date.today()
    n = 0
    people = staff()
    for am in LawAmendment.query.filter(LawAmendment.effective_on >= today.isoformat()).all():
        left = days_until(am.effective_on, today)
        if left in EFFECTIVE_MARKS:
            for u in people:
                n += add(u.id, "EFFECTIVE", f"[시행 D-{left}] {am.title} ({am.effective_on})",
                         f"/laws/{am.id}", f"eff-{am.id}-{left}")
    open_actions = ActionItem.query.filter(ActionItem.status.notin_(OPEN_STATES_EXCLUDE)).all()
    for a in open_actions:
        uid = a.assignee_id
        if not uid:
            continue
        pay = a.impact.first_pay_date
        left = days_until(pay, today)
        if left is not None and 0 <= left <= 5 and a.impact.verdict in ("CHANGE_REQUIRED", "NEEDS_EXPERT",
                                                                        "INSUFFICIENT_INFO"):
            n += add(uid, "PAYDAY", f"[급여 D-{left}] {a.client.name} · {a.impact.change_item.description} 미조치",
                     f"/actions/{a.id}", f"pay-{a.id}")
        dl = days_until(a.due_on, today)
        if dl is not None and dl < 0:
            n += add(uid, "OVERDUE", f"[기한 경과 {-dl}일] {a.client.name} · {a.impact.change_item.description}",
                     f"/actions/{a.id}", f"overdue-{a.id}-{a.due_on}")
    # 급여 마감일 임박(3일 이내) + 미완료 조치가 있는 고객사
    for c in Client.query.filter(Client.is_active == 1).all():
        cd = close_date(c, today)
        if not cd:
            continue
        left = (cd - today).days
        pending = [a for a in open_actions if a.client_id == c.id
                   and a.impact.verdict in ("CHANGE_REQUIRED", "CHANGE_RECOMMENDED")]
        if 0 <= left <= 3 and pending:
            for asg in c.assignments:
                n += add(asg.user_id, "CLOSE", f"[급여 마감 D-{left}] {c.name} · 미완료 조치 {len(pending)}건",
                         f"/actions/?client={c.id}", f"close-{c.id}-{cd.isoformat()}")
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
