"""규칙 기반 급여 계산 엔진.

- 생성형 AI를 사용하지 않는 결정적(deterministic) 순수 함수
- Decimal 사용, 법정 절사 규칙 적용 (10원 미만 절사 등)
- 모든 결과에 계산 trace 를 남긴다

※ 근로소득세: 관리자가 국세청 '근로소득 간이세액표'를 업로드(wht_table_rows)하면 표 조회값을 쓰고,
  표가 없거나 범위를 벗어나면 '연간 환산 근사 산식'을 쓴다. 어느 방식인지 결과에 표시한다.
※ 통상임금(in_ordinary)과 최저임금 산입범위(in_min_wage)는 서로 다른 기준이므로 별도로 계산한다.
※ 모든 요율·한도·가산율은 rate_tables(적용 기간·공식 출처)에서 읽는다. 키가 없으면 적용하지 않고 trace 에 남긴다.
"""
from decimal import ROUND_FLOOR, Decimal

from .catalog import NONTAX_TO_KEY

ENGINE_VERSION = "2.0.0"
D = Decimal


def d(v, default="0"):
    if v is None or v == "":
        return D(default)
    return D(str(v).replace(",", ""))


def floor_to(v, unit):
    unit = D(unit)
    return (D(v) / unit).to_integral_value(rounding=ROUND_FLOOR) * unit


def won(v):
    return int(floor_to(v, 1))


# ---------------------------------------------------------------- 근로소득세(근사)
def earned_income_deduction(total):
    t = total
    if t <= 5_000_000:
        v = t * D("0.7")
    elif t <= 15_000_000:
        v = 3_500_000 + (t - 5_000_000) * D("0.4")
    elif t <= 45_000_000:
        v = 7_500_000 + (t - 15_000_000) * D("0.15")
    elif t <= 100_000_000:
        v = 12_000_000 + (t - 45_000_000) * D("0.05")
    else:
        v = 14_750_000 + (t - 100_000_000) * D("0.02")
    return min(D(v), D(20_000_000))


TAX_BRACKETS = [  # (상한, 세율, 누진공제)
    (14_000_000, "0.06", 0),
    (50_000_000, "0.15", 1_260_000),
    (88_000_000, "0.24", 5_760_000),
    (150_000_000, "0.35", 15_440_000),
    (300_000_000, "0.38", 19_940_000),
    (500_000_000, "0.40", 25_940_000),
    (1_000_000_000, "0.42", 35_940_000),
    (None, "0.45", 65_940_000),
]


def progressive_tax(base):
    for cap, rate, ded in TAX_BRACKETS:
        if cap is None or base <= cap:
            return max(D(0), base * D(rate) - ded)
    return D(0)


def earned_income_tax_credit(calc_tax, total_pay):
    if calc_tax <= 1_300_000:
        credit = calc_tax * D("0.55")
    else:
        credit = 715_000 + (calc_tax - 1_300_000) * D("0.30")
    if total_pay <= 33_000_000:
        cap = D(740_000)
    elif total_pay <= 70_000_000:
        cap = max(D(740_000) - (total_pay - 33_000_000) * D("0.008"), D(660_000))
    else:
        cap = max(D(660_000) - (total_pay - 70_000_000) / 2, D(500_000))
    return min(credit, cap)


def monthly_income_tax(monthly_taxable, dependents, np_employee_monthly):
    annual = d(monthly_taxable) * 12
    if annual <= 0:
        return D(0), {}
    eid = earned_income_deduction(annual)
    earned = annual - eid
    personal = D(1_500_000) * max(int(dependents or 1), 1)
    pension = d(np_employee_monthly) * 12
    base = max(D(0), earned - personal - pension)
    calc_tax = progressive_tax(base)
    credit = earned_income_tax_credit(calc_tax, annual)
    final = max(D(0), calc_tax - credit)
    monthly = floor_to(final / 12, 10)
    return monthly, {
        "연간 총급여(과세)": won(annual), "근로소득공제": won(eid), "인적공제": won(personal),
        "연금보험료공제": won(pension), "과세표준": won(base), "산출세액": won(calc_tax),
        "근로소득세액공제": won(credit), "결정세액(연)": won(final),
    }


