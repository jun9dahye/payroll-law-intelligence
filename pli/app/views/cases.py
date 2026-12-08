"""과거 대응 사례 DB: 최종 완료(검수)된 실제 처리 이력만 모아 검색한다(임의 사례 생성 없음)."""
from flask import Blueprint, render_template, request
from flask_login import current_user, login_required

from ..models import VERDICTS, ActionItem, ImpactResult, LawChangeItem
from ..security import visible_client_ids

bp = Blueprint("cases", __name__, url_prefix="/cases")


def find_cases(user, kw="", key="", verdict="", include_open=False, limit=200):
    ids = visible_client_ids(user)
    q = ActionItem.query.join(ImpactResult, ActionItem.impact_result_id == ImpactResult.id).join(
        LawChangeItem, ImpactResult.change_item_id == LawChangeItem.id)
    if not include_open:
        q = q.filter(ActionItem.status == "VERIFIED")
    if ids is not None:
        q = q.filter(ActionItem.client_id.in_(ids or {-1}))
    if key:
        q = q.filter(LawChangeItem.target_key == key)
    if verdict:
        q = q.filter(ImpactResult.verdict == verdict)
    rows = q.order_by(ActionItem.completed_at.desc()).limit(limit).all()
    if kw:
        k = kw.lower()
        rows = [a for a in rows if k in " ".join([a.client.name, a.impact.change_item.description,
                                                   a.impact.change_item.amendment.title, a.impact.rationale or "",
                                                   " ".join(lg.comment or "" for lg in a.logs)]).lower()]
    return rows


@bp.route("/")
@login_required
def index():
    a = request.args
    rows = find_cases(current_user, a.get("q", "").strip(), a.get("key", ""), a.get("verdict", ""), bool(a.get("open")))
    keys = sorted({k for (k,) in LawChangeItem.query.with_entities(LawChangeItem.target_key) if k})
    return render_template("cases.html", rows=rows, f=a, keys=keys, VERDICTS=VERDICTS)
