"""계산 엔진 단위 테스트 (손으로 검산한 값과 대조)."""
from app.services import calc

RATES_2026 = {"ins.np.rate": "9.5", "ins.np.upper": "6370000", "ins.np.lower": "400000", "ins.hi.rate": "7.19",
              "ins.ltc.ratio": "13.14", "ins.ei.employee_rate": "0.9", "ins.ei.employer_rate": "1.15",
              "nontax.meal.limit": "200000"}


def test_insurance_premiums_hand_checked():
    pay = {"base": 3000000, "allowances": [{"name": "식대", "amount": 200000, "nontax_code": "meal"}]}
    r = calc.calc(pay, RATES_2026, dependents=1, industrial_rate="1.0")
    assert r["gross"] == 3200000
    assert r["nontax"] == 200000 and r["taxable"] == 3000000
    assert r["np_employee"] == 142500          # 3,000,000 × 9.5% ÷ 2
    assert r["hi_employee"] == 107850          # 3,000,000 × 7.19% ÷ 2
    assert r["ltc_employee"] == 14170          # 107,850 × 13.14% = 14,171 → 10원 미만 절사
    assert r["ei_employee"] == 27000           # 3,000,000 × 0.9%
    assert r["ei_employer"] == 34500
    assert r["ia_employer"] == 30000
    assert r["employee_burden"] == 142500 + 107850 + 14170 + 27000


def test_nontax_over_limit_is_taxable():
    pay = {"base": 2000000, "allowances": [{"name": "식대", "amount": 250000, "nontax_code": "meal"}]}
    r = calc.calc(pay, RATES_2026)
    assert r["nontax"] == 200000 and r["taxable"] == 2050000


def test_np_upper_cap():
    pay = {"base": 9000000, "allowances": []}
    r = calc.calc(pay, RATES_2026)
    assert r["np_employee"] == 302570  # 6,370,000 × 9.5% ÷ 2 = 302,575 → 절사


def test_income_tax_monotonic_and_deterministic():
    low = calc.calc({"base": 2500000, "allowances": []}, RATES_2026)
    high = calc.calc({"base": 5000000, "allowances": []}, RATES_2026)
    again = calc.calc({"base": 5000000, "allowances": []}, RATES_2026)
    assert 0 <= low["income_tax"] < high["income_tax"]
    assert high == again
    assert high["local_tax"] == (high["income_tax"] // 100) * 10


def test_min_wage_raise():
    pay = {"base": 2000000, "monthly_hours": 209, "allowances": [{"name": "식대", "amount": 100000, "in_ordinary": True}]}
    raised_pay, raised = calc.apply_min_wage(pay, "10320")
    assert raised > 0
    assert calc.ordinary_hourly(raised_pay) >= 10320
    assert pay["base"] == 2000000  # 원본 불변
