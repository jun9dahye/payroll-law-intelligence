"""고객사 커뮤니케이션: 안내 메일 초안 → 검토 요청 → 승인 → 복사(담당자가 외부 메일로 직접 발송) → 발송 기록 → 회신·후속.

메일 연동이 구축되지 않았으므로 시스템은 메일을 보내지 않는다. '발송 기록'은 담당자가 직접 보낸 사실을 기록할 뿐이다.
"""
import json

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import (COMM_STATUSES, REPLY_STATUSES, Communication, CommunicationLog, Document, ImpactResult,
                      LawAmendment, LawChangeItem, now)
from ..security import require_client, role_required, visible_client_ids, visible_clients_query
from ..services import pii
from ..services.audit import log

bp = Blueprint("comms", __name__, url_prefix="/comms")
LOG_KINDS = {"STATUS": "상태", "REPLY": "회신", "REQUEST": "고객 요청", "ANSWER": "답변", "FOLLOWUP": "후속 조치",
             "NOTE": "메모"}


def draft_body(client, am):
    """규칙 기반 안내문 초안 (판정 결과만 사용, AI 미사용 → 수치 임의 생성 없음)."""
    rows = (ImpactResult.query.join(LawChangeItem).filter(ImpactResult.client_id == client.id,
                                                          LawChangeItem.amendment_id == am.id).all())
    best = {}
    for r in rows:
        if r.change_item_id not in best or r.profile_version > best[r.change_item_id].profile_version:
            best[r.change_item_id] = r
    lines = [f"{client.profile.get('contact_name') or client.name + ' 급여 담당자'}님, 안녕하세요.",
             "이트너스 Payroll 사업부입니다.", "",
             f"{am.title}({am.stage_label}, 시행 {am.effective_on or '미정'}) 관련하여 귀사 급여 설정을 검토한 결과를 안내드립니다."]
    if not am.is_confirmed:
        lines.append("※ 현재 확정되지 않은 개정안으로, 확정 시 내용이 달라질 수 있습니다.")
    lines.append("")
    for r in best.values():
        lines.append(f"- {r.change_item.description}: {r.verdict_label}"
                     + (f" (현재 {r.current_value} → 기준 {r.required_value})" if r.current_value and r.required_value else "")
                     + (f" / 첫 반영 급여 {r.first_pay_month}" if r.first_pay_month else ""))
    if not best:
        lines.append("- (영향 분석 결과가 아직 없습니다. 분석 후 내용을 보완하세요.)")
    lines += ["", "세부 적용 방안과 일정은 회신 주시면 협의하겠습니다.", "감사합니다.", "", "이트너스 Payroll 사업부 드림"]
    return "\n".join(lines)


@bp.route("/")
@login_required
def index():
    ids = visible_client_ids(current_user)
    q = Communication.query
    if ids is not None:
        q = q.filter(Communication.client_id.in_(ids or {-1}))
    a = request.args
    if a.get("client"):
        q = q.filter_by(client_id=int(a["client"]))
    if a.get("status"):
        q = q.filter_by(status=a["status"])
    if a.get("reply"):
        q = q.filter_by(reply_status=a["reply"])
    return render_template("comms/index.html", rows=q.order_by(Communication.id.desc()).limit(200).all(),
                           clients=visible_clients_query(current_user).all(),
                           amendments=LawAmendment.query.order_by(LawAmendment.effective_on.desc()).all(),
                           STATUSES=COMM_STATUSES, REPLIES=REPLY_STATUSES, f=a)


