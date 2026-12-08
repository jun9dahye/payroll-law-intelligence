"""일정 캘린더: 법령 시행일 · 급여 지급일 · 급여 마감일 · 조치 기한 · 안내 예정일 (월/주/목록)."""
import calendar as pycal
from datetime import date, timedelta

from flask import Blueprint, render_template, request
from flask_login import current_user, login_required

from ..models import ActionItem, Communication, LawAmendment, User
from ..security import visible_client_ids, visible_clients_query

bp = Blueprint("calendar", __name__, url_prefix="/calendar")
TYPES = {"EFFECTIVE": "법령 시행", "PAY": "급여 지급", "CLOSE": "급여 마감", "DUE": "조치 기한", "COMM": "고객 안내 예정"}


def _clamp(y, m, d):
    return date(y, m, min(d, pycal.monthrange(y, m)[1]))


def events(start, end, user, client_id=None, types=None, assignee=None):
    """[start, end] 기간의 일정 목록. 고객사 권한 범위 안에서만."""
    types = types or set(TYPES)
    clients = [c for c in visible_clients_query(user).all() if not client_id or c.id == client_id]
    cids = {c.id for c in clients}
    out = []
    if "EFFECTIVE" in types and not client_id:
        for am in LawAmendment.query.filter(LawAmendment.effective_on >= start.isoformat(),
                                            LawAmendment.effective_on <= end.isoformat()).all():
            out.append({"date": am.effective_on, "type": "EFFECTIVE", "title": am.title,
                        "sub": am.stage_label, "link": f"/laws/{am.id}", "tentative": not am.is_confirmed})
    months = []
    d = date(start.year, start.month, 1)
    while d <= end:
        months.append((d.year, d.month))
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    for c in clients:
        for y, m in months:
            for typ, day, label in (("PAY", c.pay_day, "급여 지급"), ("CLOSE", c.close_day, "급여 마감")):
                if typ in types and day:
                    dd = _clamp(y, m, day)
                    if start <= dd <= end:
                        out.append({"date": dd.isoformat(), "type": typ, "title": f"{c.name} {label}",
                                    "sub": f"{c.pay_period_rule} {c.pay_day}일 지급", "link": f"/clients/{c.id}"})
    if "DUE" in types:
        q = ActionItem.query.filter(ActionItem.due_on >= start.isoformat(), ActionItem.due_on <= end.isoformat(),
                                    ActionItem.client_id.in_(cids or {-1}))
        if assignee:
            q = q.filter(ActionItem.assignee_id == assignee)
        for a in q.all():
            out.append({"date": a.due_on, "type": "DUE", "title": f"{a.client.name} · {a.impact.change_item.description}",
                        "sub": f"{a.status_label} · {a.assignee.name if a.assignee else '미지정'}",
                        "link": f"/actions/{a.id}", "done": a.status == "VERIFIED"})
    if "COMM" in types:
        for cm in Communication.query.filter(Communication.planned_on >= start.isoformat(),
                                             Communication.planned_on <= end.isoformat(),
                                             Communication.client_id.in_(cids or {-1})).all():
            out.append({"date": cm.planned_on, "type": "COMM", "title": f"{cm.client.name} · {cm.subject}",
                        "sub": cm.status_label, "link": f"/comms/{cm.id}"})
    out.sort(key=lambda e: (e["date"], list(TYPES).index(e["type"])))
    return out


@bp.route("/")
@login_required
def index():
    a = request.args
    view = a.get("view", "month")
    try:
        base = date.fromisoformat(a.get("d")) if a.get("d") else date.today()
    except ValueError:
        base = date.today()
    client_id = int(a["client"]) if a.get("client", "").isdigit() else None
    assignee = int(a["assignee"]) if a.get("assignee", "").isdigit() else None
    types = set(a.getlist("type")) & set(TYPES) or set(TYPES)
    if view == "week":
        start = base - timedelta(days=base.weekday())
        end = start + timedelta(days=6)
        prev_d, next_d = start - timedelta(days=7), start + timedelta(days=7)
    elif view == "list":
        start, end = base, base + timedelta(days=89)
        prev_d, next_d = base - timedelta(days=90), base + timedelta(days=90)
    else:
        first = base.replace(day=1)
        start = first - timedelta(days=first.weekday())
        last = _clamp(base.year, base.month, 31)
        end = last + timedelta(days=6 - last.weekday())
        prev_d = (first - timedelta(days=1)).replace(day=1)
        next_d = (last + timedelta(days=1))
    evs = events(start, end, current_user, client_id, types, assignee)
    by_day = {}
    for e in evs:
        by_day.setdefault(e["date"], []).append(e)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    return render_template("calendar.html", view=view, base=base, start=start, end=end, days=days, by_day=by_day,
                           evs=evs, prev_d=prev_d, next_d=next_d, TYPES=TYPES, types=types, client_id=client_id,
                           assignee=assignee, clients=visible_clients_query(current_user).all(),
                           staff=User.query.filter(User.role.in_(("CONSULTANT", "REVIEWER", "ADMIN"))).all())
