from collections import Counter, defaultdict
from datetime import date, timedelta

from flask import Blueprint, render_template
from flask_login import current_user, login_required

from ..models import ActionItem, LawAmendment, User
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
    affecting = [a for a in acts if a.impact.verdict in ("CHANGE_REQUIRED", "CHANGE_RECOMMENDED", "NEEDS_EXPERT")]
    overdue = [a for a in open_acts if a.due_on and a.due_on < today.isoformat()]
    by_client = defaultdict(lambda: [0, 0])
    for a in affecting:
        by_client[a.client.name][1] += 1
        if a.status == "VERIFIED":
            by_client[a.client.name][0] += 1
    by_user = defaultdict(Counter)
    for a in acts:
        by_user[a.assignee.name if a.assignee else "미지정"][a.status] += 1
    return {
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
