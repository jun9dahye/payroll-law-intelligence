from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import VERDICTS, ImpactResult, LawArticle, LawChangeItem
from ..security import require_client, role_required, visible_client_ids, visible_clients_query
from ..services import matcher

bp = Blueprint("impact", __name__, url_prefix="/impact")


def latest_matrix(clients, items):
    ids = [c.id for c in clients]
    rows = ImpactResult.query.filter(ImpactResult.client_id.in_(ids or [-1])).all()
    cell = {}
    for r in rows:
        k = (r.client_id, r.change_item_id)
        if k not in cell or r.profile_version > cell[k].profile_version:
            cell[k] = r
    return cell


@bp.route("/")
@login_required
def index():
    clients = visible_clients_query(current_user).all()
    items = (LawChangeItem.query.filter(LawChangeItem.status != "REJECTED")
             .order_by(LawChangeItem.effective_on.desc()).all())
    cell = latest_matrix(clients, items)
    verdict = request.args.get("verdict", "")
    results = sorted(cell.values(), key=lambda r: ("HML".index(r.priority or "M"), r.client.name))
    if verdict:
        results = [r for r in results if r.verdict == verdict]
    return render_template("impact/index.html", clients=clients, items=items, cell=cell, results=results,
                           verdict=verdict, VERDICTS=VERDICTS)


@bp.route("/run", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def run():
    item_ids = [int(i) for i in request.form.getlist("item_ids")]
    allowed = visible_clients_query(current_user).all()
    want = {int(i) for i in request.form.getlist("client_ids")}
    clients = [c for c in allowed if not want or c.id in want]
    if not item_ids:
        flash("분석할 변경 항목을 선택하세요.", "danger")
        return redirect(url_for("impact.index"))
    created, updated = matcher.run(item_ids, clients, current_user.id)
    db.session.commit()
    flash(f"영향 분석 완료: 고객사 {len(clients)}곳 × 항목 {len(item_ids)}건 → 신규 {created} · 갱신 {updated}", "success")
    return redirect(url_for("impact.index"))


@bp.route("/<int:rid>")
@login_required
def detail(rid):
    r = db.session.get(ImpactResult, rid) or abort(404)
    require_client(r.client_id)
    import json
    arts = [db.session.get(LawArticle, i) for i in json.loads(r.citation_ids)]
    history = (ImpactResult.query.filter_by(client_id=r.client_id, change_item_id=r.change_item_id)
               .order_by(ImpactResult.profile_version.desc()).all())
    from ..models import ActionItem
    act = ActionItem.query.filter_by(impact_result_id=r.id).first()
    return render_template("impact/detail.html", r=r, arts=[a for a in arts if a], history=history, act=act)
