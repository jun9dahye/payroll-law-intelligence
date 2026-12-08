"""JSON API. 세션 인증 + CSRF(X-CSRFToken 헤더) + 역할/고객사 권한 검사."""
import json

from flask import Blueprint, abort, jsonify, request
from flask_login import current_user, login_required

from ..extensions import db
from ..models import ActionItem, Client, ImpactResult, LawAmendment, LawArticle, LawChangeItem
from ..security import can_access_client, require_client, role_required, visible_clients_query
from ..services import ai, docgen, matcher, simulation, workflow
from ..services.audit import log
from ..services.textutil import diff_html
from .dashboard import summary

bp = Blueprint("api", __name__, url_prefix="/api")


def am_json(a):
    return {"id": a.id, "title": a.title, "stage": a.stage, "is_confirmed": a.is_confirmed,
            "promulgated_on": a.promulgated_on, "effective_on": a.effective_on, "source_url": a.source_url,
            "source_org": a.source_org, "review_status": a.review_status, "domains": a.domain_list,
            "summary": a.ai_summary}


def item_json(i):
    return {"id": i.id, "amendment_id": i.amendment_id, "article_ref": i.article.article_ref,
            "target_key": i.target_key, "description": i.description, "value_before": i.value_before,
            "value_after": i.value_after, "unit": i.unit, "effective_on": i.effective_on, "status": i.status,
            "needs_expert": bool(i.needs_expert), "confidence": i.confidence, "citation_quote": i.citation_quote}


def impact_json(r):
    am = r.change_item.amendment
    art = r.change_item.article
    return {
        "id": r.id, "client": {"id": r.client_id, "name": r.client.name},
        "law": {"title": am.title, "article_ref": art.article_ref, "stage": am.stage,
                "is_confirmed": am.is_confirmed, "source_url": am.source_url,
                "effective_on": r.change_item.effective_on},
        "target_key": r.change_item.target_key, "current_value": r.current_value,
        "required_value": r.required_value, "verdict": r.verdict, "priority": r.priority,
        "first_pay_month": r.first_pay_month, "recommended_setting": r.recommended_setting,
        "affected_pay_items": r.affected_list, "needs_expert": bool(r.needs_expert),
        "is_tentative": bool(r.is_tentative), "match_method": r.match_method, "rationale": r.rationale,
        "citations": [{"article_ref": art.article_ref, "quote": r.change_item.citation_quote}],
    }


@bp.get("/laws")
@login_required
def laws():
    q = LawAmendment.query
    if request.args.get("stage"):
        q = q.filter_by(stage=request.args["stage"])
    if request.args.get("from"):
        q = q.filter(LawAmendment.effective_on >= request.args["from"])
    if request.args.get("to"):
        q = q.filter(LawAmendment.effective_on <= request.args["to"])
    rows = q.order_by(LawAmendment.effective_on.desc()).all()
    if request.args.get("domain"):
        rows = [r for r in rows if request.args["domain"] in r.domain_list]
    return jsonify([am_json(a) for a in rows])


@bp.post("/laws")
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def create_law():
    d = request.get_json(force=True) or {}
    if not d.get("source_url") or not d.get("source_org") or not d.get("title"):
        return jsonify(error="title, source_url, source_org 는 필수입니다."), 400
    am = LawAmendment(title=d["title"], stage=d.get("stage", "PROMULGATED"), promulgated_on=d.get("promulgated_on"),
                      effective_on=d.get("effective_on"), reason=d.get("reason"), source_url=d["source_url"],
                      source_org=d["source_org"], created_by=current_user.id)
    for a in d.get("articles", []):
        am.articles.append(LawArticle(article_ref=a["article_ref"], text_before=a.get("text_before", ""),
                                      text_after=a.get("text_after", "")))
    db.session.add(am)
    db.session.flush()
    from ..services import rag
    for a in am.articles:
        rag.index_article(a)
    log("CREATE", "law_amendment", am.id, after={"title": am.title, "via": "api"})
    db.session.commit()
    return jsonify(am_json(am)), 201


@bp.get("/laws/<int:aid>/diff")
@login_required
def law_diff(aid):
    am = db.session.get(LawAmendment, aid) or abort(404)
    out = []
    for a in am.articles:
        left, right = diff_html(a.text_before, a.text_after)
        out.append({"article_ref": a.article_ref, "before_html": left, "after_html": right})
    return jsonify(out)


@bp.post("/laws/<int:aid>/analyze")
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def law_analyze(aid):
    am = db.session.get(LawAmendment, aid) or abort(404)
    try:
        provider, n, warn = ai.analyze_amendment(am, current_user.id)
    except ai.AiError as e:
        return jsonify(error=str(e)), 400
    log("AI_CALL", "law_amendment", am.id, after={"provider": provider, "items": n})
    db.session.commit()
    return jsonify(provider=provider, warning=warn, items=[item_json(i) for i in am.change_items])


@bp.patch("/change-items/<int:iid>")
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def patch_item(iid):
    it = db.session.get(LawChangeItem, iid) or abort(404)
    d = request.get_json(force=True) or {}
    before = item_json(it)
    for k in ("value_before", "value_after", "effective_on", "description"):
        if k in d:
            setattr(it, k, d[k])
    it.status, it.created_by = "DRAFT", current_user.id
    log("UPDATE", "law_change_item", it.id, before=before, after=item_json(it))
    db.session.commit()
    return jsonify(item_json(it))


