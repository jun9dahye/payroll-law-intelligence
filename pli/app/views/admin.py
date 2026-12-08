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
                           catalog=catalog.CATALOG, provider=ai.provider_name(), wht=_wht_summary())


def _wht_summary():
    from sqlalchemy import func
    from ..models import WhtTableRow
    return (db.session.query(WhtTableRow.valid_from, func.count(WhtTableRow.id), func.min(WhtTableRow.source_url))
            .group_by(WhtTableRow.valid_from).order_by(WhtTableRow.valid_from.desc()).all())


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


# ---------------------------------------------------------------- 근로소득 간이세액표
def parse_wht(fh, unit):
    """국세청 간이세액표 형식: 머리글 '이상', '미만', '1'..'11'(공제대상가족 수). unit=1000 이면 천원 단위."""
    from openpyxl import load_workbook
    wb = load_workbook(fh, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    hi = next((i for i, r in enumerate(rows) if r and str(r[0] or "").strip() == "이상"), None)
    if hi is None:
        raise ValueError("머리글 행(첫 열 '이상', 둘째 열 '미만', 이후 1~11)을 찾지 못했습니다.")
    head = [str(h or "").strip() for h in rows[hi]]
    deps = {}
    for i, h in enumerate(head[2:], start=2):
        if h.isdigit() and 1 <= int(h) <= 11:
            deps[i] = int(h)
    if not deps:
        raise ValueError("공제대상가족 수(1~11) 열이 없습니다.")
    out = []
    for n, r in enumerate(rows[hi + 1:], start=hi + 2):
        if not r or r[0] in (None, ""):
            continue
        try:
            lo, up = int(float(r[0]) * unit), int(float(r[1]) * unit)
            if up <= lo:
                raise ValueError
            for i, d in deps.items():
                v = r[i] if i < len(r) else None
                if v in (None, "", "-"):
                    v = 0
                out.append((lo, up, d, int(float(v))))
        except (TypeError, ValueError):
            raise ValueError(f"{n}행 형식 오류: {r[:4]}")
    if not out:
        raise ValueError("세액 행이 없습니다.")
    return out


@bp.route("/wht", methods=["POST"])
@role_required("ADMIN")
def upload_wht():
    from ..models import WhtTableRow
    from ..services.uploads import check_upload
    f = request.files.get("file")
    vf, url = request.form.get("valid_from"), (request.form.get("source_url") or "").strip()
    unit = 1000 if request.form.get("unit") == "1000" else 1
    try:
        if not vf:
            raise ValueError("적용 시작일을 입력하세요.")
        if not url.startswith("https://"):
            raise ValueError("국세청 등 공식 출처 URL(https)이 필요합니다.")
        check_upload(f, {".xlsx"})
        rows = parse_wht(f.stream, unit)
    except ValueError as e:
        flash(str(e), "danger")
        return redirect(url_for("admin.index") + "#wht")
    old = WhtTableRow.query.filter_by(valid_from=vf).delete()
    for lo, up, d, tax in rows:
        db.session.add(WhtTableRow(valid_from=vf, pay_from=lo, pay_to=up, dependents=d, tax=tax, source_url=url))
    log("WHT_UPLOAD", "wht_table_rows", None, after={"valid_from": vf, "rows": len(rows), "replaced": old,
                                                    "file": f.filename})
    db.session.commit()
    flash(f"간이세액표 {vf} 적용분 {len(rows)}행을 등록했습니다(기존 {old}행 교체). 이후 계산은 표 조회 방식입니다.",
          "success")
    return redirect(url_for("admin.index") + "#wht")


@bp.route("/wht/delete", methods=["POST"])
@role_required("ADMIN")
def delete_wht():
    from ..models import WhtTableRow
    vf = request.form.get("valid_from")
    n = WhtTableRow.query.filter_by(valid_from=vf).delete()
    log("WHT_DELETE", "wht_table_rows", None, after={"valid_from": vf, "rows": n})
    db.session.commit()
    flash(f"{vf} 간이세액표 {n}행을 삭제했습니다.", "info")
    return redirect(url_for("admin.index") + "#wht")


# ---------------------------------------------------------------- 외부 연동(준비 단계)·작업 큐
@bp.route("/integrations")
@role_required("ADMIN")
def integrations():
    from flask import current_app
    from ..models import Job
    from ..services import esrm
    return render_template("admin/integrations.html", status=esrm.status(current_app.config),
                           jobs=Job.query.order_by(Job.id.desc()).limit(30).all())


@bp.route("/kpi", methods=["POST"])
@role_required("ADMIN")
def save_kpi():
    from ..models import KPI_DEFS, KPI_KINDS, KpiMeasurement
    f = request.form
    try:
        if f.get("kpi_key") not in KPI_DEFS or f.get("kind") not in KPI_KINDS:
            raise ValueError("KPI 와 구분을 선택하세요.")
        v = float(f.get("value") or "x")
    except ValueError as e:
        flash(str(e) if str(e) else "값은 숫자여야 합니다.", "danger")
        return redirect(url_for("kpi.index"))
    m = KpiMeasurement(kpi_key=f["kpi_key"], kind=f["kind"], period=(f.get("period") or "")[:10] or None, value=v,
                       note=(f.get("note") or "")[:200] or None, created_by=__import__("flask_login").current_user.id)
    db.session.add(m)
    db.session.flush()
    log("KPI_SAVE", "kpi_measurement", m.id, after={"key": m.kpi_key, "kind": m.kind, "value": v})
    db.session.commit()
    flash("KPI 값을 기록했습니다.", "success")
    return redirect(url_for("kpi.index"))