# ---------------------------------------------------------------- 급여 계산
def ordinary_monthly(pay):
    total = d(pay.get("base"))
    for a in pay.get("allowances", []):
        if a.get("in_ordinary", True):
            total += d(a.get("amount"))
    return total


def ordinary_hourly(pay):
    hours = d(pay.get("monthly_hours") or 209)
    return ordinary_monthly(pay) / hours


def min_wage_monthly(pay):
    """최저임금 산입 임금: 기본급 + 산입 대상 수당(in_min_wage). 연장·야간·휴일 가산수당은 제외."""
    total = d(pay.get("base"))
    for a in pay.get("allowances", []):
        if a.get("in_min_wage", True):
            total += d(a.get("amount"))
    return total


def min_wage_hourly(pay):
    """최저임금 비교용 시간급 = 산입 임금 ÷ 월 기준시간(유급 주휴 포함, 기본 209시간)."""
    hours = d(pay.get("monthly_hours") or 209)
    return min_wage_monthly(pay) / hours


def fmt_mult(m):
    return f"{m.normalize()}" if m == m.to_integral() else f"{m}"


def premium_pay(pay, rates, size_band=None):
    """연장·야간·휴일근로 수당(월). 5인 미만은 가산 의무 없음(통상시급 × 시간만).

    rates 키: wage.overtime.rate, wage.night.rate, wage.holiday.rate, wage.holiday_over8.rate (가산율 %)
    pay 키: overtime_hours, night_hours, holiday_hours, holiday_over8_hours
    """
    hourly = ordinary_hourly(pay)
    small = size_band == "5인미만"
    out, trace = D(0), []
    spec = [("overtime_hours", "wage.overtime.rate", "연장근로수당", True),
            ("night_hours", "wage.night.rate", "야간근로 가산수당", False),
            ("holiday_hours", "wage.holiday.rate", "휴일근로수당(8시간 이내)", True),
            ("holiday_over8_hours", "wage.holiday_over8.rate", "휴일근로수당(8시간 초과)", True)]
    for hk, rk, label, includes_base in spec:
        h = d(pay.get(hk))
        if h <= 0:
            continue
        add = D(0) if small else d(rates.get(rk))
        mult = (D(1) if includes_base else D(0)) + add / 100
        amt = floor_to(hourly * h * mult, 1)
        out += amt
        note = " (5인 미만: 가산 없음)" if small else f" [가산율 {add}%]"
        trace.append((label, f"통상시급 {won(hourly):,} × {h}h × {fmt_mult(mult)}{note}", won(amt)))
    return out, trace


def apply_min_wage(pay, min_wage):
    """최저임금 산입 임금(시간급 환산)이 최저임금 미달이면 기본급을 최저임금 수준으로 인상한 사본."""
    pay = {**pay, "allowances": [dict(a) for a in pay.get("allowances", [])]}
    hours = d(pay.get("monthly_hours") or 209)
    need = d(min_wage) * hours
    cur = min_wage_monthly(pay)
    raised = 0
    if cur < need:
        raised = won(need - cur + D("0.999"))  # 원 단위 올림
        pay["base"] = won(d(pay.get("base")) + raised)
    return pay, raised


