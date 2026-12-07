"""개정 전후 급여·인건비 시뮬레이션 (규칙 엔진만 사용)."""
import json
from datetime import timedelta

from ..extensions import db
from ..models import ImpactResult, Simulation
from . import calc, catalog
from .dates import parse
from .rates import as_of


def scenario_rates(item):
    """(개정 전 기준표, 개정 후 기준표, 출처). 개정 후는 '전날 기준표 + 이 변경 항목만 반영'."""
    eff = parse(item.effective_on or item.amendment.effective_on)
    before, src = as_of((eff - timedelta(days=1)).isoformat())
    after = dict(before)
    if item.target_key and item.value_after:
        after[item.target_key] = item.value_after
    return before, after, src


def run(client, item, user_id=None):
    before_rates, after_rates, src = scenario_rates(item)
    ia = client.setting("ins.ia.rate")
    ia_rate = ia.setting_value if ia else "0"
    kind = catalog.CATALOG.get(item.target_key or "", {}).get("kind")
    rows, tot_m = [], 0
    totals = {"employee_burden": 0, "employer_burden": 0, "taxable": 0, "net_pay": 0, "employer_cost": 0,
              "gross": 0, "income_tax": 0, "local_tax": 0}
    for case in client.sample_cases:
        pay = case.pay
        b = calc.calc(pay, before_rates, case.dependents, ia_rate)
        pay_after, raised = pay, 0
        if kind == "floor":
            pay_after, raised = calc.apply_min_wage(pay, after_rates.get(item.target_key))
        a = calc.calc(pay_after, after_rates, case.dependents, ia_rate)
        delta = calc.compare(b, a)
        w = case.headcount_weight or 1
        for k in totals:
            totals[k] += delta[k] * w
        tot_m += delta["employer_cost"] * w
        rows.append({"label": case.label, "weight": w, "before": b, "after": a, "delta": delta,
                     "raised_base": raised})
    result = {
        "rows": rows,
        "totals_monthly": totals,
        "totals_annual": {k: v * 12 for k, v in totals.items()},
        "rates_before": before_rates, "rates_after": after_rates,
        "rate_sources": {k: {"valid_from": r.valid_from, "source_url": r.source_url} for k, r in src.items()},
        "changed_key": item.target_key, "engine_version": calc.ENGINE_VERSION,
        "note": "근로소득세는 연간 환산 근사 산식 — 간이세액표와 차이가 있을 수 있음",
    }
    impact = ImpactResult.query.filter_by(client_id=client.id, change_item_id=item.id) \
        .order_by(ImpactResult.profile_version.desc()).first()
    sim = Simulation(client_id=client.id, change_item_id=item.id, impact_result_id=impact.id if impact else None,
                     base_date=item.effective_on,
                     input_json=json.dumps({"cases": [c.pay | {"label": c.label, "dependents": c.dependents,
                                                               "weight": c.headcount_weight}
                                                      for c in client.sample_cases], "ia_rate": ia_rate},
                                           ensure_ascii=False),
                     result_json=json.dumps(result, ensure_ascii=False),
                     total_monthly_delta=tot_m, total_annual_delta=tot_m * 12,
                     engine_version=calc.ENGINE_VERSION, created_by=user_id)
    db.session.add(sim)
    return sim
