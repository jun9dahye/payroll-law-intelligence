"""규칙 기반 급여 계산 엔진.

- 생성형 AI를 사용하지 않는 결정적(deterministic) 순수 함수
- Decimal 사용, 법정 절사 규칙 적용 (10원 미만 절사 등)
- 모든 결과에 계산 trace 를 남긴다

※ 근로소득세는 간이세액표 대신 '연간 환산 근사 산식'을 쓴다. 실제 간이세액표와 차이가 날 수 있으므로
  화면에 근사치임을 표시한다. (간이세액표 데이터 적재는 Phase 2)
"""
from decimal import ROUND_FLOOR, Decimal

from .catalog import NONTAX_TO_KEY

ENGINE_VERSION = "1.0.0"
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


def apply_min_wage(pay, min_wage):
    """통상시급이 최저임금 미달이면 기본급을 최저임금 수준으로 인상한 사본을 돌려준다."""
    pay = {**pay, "allowances": [dict(a) for a in pay.get("allowances", [])]}
    hours = d(pay.get("monthly_hours") or 209)
    need = d(min_wage) * hours
    cur = ordinary_monthly(pay)
    raised = 0
    if cur < need:
        raised = won(need - cur + D("0.999"))  # 원 단위 올림
        pay["base"] = won(d(pay.get("base")) + raised)
    return pay, raised


def calc(pay, rates, dependents=1, industrial_rate="0"):
    """대표 케이스 1명의 월 급여를 계산한다.

    pay: {"base": int, "allowances": [{"name","amount","nontax_code","in_ordinary"}], "monthly_hours": 209}
    rates: {target_key: value} (rate_tables 기준)
    """
    trace = []
    base = d(pay.get("base"))
    gross = base
    nontax_total = D(0)
    for a in pay.get("allowances", []):
        amt = d(a.get("amount"))
        gross += amt
        code = a.get("nontax_code") or ""
        if code:
            key = NONTAX_TO_KEY.get(code)
            limit = d(rates.get(key), "0") if key else D(0)
            nt = min(amt, limit)
            nontax_total += nt
            trace.append((f"비과세 {a.get('name')}", f"min({won(amt):,}, 한도 {won(limit):,})", won(nt)))
    taxable = gross - nontax_total
    trace.append(("과세소득", f"총지급 {won(gross):,} − 비과세 {won(nontax_total):,}", won(taxable)))

    # 국민연금: 기준소득월액(천원 미만 절사) 상·하한 적용, 근로자·사업주 각 1/2, 10원 미만 절사
    np_rate = d(rates.get("ins.np.rate"))
    np_base = floor_to(taxable, 1000)
    np_base = min(max(np_base, d(rates.get("ins.np.lower"), "0")), d(rates.get("ins.np.upper"), "99999999999"))
    np_half = floor_to(np_base * np_rate / 100 / 2, 10)
    trace.append(("국민연금(각)", f"기준소득월액 {won(np_base):,} × {np_rate}% ÷ 2", won(np_half)))

    # 건강보험: 보수월액 × 요율 ÷ 2, 10원 미만 절사
    hi_rate = d(rates.get("ins.hi.rate"))
    hi_half = floor_to(taxable * hi_rate / 100 / 2, 10)
    trace.append(("건강보험(각)", f"{won(taxable):,} × {hi_rate}% ÷ 2", won(hi_half)))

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

    tax, tax_detail = monthly_income_tax(taxable, dependents, np_half)
    local = floor_to(tax * D("0.1"), 10)
    trace.append(("근로소득세(근사)", "연간 환산 산식 ÷ 12, 10원 미만 절사", won(tax)))
    trace.append(("지방소득세", f"소득세 {won(tax):,} × 10%", won(local)))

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
        "ordinary_hourly": won(ordinary_hourly(pay)),
        "trace": [list(t) for t in trace],
        "tax_detail": tax_detail,
    }


COMPARE_FIELDS = [
    ("gross", "총지급액"), ("taxable", "과세소득"), ("employee_burden", "근로자 4대보험 부담"),
    ("employer_burden", "기업 4대보험·산재 부담"), ("income_tax", "근로소득세"), ("local_tax", "지방소득세"),
    ("net_pay", "예상 실수령액"), ("employer_cost", "기업 인건비(월)"),
]


def compare(before, after):
    return {k: after[k] - before[k] for k, _ in COMPARE_FIELDS}
