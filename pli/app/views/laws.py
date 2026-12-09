import io
import json

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, session,
                   url_for)
from flask_login import current_user, login_required

from ..extensions import db
from ..models import (DISPLAY_STAGES, DOMAINS, LAW_STAGES, CollectedNotice, CollectionRun, CollectSource,
                      LawAmendment, LawAnalysisReport, LawArticle, LawChangeItem, LawSource, LawStageHistory,
                      UserFavorite)
from ..security import role_required
from ..services import ai, analysis_report, catalog, collector, rag, reanalysis
from ..services.audit import log
from ..services.collector import CollectError
from ..services.textutil import diff_html, numeric_changes, verify_citation
from ..services.workflow import WorkflowError, approve_change_item

bp = Blueprint("laws", __name__, url_prefix="/laws")
EDITORS = ("ADMIN", "CONSULTANT", "REVIEWER")


@bp.route("/")
@login_required
def index():
    stage = request.args.get("stage", "")
    domain = request.args.get("domain", "")
    kw = (request.args.get("q") or "").strip()
    sort = request.args.get("sort", "effective")
    q = LawAmendment.query
    if kw:
        q = q.filter(LawAmendment.title.contains(kw))
    order = {"effective": LawAmendment.effective_on.desc(), "promulgated": LawAmendment.promulgated_on.desc(),
             "recent": LawAmendment.id.desc()}.get(sort, LawAmendment.effective_on.desc())
    rows = q.order_by(order).all()
    if stage:
        rows = [r for r in rows if r.display_stage == stage]
    if domain:
        rows = [r for r in rows if domain in r.domain_list]
    if request.args.get("stale"):
        ids = {r.change_item.amendment_id for r in reanalysis.stale_results()}
        rows = [r for r in rows if r.id in ids]
    favs = {f.ref_id for f in UserFavorite.query.filter_by(user_id=current_user.id, kind="law")}
    if request.args.get("fav"):
        rows = [r for r in rows if r.id in favs]
    return render_template("laws/index.html", rows=rows, stage=stage, domain=domain, kw=kw, sort=sort, favs=favs,
                           last_run=collector.last_run(), interval=collector.schedule_label(),
                           DISPLAY_STAGES=DISPLAY_STAGES,
                           new_candidates=CollectedNotice.query.filter_by(status="NEW").count())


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
    if am.effective_on and am.promulgated_on and am.effective_on < am.promulgated_on:
        raise ValueError("시행일이 공포일보다 빠를 수 없습니다.")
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
    cand = db.session.get(CollectedNotice, int(request.args["candidate"])) if request.args.get("candidate") else None
    if cand and request.method == "GET":
        am.title, am.source_url, am.promulgated_on = cand.title, cand.url, cand.published_on
        am.source_org = {s.code: s.org for s in CollectSource.query}.get(cand.source_code)
    if request.method == "POST":
        try:
            am.created_by = current_user.id
            am.collect_method = "MANUAL"
            db.session.add(am)
            _save_form(am)
            db.session.flush()
            dup = None
            if am.promulgation_no and am.source_id:
                dup = LawAmendment.query.filter(LawAmendment.source_id == am.source_id,
                                                LawAmendment.promulgation_no == am.promulgation_no,
                                                LawAmendment.id != am.id).first()
            if dup:
                raise ValueError(f"같은 법령·공포번호가 이미 등록되어 있습니다: '{dup.title}'. "
                                 "진행 상태가 바뀐 경우 기존 건에서 '진행 상태 변경'으로 이력을 남기세요.")
            db.session.flush()
            db.session.add(LawStageHistory(amendment_id=am.id, from_stage=None, to_stage=am.stage,
                                           effective_after=am.effective_on, note="최초 등록",
                                           actor_id=current_user.id))
            cand_id = request.form.get("candidate_id")
            cn = db.session.get(CollectedNotice, int(cand_id)) if cand_id else None
            if cn:
                cn.status, cn.amendment_id = "REGISTERED", am.id
            for a in am.articles:
                rag.index_article(a)
            log("CREATE", "law_amendment", am.id, after={"title": am.title, "stage": am.stage})
            db.session.commit()
            flash("개정 법령을 등록했습니다. 'AI 분석 실행'으로 변경 항목을 추출하세요.", "success")
            return redirect(url_for("laws.detail", aid=am.id))
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "danger")
    return render_template("laws/form.html", am=am, sources=LawSource.query.order_by(LawSource.law_name).all(),
                           candidate=cand)


