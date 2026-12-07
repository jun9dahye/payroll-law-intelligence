import json

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import DOMAINS, LAW_STAGES, LawAmendment, LawArticle, LawChangeItem, LawSource
from ..security import role_required
from ..services import ai, catalog, rag
from ..services.audit import log
from ..services.collector import CollectError, collect
from ..services.textutil import diff_html, verify_citation
from ..services.workflow import WorkflowError, approve_change_item

bp = Blueprint("laws", __name__, url_prefix="/laws")
EDITORS = ("ADMIN", "CONSULTANT", "REVIEWER")


@bp.route("/")
@login_required
def index():
    stage = request.args.get("stage", "")
    domain = request.args.get("domain", "")
    q = LawAmendment.query
    if stage:
        q = q.filter_by(stage=stage)
    rows = q.order_by(LawAmendment.effective_on.desc()).all()
    if domain:
        rows = [r for r in rows if domain in r.domain_list]
    return render_template("laws/index.html", rows=rows, stage=stage, domain=domain)


def _save_form(am):
    f = request.form
    for k in ("title", "promulgation_no", "stage", "promulgated_on", "effective_on", "reason", "target_scope",
              "exceptions", "transitional", "source_url", "source_org"):
        setattr(am, k, (f.get(k) or "").strip() or None)
    if not am.source_url or not am.source_org:
        raise ValueError("공식 출처 URL과 출처 기관은 필수입니다.")
    if not am.source_url.startswith(("http://", "https://")):
        raise ValueError("출처 URL은 http(s) 주소여야 합니다.")
    if am.stage not in LAW_STAGES:
        raise ValueError("진행 상태를 선택하세요.")
    src_name = (f.get("law_name") or "").strip()
    if src_name:
        src = LawSource.query.filter_by(law_name=src_name).first()
        if not src:
            src = LawSource(law_name=src_name, law_type=f.get("law_type") or "법률")
            db.session.add(src)
            db.session.flush()
        am.source_id = src.id
    refs, befores, afters = f.getlist("article_ref"), f.getlist("text_before"), f.getlist("text_after")
    keep = {}
    for ref, b, a in zip(refs, befores, afters):
        ref = ref.strip()
        if not ref or not (b.strip() or a.strip()):
            continue
        keep[ref] = (b.strip(), a.strip())
    existing = {a.article_ref: a for a in am.articles}
    used_ids = {ci.article_id for ci in am.change_items}
    for ref, art in existing.items():
        if ref not in keep:
            if art.id in used_ids:
                raise ValueError(f"{ref} 은(는) 변경 항목의 근거라 삭제할 수 없습니다.")
            db.session.delete(art)
    for ref, (b, a) in keep.items():
        art = existing.get(ref) or LawArticle(article_ref=ref)
        art.text_before, art.text_after = b, a
        if ref not in existing:
            am.articles.append(art)


@bp.route("/new", methods=["GET", "POST"])
@role_required(*EDITORS)
def new():
    am = LawAmendment(stage="PROMULGATED")
    if request.method == "POST":
        try:
            am.created_by = current_user.id
            am.collect_method = "MANUAL"
            db.session.add(am)
            _save_form(am)
            db.session.flush()
            for a in am.articles:
                rag.index_article(a)
            log("CREATE", "law_amendment", am.id, after={"title": am.title, "stage": am.stage})
            db.session.commit()
            flash("개정 법령을 등록했습니다. 'AI 분석 실행'으로 변경 항목을 추출하세요.", "success")
            return redirect(url_for("laws.detail", aid=am.id))
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "danger")
    return render_template("laws/form.html", am=am, sources=LawSource.query.order_by(LawSource.law_name).all())


@bp.route("/<int:aid>/edit", methods=["GET", "POST"])
@role_required(*EDITORS)
def edit(aid):
    am = db.session.get(LawAmendment, aid) or abort(404)
    if request.method == "POST":
        before = {"title": am.title, "stage": am.stage, "effective_on": am.effective_on}
        try:
            _save_form(am)
            db.session.flush()
            for a in am.articles:
                rag.index_article(a)
            log("UPDATE", "law_amendment", am.id, before=before,
                after={"title": am.title, "stage": am.stage, "effective_on": am.effective_on})
            db.session.commit()
            flash("저장했습니다.", "success")
            return redirect(url_for("laws.detail", aid=am.id))
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "danger")
    return render_template("laws/form.html", am=am, sources=LawSource.query.order_by(LawSource.law_name).all())


@bp.route("/<int:aid>")
@login_required
def detail(aid):
    am = db.session.get(LawAmendment, aid) or abort(404)
    diffs = {a.id: diff_html(a.text_before, a.text_after) for a in am.articles}
    return render_template("laws/detail.html", am=am, diffs=diffs, catalog=catalog.CATALOG, domains=DOMAINS,
                           provider=ai.provider_name())