@bp.route("/new", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def new():
    c = require_client(int(request.form.get("client_id") or 0))
    am = db.session.get(LawAmendment, int(request.form.get("amendment_id") or 0))
    subject = (request.form.get("subject") or "").strip() or (f"[안내] {am.title} 관련 급여 영향 검토 결과" if am else "[안내] 급여 관련 안내")
    body = draft_body(c, am) if am else "(본문을 작성하세요)"
    docs = [d.id for d in Document.query.filter_by(client_id=c.id, amendment_id=am.id).all()] if am else []
    cm = Communication(client_id=c.id, amendment_id=am.id if am else None, subject=subject[:200], body=body,
                       recipient=c.profile.get("contact_email"), attachments_json=json.dumps(docs),
                       planned_on=request.form.get("planned_on") or None, created_by=current_user.id)
    db.session.add(cm)
    db.session.flush()
    db.session.add(CommunicationLog(communication_id=cm.id, kind="STATUS", content="초안 생성", actor_id=current_user.id))
    log("CREATE", "communication", cm.id, after={"client": c.id, "amendment": cm.amendment_id})
    db.session.commit()
    flash("안내 메일 초안을 만들었습니다. 내용을 확인·수정한 뒤 검토 요청하세요.", "success")
    return redirect(url_for("comms.detail", cid=cm.id))


def _get(cid):
    cm = db.session.get(Communication, cid) or abort(404)
    require_client(cm.client_id)
    return cm


@bp.route("/<int:cid>")
@login_required
def detail(cid):
    cm = _get(cid)
    logs = CommunicationLog.query.filter_by(communication_id=cm.id).order_by(CommunicationLog.id).all()
    docs = Document.query.filter(Document.id.in_(json.loads(cm.attachments_json or "[]") or [-1])).all()
    return render_template("comms/detail.html", cm=cm, logs=logs, docs=docs, STATUSES=COMM_STATUSES,
                           REPLIES=REPLY_STATUSES, LOG_KINDS=LOG_KINDS)


@bp.route("/<int:cid>/edit", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def edit(cid):
    cm = _get(cid)
    if cm.status not in ("DRAFT", "REJECTED"):
        flash("검토 요청·승인 후에는 수정할 수 없습니다. 반려 후 수정하세요.", "danger")
        return redirect(url_for("comms.detail", cid=cid))
    body = request.form.get("body") or cm.body
    masked, n = pii.mask(body)
    if n:
        flash(f"본문에서 개인정보로 보이는 {n}건을 가렸습니다.", "warning")
    cm.subject = (request.form.get("subject") or cm.subject)[:200]
    cm.body, cm.recipient = masked, (request.form.get("recipient") or "")[:200] or None
    cm.planned_on = request.form.get("planned_on") or None
    cm.status = "DRAFT"
    log("UPDATE", "communication", cm.id)
    db.session.commit()
    flash("저장했습니다.", "success")
    return redirect(url_for("comms.detail", cid=cid))


@bp.route("/<int:cid>/status", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def status(cid):
    cm = _get(cid)
    to = request.form.get("to")
    comment = (request.form.get("comment") or "").strip()
    allowed = {"DRAFT": ("REQUESTED",), "REJECTED": ("REQUESTED",), "REQUESTED": ("APPROVED", "REJECTED"),
               "APPROVED": ("SENT_MANUAL",)}
    if to not in allowed.get(cm.status, ()):
        flash("이 상태에서는 변경할 수 없습니다.", "danger")
        return redirect(url_for("comms.detail", cid=cid))
    if to in ("APPROVED", "REJECTED"):
        if not current_user.has_role("REVIEWER", "ADMIN"):
            flash("승인·반려는 검토자만 할 수 있습니다.", "danger")
            return redirect(url_for("comms.detail", cid=cid))
        if cm.created_by == current_user.id:
            flash("작성자 본인은 승인할 수 없습니다(자기 승인 금지).", "danger")
            return redirect(url_for("comms.detail", cid=cid))
        if to == "REJECTED" and not comment:
            flash("반려 사유를 입력하세요.", "danger")
            return redirect(url_for("comms.detail", cid=cid))
        if to == "APPROVED":
            cm.approved_by, cm.approved_at = current_user.id, now()
    if to == "SENT_MANUAL":
        cm.sent_on = request.form.get("sent_on") or now()[:10]
    if to == "REQUESTED":
        from ..services.notify import add, reviewers
        for u in reviewers():
            if u.id != current_user.id:
                add(u.id, "REVIEW", f"[메일 검토 요청] {cm.client.name} · {cm.subject}", f"/comms/{cm.id}",
                    f"comm-rq-{cm.id}-{now()}")
    before = cm.status
    cm.status = to
    db.session.add(CommunicationLog(communication_id=cm.id, kind="STATUS",
                                    content=f"{COMM_STATUSES[before]} → {COMM_STATUSES[to]}" + (f": {comment}" if comment else ""),
                                    actor_id=current_user.id))
    log("STATUS", "communication", cm.id, before={"status": before}, after={"status": to, "comment": comment})
    db.session.commit()
    flash({"REQUESTED": "검토를 요청했습니다.", "APPROVED": "승인했습니다. 본문을 복사해 외부 메일로 발송하세요.",
           "REJECTED": "반려했습니다.", "SENT_MANUAL": "발송 사실을 기록했습니다(시스템이 보낸 것이 아님)."}[to], "success")
    return redirect(url_for("comms.detail", cid=cid))


@bp.route("/<int:cid>/log", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def add_log(cid):
    cm = _get(cid)
    kind = request.form.get("kind") if request.form.get("kind") in LOG_KINDS else "NOTE"
    content = (request.form.get("content") or "").strip()
    if kind == "REPLY" or request.form.get("reply_status"):
        rs = request.form.get("reply_status")
        if rs in REPLY_STATUSES:
            cm.reply_status = rs
    if not content and kind != "REPLY":
        flash("내용을 입력하세요.", "danger")
        return redirect(url_for("comms.detail", cid=cid))
    masked, _ = pii.mask(content)
    if kind == "REPLY":
        cm.reply_note = masked or cm.reply_note
    if kind == "FOLLOWUP":
        cm.followup = masked
    db.session.add(CommunicationLog(communication_id=cm.id, kind=kind, content=masked or REPLY_STATUSES.get(cm.reply_status),
                                    actor_id=current_user.id))
    log("COMM_LOG", "communication", cm.id, after={"kind": kind})
    db.session.commit()
    flash("기록했습니다.", "success")
    return redirect(url_for("comms.detail", cid=cid))