@bp.route("/<int:aid>/edit", methods=["GET", "POST"])
@role_required(*EDITORS)
def edit(aid):
    am = db.session.get(LawAmendment, aid) or abort(404)
    if request.method == "POST":
        before = {"title": am.title, "stage": am.stage, "effective_on": am.effective_on}
        text_before = analysis_report.law_version_hash(am)
        try:
            _save_form(am)
            new_stage, new_eff = am.stage, am.effective_on
            stage_changed = (new_stage, new_eff) != (before["stage"], before["effective_on"])
            if stage_changed:  # 진행 상태·시행일 변경은 이력으로
                am.stage, am.effective_on = before["stage"], before["effective_on"]
                reanalysis.change_stage(am, new_stage, current_user.id,
                                        request.form.get("stage_note") or "수정 화면에서 변경", effective_on=new_eff)
            db.session.flush()
            if not stage_changed and analysis_report.law_version_hash(am) != text_before:
                reanalysis.mark_amendment(am, "조문 원문 수정", current_user.id)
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
    nums = {a.id: numeric_changes(a.text_before, a.text_after) for a in am.articles}
    history = LawStageHistory.query.filter_by(amendment_id=am.id).order_by(LawStageHistory.id).all()
    reports = (LawAnalysisReport.query.filter_by(amendment_id=am.id)
               .order_by(LawAnalysisReport.version_no.desc()).all())
    remember_recent("law", am.id)
    fav = UserFavorite.query.filter_by(user_id=current_user.id, kind="law", ref_id=am.id).first() is not None
    return render_template("laws/detail.html", am=am, diffs=diffs, nums=nums, catalog=catalog.CATALOG,
                           domains=DOMAINS, provider=ai.provider_name(), history=history, reports=reports,
                           report_outdated=bool(reports) and analysis_report.is_outdated(reports[0]),
                           applicable=reanalysis.is_applicable_to_payroll(am), fav=fav)


def remember_recent(kind, rid):
    rec = [x for x in session.get("recent", []) if x != [kind, rid]]
    session["recent"] = ([[kind, rid]] + rec)[:8]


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
    after = {k: getattr(it, k) for k in before}
    log("UPDATE", "law_change_item", it.id, before=before, after=after)
    if after != before:
        reanalysis.mark_item(it, "변경 항목 수정", current_user.id)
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


# ---------------------------------------------------------------- 진행 상태·원문
@bp.route("/<int:aid>/stage", methods=["POST"])
@role_required(*EDITORS)
def stage(aid):
    am = db.session.get(LawAmendment, aid) or abort(404)
    f = request.form
    try:
        changed = reanalysis.change_stage(am, f.get("stage"), current_user.id, (f.get("note") or "").strip() or None,
                                          effective_on=f.get("effective_on") or None)
        db.session.commit()
        if changed:
            flash("진행 상태 변경을 이력으로 남겼습니다. 관련 영향 분석은 재검토 대상으로 표시됩니다.", "success")
        else:
            flash("변경 사항이 없습니다.", "info")
    except ValueError as e:
        db.session.rollback()
        flash(str(e), "danger")
    return redirect(url_for("laws.detail", aid=aid))


