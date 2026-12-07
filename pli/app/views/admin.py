from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..extensions import db
from ..models import ROLE_LABELS, ROLES, AiAnalysis, AuditLog, Client, ClientAssignment, RateTable, User
from ..security import role_required
from ..services import ai, catalog
from ..services.audit import log

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.route("/")
@role_required("ADMIN")
def index():
    return render_template("admin/index.html", users=User.query.order_by(User.role, User.name).all(),
                           clients=Client.query.order_by(Client.name).all(),
                           assignments=ClientAssignment.query.all(), ROLES=ROLES, ROLE_LABELS=ROLE_LABELS,
                           rates=RateTable.query.order_by(RateTable.key, RateTable.valid_from.desc()).all(),
                           catalog=catalog.CATALOG, provider=ai.provider_name())


@bp.route("/users", methods=["POST"])
@role_required("ADMIN")
def save_user():
    f = request.form
    u = db.session.get(User, int(f["id"])) if f.get("id") else None
    if u is None:
        if not f.get("employee_no") or not f.get("password"):
            flash("신규 사용자는 사번과 초기 비밀번호가 필요합니다.", "danger")
            return redirect(url_for("admin.index"))
        u = User(employee_no=f["employee_no"].strip(), name=f.get("name") or f["employee_no"])
        db.session.add(u)
    u.name = f.get("name") or u.name
    u.email = f.get("email") or u.email
    if f.get("role") in ROLES:
        u.role = f["role"]
    u.is_active_flag = int(bool(f.get("is_active")))
    if f.get("password"):
        if len(f["password"]) < 8:
            flash("비밀번호는 8자 이상이어야 합니다.", "danger")
            return redirect(url_for("admin.index"))
        u.set_password(f["password"])
    if f.get("unlock"):
        u.failed_login, u.locked_until = 0, None
    db.session.flush()
    log("USER_SAVE", "user", u.id, after={"role": u.role, "active": u.is_active_flag})
    db.session.commit()
    flash("사용자를 저장했습니다.", "success")
    return redirect(url_for("admin.index"))


@bp.route("/assignments", methods=["POST"])
@role_required("ADMIN")
def assignment():
    uid, cid = int(request.form["user_id"]), int(request.form["client_id"])
    a = db.session.get(ClientAssignment, (uid, cid))
    if request.form.get("delete"):
        if a:
            db.session.delete(a)
        log("UNASSIGN", "client", cid, after={"user": uid})
    elif not a:
        db.session.add(ClientAssignment(user_id=uid, client_id=cid))
        log("ASSIGN", "client", cid, after={"user": uid})
    db.session.commit()
    return redirect(url_for("admin.index") + "#assign")


@bp.route("/rates", methods=["POST"])
@role_required("ADMIN")
def save_rate():
    f = request.form
    if f.get("key") not in catalog.CATALOG or not f.get("value") or not f.get("valid_from"):
        flash("키·값·시작일을 확인하세요.", "danger")
        return redirect(url_for("admin.index") + "#rates")
    if not (f.get("source_url") or "").startswith("http"):
        flash("기준표에는 공식 출처 URL이 필요합니다.", "danger")
        return redirect(url_for("admin.index") + "#rates")
    r = RateTable.query.filter_by(key=f["key"], valid_from=f["valid_from"]).first() or RateTable(
        key=f["key"], valid_from=f["valid_from"])
    r.value, r.valid_to, r.source_url, r.note = f["value"].replace(",", ""), f.get("valid_to") or None, f["source_url"], f.get("note")
    db.session.add(r)
    db.session.flush()
    log("RATE_SAVE", "rate_table", r.id, after={"key": r.key, "value": r.value, "from": r.valid_from})
    db.session.commit()
    flash("기준표를 저장했습니다.", "success")
    return redirect(url_for("admin.index") + "#rates")


@bp.route("/audit")
@role_required("ADMIN")
def audit():
    q = AuditLog.query
    if request.args.get("entity"):
        q = q.filter_by(entity=request.args["entity"])
    if request.args.get("action"):
        q = q.filter_by(action=request.args["action"])
    rows = q.order_by(AuditLog.id.desc()).limit(500).all()
    ai_rows = AiAnalysis.query.order_by(AiAnalysis.id.desc()).limit(100).all()
    return render_template("admin/audit.html", rows=rows, ai_rows=ai_rows)
