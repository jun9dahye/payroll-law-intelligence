"""고객사별 법령 영향 분석.

1차 규칙 매칭: 변경 항목 target_key ↔ 고객사 ERP 설정·급여 항목·규정 직접 비교
2차 AI 보조: 규칙으로 판정할 수 없는 서술형/범위 변경만 (오프라인이면 전문가 검토)
"""
import json
from datetime import date

from ..extensions import db
from ..models import NONTAX_CODES, ActionItem, ImpactResult, LawChangeItem
from . import ai, calc, catalog
from .audit import log
from .dates import days_until, first_pay_month, minus_business_days, parse
from .textutil import fmt_num

AFFECTING = ("CHANGE_REQUIRED", "CHANGE_RECOMMENDED", "NEEDS_EXPERT", "INSUFFICIENT_INFO")


def _num(v):
    try:
        return calc.d(v)
    except Exception:
        return None


def _fmt(v, unit):
    if v in (None, ""):
        return "-"
    n = _num(v)
    if n is None:
        return str(v)
    if unit == "원":
        return f"{int(n):,}원"
    return f"{fmt_num(n)}{unit or ''}"


def evaluate(client, item):
    """단일 고객사 × 변경 항목 판정. dict 반환 (DB 저장 전)."""
    meta = catalog.CATALOG.get(item.target_key or "", {})
    unit = meta.get("unit") or item.unit or ""
    after = item.value_after
    res = dict(verdict="NEEDS_EXPERT", current_value=None, required_value=_fmt(after, unit),
               recommended_setting=None, affected=[], rationale="", match_method="RULE", action="")

    # 적용 조건(사업장 규모) 확인
    bands = item.conditions.get("size_bands") or []
    if bands and client.size_band not in bands:
        res.update(verdict="NOT_APPLICABLE",
                   rationale=f"적용 대상 규모({', '.join(bands)})에 해당하지 않음 (고객사: {client.size_band})")
        return res

    kind = meta.get("kind")
    key = item.target_key

    if kind == "rate":
        s = client.setting(key)
        if s is None:
            res.update(verdict="INSUFFICIENT_INFO", rationale=f"ERP 설정값({meta['label']})이 등록되어 있지 않아 비교 불가",
                       action="고객사 ERP 설정값을 확인·등록 후 재분석")
            return res
        res["current_value"] = _fmt(s.setting_value, unit)
        if _num(s.setting_value) == _num(after):
            res.update(verdict="COMPLIANT", rationale=f"ERP 설정 {res['current_value']} = 개정 기준 {res['required_value']}")
        else:
            res.update(verdict="CHANGE_REQUIRED",
                       rationale=f"ERP 설정 {res['current_value']} ≠ 개정 기준 {res['required_value']}",
                       recommended_setting=f"{meta['label']} {res['current_value']} → {res['required_value']}"
                                           + (f" (ERP 항목: {s.erp_native_key})" if s.erp_native_key else ""),
                       affected=["4대보험 공제"] if key.startswith("ins.") else [meta["label"]],
                       action="시행일 이전 ERP 요율·기준값 변경 후 테스트 급여 대조")
        return res

    if kind == "limit":
        code = meta["nontax_code"]
        pays = [p for p in client.pay_items if p.nontax_code == code]
        if not pays:
            res.update(verdict="NOT_APPLICABLE", rationale=f"{NONTAX_CODES.get(code, code)} 비과세 항목 미지급")
            return res
        res["affected"] = [p.name for p in pays]
        s = client.setting(key)
        if s is None:
            res.update(verdict="INSUFFICIENT_INFO", rationale=f"ERP 비과세 한도 설정({meta['label']}) 미등록",
                       action="ERP 비과세 한도 설정 확인·등록 후 재분석")
            return res
        res["current_value"] = _fmt(s.setting_value, unit)
        if _num(s.setting_value) == _num(after):
            res.update(verdict="COMPLIANT", rationale=f"ERP 한도 {res['current_value']} = 개정 한도 {res['required_value']}")
            return res
        before = _num(item.value_before) or _num(s.setting_value)
        new = _num(after)
        over = [p for p in pays if p.amount and _num(p.amount) > min(before, new)]
        rec = f"ERP {meta['label']} {res['current_value']} → {res['required_value']}"
        if over:
            names = ", ".join(f"{p.name} {p.amount:,}원" for p in over)
            res.update(verdict="CHANGE_REQUIRED", recommended_setting=rec,
                       rationale=f"지급액({names})이 한도 변경 구간에 걸쳐 과세소득·원천세가 달라짐",
                       action="ERP 비과세 한도 변경, 원천세·4대보험 보수월액 재산정 확인")
        else:
            res.update(verdict="CHANGE_RECOMMENDED", recommended_setting=rec,
                       rationale="현재 지급액은 한도 이내라 세액 영향은 없으나 ERP 기준값 갱신 필요",
                       action="ERP 비과세 한도 기준값 갱신")
        return res

    if kind == "floor":  # 최저임금 — 최저임금 산입범위 기준 시간급 (통상임금과 별도 로직)
        cases = population(client)
        s = client.setting(key)
        res["current_value"] = _fmt(s.setting_value, unit) if s else None
        if not cases:
            res.update(verdict="INSUFFICIENT_INFO", rationale="대표 케이스·임직원 명부가 없어 최저임금 충족 여부 판단 불가",
                       action="대표 케이스 등록 후 재분석")
            return res
        low = min(cases, key=lambda c: calc.min_wage_hourly(c.pay))
        hourly = calc.min_wage_hourly(low.pay)
        res["affected"] = ["기본급"]
        if hourly < _num(after):
            res.update(verdict="CHANGE_REQUIRED",
                       rationale=f"'{low.label}' 최저임금 산입 시간급 {int(hourly):,}원 < 개정 최저임금 {res['required_value']}",
                       recommended_setting=f"최저임금 미달 구간 기본급 인상, ERP 최저임금 기준값 → {res['required_value']}",
                       action="최저임금 미달 직군 임금 조정안 고객사 협의, ERP 기준값 변경")
        elif s is None or _num(s.setting_value) != _num(after):
            res.update(verdict="CHANGE_RECOMMENDED",
                       rationale=f"최저 산입 시간급 {int(hourly):,}원은 기준 충족, ERP 최저임금 기준값 갱신 필요",
                       recommended_setting=f"ERP 최저임금 기준값 {res['current_value'] or '미등록'} → {res['required_value']}",
                       action="ERP 최저임금 점검 기준값 갱신")
        else:
            res.update(verdict="COMPLIANT", rationale=f"최저 산입 시간급 {int(hourly):,}원 ≥ 기준, ERP 기준값 일치")
        return res

    if kind == "multiplier":
        rule = next((r for r in client.rules if r.rule_type == meta["rule_type"]), None)
        cur = rule.params.get(meta["param"]) if rule else None
        if cur is None:
            res.update(verdict="INSUFFICIENT_INFO", rationale=f"{meta['label']} 규정 미등록", action="급여 규정 확인 후 재분석")
            return res
        res["current_value"] = _fmt(cur, unit)
        if _num(cur) >= _num(after):
            res.update(verdict="COMPLIANT", rationale=f"규정 {res['current_value']} ≥ 기준 {res['required_value']}")
        else:
            res.update(verdict="CHANGE_REQUIRED", rationale=f"규정 {res['current_value']} < 기준 {res['required_value']}",
                       recommended_setting=f"{meta['label']} {res['current_value']} → {res['required_value']}",
                       affected=[meta["label"]], action="급여 규정 및 ERP 수당 계산식 수정")
        return res

    # scope / 키 없음 → AI 보조 판정, 없으면 전문가 검토
    if kind == "scope":
        bonus = [p for p in client.pay_items if p.category == "상여"]
        if not bonus:
            res.update(verdict="NOT_APPLICABLE", rationale="정기상여 등 통상임금 범위 논점 항목 없음")
            return res
        excluded = [p for p in bonus if not p.in_ordinary_wage]
        res["affected"] = [p.name for p in excluded or bonus]
        if not excluded:
            res.update(verdict="COMPLIANT", rationale="상여 항목이 이미 통상임금에 포함되어 있음")
            return res
    out = ai.match_text(client, item)
    if out:
        res.update(verdict=out["verdict"], rationale=out["rationale"], match_method="AI",
                   affected=out.get("affected_pay_items") or res["affected"], action=out.get("recommended_action", ""))
        return res
    res.update(verdict="NEEDS_EXPERT",
               rationale=(f"통상임금 제외 상여({', '.join(res['affected'])})의 지급조건 검토 필요"
                          if kind == "scope" else "규칙으로 판정할 수 없는 서술형 변경"),
               action="세무·노무 전문가 검토 요청")
    return res