@bp.route("/<int:aid>/analyze", methods=["POST"])
@role_required(*EDITORS)
def analyze(aid):
    am = db.session.get(LawAmendment, aid) or abort(404)
    try:
        provider, n, warn = ai.analyze_amendment(am, current_user.id)
        log("AI_CALL", "law_amendment", am.id, after={"provider": provider, "items": n})
        db.session.commit()
        if warn:
            flash(warn, "warning")
        flash(f"분석 완료({'Claude' if provider == 'claude' else '오프라인 규칙'}): 변경 항목 {n}건 초안 생성. "
              "검토자 승인 후 영향 분석에 '확정' 값으로 사용됩니다.", "success")
    except ai.AiError as e:
        db.session.rollback()
        flash(str(e), "danger")
    return redirect(url_for("laws.detail", aid=aid))


@bp.route("/items/<int:iid>/edit", methods=["POST"])
@role_required(*EDITORS)
def edit_item(iid):
    it = db.session.get(LawChangeItem, iid) or abort(404)
    if it.status == "CONFIRMED" and not current_user.has_role("REVIEWER", "ADMIN"):
        flash("확정된 항목은 검토자만 수정할 수 있습니다.", "danger")
        return redirect(url_for("laws.detail", aid=it.amendment_id))
    f = request.form
    before = {k: getattr(it, k) for k in ("target_key", "value_before", "value_after", "effective_on", "citation_quote")}
    quote = (f.get("citation_quote") or "").strip()
    if not verify_citation(quote, it.article.text_after, it.article.text_before):
        flash("근거 인용문이 조문 원문과 일치하지 않습니다. 원문 문장을 그대로 입력하세요.", "danger")
        return redirect(url_for("laws.detail", aid=it.amendment_id))
    it.target_key = f.get("target_key") or None
    it.description = f.get("description")
    it.value_before = f.get("value_before") or None
    it.value_after = f.get("value_after") or None
    it.unit = catalog.CATALOG.get(it.target_key or "", {}).get("unit", it.unit)
    it.effective_on = f.get("effective_on") or it.effective_on
    it.domain = f.get("domain") or it.domain
    it.condition_json = json.dumps({"size_bands": f.getlist("size_bands")}, ensure_ascii=False)
    it.citation_quote = quote
    it.needs_expert = int(bool(f.get("needs_expert")))
    it.expert_reason = f.get("expert_reason") or None
    if it.status == "CONFIRMED":
        it.status = "DRAFT"  # 확정값 수정 시 재승인
        it.approved_by = it.approved_at = None
    it.created_by = current_user.id
    log("UPDATE", "law_change_item", it.id, before=before,
        after={k: getattr(it, k) for k in before})
    db.session.commit()
    flash("변경 항목을 수정했습니다(초안 상태 — 검토자 승인 필요).", "success")
    return redirect(url_for("laws.detail", aid=it.amendment_id))


@bp.route("/<int:aid>/items/new", methods=["POST"])
@role_required(*EDITORS)
def add_item(aid):
    am = db.session.get(LawAmendment, aid) or abort(404)
    f = request.form
    art = db.session.get(LawArticle, int(f.get("article_id") or 0))
    if not art or art.amendment_id != am.id:
        flash("근거 조문을 선택하세요.", "danger")
        return redirect(url_for("laws.detail", aid=aid))
    quote = (f.get("citation_quote") or "").strip()
    if not verify_citation(quote, art.text_after, art.text_before):
        flash("근거 인용문이 조문 원문과 일치하지 않습니다.", "danger")
        return redirect(url_for("laws.detail", aid=aid))
    key = f.get("target_key") or None
    it = LawChangeItem(amendment_id=am.id, article_id=art.id, target_key=key, description=f.get("description"),
                       value_before=f.get("value_before") or None, value_after=f.get("value_after") or None,
                       unit=catalog.CATALOG.get(key or "", {}).get("unit"),
                       domain=catalog.CATALOG.get(key or "", {}).get("domain", "PAYROLL"),
                       effective_on=f.get("effective_on") or am.effective_on, citation_quote=quote,
                       condition_json='{"size_bands": []}', confidence=1.0, needs_expert=int(not key),
                       expert_reason=None if key else "표준 키 없음", status="DRAFT", created_by=current_user.id)
    db.session.add(it)
    db.session.flush()
    log("CREATE", "law_change_item", it.id, after={"target_key": key, "value_after": it.value_after})
    db.session.commit()
    flash("변경 항목을 추가했습니다.", "success")
    return redirect(url_for("laws.detail", aid=aid))


@bp.route("/items/<int:iid>/review", methods=["POST"])
@role_required("REVIEWER", "ADMIN")
def review_item(iid):
    it = db.session.get(LawChangeItem, iid) or abort(404)
    try:
        approve_change_item(it, current_user, request.form.get("decision") == "approve", request.form.get("comment"))
        db.session.commit()
        flash("검토 결과를 저장했습니다.", "success")
    except WorkflowError as e:
        db.session.rollback()
        flash(str(e), "danger")
    return redirect(url_for("laws.detail", aid=it.amendment_id))


@bp.route("/collect", methods=["POST"])
@role_required("ADMIN")
def run_collect():
    try:
        n, errs = collect(current_user.id)
        flash(f"Open API 수집 완료: 신규 {n}건" + (f", 오류 {len(errs)}건" if errs else ""), "success")
        for e in errs[:5]:
            flash(e, "warning")
    except CollectError as e:
        flash(str(e), "danger")
    return redirect(url_for("laws.index"))
