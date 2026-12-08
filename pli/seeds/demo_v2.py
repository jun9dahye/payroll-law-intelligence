"""v2 데모 보강 데이터 (기존 데이터를 지우지 않고 없는 것만 추가 — 여러 번 실행해도 같은 결과).

- 근로기준법 제56조 가산율(원문 확인): 연장 50%, 야간 50%, 휴일 8시간 이내 50%, 8시간 초과 100%
- 데모 고객사 세부 프로필·급여 마감일 (비어 있는 경우만)
- 가명 임직원 명부(데모 표시 is_demo=1): 대표 케이스에서 규칙적으로 파생 — 실존 인물 아님
- KPI 목표·데모 예시값 (실측값과 구분 표시)
"""
import json

from app.extensions import db
from app.models import Client, ClientEmployee, KpiMeasurement, RateTable
from app.services.audit import log

LBS56 = "https://www.law.go.kr/법령/근로기준법/제56조"
VERIFIED_RATES = [  # key, value, valid_from, source, note — 2026-12-08 법령 원문 조회로 확인
    ("wage.overtime.rate", "50", "2018-03-20", LBS56, "근로기준법 제56조①: 통상임금의 100분의 50 이상 가산"),
    ("wage.night.rate", "50", "2018-03-20", LBS56, "근로기준법 제56조③: 22시~06시, 100분의 50 이상 가산"),
    ("wage.holiday.rate", "50", "2018-03-20", LBS56, "근로기준법 제56조②1: 8시간 이내 휴일근로 100분의 50"),
    ("wage.holiday_over8.rate", "100", "2018-03-20", LBS56, "근로기준법 제56조②2: 8시간 초과 휴일근로 100분의 100"),
]

DEMO_PROFILES = {
    "C001": dict(close_day=3, profile={"sites": ["본사", "평택공장"], "wage_system": "호봉제", "inclusive_wage": False,
                                       "shift_work": True, "night_work": True, "holiday_work": True,
                                       "foreign_workers": True, "daily_workers": False, "part_time": False,
                                       "severance_plan": "DB", "contact_name": "(가상) 인사팀 급여 담당 과장",
                                       "contact_email": "payroll@hanbit.example"}),
    "C002": dict(close_day=18, profile={"sites": ["판교 본사", "연구소"], "wage_system": "연봉제", "inclusive_wage": False,
                                        "shift_work": False, "night_work": False, "holiday_work": False,
                                        "foreign_workers": False, "daily_workers": False, "part_time": False,
                                        "severance_plan": "DC", "contact_name": "(가상) 경영지원팀 대리",
                                        "contact_email": "hr@nuri.example"}),
}
ROSTER_CLIENTS = ("C002",)  # 명부 기반(실인원) 데모 — 나머지는 대표 케이스 추정 기준으로 비교 가능


def _roster_for(c):
    sites = (c.profile.get("sites") or ["본사"])
    out, n = [], 0
    for case in c.sample_cases:
        w = int(case.headcount_weight or 1)
        for i in range(min(w, 12)):
            n += 1
            pay = case.pay
            out.append(ClientEmployee(
                client_id=c.id, emp_code=f"D{n:04d}", grade=case.label.split()[-1], is_demo=1,
                employment_type="계약직" if i % 5 == 4 else "정규직", pay_type="연봉제",
                site=sites[i % len(sites)], base=int(pay.get("base", 0) * (1 + 0.015 * (i % 6))),
                allowances_json=json.dumps(pay.get("allowances", []), ensure_ascii=False),
                monthly_hours=pay.get("monthly_hours", 209), dependents=case.dependents or 1,
                overtime_hours=float((i % 4) * 4), night_hours=float(2 if i % 7 == 0 else 0), holiday_hours=0.0))
    return out


def run_v2(verbose=True):
    added = {"rates": 0, "profiles": 0, "roster": 0, "kpi": 0}
    for key, val, frm, url, note in VERIFIED_RATES:
        if not RateTable.query.filter_by(key=key, valid_from=frm).first():
            db.session.add(RateTable(key=key, value=val, valid_from=frm, source_url=url, note=note))
            added["rates"] += 1
    for code, d in DEMO_PROFILES.items():
        c = Client.query.filter_by(code=code).first()
        if c and not c.profile_json:
            c.profile_json = json.dumps(d["profile"], ensure_ascii=False)
            c.close_day = c.close_day or d["close_day"]
            added["profiles"] += 1
    db.session.flush()
    for code in ROSTER_CLIENTS:
        c = Client.query.filter_by(code=code).first()
        if c and not ClientEmployee.query.filter_by(client_id=c.id).count():
            for e in _roster_for(c):
                db.session.add(e)
                added["roster"] += 1
    if not KpiMeasurement.query.filter(KpiMeasurement.kind.in_(("TARGET", "DEMO"))).count():
        for key, target, demo in (("research_minutes", 30, 25), ("analysis_minutes", 60, 48),
                                  ("impact_minutes", 20, 15), ("doc_minutes", 40, 30)):
            db.session.add(KpiMeasurement(kpi_key=key, kind="TARGET", period="2027", value=target,
                                          note="목표치(도입 계획)"))
            db.session.add(KpiMeasurement(kpi_key=key, kind="DEMO", period="데모", value=demo,
                                          note="데모 시연용 예시값 — 실측 아님"))
            added["kpi"] += 2
    if any(added.values()):
        log("SEED", "demo_v2", None, after=added)
    db.session.commit()
    if verbose:
        print(f"v2 데모 보강: {added}")
    return added
