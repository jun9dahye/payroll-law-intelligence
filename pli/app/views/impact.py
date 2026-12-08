import json

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import (IMPACT_CATEGORIES, VERDICTS, ActionItem, ImpactHistory, ImpactResult, LawArticle,
                      LawChangeItem)
from ..security import require_client, role_required, visible_clients_query
from ..services import matcher

bp = Blueprint("impact", __name__, url_prefix="/impact")
PER_PAGE = 30


def latest_matrix(clients, items):
    ids = [c.id for c in clients]
    rows = ImpactResult.query.filter(ImpactResult.client_id.in_(ids or [-1])).all()
    cell = {}
    for r in rows:
        k = (r.client_id, r.change_item_id)
        if k not in cell or r.profile_version > cell[k].profile_version:
            cell[k] = r
    return cell


class _Page:
    def __init__(self, rows, page):
        self.total = len(rows)
        self.pages = max(1, -(-self.total // PER_PAGE))
        self.page = min(max(1, page), self.pages)
        self.items = rows[(self.page - 1) * PER_PAGE:self.page * PER_PAGE]


@bp.route("/")
@login_required
def index():
    clients = visible_clients_query(current_user).all()
    items = (LawChangeItem.query.filter(LawChangeItem.status != "REJECTED")
             .order_by(LawChangeItem.effective_on.desc()).all())
    cell = latest_matrix(clients, items)
    a = request.args
    verdict, category, client = a.get("verdict", ""), a.get("category", ""), a.get("client", "")
    sort = a.get("sort", "priority")
    results = list(cell.values())
    if verdict:
        results = [r for r in results if r.verdict == verdict]
    if category:
        results = [r for r in results if r.category == category]
    if client:
        results = [r for r in results if str(r.client_id) == client]
    if a.get("stale"):
        results = [r for r in results if r.stale]
    keys = {"priority": lambda r: ("HML".index(r.priority or "M"), r.client.name),
            "effective": lambda r: r.change_item.effective_on or "9999",
            "cost": lambda r: -(r.cost_delta_monthly or 0),
            "client": lambda r: r.client.name}
    results.sort(key=keys.get(sort, keys["priority"]))
    counts = {k: 0 for k in IMPACT_CATEGORIES}
    for r in cell.values():
        counts[r.category] += 1
    stale_n = sum(1 for r in cell.values() if r.stale)
    page = _Page(results, int(a.get("page", 1) or 1))
    return render_template("impact/index.html", clients=clients, items=items, cell=cell, results=page.items,
                           page=page, verdict=verdict, category=category, client=client, sort=sort, counts=counts,
                           stale_n=stale_n, VERDICTS=VERDICTS, CATEGORIES=IMPACT_CATEGORIES)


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
    created, updated = matcher.run(item_ids, clients, current_user.id, reason="수동 실행")
    db.session.commit()
    flash(f"영향 분석 완료: 고객사 {len(clients)}곳 × 항목 {len(item_ids)}건 → 신규 {created} · 갱신 {updated}", "success")
    return redirect(url_for("impact.index"))


@bp.route("/rerun-stale", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def rerun_stale():
    from ..services import jobs
    allowed = {c.id for c in visible_clients_query(current_user).all()}
    ids = [int(i) for i in request.form.getlist("ids")] or None
    q = ImpactResult.query.filter(ImpactResult.stale == 1, ImpactResult.client_id.in_(allowed or {-1}))
    if ids:
        q = q.filter(ImpactResult.id.in_(ids))
    rows = q.all()
    if not rows:
        flash("재분석할 재검토 대상이 없습니다.", "info")
        return redirect(url_for("impact.index", stale=1))
    job, created = jobs.enqueue("rerun_stale", {"ids": [r.id for r in rows]},
                                f"rerun:{current_user.id}:{','.join(str(r.id) for r in rows)[:90]}", current_user.id)
    if not created:
        flash("같은 재분석 작업이 이미 진행 중입니다.", "info")
    elif job.status == "DONE":
        flash(f"재분석 완료: {job.message}. 이전 결과와 조치 이력은 '변경 이력'에 보존됩니다.", "success")
    else:
        flash(f"재분석 작업 #{job.id}을 시작했습니다. 완료되면 목록이 갱신됩니다.", "info")
    return redirect(url_for("impact.index", stale=1))


@bp.route("/<int:rid>")
@login_required
def detail(rid):
    r = db.session.get(ImpactResult, rid) or abort(404)
    require_client(r.client_id)
    arts = [db.session.get(LawArticle, i) for i in json.loads(r.citation_ids)]
    history = (ImpactResult.query.filter_by(client_id=r.client_id, change_item_id=r.change_item_id)
               .order_by(ImpactResult.profile_version.desc()).all())
    snaps = (ImpactHistory.query.filter(ImpactHistory.impact_result_id.in_([h.id for h in history]))
             .order_by(ImpactHistory.id.desc()).all())
    act = ActionItem.query.filter_by(impact_result_id=r.id).first()
    pop = matcher.population(r.client)
    return render_template("impact/detail.html", r=r, arts=[a for a in arts if a], history=history, act=act,
                           snaps=[(s, json.loads(s.snapshot_json)) for s in snaps], pop_basis=matcher.basis_of(r.client),
                           pop_n=len(pop))
