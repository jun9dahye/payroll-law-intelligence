from collections import Counter, defaultdict
from datetime import date, timedelta

from flask import Blueprint, render_template
from flask_login import current_user, login_required

from ..models import ActionItem, Client, Communication, ErpVerification, ImpactResult, LawAmendment, User
from ..security import visible_client_ids, visible_clients_query
from ..services.notify import generate_if_due

bp = Blueprint("dashboard", __name__)


def summary(user):
    today = date.today()
    ids = visible_client_ids(user)
    acts = ActionItem.query
    if ids is not None:
        acts = acts.filter(ActionItem.client_id.in_(ids or {-1}))
    acts = acts.all()
    ams = LawAmendment.query.all()
    week_ago = (today - timedelta(days=7)).isoformat()
    upcoming = {n: [a for a in ams if a.effective_on and today.isoformat() <= a.effective_on <=
                    (today + timedelta(days=n)).isoformat()] for n in (30, 60, 90)}
    open_acts = [a for a in acts if a.status != "VERIFIED"]
    affecting = [a for a in acts if a.impact.verdict in ("CHANGE_REQUIRED", "CHANGE_RECOMMENDED", "NEEDS_EXPERT", "INSUFFICIENT_INFO")]
    overdue = [a for a in open_acts if a.due_on and a.due_on < today.isoformat()]
    by_client = defaultdict(lambda: [0, 0])
    for a in affecting:
        by_client[a.client.name][1] += 1
        if a.status == "VERIFIED":
            by_client[a.client.name][0] += 1
    by_user = defaultdict(Counter)
    for a in acts:
        by_user[a.assignee.name if a.assignee else "미지정"][a.status] += 1
    # 영향 분류(최신 프로필 버전 결과 기준)
    rq = ImpactResult.query.join(Client, Client.id == ImpactResult.client_id).filter(
        ImpactResult.profile_version == Client.version_no)
    if ids is not None:
        rq = rq.filter(ImpactResult.client_id.in_(ids or {-1}))
    latest = rq.all()
    categories = Counter(r.category for r in latest)
    stale = sum(1 for r in latest if r.stale)
    # ERP 검증: 고객사별 최신 검증의 불일치 항목 수
    vq = ErpVerification.query
    if ids is not None:
        vq = vq.filter(ErpVerification.client_id.in_(ids or {-1}))
    last_v = {}
    for v in vq.order_by(ErpVerification.id).all():
        last_v[(v.client_id, v.kind)] = v
    erp_errors = sum(sum(1 for i in v.items if i.result in ("NOT_APPLIED", "WRONG_VALUE", "DATE_MISMATCH"))
                     for v in last_v.values())
    cq = Communication.query.filter_by(status="SENT_MANUAL", reply_status="NONE")
    if ids is not None:
        cq = cq.filter(Communication.client_id.in_(ids or {-1}))
    # 7일 이내 급여 마감(고객사 프로필의 마감일 기준)
    closing = []
    for c in (Client.query.filter(Client.id.in_(ids or {-1})) if ids is not None else Client.query).all():
        if not c.close_day:
            continue
        for k in range(8):
            d = today + timedelta(days=k)
            if d.day == min(c.close_day, 28 if d.month == 2 else 30 if d.month in (4, 6, 9, 11) else 31):
                closing.append((d.isoformat(), c))
                break
    return {
        "categories": categories,
        "stale": stale,
        "erp_errors": erp_errors,
        "awaiting_reply": cq.count(),
        "closing": sorted(closing, key=lambda x: x[0]),
        "new_count": sum(1 for a in ams if a.review_status == "NEW" or (a.created_at or "") >= week_ago),
        "upcoming": upcoming,
        "affected_clients": len({a.client_id for a in affecting}),
        "change_required": sum(1 for a in open_acts if a.impact.verdict == "CHANGE_REQUIRED"),
        "overdue": overdue,
        "top_open": sorted([a for a in open_acts if a.impact.verdict != "NOT_APPLICABLE"
                            and a.impact.verdict != "COMPLIANT"],
                           key=lambda a: ("HML".index(a.impact.priority or "M"), a.due_on or "9999"))[:10],
        "by_client": sorted(((k, v[0], v[1], round(v[0] * 100 / v[1]) if v[1] else 100)
                             for k, v in by_client.items()), key=lambda r: r[3]),
        "by_user": {k: dict(v) for k, v in by_user.items()},
        "timeline": sorted([a for a in ams if a.effective_on and a.effective_on >= (today - timedelta(days=30)).isoformat()],
                           key=lambda a: a.effective_on)[:12],
    }


@bp.route("/")
@login_required
def index():
    generate_if_due()
    s = summary(current_user)
    clients = visible_clients_query(current_user).all()
    return render_template("dashboard.html", s=s, clients=clients, users=User.query.all())
