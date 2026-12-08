import json
from pathlib import Path

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file,
                   url_for)
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from ..extensions import db
from ..models import (NONTAX_CODES, PAY_CATEGORIES, RULE_TYPES, SIZE_BANDS, WORK_TYPES, Client,
                      ClientAssignment, ClientProfileVersion, ClientRule, ErpSetting, ImportJob, PayItem,
                      SampleCase)
from ..security import require_client, role_required, visible_clients_query
from ..services import catalog, importer
from ..services.audit import log

bp = Blueprint("clients", __name__, url_prefix="/clients")

# 고객사 세부 프로필 (영향 판정·시뮬레이션·일정에 사용). 실제 개인정보는 넣지 않는다.
PROFILE_FIELDS = [
    ("sites", "사업장(쉼표 구분)", "list"),
    ("wage_system", "임금 체계(호봉제·직무급·연봉제 등)", "text"),
    ("inclusive_wage", "포괄임금제 운영", "bool"),
    ("shift_work", "교대제 운영", "bool"),
    ("night_work", "야간근로 발생", "bool"),
    ("holiday_work", "휴일근로 발생", "bool"),
    ("foreign_workers", "외국인 근로자 고용", "bool"),
    ("daily_workers", "일용직 고용", "bool"),
    ("part_time", "단시간 근로자 고용", "bool"),
    ("severance_plan", "퇴직급여 제도(퇴직금·DB·DC)", "text"),
    ("contact_name", "고객사 급여 담당자(가상·직함)", "text"),
    ("contact_email", "고객사 담당 메일(데모는 가상 주소)", "text"),
]


@bp.route("/")
@login_required
def index():
    return render_template("clients/index.html", rows=visible_clients_query(current_user).all())


def _fill_client(c):
    f = request.form
    c.code = f.get("code", "").strip()
    c.name = f.get("name", "").strip()
    if not c.code or not c.name:
        raise ValueError("고객사 코드와 이름은 필수입니다.")
    c.size_band = f.get("size_band") if f.get("size_band") in SIZE_BANDS else "30~299인"
    c.headcount = int(f.get("headcount") or 0)
    c.industry = f.get("industry")
    c.work_types = ",".join(w for w in f.getlist("work_types") if w in WORK_TYPES) or "정규직"
    c.pay_day = max(1, min(31, int(f.get("pay_day") or 25)))
    c.pay_period_rule = "익월" if f.get("pay_period_rule") == "익월" else "당월"
    c.erp_product, c.erp_version, c.notes = f.get("erp_product"), f.get("erp_version"), f.get("notes")
    c.close_day = max(1, min(31, int(f.get("close_day")))) if (f.get("close_day") or "").isdigit() else None
    prof = dict(c.profile)
    for k, _label, kind in PROFILE_FIELDS:
        v = (f.get(f"p_{k}") or "").strip()
        if kind == "bool":
            prof[k] = bool(f.get(f"p_{k}"))
        elif kind == "list":
            prof[k] = [x.strip() for x in v.replace("\n", ",").split(",") if x.strip()]
        else:
            prof[k] = v or None
    c.profile_json = json.dumps(prof, ensure_ascii=False)


@bp.route("/new", methods=["GET", "POST"])
@role_required("ADMIN", "CONSULTANT")
def new():
    c = Client()
    if request.method == "POST":
        try:
            _fill_client(c)
            if Client.query.filter_by(code=c.code).first():
                raise ValueError("이미 있는 고객사 코드입니다.")
            db.session.add(c)
            db.session.flush()
            if current_user.has_role("CONSULTANT"):
                db.session.add(ClientAssignment(user_id=current_user.id, client_id=c.id))
            db.session.flush()
            importer.save_version(c, current_user.id, "신규 등록")
            log("CREATE", "client", c.id, after=c.snapshot()["client"])
            db.session.commit()
            flash("고객사를 등록했습니다.", "success")
            return redirect(url_for("clients.detail", cid=c.id))
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "danger")
    return render_template("clients/form.html", c=c, SIZE_BANDS=SIZE_BANDS, WORK_TYPES=WORK_TYPES,
                           PROFILE_FIELDS=PROFILE_FIELDS)


