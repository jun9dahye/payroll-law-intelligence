"""복수 법령 통합 시뮬레이션 (규칙 엔진만 사용, AI 미사용).

- 선택한 변경 항목을 '모두 동시에' 반영해 급여를 다시 계산한다(개별 증감 단순 합산 아님).
- 항목별 시행일을 반영해 해당 연도 월별로 기준표를 만들고, 실제 적용 개월 수로 연간 증감을 낸다.
  (시행일이 1일이면 그 달부터, 월 중간이면 다음 달부터 반영 — 일할 계산은 하지 않음)
- 비교 기준 3종: ① 현재 고객사 ERP 설정 ② 개정 전 법정 기준 ③ 개정 후 법정 기준
- 대상: 임직원 명부(실데이터)가 있으면 명부, 없으면 대표 케이스 × 인원 가중치(추정)
"""
import json
from collections import defaultdict
from datetime import date, timedelta

from ..extensions import db
from ..models import LawChangeItem, SimScenario
from . import calc, catalog
from .dates import parse
from .matcher import basis_of, population
from .rates import as_of, wht_lookup

FIELDS = [k for k, _ in calc.COMPARE_FIELDS]
FIELD_LABELS = dict(calc.COMPARE_FIELDS)
# 어떤 기준값이 어떤 결과 항목에 영향을 주는지 (항목별 변경 사유 표시용)
KEY_EFFECTS = {
    "ins.": ("employee_burden", "employer_burden", "net_pay", "employer_cost", "income_tax", "local_tax"),
    "nontax.": ("taxable", "nontax", "income_tax", "local_tax", "employee_burden", "employer_burden", "net_pay",
                "employer_cost"),
    "min_wage.": FIELDS,
    "wage.": FIELDS,
}
PAY_BANDS = [(0, 2_500_000, "250만 미만"), (2_500_000, 4_000_000, "250~400만"),
             (4_000_000, 6_000_000, "400~600만"), (6_000_000, None, "600만 이상")]


def start_month(effective_on, year):
    """해당 연도에서 처음 반영되는 월(1~12), 해당 없음은 None, 이전 연도 시행은 1."""
    e = parse(effective_on)
    if not e:
        return None
    if e.year < year:
        return 1
    if e.year > year:
        return None
    m = e.month if e.day == 1 else e.month + 1
    return m if m <= 12 else None


def _item_effective(item):
    return item.effective_on or item.amendment.effective_on


def baseline_rates(items, year):
    """개정 전 법정 기준: 해당 연도 1월 1일 기준표에서, 선택 항목의 키는 개정 전 값으로 되돌린다."""
    rates, src = as_of(f"{year}-01-01")
    for it in sorted(items, key=lambda i: _item_effective(i) or ""):
        if not it.target_key:
            continue
        if it.value_before:
            rates[it.target_key] = it.value_before
        else:
            eff = parse(_item_effective(it))
            if eff:
                prev, _ = as_of((eff - timedelta(days=1)).isoformat())
                if it.target_key in prev:
                    rates[it.target_key] = prev[it.target_key]
    return rates, src


def applied_rates(baseline, items, year, month=None):
    """month 에 적용되는 기준표. month=None 이면 선택 항목 전부 반영(완전 적용 상태)."""
    r = dict(baseline)
    flags = {"min_wage": None, "scope": False}
    for it in sorted(items, key=lambda i: _item_effective(i) or ""):
        sm = start_month(_item_effective(it), year)
        if month is not None and (sm is None or month < sm):
            continue
        kind = catalog.CATALOG.get(it.target_key or "", {}).get("kind")
        if kind == "scope":
            flags["scope"] = True
        elif it.target_key and it.value_after:
            r[it.target_key] = it.value_after
            if kind == "floor":
                flags["min_wage"] = it.value_after
    return r, flags


def erp_rates(client, baseline):
    r = dict(baseline)
    for s in client.erp_settings:
        meta = catalog.CATALOG.get(s.setting_key)
        if meta and meta.get("kind") in ("rate", "limit", "floor"):
            r[s.setting_key] = s.setting_value
    return r


def _pay_under(pay, flags):
    p = pay
    raised = 0
    if flags.get("scope"):  # 통상임금 범위 변경: 통상임금 제외 정기상여를 통상임금에 포함한 경우를 가정
        p = {**p, "allowances": [dict(a, in_ordinary=True) if "상여" in (a.get("name") or "") else dict(a)
                                 for a in p.get("allowances", [])]}
    if flags.get("min_wage"):
        p, raised = calc.apply_min_wage(p, flags["min_wage"])
    return p, raised