@bp.route("/<int:aid>/download")
@login_required
def download(aid):
    am = db.session.get(LawAmendment, aid) or abort(404)
    fmt = request.args.get("fmt", "txt")
    head = [am.title, f"진행 상태: {am.stage_label} · 공포 {am.promulgated_on or '-'} · 시행 {am.effective_on or '-'}",
            f"출처: {am.source_org} {am.source_url}",
            "※ 시스템에 저장된 신구 조문입니다. 법적 효력은 공식 출처 원문을 기준으로 합니다."]
    log("EXPORT", "law_amendment", am.id, after={"fmt": fmt})
    db.session.commit()
    if fmt == "docx":
        from docx import Document as Docx
        d = Docx()
        d.add_heading(am.title, 1)
        for h in head[1:]:
            d.add_paragraph(h)
        t = d.add_table(rows=1, cols=3)
        t.style = "Table Grid"
        for c, v in zip(t.rows[0].cells, ("조문", "개정 전", "개정 후")):
            c.text = v
        for a in am.articles:
            r = t.add_row().cells
            r[0].text, r[1].text, r[2].text = a.article_ref, a.text_before or "(신설)", a.text_after or "(삭제)"
        buf = io.BytesIO()
        d.save(buf)
        buf.seek(0)
        return send_file(buf, as_attachment=True, download_name=f"law_{am.id}_old_new.docx")
    lines = head + [""]
    for a in am.articles:
        lines += [f"[{a.article_ref}]", "  개정 전: " + (a.text_before or "(신설)"),
                  "  개정 후: " + (a.text_after or "(삭제)"), ""]
    return send_file(io.BytesIO("\n".join(lines).encode("utf-8-sig")), as_attachment=True,
                     download_name=f"law_{am.id}_old_new.txt", mimetype="text/plain")


# ---------------------------------------------------------------- 구조화 분석 보고서(16개 항목)
@bp.route("/<int:aid>/report", methods=["POST"])
@role_required(*EDITORS)
def create_report(aid):
    am = db.session.get(LawAmendment, aid) or abort(404)
    try:
        rep, provider, warn = analysis_report.create(am, current_user.id)
        db.session.commit()
        if warn:
            flash(warn, "warning")
        flash(f"구조화 분석 v{rep.version_no} 생성 ("
              f"{'Claude AI' if provider == 'claude' else '오프라인 규칙 엔진 — 실제 AI 분석 아님'}).", "success")
        return redirect(url_for("laws.report", rid=rep.id))
    except ai.AiError as e:
        db.session.rollback()
        flash(str(e), "danger")
        return redirect(url_for("laws.detail", aid=aid))


@bp.route("/reports/<int:rid>")
@login_required
def report(rid):
    rep = db.session.get(LawAnalysisReport, rid) or abort(404)
    versions = (LawAnalysisReport.query.filter_by(amendment_id=rep.amendment_id)
                .order_by(LawAnalysisReport.version_no.desc()).all())
    other = None
    if request.args.get("vs"):
        other = db.session.get(LawAnalysisReport, int(request.args["vs"]))
        if not other or other.amendment_id != rep.amendment_id:
            other = None
    return render_template("laws/report.html", rep=rep, am=rep.amendment, rows=analysis_report.diff_rows(rep),
                           versions=versions, outdated=analysis_report.is_outdated(rep), other=other,
                           STATUS=analysis_report.STATUS_LABELS, FIELDS=analysis_report.ANALYSIS_FIELDS)


@bp.route("/reports/<int:rid>/edit", methods=["POST"])
@role_required(*EDITORS)
def edit_report(rid):
    rep = db.session.get(LawAnalysisReport, rid) or abort(404)
    if rep.status == "SUPERSEDED":
        flash("이전 버전은 수정할 수 없습니다. 최신 버전에서 수정하세요.", "danger")
        return redirect(url_for("laws.report", rid=rid))
    try:
        changed = analysis_report.save_edit(rep, request.form, current_user)
        db.session.commit()
        if changed:
            flash(f"{len(changed)}개 항목 수정을 저장했습니다(AI 원본은 별도 보존). 관련 영향 분석은 재검토 대상입니다.",
                  "success")
        else:
            flash("변경된 항목이 없습니다.", "info")
    except ValueError as e:
        db.session.rollback()
        flash(str(e), "danger")
    return redirect(url_for("laws.report", rid=rid))


