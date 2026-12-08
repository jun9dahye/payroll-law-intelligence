"""법령 진행 상태 이력과 자동 재분석 대상 관리.

재검토 대상이 되는 경우 (기존 결과·승인·조치 이력은 지우지 않고 stale 표시만 한다)
  - 법령 원문(조문) 또는 시행일·진행 상태 변경
  - 변경 항목 수정·반려
  - 구조화 AI 분석 결과 수정
  - 고객사 급여 규정·ERP 설정 변경 (프로필 버전 증가)
"""
import json

from ..extensions import db
from ..models import (CONFIRMED_STAGES, LAW_STAGES, ActionItem, ImpactHistory, ImpactResult, LawChangeItem,
                      LawStageHistory, User, now)
from .audit import log


# ---------------------------------------------------------------- 진행 상태
def change_stage(am, new_stage, user_id=None, note=None, source="MANUAL", effective_on=None):
    """진행 상태·시행일 변경을 같은 법령의 이력으로 남긴다(중복 등록 대신). 변경 없으면 False."""
    if new_stage not in LAW_STAGES:
        raise ValueError("알 수 없는 진행 상태")
    eff_changed = effective_on is not None and effective_on != am.effective_on
    if new_stage == am.stage and not eff_changed:
        return False
    db.session.add(LawStageHistory(amendment_id=am.id, from_stage=am.stage, to_stage=new_stage,
                                   effective_before=am.effective_on,
                                   effective_after=effective_on if eff_changed else am.effective_on,
                                   note=note, source=source, actor_id=user_id))
    was_confirmed = am.is_confirmed
    am.stage = new_stage
    if eff_changed:
        am.effective_on = effective_on
        for ci in am.change_items:
            if not ci.effective_on or ci.effective_on == effective_on or source == "COLLECT":
                ci.effective_on = effective_on
    am.stage_changed_at = now()
    reasons = []
    if eff_changed:
        reasons.append("시행일 변경")
    if was_confirmed != am.is_confirmed or new_stage == "REPEALED":
        reasons.append(f"진행 상태 변경({LAW_STAGES[new_stage]})")
    if reasons:
        mark_amendment(am, " · ".join(reasons), user_id)
    log("STAGE", "law_amendment", am.id, after={"stage": new_stage, "effective_on": am.effective_on, "note": note},
        actor_id=user_id)
    return True


def is_applicable_to_payroll(am):
    """미확정·폐지 법령은 실제 급여 기준표(rate_tables)에 자동 반영하지 않는다."""
    return am.stage in CONFIRMED_STAGES


# ---------------------------------------------------------------- 재검토 표시
def _mark(rows, reason, user_id=None):
    n = 0
    for r in rows:
        if r.stale and r.stale_reason and reason in r.stale_reason:
            continue
        r.stale = 1
        r.stale_reason = ((r.stale_reason + " / ") if r.stale_reason else "") + reason
        r.stale_reason = r.stale_reason[-300:]
        n += 1
    if n:
        _notify(rows, reason)
        log("STALE", "impact_result", None, after={"count": n, "reason": reason}, actor_id=user_id)
    return n


def _latest_rows(q):
    best = {}
    for r in q.all():
        k = (r.client_id, r.change_item_id)
        if k not in best or r.profile_version > best[k].profile_version:
            best[k] = r
    return list(best.values())


def mark_amendment(am, reason, user_id=None):
    ids = [ci.id for ci in am.change_items]
    rows = _latest_rows(ImpactResult.query.filter(ImpactResult.change_item_id.in_(ids or [-1])))
    return _mark(rows, f"[법령] {reason}", user_id)


def mark_item(item, reason, user_id=None):
    rows = _latest_rows(ImpactResult.query.filter_by(change_item_id=item.id))
    return _mark(rows, f"[변경항목] {reason}", user_id)


def mark_client(client, reason, user_id=None):
    rows = _latest_rows(ImpactResult.query.filter_by(client_id=client.id))
    rows = [r for r in rows if r.profile_version < client.version_no]
    return _mark(rows, f"[고객사] {reason}", user_id)


def _notify(rows, reason):
    from .notify import add as notify_add
    clients = {}
    for r in rows:
        clients.setdefault(r.client_id, r)
    reviewers = [u.id for u in User.query.filter(User.role.in_(("REVIEWER", "ADMIN"))).all()]
    for cid, r in clients.items():
        targets = {a.user_id for a in r.client.assignments} | set(reviewers)
        for uid in targets:
            notify_add(uid, "REANALYSIS", f"[재검토] {r.client.name} · {reason}",
                       f"/impact/?stale=1&client={cid}", f"stale-{cid}-{hash(reason) & 0xffffff}-{now()[:10]}")


def stale_results(client_ids=None):
    q = ImpactResult.query.filter(ImpactResult.stale == 1)
    if client_ids is not None:
        q = q.filter(ImpactResult.client_id.in_(client_ids or {-1}))
    return q.all()


def snapshot(row, reason, user_id=None):
    """덮어쓰기 전 영향 분석 결과·조치 상태를 이력으로 남긴다."""
    act = ActionItem.query.filter_by(impact_result_id=row.id).first()
    snap = {c: getattr(row, c) for c in ("verdict", "current_value", "required_value", "recommended_setting",
                                          "rationale", "priority", "is_tentative", "stale_reason",
                                          "affected_headcount", "cost_delta_monthly", "updated_at")}
    if act:
        snap["action"] = {"status": act.status, "assignee_id": act.assignee_id, "due_on": act.due_on,
                          "logs": len(act.logs)}
    db.session.add(ImpactHistory(impact_result_id=row.id, snapshot_json=json.dumps(snap, ensure_ascii=False),
                                 reason=reason, created_by=user_id))


def rerun_stale(results, user_id=None):
    """재검토 대상 재분석: 고객사 최신 프로필로 다시 판정한다."""
    from . import matcher
    by_client = {}
    for r in results:
        by_client.setdefault(r.client, set()).add(r.change_item_id)
    total = 0
    for client, item_ids in by_client.items():
        items = [i for i in LawChangeItem.query.filter(LawChangeItem.id.in_(item_ids)).all()]
        c, u = matcher.run([i.id for i in items], [client], user_id, reason="재검토 재분석")
        total += c + u
    for r in results:  # 같은 버전이면 matcher 가 stale 해제, 이전 버전 결과는 이력으로 보존
        if r.stale and r.profile_version < r.client.version_no:
            r.stale = 0
            r.stale_reason = ((r.stale_reason or "") + f" → v{r.client.version_no} 로 재분석됨")[-300:]
    return total