class _Person:
    """판정·시뮬레이션 공통 대상 (명부 1인 또는 대표 케이스)."""

    def __init__(self, label, pay, dependents, weight, group=None):
        self.label, self.pay, self.dependents, self.weight, self.group = label, pay, dependents, weight, group or {}


def population(client):
    """임직원 명부(실데이터)가 있으면 명부, 없으면 대표 케이스(추정). 명부 1인 = weight 1."""
    from ..models import ClientEmployee
    emps = ClientEmployee.query.filter_by(client_id=client.id).all()
    if emps:
        return [_Person(e.emp_code, e.pay, e.dependents, 1,
                        {"grade": e.grade, "employment_type": e.employment_type, "site": e.site,
                         "pay_type": e.pay_type, "demo": e.is_demo}) for e in emps]
    return [_Person(c.label, c.pay, c.dependents, c.headcount_weight or 1, {"grade": c.label})
            for c in client.sample_cases]


def basis_of(client):
    from ..models import ClientEmployee
    if ClientEmployee.query.filter_by(client_id=client.id).count():
        return "ACTUAL"
    return "ESTIMATE" if client.sample_cases else "UNKNOWN"


def headcount_for(client, item, verdict):
    """영향 인원. 명부=실제 인원, 대표 케이스=가중치 합(추정), 둘 다 없으면 None(정보 부족). 임의 생성 금지."""
    if verdict in ("COMPLIANT", "NOT_APPLICABLE"):
        return 0, basis_of(client)
    meta = catalog.CATALOG.get(item.target_key or "", {})
    people = population(client)
    if not people:
        return None, "UNKNOWN"
    kind = meta.get("kind")
    if kind == "floor" and item.value_after:
        sel = [p for p in people if calc.min_wage_hourly(p.pay) < _num(item.value_after)]
        if not sel and verdict == "CHANGE_REQUIRED":
            sel = people
    elif kind == "limit":
        code = meta.get("nontax_code")
        sel = [p for p in people if any(a.get("nontax_code") == code for a in p.pay.get("allowances", []))]
    else:
        sel = people
    return sum(p.weight for p in sel), basis_of(client)