# ---------------------------------------------------------------- 자동 모니터링(수집)
@bp.route("/monitor")
@login_required
def monitor():
    collector.ensure_sources()
    db.session.commit()
    status = request.args.get("status")
    q = CollectionRun.query
    if status:
        q = q.filter_by(status=status)
    runs = q.order_by(CollectionRun.id.desc()).limit(60).all()
    cands = (CollectedNotice.query.order_by(CollectedNotice.status.desc(), CollectedNotice.id.desc())
             .limit(100).all())
    return render_template("laws/monitor.html", sources=CollectSource.query.order_by(CollectSource.id).all(),
                           runs=runs, cands=cands, interval=collector.interval_hours(), last=collector.last_run(),
                           mode=collector.schedule_mode(), daily_at=collector.daily_at(),
                           schedule_label=collector.schedule_label(),
                           status=status, key_set=bool(current_app.config.get("LAW_API_OC")),
                           scheduler_on=bool(current_app.config.get("SCHEDULER")))


@bp.route("/collect", methods=["POST"])
@role_required("ADMIN")
def run_collect():
    try:
        new, runs = collector.collect(current_user.id, "MANUAL")
        st = {}
        for r in runs:
            st[r.status] = st.get(r.status, 0) + 1
        flash(f"수집 실행 완료: 신규 {new}건 · " + ", ".join(f"{k} {v}" for k, v in st.items()),
              "warning" if st.get("FAILED") else "success")
    except CollectError as e:
        flash(str(e), "danger")
    return redirect(url_for("laws.monitor"))


@bp.route("/collect/<int:run_id>/retry", methods=["POST"])
@role_required("ADMIN")
def retry_collect(run_id):
    try:
        r = collector.retry(run_id, current_user.id)
        flash(f"재시도 결과: {r.status}" + (f" — {r.error}" if r.error else ""),
              "success" if r.status == "SUCCESS" else "warning")
    except CollectError as e:
        flash(str(e), "danger")
    return redirect(url_for("laws.monitor"))


@bp.route("/collect/settings", methods=["POST"])
@role_required("ADMIN")
def collect_settings():
    mode = request.form.get("mode") or "DAILY"
    try:
        h = int(request.form.get("interval_hours") or 24)
        if not 1 <= h <= 168:
            raise ValueError("수집 주기는 1~168시간 사이로 입력하세요.")
        collector.set_schedule(mode, request.form.get("daily_at"), h)
    except ValueError as e:
        flash(str(e) if str(e) else "입력값을 확인하세요.", "danger")
        return redirect(url_for("laws.monitor"))
    enabled = set(request.form.getlist("enabled"))
    for src in CollectSource.query.all():
        src.is_enabled = int(src.code in enabled)
    log("SETTINGS", "collect_sources", None, after={"mode": mode, "daily_at": request.form.get("daily_at"),
                                                    "interval_hours": h, "enabled": sorted(enabled)})
    db.session.commit()
    flash(f"수집 일정 '{collector.schedule_label()}', 활성 채널 {len(enabled)}개로 저장했습니다.", "success")
    return redirect(url_for("laws.monitor"))


@bp.route("/candidates/<int:cid>/ignore", methods=["POST"])
@role_required(*EDITORS)
def ignore_candidate(cid):
    c = db.session.get(CollectedNotice, cid) or abort(404)
    c.status = "IGNORED"
    log("IGNORE", "collected_notice", c.id)
    db.session.commit()
    return redirect(url_for("laws.monitor"))


@bp.route("/<int:aid>/favorite", methods=["POST"])
@login_required
def favorite(aid):
    db.session.get(LawAmendment, aid) or abort(404)
    f = UserFavorite.query.filter_by(user_id=current_user.id, kind="law", ref_id=aid).first()
    if f:
        db.session.delete(f)
    else:
        db.session.add(UserFavorite(user_id=current_user.id, kind="law", ref_id=aid))
    db.session.commit()
    return redirect(request.referrer or url_for("laws.detail", aid=aid))
