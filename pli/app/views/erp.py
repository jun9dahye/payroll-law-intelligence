from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import ERP_VERIFY_RESULTS, ErpVerification, ErpVerificationItem
from ..security import require_client, role_required, visible_client_ids, visible_clients_query
from ..services import erp_verify
from ..services.uploads import check_upload

bp = Blueprint("erp", __name__, url_prefix="/erp")


@bp.route("/")
@login_required
def index():
    ids = visible_client_ids(current_user)
    q = ErpVerification.query
    if ids is not None:
        q = q.filter(ErpVerification.client_id.in_(ids or {-1}))
    if request.args.get("client"):
        q = q.filter_by(client_id=int(request.args["client"]))
    return render_template("erp/index.html", rows=q.order_by(ErpVerification.id.desc()).limit(50).all(),
                           clients=visible_clients_query(current_user).all(), today=date.today().isoformat(),
                           RESULTS=ERP_VERIFY_RESULTS)


@bp.route("/sample/<kind>.xlsx")
@login_required
def sample(kind):
    kind = "PAYROLL" if kind.upper() == "PAYROLL" else "SETTINGS"
    return send_file(erp_verify.sample_file(kind), as_attachment=True, download_name=f"erp_{kind.lower()}_sample.xlsx")


@bp.route("/run", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def run():
    c = require_client(int(request.form.get("client_id") or 0))
    f = request.files.get("file")
    kind = "PAYROLL" if request.form.get("kind") == "PAYROLL" else "SETTINGS"
    ref = request.form.get("reference_date") or date.today().isoformat()
    try:
        tol = max(0, int(request.form.get("tolerance") or 10))
        check_upload(f, {".xlsx", ".csv"})
        v = erp_verify.run(c, kind, ref, f.stream, f.filename, current_user.id, tol)
        db.session.commit()
    except ValueError as e:
        db.session.rollback()
        flash(str(e), "danger")
        return redirect(url_for("erp.index"))
    flash("검증을 마쳤습니다. 실제 ERP 는 변경하지 않았습니다.", "success")
    return redirect(url_for("erp.detail", vid=v.id))


@bp.route("/<int:vid>")
@login_required
def detail(vid):
    v = db.session.get(ErpVerification, vid) or abort(404)
    require_client(v.client_id)
    flt = request.args.get("result")
    items = [i for i in v.items if not flt or i.result == flt]
    return render_template("erp/detail.html", v=v, items=items, flt=flt, RESULTS=ERP_VERIFY_RESULTS,
                           FAIL=erp_verify.FAIL)


@bp.route("/items/<int:iid>/rework", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def rework(iid):
    it = db.session.get(ErpVerificationItem, iid) or abort(404)
    require_client(it.verification.client_id)
    try:
        act, reopened = erp_verify.request_rework(it, current_user)
        db.session.commit()
        flash(("조치 건을 'ERP 반영 중'으로 되돌리고 담당자에게 재조치를 요청했습니다." if reopened
               else "담당자에게 재조치 알림을 보냈습니다(연결된 조치 상태는 유지)."), "success")
    except ValueError as e:
        db.session.rollback()
        flash(str(e), "danger")
    return redirect(url_for("erp.detail", vid=it.verification_id))


@bp.route("/<int:vid>/apply", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def apply(vid):
    v = db.session.get(ErpVerification, vid) or abort(404)
    require_client(v.client_id, edit=not current_user.has_role("REVIEWER"))
    if v.kind != "SETTINGS":
        flash("설정값 검증만 설정 현황에 반영할 수 있습니다.", "danger")
        return redirect(url_for("erp.detail", vid=vid))
    n = erp_verify.apply_to_settings(v, current_user.id)
    db.session.commit()
    flash(f"PLI 고객사 ERP 설정 현황 {n}건을 검증 결과로 갱신했습니다(실제 ERP 변경 아님).", "success")
    return redirect(url_for("erp.detail", vid=vid))
