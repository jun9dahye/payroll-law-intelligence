"""시행일 → 급여 반영월, 조치 기한 계산."""
import calendar
from datetime import date, timedelta


def parse(s):
    return date.fromisoformat(s) if s else None


def add_months(d, n):
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def pay_date_for(work_month, pay_day, rule):
    """귀속월(work_month의 1일) 급여의 지급일. rule: 당월 / 익월"""
    target = work_month if rule == "당월" else add_months(work_month, 1)
    day = min(pay_day or 25, calendar.monthrange(target.year, target.month)[1])
    return date(target.year, target.month, day)


def first_pay_month(effective_on, pay_day, rule):
    """시행일 이후 처음 개정 기준이 적용되는 귀속월과 그 지급일.

    시행일이 1일이면 그 달 귀속분부터, 월 중간이면 그 달은 일할(혼재)이므로 표시상 그 달로 하되
    rationale 에 '월중 시행' 을 남긴다.
    """
    eff = parse(effective_on)
    if not eff:
        return None, None, False
    month = date(eff.year, eff.month, 1)
    mid_month = eff.day != 1
    return month.strftime("%Y-%m"), pay_date_for(month, pay_day, rule).isoformat(), mid_month


def minus_business_days(d, n):
    cur = d
    while n > 0:
        cur -= timedelta(days=1)
        if cur.weekday() < 5:
            n -= 1
    return cur


def days_until(s, today=None):
    t = today or date.today()
    p = parse(s)
    return (p - t).days if p else None