def calc(pay, rates, dependents=1, industrial_rate="0", wht=None, size_band=None):
    """1명의 월 급여를 계산한다.

    pay: {"base": int, "allowances": [{"name","amount","nontax_code","in_ordinary","in_min_wage"}],
          "monthly_hours": 209, "overtime_hours"...}
    rates: {target_key: value} (rate_tables 기준)
    wht: callable(monthly_taxable, dependents) -> int | None  (간이세액표 조회, 없으면 근사 산식)
    """
    trace = []
    basis = {}
    base = d(pay.get("base"))
    gross = base
    nontax_total = D(0)
    used = {}  # 비과세 코드별 누적 (같은 코드 항목은 한도를 합산 적용)
    for a in pay.get("allowances", []):
        amt = d(a.get("amount"))
        gross += amt
        code = a.get("nontax_code") or ""
        if code:
            key = NONTAX_TO_KEY.get(code)
            limit = d(rates.get(key), "0") if key else D(0)
            prev = used.get(code, D(0))
            nt = max(D(0), min(amt, limit - prev))
            used[code] = prev + nt
            nontax_total += nt
            extra = f" − 기적용 {won(prev):,}" if prev else ""
            trace.append((f"비과세 {a.get('name')}", f"min({won(amt):,}, 한도 {won(limit):,}{extra})", won(nt)))
            basis[f"nontax:{a.get('name')}"] = {"keys": {key: rates.get(key)}, "rounding": "원 단위"}
    prem, prem_trace = premium_pay(pay, rates, size_band)
    if prem:
        gross += prem
        trace += prem_trace
        basis["premium"] = {"keys": {k: rates.get(k) for k in ("wage.overtime.rate", "wage.night.rate",
                                                                 "wage.holiday.rate", "wage.holiday_over8.rate")},
                            "rounding": "원 미만 절사", "note": "가산수당은 과세 처리(생산직 비과세 특례 미반영)"}
    taxable = gross - nontax_total
    trace.append(("과세소득", f"총지급 {won(gross):,} − 비과세 {won(nontax_total):,}", won(taxable)))

    # 국민연금: 기준소득월액(천원 미만 절사) 상·하한 적용, 근로자·사업주 각 1/2, 10원 미만 절사
    np_rate = d(rates.get("ins.np.rate"))
    np_base = floor_to(taxable, 1000)
    np_base = min(max(np_base, d(rates.get("ins.np.lower"), "0")), d(rates.get("ins.np.upper"), "99999999999"))
    np_half = floor_to(np_base * np_rate / 100 / 2, 10)
    trace.append(("국민연금(각)", f"기준소득월액 {won(np_base):,} × {np_rate}% ÷ 2", won(np_half)))

    basis["np"] = {"keys": {k: rates.get(k) for k in ("ins.np.rate", "ins.np.lower", "ins.np.upper")},
                   "rounding": "기준소득월액 천원 미만 절사, 보험료 10원 미만 절사"}

    # 건강보험: 보수월액 × 요율 ÷ 2, 10원 미만 절사. 보험료 상·하한(월 합계)은 기준표에 등록된 경우만 적용
    hi_rate = d(rates.get("ins.hi.rate"))
    hi_total = taxable * hi_rate / 100
    cap_note = ""
    if rates.get("ins.hi.premium_upper"):
        hi_total = min(hi_total, d(rates.get("ins.hi.premium_upper")))
        cap_note += f" · 상한 {won(d(rates.get('ins.hi.premium_upper'))):,}"
    if rates.get("ins.hi.premium_lower"):
        hi_total = max(hi_total, d(rates.get("ins.hi.premium_lower")))
        cap_note += f" · 하한 {won(d(rates.get('ins.hi.premium_lower'))):,}"
    hi_half = floor_to(hi_total / 2, 10)
    trace.append(("건강보험(각)", f"{won(taxable):,} × {hi_rate}% ÷ 2{cap_note or ' (보험료 상·하한 미등록)'}",
                  won(hi_half)))
    basis["hi"] = {"keys": {k: rates.get(k) for k in ("ins.hi.rate", "ins.hi.premium_upper",
                                                       "ins.hi.premium_lower")}, "rounding": "10원 미만 절사"}

    # 장기요양: 건강보험료 × (장기요양 비율)
    ltc_ratio = d(rates.get("ins.ltc.ratio"))
    ltc_half = floor_to(hi_half * ltc_ratio / 100, 10)
    trace.append(("장기요양(각)", f"건강보험료 {won(hi_half):,} × {ltc_ratio}%", won(ltc_half)))

    # 고용보험
    ei_e_rate = d(rates.get("ins.ei.employee_rate"))
    ei_r_rate = d(rates.get("ins.ei.employer_rate"))
    ei_emp = floor_to(taxable * ei_e_rate / 100, 10)
    ei_er = floor_to(taxable * ei_r_rate / 100, 10)
    trace.append(("고용보험(근로자)", f"{won(taxable):,} × {ei_e_rate}%", won(ei_emp)))
    trace.append(("고용보험(사업주)", f"{won(taxable):,} × {ei_r_rate}%", won(ei_er)))

    # 산재보험 (사업주 전액)
    ia_rate = d(industrial_rate)
    ia = floor_to(taxable * ia_rate / 100, 10)
    trace.append(("산재보험(사업주)", f"{won(taxable):,} × {ia_rate}%", won(ia)))

    basis["ltc"] = {"keys": {"ins.ltc.ratio": rates.get("ins.ltc.ratio")}, "rounding": "10원 미만 절사"}
    basis["ei"] = {"keys": {k: rates.get(k) for k in ("ins.ei.employee_rate", "ins.ei.employer_rate")},
                   "rounding": "10원 미만 절사"}
    basis["ia"] = {"keys": {"ins.ia.rate(고객사)": str(industrial_rate)}, "rounding": "10원 미만 절사"}

    table_tax = wht(won(taxable), int(dependents or 1)) if wht else None
    if table_tax is not None:
        tax, tax_method = D(table_tax), "TABLE"
        tax_detail = {"간이세액표": f"월 과세급여 {won(taxable):,}원 · 공제대상가족 {dependents}명"}
        trace.append(("근로소득세(간이세액표)", f"월 과세급여 {won(taxable):,} · 공제대상가족 {dependents}명", won(tax)))
    else:
        tax, tax_detail = monthly_income_tax(taxable, dependents, np_half)
        tax_method = "APPROX"
        trace.append(("근로소득세(근사)", "간이세액표 미등록 → 연간 환산 산식 ÷ 12, 10원 미만 절사", won(tax)))
    local = floor_to(tax * D("0.1"), 10)
    trace.append(("지방소득세", f"소득세 {won(tax):,} × 10%, 10원 미만 절사", won(local)))
    basis["income_tax"] = {"method": tax_method, "rounding": "10원 미만 절사"}

    emp_burden = np_half + hi_half + ltc_half + ei_emp
    er_burden = np_half + hi_half + ltc_half + ei_er + ia
    net = gross - emp_burden - tax - local
    return {
        "gross": won(gross),
        "nontax": won(nontax_total),
        "taxable": won(taxable),
        "np_employee": won(np_half), "np_employer": won(np_half),
        "hi_employee": won(hi_half), "hi_employer": won(hi_half),
        "ltc_employee": won(ltc_half), "ltc_employer": won(ltc_half),
        "ei_employee": won(ei_emp), "ei_employer": won(ei_er),
        "ia_employer": won(ia),
        "income_tax": won(tax), "local_tax": won(local),
        "employee_burden": won(emp_burden),
        "employer_burden": won(er_burden),
        "net_pay": won(net),
        "employer_cost": won(gross + er_burden),
        "premium_pay": won(prem),
        "ordinary_hourly": won(ordinary_hourly(pay)),
        "min_wage_hourly": won(min_wage_hourly(pay)),
        "tax_method": tax_method,
        "trace": [list(t) for t in trace],
        "tax_detail": tax_detail,
        "basis": basis,
    }


COMPARE_FIELDS = [
    ("gross", "세전 급여"), ("taxable", "과세 급여"), ("nontax", "비과세 급여"),
    ("income_tax", "근로소득세"), ("local_tax", "지방소득세"),
    ("employee_burden", "근로자 부담 사회보험료"), ("employer_burden", "사업주 부담 사회보험료"),
    ("net_pay", "실수령액"), ("employer_cost", "기업 총인건비(월)"),
]


def compare(before, after):
    return {k: after[k] - before[k] for k, _ in COMPARE_FIELDS}