def priority_of(verdict, effective_on, headcount):
    if verdict in ("COMPLIANT", "NOT_APPLICABLE"):
        return "L"
    score = {"CHANGE_REQUIRED": 3, "CHANGE_RECOMMENDED": 1, "NEEDS_EXPERT": 2,
             "INSUFFICIENT_INFO": 2}.get(verdict, 0)
    left = days_until(effective_on)
    if left is not None:
        score += 2 if left <= 30 else (1 if left <= 60 else 0)
    if (headcount or 0) >= 300:
        score += 1
    return "H" if score >= 4 else ("M" if score >= 2 else "L")


def run(change_item_ids, clients, user_id=None, reason=None):
    """영향 분석 실행. 같은 고객사 프로필 버전이면 결과를 갱신한다(갱신 전 스냅샷 보존). (생성 수, 갱신 수)"""
    from .reanalysis import snapshot
    created = updated = 0
    items = LawChangeItem.query.filter(LawChangeItem.id.in_(change_item_ids)).all()
    for item in items:
        if item.status == "REJECTED":
            continue
        am = item.amendment
        for client in clients:
            r = evaluate(client, item)
            month, pay_date, mid = first_pay_month(item.effective_on or am.effective_on,
                                                   client.pay_day, client.pay_period_rule)
            rationale = r["rationale"] + (" · 월중 시행: 해당 월 일할 적용 검토" if mid else "")
            if item.status != "CONFIRMED":
                rationale += " · 변경 항목 미확정(검토자 승인 전)"
            row = ImpactResult.query.filter_by(client_id=client.id, change_item_id=item.id,
                                               profile_version=client.version_no).first()
            is_new = row is None
            if is_new:
                row = ImpactResult(client_id=client.id, change_item_id=item.id, profile_version=client.version_no,
                                   created_by=user_id)
                db.session.add(row)
            before = None if is_new else {"verdict": row.verdict}
            if not is_new:
                snapshot(row, reason or "영향 분석 재실행", user_id)
            row.verdict = r["verdict"]
            row.current_value = r["current_value"]
            row.required_value = r["required_value"]
            row.recommended_setting = r["recommended_setting"]
            row.affected_pay_items = json.dumps(r["affected"], ensure_ascii=False)
            row.first_pay_month, row.first_pay_date = month, pay_date
            row.action_summary = r["action"]
            row.priority = priority_of(r["verdict"], item.effective_on, client.headcount)
            row.match_method = r["match_method"]
            row.rationale = rationale
            row.citation_ids = json.dumps([item.article_id])
            row.needs_expert = int(bool(item.needs_expert) or r["verdict"] == "NEEDS_EXPERT")
            row.is_tentative = int(not am.is_confirmed or item.status != "CONFIRMED")
            row.stale, row.stale_reason = 0, None
            row.affected_headcount, row.headcount_basis = headcount_for(client, item, r["verdict"])
            row.cost_delta_monthly = _cost_delta(client, item, r["verdict"])
            db.session.flush()
            _ensure_action(row, client, pay_date)
            log("IMPACT_RUN", "impact_result", row.id, before=before, after={"verdict": row.verdict},
                actor_id=user_id)
            created += is_new
            updated += not is_new
    return created, updated


def _cost_delta(client, item, verdict):
    """기업 인건비 월 증감(규칙 엔진). 수치 변경이 없거나 대상이 아니면 None."""
    if verdict in ("COMPLIANT", "NOT_APPLICABLE", "INSUFFICIENT_INFO") or not item.value_after:
        return None
    try:
        from .multisim import single_item_monthly_delta
        return single_item_monthly_delta(client, item)
    except Exception:  # 계산 불가 → 표시 생략 (판정에는 영향 없음)
        return None


def _ensure_action(row, client, pay_date):
    act = ActionItem.query.filter_by(impact_result_id=row.id).first()
    if act:
        return act
    due = None
    if pay_date:
        due = minus_business_days(parse(pay_date), 5)
        due = max(due, date.today()).isoformat()
    assignee = next((a.user_id for a in client.assignments), None)
    act = ActionItem(impact_result_id=row.id, client_id=client.id, assignee_id=assignee, due_on=due,
                     status="UNREVIEWED", checklist_json="{}")
    db.session.add(act)
    return act
