"""검토·승인 워크플로 규칙.

조치 상태: UNREVIEWED → IN_REVIEW → CHANGE_REQUESTED → APPLIED → VERIFIED
- 되돌리기(반려)는 사유 필수
- VERIFIED 는 REVIEWER/ADMIN 만, 체크리스트 전 항목 필수, 적용 처리자와 다른 사람이어야 함(자기 승인 금지)
- 판정이 '적합/대상 아님' 이면 검토자가 IN_REVIEW 에서 바로 VERIFIED 종결 가능
"""
import json

from ..extensions import db
from ..models import VERIFY_CHECKLIST, ActionLog, now
from .audit import log

FORWARD = {
    "UNREVIEWED": ["IN_REVIEW"],
    "IN_REVIEW": ["CHANGE_REQUESTED", "VERIFIED"],
    "CHANGE_REQUESTED": ["APPLIED"],
    "APPLIED": ["VERIFIED"],
    "VERIFIED": [],
}
BACKWARD = {
    "IN_REVIEW": ["UNREVIEWED"],
    "CHANGE_REQUESTED": ["IN_REVIEW"],
    "APPLIED": ["CHANGE_REQUESTED"],
    "VERIFIED": ["APPLIED"],
}


class WorkflowError(Exception):
    pass


def allowed_targets(action, user):
    out = []
    for t in FORWARD.get(action.status, []) + BACKWARD.get(action.status, []):
        try:
            check(action, t, user, comment="x", checklist={k: True for k, _ in VERIFY_CHECKLIST})
            out.append(t)
        except WorkflowError:
            pass
    return out


def _last_actor(action, to_status):
    for lg in reversed(action.logs):
        if lg.to_status == to_status:
            return lg.actor_id
    return None


def check(action, to, user, comment="", checklist=None):
    if user.has_role("VIEWER"):
        raise WorkflowError("조회자는 상태를 변경할 수 없습니다.")
    frm = action.status
    backward = to in BACKWARD.get(frm, [])
    if to not in FORWARD.get(frm, []) and not backward:
        raise WorkflowError(f"'{frm}'에서 '{to}'로 변경할 수 없습니다.")
    if backward and not (comment or "").strip():
        raise WorkflowError("되돌릴 때는 사유를 입력해야 합니다.")
    if to == "VERIFIED":
        if not user.has_role("REVIEWER", "ADMIN"):
            raise WorkflowError("검수 완료는 검토자만 처리할 수 있습니다.")
        if frm == "IN_REVIEW" and action.impact.verdict not in ("COMPLIANT", "NOT_APPLICABLE"):
            raise WorkflowError("변경이 필요한 건은 변경 요청 → 적용 완료를 거쳐야 합니다.")
        if frm == "APPLIED":
            if _last_actor(action, "APPLIED") == user.id:
                raise WorkflowError("적용 처리자 본인은 검수 완료할 수 없습니다(자기 승인 금지).")
            cl = checklist or {}
            missing = [lbl for k, lbl in VERIFY_CHECKLIST if not cl.get(k)]
            if missing:
                raise WorkflowError("검수 체크리스트 미완료: " + ", ".join(missing))


def transition(action, to, user, comment="", checklist=None, attachment=None):
    check(action, to, user, comment, checklist)
    frm = action.status
    action.status = to
    if to == "VERIFIED":
        action.checklist_json = json.dumps(checklist or {k: True for k, _ in VERIFY_CHECKLIST})
        action.completed_at = now()
    elif frm == "VERIFIED":
        action.completed_at = None
    db.session.add(ActionLog(action_item_id=action.id, from_status=frm, to_status=to, actor_id=user.id,
                             comment=comment, attachment_path=attachment))
    log("STATUS", "action_item", action.id, before={"status": frm}, after={"status": to, "comment": comment})


def approve_change_item(item, user, approve, comment):
    if not user.has_role("REVIEWER", "ADMIN"):
        raise WorkflowError("검토자만 승인할 수 있습니다.")
    if item.created_by and item.created_by == user.id:
        raise WorkflowError("분석 실행자 본인은 승인할 수 없습니다(자기 승인 금지).")
    if not (comment or "").strip():
        raise WorkflowError("검토 의견을 입력하세요.")
    before = {"status": item.status}
    item.status = "CONFIRMED" if approve else "REJECTED"
    item.approved_by, item.approved_at, item.review_comment = user.id, now(), comment
    am = item.amendment
    if all(ci.status != "DRAFT" for ci in am.change_items):
        am.review_status = "APPROVED" if any(ci.status == "CONFIRMED" for ci in am.change_items) else "REJECTED"
    log("APPROVE" if approve else "REJECT", "law_change_item", item.id, before=before,
        after={"status": item.status, "comment": comment})