@bp.route("/<int:cid>/edit", methods=["GET", "POST"])
@login_required
def edit(cid):
    c = require_client(cid, edit=True)
    if request.method == "POST":
        before = c.snapshot()["client"]
        try:
            _fill_client(c)
            importer.save_version(c, current_user.id, request.form.get("reason") or "기본정보 수정")
            log("UPDATE", "client", c.id, before=before, after=c.snapshot()["client"])
            db.session.commit()
            flash("저장했습니다.", "success")
            return redirect(url_for("clients.detail", cid=c.id))
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "danger")
    return render_template("clients/form.html", c=c, SIZE_BANDS=SIZE_BANDS, WORK_TYPES=WORK_TYPES,
                           PROFILE_FIELDS=PROFILE_FIELDS)


@bp.route("/<int:cid>")
@login_required
def detail(cid):
    c = require_client(cid)
    tab = request.args.get("tab", "info")
    versions = ClientProfileVersion.query.filter_by(client_id=cid).order_by(ClientProfileVersion.version_no.desc()).all()
    jobs = ImportJob.query.filter_by(client_id=cid).order_by(ImportJob.id.desc()).limit(10).all()
    from ..security import can_edit_client
    from ..models import ClientEmployee, ImpactResult, SimScenario, UserFavorite
    from .laws import remember_recent
    remember_recent("client", cid)
    roster = ClientEmployee.query.filter_by(client_id=cid).order_by(ClientEmployee.emp_code).all()
    stale = ImpactResult.query.filter_by(client_id=cid, stale=1).count()
    fav = UserFavorite.query.filter_by(user_id=current_user.id, kind="client", ref_id=cid).first() is not None
    scenarios = SimScenario.query.filter_by(client_id=cid).order_by(SimScenario.id.desc()).limit(10).all()
    return render_template("clients/detail.html", c=c, ocr=importer.ocr_available(), tab=tab, versions=versions, jobs=jobs, roster=roster,
                           stale_count=stale, fav=fav, PROFILE_FIELDS=PROFILE_FIELDS, scenarios=scenarios,
                           can_edit=can_edit_client(current_user, cid), catalog=catalog.CATALOG,
                           NONTAX_CODES=NONTAX_CODES, PAY_CATEGORIES=PAY_CATEGORIES, RULE_TYPES=RULE_TYPES)


def _changed(c, what):
    importer.save_version(c, current_user.id, what)
    log("UPDATE", "client", c.id, after={"change": what})
    db.session.commit()


# ---------------------------------------------------------------- 하위 항목 CRUD
@bp.route("/<int:cid>/pay-items", methods=["POST"])
@login_required
def save_pay_item(cid):
    c = require_client(cid, edit=True)
    f = request.form
    pid = f.get("id")
    p = (db.session.get(PayItem, int(pid)) if pid else None) or PayItem(client_id=c.id)
    if p.client_id != c.id:
        abort(403)
    if f.get("delete"):
        db.session.delete(p)
        _changed(c, f"급여항목 삭제: {p.name}")
        return redirect(url_for("clients.detail", cid=cid, tab="pay"))
    p.code, p.name = f.get("code") or f"P{len(c.pay_items) + 1:02d}", f.get("name") or "항목"
    p.category = f.get("category") if f.get("category") in PAY_CATEGORIES else "수당"
    p.amount = int((f.get("amount") or "0").replace(",", ""))
    p.nontax_code = f.get("nontax_code") if f.get("nontax_code") in NONTAX_CODES else ""
    p.is_taxable = int(not p.nontax_code or bool(f.get("is_taxable")))
    p.in_ordinary_wage = int(bool(f.get("in_ordinary_wage")))
    p.in_min_wage = int(bool(f.get("in_min_wage")))
    p.pay_condition, p.formula, p.amount_rule = f.get("pay_condition"), f.get("formula"), f.get("amount_rule")
    if not pid:
        c.pay_items.append(p)
    _changed(c, f"급여항목 저장: {p.name}")
    return redirect(url_for("clients.detail", cid=cid, tab="pay"))


@bp.route("/<int:cid>/rules", methods=["POST"])
@login_required
def save_rule(cid):
    c = require_client(cid, edit=True)
    f = request.form
    rid = f.get("id")
    r = (db.session.get(ClientRule, int(rid)) if rid else None) or ClientRule(client_id=c.id)
    if r.client_id != c.id:
        abort(403)
    if f.get("delete"):
        db.session.delete(r)
        _changed(c, f"규정 삭제: {r.type_label}")
        return redirect(url_for("clients.detail", cid=cid, tab="rules"))
    r.rule_type = f.get("rule_type") if f.get("rule_type") in RULE_TYPES else "ETC"
    r.content_text = f.get("content_text")
    params = {}
    for k, v in zip(f.getlist("param_key"), f.getlist("param_value")):
        if k.strip():
            params[k.strip()] = v.strip()
    r.params_json = json.dumps(params, ensure_ascii=False)
    if not rid:
        c.rules.append(r)
    _changed(c, f"규정 저장: {r.type_label}")
    return redirect(url_for("clients.detail", cid=cid, tab="rules"))


