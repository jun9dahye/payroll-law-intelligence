"""검토·승인 워크플로 규칙 (10단계).

미착수 → 분석 중 → 검토 요청 → 검토 중 → 승인 완료 → 고객사 안내 완료 → ERP 반영 중 → 반영 검증 중 → 최종 완료
                              └→ 수정 요청 → 분석 중
- 검토 중·승인·수정 요청·최종 완료는 검토자(REVIEWER)·관리자만
- 검토 요청자 본인은 승인할 수 없고, 반영 처리자 본인은 최종 완료할 수 없다(자기 승인 금지)
- 최종 완료는 체크리스트 전 항목 필수. 판정이 '적합/대상 아님'이면 검토 중에서 바로 종결 가능
- 되돌리기·수정 요청은 사유 필수. 모든 변경은 action_logs·감사 로그에 남는다.
"""
import json

from ..extensions import db
from ..models import VERIFY_CHECKLIST, ActionLog, now
from .audit import log

FORWARD = {
    "UNREVIEWED": ["ANALYZING"],
    "ANALYZING": ["REVIEW_REQUESTED"],
    "REVIEW_REQUESTED": ["IN_REVIEW"],
    "IN_REVIEW": ["APPROVED", "REVISION_REQUESTED", "VERIFIED"],
    "REVISION_REQUESTED": ["ANALYZING"],
    "APPROVED": ["CLIENT_NOTIFIED", "CHANGE_REQUESTED"],
    "CLIENT_NOTIFIED": ["CHANGE_REQUESTED"],
    "CHANGE_REQUESTED": ["APPLIED"],
    "APPLIED": ["VERIFIED"],
    "VERIFIED": [],
}
BACKWARD = {
    "ANALYZING": ["UNREVIEWED"],
    "REVIEW_REQUESTED": ["ANALYZING"],
    "IN_REVIEW": ["REVIEW_REQUESTED"],
    "APPROVED": ["IN_REVIEW"],
    "CLIENT_NOTIFIED": ["APPROVED"],
    "CHANGE_REQUESTED": ["APPROVED"],
    "APPLIED": ["CHANGE_REQUESTED"],
    "VERIFIED": ["APPLIED"],
}
REVIEWER_ONLY = ("IN_REVIEW", "APPROVED", "REVISION_REQUESTED", "VERIFIED")
NEEDS_COMMENT = ("REVISION_REQUESTED",)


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
    if (backward or to in NEEDS_COMMENT) and not (comment or "").strip():
        raise WorkflowError("되돌리기·수정 요청 시 사유를 입력해야 합니다.")
    if to in REVIEWER_ONLY and not backward and not user.has_role("REVIEWER", "ADMIN"):
        raise WorkflowError("검토·승인·수정 요청·최종 완료는 검토자만 처리할 수 있습니다.")
    if to == "APPROVED" and _last_actor(action, "REVIEW_REQUESTED") == user.id:
        raise WorkflowError("검토 요청자 본인은 승인할 수 없습니다(자기 승인 금지).")
    if to == "VERIFIED":
        if frm == "IN_REVIEW" and action.impact.verdict not in ("COMPLIANT", "NOT_APPLICABLE"):
            raise WorkflowError("변경이 필요한 건은 승인 → ERP 반영 → 반영 검증을 거쳐야 합니다.")
        if frm == "APPLIED":
            if _last_actor(action, "APPLIED") == user.id:
                raise WorkflowError("반영 처리자 본인은 최종 완료할 수 없습니다(자기 승인 금지).")
            cl = checklist or {}
            missing = [lbl for k, lbl in VERIFY_CHECKLIST if not cl.get(k)]
            if missing:
                raise WorkflowError("검수 체크리스트 미완료: " + ", ".join(missing))


def transition(action, to, user, comment="", checklist=None, attachment=None, notify=True):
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
    if notify:
        _notify(action, frm, to, user, comment)


def force_reopen(action, user_id, reason):
    """ERP 검증 오류 등 시스템 재조치: 반영 검증 중/최종 완료 → ERP 반영 중 (이력 보존)."""
    if action.status not in ("APPLIED", "VERIFIED", "CHANGE_REQUESTED"):
        return False
    frm = action.status
    action.status, action.completed_at = "CHANGE_REQUESTED", None
    db.session.add(ActionLog(action_item_id=action.id, from_status=frm, to_status="CHANGE_REQUESTED",
                             actor_id=user_id, comment=f"[재조치] {reason}"))
    log("STATUS", "action_item", action.id, before={"status": frm}, after={"status": "CHANGE_REQUESTED",
                                                                           "comment": reason}, actor_id=user_id)
    return True


def _notify(action, frm, to, user, comment):
    from .notify import add, reviewers
    label = f"{action.client.name} · {action.impact.change_item.description}"
    if to == "REVIEW_REQUESTED":
        for u in reviewers():
            if u.id != user.id:
                add(u.id, "REVIEW", f"[검토 요청] {label}", f"/actions/{action.id}", f"rq-{action.id}-{now()}")
    elif to == "REVISION_REQUESTED" or (to in BACKWARD.get(frm, []) and frm in ("IN_REVIEW", "APPROVED")):
        add(action.assignee_id, "REVIEW", f"[반려·수정 요청] {label}: {comment[:80]}", f"/actions/{action.id}",
            f"rj-{action.id}-{now()}")
        from .reanalysis import mark_item
        mark_item(action.impact.change_item, f"검토자 수정 요청({comment[:40]})", user.id)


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
    if not approve:
        from .notify import add
        from .reanalysis import mark_item
        mark_item(item, f"변경 항목 반려({comment[:40]})", user.id)
        add(item.created_by, "REVIEW", f"[반려] {item.description}: {comment[:80]}",
            f"/laws/{item.amendment_id}", f"item-rj-{item.id}-{now()}")