@bp.post("/change-items/<int:iid>/approve")
@role_required("REVIEWER", "ADMIN")
def approve_item(iid):
    it = db.session.get(LawChangeItem, iid) or abort(404)
    d = request.get_json(force=True) or {}
    try:
        workflow.approve_change_item(it, current_user, d.get("approve", True), d.get("comment"))
    except workflow.WorkflowError as e:
        return jsonify(error=str(e)), 400
    db.session.commit()
    return jsonify(item_json(it))


@bp.get("/clients")
@login_required
def clients():
    return jsonify([{"id": c.id, "code": c.code, "name": c.name, "size_band": c.size_band,
                     "version_no": c.version_no} for c in visible_clients_query(current_user).all()])


@bp.get("/clients/<int:cid>")
@login_required
def client(cid):
    c = require_client(cid)
    return jsonify(c.snapshot() | {"id": c.id, "version_no": c.version_no})


@bp.post("/impact/run")
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def impact_run():
    d = request.get_json(force=True) or {}
    allowed = visible_clients_query(current_user).all()
    want = set(d.get("client_ids") or [])
    targets = [c for c in allowed if not want or c.id in want]
    denied = sorted(want - {c.id for c in allowed})
    if denied:
        log("DENIED", "client", None, after={"client_ids": denied})
        db.session.commit()
        return jsonify(error="접근 권한이 없는 고객사", client_ids=denied), 403
    created, updated = matcher.run(d.get("change_item_ids") or [], targets, current_user.id)
    db.session.commit()
    return jsonify(created=created, updated=updated)


@bp.get("/impact")
@login_required
def impact_list():
    q = ImpactResult.query
    if request.args.get("client_id"):
        cid = int(request.args["client_id"])
        require_client(cid)
        q = q.filter_by(client_id=cid)
    if request.args.get("verdict"):
        q = q.filter_by(verdict=request.args["verdict"])
    rows = [r for r in q.all() if can_access_client(current_user, r.client_id)]
    return jsonify([impact_json(r) for r in rows])


@bp.post("/simulations")
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def simulations():
    d = request.get_json(force=True) or {}
    c = require_client(int(d.get("client_id") or 0))
    it = db.session.get(LawChangeItem, int(d.get("change_item_id") or 0)) or abort(404)
    sim = simulation.run(c, it, current_user.id)
    db.session.flush()
    log("SIMULATE", "simulation", sim.id)
    db.session.commit()
    return jsonify(id=sim.id, total_monthly_delta=sim.total_monthly_delta,
                   total_annual_delta=sim.total_annual_delta, result=sim.result), 201


@bp.post("/documents")
@role_required("ADMIN", "CONSULTANT")
def documents():
    from ..models import Document, DocumentVersion
    d = request.get_json(force=True) or {}
    c = require_client(int(d.get("client_id") or 0), edit=True)
    am = db.session.get(LawAmendment, int(d.get("amendment_id") or 0)) or abort(404)
    try:
        title, html = docgen.generate(d.get("doc_type"), c, am, current_user.id)
    except docgen.DocError as e:
        return jsonify(error=str(e)), 400
    doc = Document(client_id=c.id, amendment_id=am.id, doc_type=d["doc_type"], title=title, content_html=html,
                   created_by=current_user.id)
    db.session.add(doc)
    db.session.flush()
    db.session.add(DocumentVersion(document_id=doc.id, version_no=1, content_html=html, edited_by=current_user.id))
    log("CREATE", "document", doc.id, after={"type": d["doc_type"], "via": "api"})
    db.session.commit()
    return jsonify(id=doc.id, title=title, status=doc.status), 201


@bp.patch("/actions/<int:aid>")
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def patch_action(aid):
    a = db.session.get(ActionItem, aid) or abort(404)
    require_client(a.client_id)
    d = request.get_json(force=True) or {}
    if "assignee_id" in d or "due_on" in d:
        before = {"assignee": a.assignee_id, "due_on": a.due_on}
        a.assignee_id = d.get("assignee_id", a.assignee_id)
        a.due_on = d.get("due_on", a.due_on)
        log("ASSIGN", "action_item", a.id, before=before, after={"assignee": a.assignee_id, "due_on": a.due_on})
    if d.get("status"):
        try:
            workflow.transition(a, d["status"], current_user, d.get("comment", ""), d.get("checklist"))
        except workflow.WorkflowError as e:
            db.session.rollback()
            return jsonify(error=str(e)), 400
    db.session.commit()
    return jsonify(id=a.id, status=a.status, assignee_id=a.assignee_id, due_on=a.due_on)


@bp.get("/dashboard/summary")
@login_required
def dashboard_summary():
    s = summary(current_user)
    return jsonify(new_count=s["new_count"], upcoming={k: len(v) for k, v in s["upcoming"].items()},
                   affected_clients=s["affected_clients"], change_required=s["change_required"],
                   overdue=len(s["overdue"]), by_client=s["by_client"], by_user=s["by_user"])


# ---------------------------------------------------------------- ESRM 읽기 전용 내보내기 (연동 준비)
@bp.route("/v1/esrm/impacts")
def esrm_impacts():
    import os
    from ..services import esrm
    if not os.environ.get("ESRM_API_KEY"):
        return jsonify({"error": "ESRM 연동 준비 단계 — ESRM_API_KEY 미설정으로 비활성"}), 503
    if not esrm.check_key(request.headers.get("X-API-Key", "")):
        log("DENIED", "esrm_api", None, after={"path": request.path})
        db.session.commit()
        return jsonify({"error": "인증 실패"}), 401
    data = esrm.export_impacts()
    log("EXPORT", "esrm_api", None, after={"rows": len(data)})
    db.session.commit()
    return jsonify({"stage": "preparation", "count": len(data), "items": data})