@bp.route("/<int:cid>/settings", methods=["POST"])
@login_required
def save_setting(cid):
    c = require_client(cid, edit=True)
    f = request.form
    key = f.get("setting_key")
    s = c.setting(key)
    if f.get("delete") and s:
        db.session.delete(s)
        _changed(c, f"ERP 설정 삭제: {key}")
        return redirect(url_for("clients.detail", cid=cid, tab="erp"))
    if not key or not (f.get("setting_value") or "").strip():
        flash("설정 키와 값을 입력하세요.", "danger")
        return redirect(url_for("clients.detail", cid=cid, tab="erp"))
    if s is None:
        s = ErpSetting(client_id=c.id, setting_key=key, setting_value="")
        c.erp_settings.append(s)
    old = s.setting_value
    s.setting_value = f.get("setting_value").replace(",", "").strip()
    s.erp_native_key = f.get("erp_native_key") or s.erp_native_key
    s.verified_on = f.get("verified_on") or s.verified_on
    _changed(c, f"ERP 설정 {key}: {old or '-'} → {s.setting_value}")
    return redirect(url_for("clients.detail", cid=cid, tab="erp"))


def _parse_allowances(text):
    out = []
    for line in (text or "").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2 or not parts[0]:
            continue
        out.append({"name": parts[0], "amount": int(parts[1].replace(",", "") or 0),
                    "nontax_code": parts[2] if len(parts) > 2 and parts[2] in NONTAX_CODES else "",
                    "in_ordinary": (parts[3].upper() != "N") if len(parts) > 3 else True})
    return out


@bp.route("/<int:cid>/cases", methods=["POST"])
@login_required
def save_case(cid):
    c = require_client(cid, edit=True)
    f = request.form
    sid = f.get("id")
    s = (db.session.get(SampleCase, int(sid)) if sid else None) or SampleCase(client_id=c.id)
    if s.client_id != c.id:
        abort(403)
    if f.get("delete"):
        db.session.delete(s)
        _changed(c, f"대표 케이스 삭제: {s.label}")
        return redirect(url_for("clients.detail", cid=cid, tab="cases"))
    s.label = f.get("label") or "케이스"
    s.pay_json = json.dumps({"base": int((f.get("base") or "0").replace(",", "")),
                             "monthly_hours": int(f.get("monthly_hours") or 209),
                             "allowances": _parse_allowances(f.get("allowances"))}, ensure_ascii=False)
    s.dependents = int(f.get("dependents") or 1)
    s.headcount_weight = int(f.get("headcount_weight") or 1)
    if not sid:
        c.sample_cases.append(s)
    _changed(c, f"대표 케이스 저장: {s.label}")
    return redirect(url_for("clients.detail", cid=cid, tab="cases"))


# ---------------------------------------------------------------- 업로드
@bp.route("/template.xlsx")
@login_required
def template():
    return send_file(importer.template_xlsx(), as_attachment=True, download_name="PLI_급여규정_템플릿.xlsx")


@bp.route("/<int:cid>/import", methods=["POST"])
@login_required
def upload(cid):
    from ..services.uploads import check_upload
    c = require_client(cid, edit=True)
    f = request.files.get("file")
    try:
        ext = check_upload(f, current_app.config["ALLOWED_UPLOADS"])
    except ValueError as e:
        flash(str(e), "danger")
        return redirect(url_for("clients.detail", cid=cid, tab="import"))
    name = secure_filename(f.filename) or f"upload{ext}"
    path = current_app.config["UPLOAD_DIR"] / f"c{cid}_{name}"
    f.save(path)
    try:
        with open(path, "rb") as fh:
            if ext == ".xlsx":
                draft, errors = importer.parse_xlsx(fh)
                for e in errors:
                    flash(e, "warning")
                job = importer.new_job(c, "XLSX", f.filename, draft, current_user.id)
            else:
                parser, kind = {".pdf": (importer.parse_pdf, "PDF"), ".docx": (importer.parse_docx, "DOCX"),
                                ".png": (importer.parse_image, "IMAGE"), ".jpg": (importer.parse_image, "IMAGE"),
                                ".jpeg": (importer.parse_image, "IMAGE")}[ext]
                masked, n, draft, warn = parser(fh, current_user.id)
                if warn:
                    flash(warn, "warning")
                job = importer.new_job(c, kind, f.filename, draft, current_user.id, masked, n)
        db.session.flush()
        log("UPLOAD", "import_job", job.id, after={"file": f.filename})
        db.session.commit()
    except ValueError as e:
        db.session.rollback()
        flash(str(e), "danger")
        return redirect(url_for("clients.detail", cid=cid, tab="import"))
    return redirect(url_for("clients.review_import", cid=cid, jid=job.id))