def _band(gross):
    for lo, hi, label in PAY_BANDS:
        if gross >= lo and (hi is None or gross < hi):
            return label
    return PAY_BANDS[-1][2]


def _reasons(items, before_rates, after_rates):
    out = defaultdict(list)
    for it in items:
        k = it.target_key or ""
        changed = before_rates.get(k) != after_rates.get(k) or catalog.CATALOG.get(k, {}).get("kind") == "scope"
        if not changed:
            continue
        label = f"{catalog.label(k)} {before_rates.get(k) or '-'} → {after_rates.get(k) or '범위 변경'}"
        for prefix, fields in KEY_EFFECTS.items():
            if k.startswith(prefix):
                for f in fields:
                    out[f].append(label)
    return dict(out)


def simulate(client, items, year, persist=False, name=None, user_id=None):
    items = [i for i in items if i.status != "REJECTED"]
    people = population(client)
    if not people:
        raise ValueError("임직원 명부나 대표 케이스가 없어 시뮬레이션할 수 없습니다(정보 부족).")
    ia = client.setting("ins.ia.rate")
    ia_rate = ia.setting_value if ia else "0"
    base_rates, src = baseline_rates(items, year)
    full_rates, full_flags = applied_rates(base_rates, items, year)
    erp = erp_rates(client, base_rates)
    wht = wht_lookup(f"{year}-01-01")
    reasons = _reasons(items, base_rates, full_rates)

    def run(pay, rates, deps):
        return calc.calc(pay, rates, deps, ia_rate, wht=wht, size_band=client.size_band)

    month_rates = {m: applied_rates(base_rates, items, year, m) for m in range(1, 13)}
    person_rows = []
    monthly = [{"month": m, "before": 0, "after": 0} for m in range(1, 13)]
    annual = {f: {"before": 0, "after": 0} for f in FIELDS}
    groups = {g: defaultdict(lambda: {"headcount": 0, "monthly_delta": 0, "annual_delta": 0})
              for g in ("grade", "employment_type", "site", "pay_band")}
    for p in people:
        w = p.weight or 1
        b = run(p.pay, base_rates, p.dependents)
        pay_full, raised = _pay_under(p.pay, full_flags)
        a = run(pay_full, full_rates, p.dependents)
        e = run(p.pay, erp, p.dependents)
        delta = {f: a[f] - b[f] for f in FIELDS}
        person_annual = 0
        for m in range(1, 13):
            r_m, flags_m = month_rates[m]
            pay_m, _ = _pay_under(p.pay, flags_m)
            am = run(pay_m, r_m, p.dependents) if (r_m != base_rates or flags_m != {"min_wage": None, "scope": False}) else b
            monthly[m - 1]["before"] += b["employer_cost"] * w
            monthly[m - 1]["after"] += am["employer_cost"] * w
            for f in FIELDS:
                annual[f]["before"] += b[f] * w
                annual[f]["after"] += am[f] * w
            person_annual += (am["employer_cost"] - b["employer_cost"]) * w
        gkeys = {"grade": p.group.get("grade") or "-", "employment_type": p.group.get("employment_type") or "미분류",
                 "site": p.group.get("site") or "미분류", "pay_band": _band(b["gross"])}
        for g, key in gkeys.items():
            groups[g][key]["headcount"] += w
            groups[g][key]["monthly_delta"] += delta["employer_cost"] * w
            groups[g][key]["annual_delta"] += person_annual
        person_rows.append({"label": p.label, "weight": w, "group": gkeys, "demo": p.group.get("demo"),
                            "erp": e, "before": b, "after": a, "delta": delta, "raised_base": raised,
                            "annual_employer_delta": person_annual})
    for m in monthly:
        m["delta"] = m["after"] - m["before"]
    totals = {}
    for f in FIELDS:
        bv, av = annual[f]["before"], annual[f]["after"]
        totals[f] = {"label": FIELD_LABELS[f], "before": bv, "after": av, "delta": av - bv,
                     "pct": round((av - bv) * 100 / bv, 2) if bv else None,
                     "monthly_full_delta": sum(r["delta"][f] * r["weight"] for r in person_rows),
                     "reasons": reasons.get(f, [])}
    # 법령별 기여도: 해당 항목만 적용한 연간 인건비 증감 (상호작용 차이는 별도 표시)
    contributions = []
    for it in items:
        if len(items) == 1:
            contributions.append({"item_id": it.id, "label": it.description, "annual_delta": totals["employer_cost"]["delta"]})
            break
        only = _annual_employer_delta(client, [it], year, people, base_rates, ia_rate, wht)
        contributions.append({"item_id": it.id, "label": it.description, "annual_delta": only})
    interaction = totals["employer_cost"]["delta"] - sum(c["annual_delta"] for c in contributions)
    result = {
        "year": year, "basis": basis_of(client), "headcount": sum(p.weight or 1 for p in people),
        "items": [{"id": it.id, "label": it.description, "key": it.target_key, "before": it.value_before,
                   "after": it.value_after, "effective_on": _item_effective(it),
                   "start_month": start_month(_item_effective(it), year),
                   "months_applied": (13 - start_month(_item_effective(it), year))
                   if start_month(_item_effective(it), year) else 0,
                   "tentative": int(not it.amendment.is_confirmed or it.status != "CONFIRMED"),
                   "stage": it.amendment.stage_label} for it in items],
        "rates_before": base_rates, "rates_after": full_rates, "rates_erp": erp,
        "rate_sources": {k: {"valid_from": r.valid_from, "source_url": r.source_url, "note": r.note}
                         for k, r in src.items()},
        "persons": person_rows, "monthly": monthly, "totals": totals,
        "groups": {g: dict(v) for g, v in groups.items()},
        "contributions": contributions, "interaction": interaction,
        "wht_method": f"간이세액표({wht.valid_from})" if wht else "근사 산식(간이세액표 미등록)",
        "engine_version": calc.ENGINE_VERSION,
        "notes": ["월 중간 시행 항목은 다음 달부터 반영(일할 계산 미반영)",
                  "미확정(입법예고·심의 중) 항목은 시나리오에만 반영되며 실제 급여 기준표에는 적용되지 않음",
                  "통상임금 범위 변경은 '통상임금 제외 정기상여를 포함'하는 가정으로 가산수당만 재계산"],
    }
    scen = None
    if persist:
        scen = SimScenario(client_id=client.id, name=name or f"{year}년 통합 시나리오", year=year,
                           item_ids_json=json.dumps([i.id for i in items]), basis=result["basis"],
                           result_json=json.dumps(result, ensure_ascii=False), annual_delta=totals["employer_cost"]["delta"],
                           engine_version=calc.ENGINE_VERSION, created_by=user_id)
        db.session.add(scen)
    return result, scen


def _annual_employer_delta(client, items, year, people, base_rates, ia_rate, wht):
    total = 0
    mr = {m: applied_rates(base_rates, items, year, m) for m in range(1, 13)}
    for p in people:
        w = p.weight or 1
        b = calc.calc(p.pay, base_rates, p.dependents, ia_rate, wht=wht, size_band=client.size_band)["employer_cost"]
        for m in range(1, 13):
            r_m, flags = mr[m]
            if r_m == base_rates and not flags["scope"] and not flags["min_wage"]:
                continue
            pay_m, _ = _pay_under(p.pay, flags)
            total += (calc.calc(pay_m, r_m, p.dependents, ia_rate, wht=wht,
                                size_band=client.size_band)["employer_cost"] - b) * w
    return total


def single_item_monthly_delta(client, item):
    """영향 분석용: 해당 항목 완전 적용 시 기업 인건비 월 증감(가중 합)."""
    year = (parse(_item_effective(item)) or date.today()).year
    people = population(client)
    if not people:
        return None
    base, _ = baseline_rates([item], year)
    full, flags = applied_rates(base, [item], year)
    ia = client.setting("ins.ia.rate")
    ia_rate = ia.setting_value if ia else "0"
    total = 0
    for p in people:
        b = calc.calc(p.pay, base, p.dependents, ia_rate, size_band=client.size_band)["employer_cost"]
        pay, _ = _pay_under(p.pay, flags)
        a = calc.calc(pay, full, p.dependents, ia_rate, size_band=client.size_band)["employer_cost"]
        total += (a - b) * (p.weight or 1)
    return total


def items_for(ids):
    return LawChangeItem.query.filter(LawChangeItem.id.in_(ids or [-1])).all()