@bp.route("/<int:cid>/imports/<int:jid>", methods=["GET", "POST"])
@login_required
def review_import(cid, jid):
    c = require_client(cid, edit=True)
    job = db.session.get(ImportJob, jid) or abort(404)
    if job.client_id != c.id:
        abort(403)
    if request.method == "POST" and job.status == "DRAFT":
        if request.form.get("discard"):
            job.status = "DISCARDED"
            db.session.commit()
            flash("업로드 초안을 폐기했습니다.", "info")
        else:
            importer.apply(job, [int(i) for i in request.form.getlist("pay")],
                           [int(i) for i in request.form.getlist("set")], current_user.id)
            db.session.commit()
            flash("확인한 항목을 고객사 정보에 반영했습니다(새 프로필 버전 생성).", "success")
        return redirect(url_for("clients.detail", cid=cid, tab="pay"))
    return render_template("clients/import_review.html", c=c, job=job, catalog=catalog.CATALOG)


@bp.route("/<int:cid>/versions/<int:vno>")
@login_required
def version(cid, vno):
    c = require_client(cid)
    v = ClientProfileVersion.query.filter_by(client_id=cid, version_no=vno).first_or_404()
    return render_template("clients/version.html", c=c, v=v,
                           snap=json.dumps(json.loads(v.snapshot_json), ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- 가명 명부 (시뮬레이션 실인원 기준)
@bp.route("/roster-template.xlsx")
@login_required
def roster_template():
    from ..services import roster
    return send_file(roster.template_xlsx(), as_attachment=True, download_name="PLI_roster_template.xlsx")


@bp.route("/<int:cid>/roster", methods=["POST"])
@login_required
def upload_roster(cid):
    from ..services import roster
    from ..services.uploads import check_upload
    c = require_client(cid, edit=True)
    f = request.files.get("file")
    try:
        check_upload(f, {".xlsx"})
        rows, errors, warnings = roster.parse(f.stream)
    except ValueError as e:
        flash(str(e), "danger")
        return redirect(url_for("clients.detail", cid=cid, tab="roster"))
    for w in warnings:
        flash(w, "warning")
    if errors:
        for e in errors[:10]:
            flash(e, "danger")
        flash(f"오류 {len(errors)}행이 있어 반영하지 않았습니다. 수정 후 다시 올리세요.", "danger")
        return redirect(url_for("clients.detail", cid=cid, tab="roster"))
    old = roster.replace(c, rows)
    importer.save_version(c, current_user.id, f"가명 명부 업로드 {old}명 → {len(rows)}명")
    log("UPLOAD", "client_roster", c.id, after={"rows": len(rows), "file": f.filename})
    db.session.commit()
    flash(f"명부 {len(rows)}명을 반영했습니다. 시뮬레이션·영향 인원이 '실제 명부' 기준으로 계산됩니다.", "success")
    return redirect(url_for("clients.detail", cid=cid, tab="roster"))


@bp.route("/<int:cid>/roster/clear", methods=["POST"])
@login_required
def clear_roster(cid):
    from ..models import ClientEmployee
    c = require_client(cid, edit=True)
    n = ClientEmployee.query.filter_by(client_id=cid).delete()
    importer.save_version(c, current_user.id, f"가명 명부 삭제({n}명)")
    log("DELETE", "client_roster", c.id, after={"rows": n})
    db.session.commit()
    flash(f"명부 {n}명을 삭제했습니다. 이후 계산은 대표 케이스(추정) 기준입니다.", "info")
    return redirect(url_for("clients.detail", cid=cid, tab="roster"))


@bp.route("/<int:cid>/favorite", methods=["POST"])
@login_required
def favorite(cid):
    from ..models import UserFavorite
    require_client(cid)
    f = UserFavorite.query.filter_by(user_id=current_user.id, kind="client", ref_id=cid).first()
    if f:
        db.session.delete(f)
    else:
        db.session.add(UserFavorite(user_id=current_user.id, kind="client", ref_id=cid))
    db.session.commit()
    return redirect(request.referrer or url_for("clients.detail", cid=cid))
