"""개발·테스트용 시드 데이터.

- 고객사는 모두 가상이다. 실제 임직원 개인정보를 넣지 않는다.
- 법령 조문은 Payroll 시연용으로 요약·재구성한 샘플 문장이다. 실무 사용 전 반드시 공식 원문과 대조한다.
- '(가상 시나리오)' 로 표시된 개정 건은 실제로 존재하지 않는 시연용 가정이다.
- 기준표 값은 공개 고시를 바탕으로 입력한 샘플이며, 운영 전 공식 고시로 재확인한다.
"""
import json

from app.extensions import db
from app.models import (ClientAssignment, Client, ClientRule, ErpSetting, LawAmendment, LawArticle,
                        LawChangeItem, LawSource, PayItem, RateTable, SampleCase, User, now)
from app.services import importer, matcher, rag

# 로컬 시연용 계정. 운영 배포 전에 반드시 비밀번호를 바꾸거나 계정을 새로 만든다.
DEMO_PASSWORD = "Pli!2026demo"
USERS = [
    ("admin", "관리자", "ADMIN"),
    ("consult1", "김컨설", "CONSULTANT"),
    ("consult2", "이컨설", "CONSULTANT"),
    ("review1", "박검토", "REVIEWER"),
    ("viewer1", "최조회", "VIEWER"),
]

LAW_SOURCES = [
    ("소득세법", "법률", "기획재정부", "WHT,YEAR_END"),
    ("소득세법 시행령", "시행령", "기획재정부", "WHT,YEAR_END"),
    ("조세특례제한법", "법률", "기획재정부", "WHT,YEAR_END"),
    ("근로기준법", "법률", "고용노동부", "PAYROLL,ATTENDANCE,LEAVE"),
    ("근로기준법 시행령", "시행령", "고용노동부", "PAYROLL,ATTENDANCE"),
    ("최저임금법", "법률", "고용노동부", "PAYROLL"),
    ("최저임금 고시", "고시", "고용노동부", "PAYROLL"),
    ("국민연금법", "법률", "보건복지부", "INSURANCE"),
    ("국민건강보험법 시행령", "시행령", "보건복지부", "INSURANCE"),
    ("고용보험법", "법률", "고용노동부", "INSURANCE"),
    ("산업재해보상보험법", "법률", "고용노동부", "INSURANCE"),
    ("근로자퇴직급여 보장법", "법률", "고용노동부", "SEVERANCE"),
    ("남녀고용평등과 일·가정 양립 지원에 관한 법률", "법률", "고용노동부", "LEAVE"),
    ("통상임금 노사지도 지침", "행정해석", "고용노동부", "PAYROLL"),
]

LAW = "https://www.law.go.kr"
RATES = [  # key, value, valid_from, source, note
    ("min_wage.hourly", "10030", "2025-01-01", "https://www.minimumwage.go.kr", "2025년 최저임금(샘플)"),
    ("min_wage.hourly", "10320", "2026-01-01", "https://www.minimumwage.go.kr", "2026년 최저임금(샘플)"),
    ("ins.np.rate", "9.0", "2025-01-01", "https://www.nps.or.kr", "국민연금 보험료율(샘플)"),
    ("ins.np.rate", "9.5", "2026-01-01", "https://www.nps.or.kr", "연금개혁 단계 인상 1단계(샘플)"),
    ("ins.np.upper", "6170000", "2025-01-01", "https://www.nps.or.kr", "기준소득월액 상한(샘플)"),
    ("ins.np.lower", "390000", "2025-01-01", "https://www.nps.or.kr", "기준소득월액 하한(샘플)"),
    ("ins.np.upper", "6370000", "2025-07-01", "https://www.nps.or.kr", "기준소득월액 상한(샘플)"),
    ("ins.np.lower", "400000", "2025-07-01", "https://www.nps.or.kr", "기준소득월액 하한(샘플)"),
    ("ins.hi.rate", "7.09", "2025-01-01", "https://www.nhis.or.kr", "건강보험료율(샘플)"),
    ("ins.hi.rate", "7.19", "2026-01-01", "https://www.nhis.or.kr", "건강보험료율(샘플)"),
    ("ins.ltc.ratio", "12.95", "2025-01-01", "https://www.longtermcare.or.kr", "장기요양: 건보료 대비(샘플)"),
    ("ins.ltc.ratio", "13.14", "2026-01-01", "https://www.longtermcare.or.kr", "장기요양: 건보료 대비(샘플)"),
    ("ins.ei.employee_rate", "0.9", "2025-01-01", "https://www.ei.go.kr", "실업급여 근로자분(샘플)"),
    ("ins.ei.employer_rate", "1.15", "2025-01-01", "https://www.ei.go.kr", "실업급여+고용안정(150인 미만)(샘플)"),
    ("nontax.meal.limit", "200000", "2023-01-01", LAW, "식대 비과세 월 한도(샘플)"),
    ("nontax.childcare.limit", "200000", "2024-01-01", LAW, "출산·보육수당 비과세 월 한도(샘플)"),
    ("nontax.car.limit", "200000", "2020-01-01", LAW, "자가운전보조금 비과세 월 한도(샘플)"),
]

# (source, title, stage, promulgated, effective, url, org, reason, scope, transitional, articles, items)
#   items: (article_ref, key, before, after, effective, quote, needs_expert, reason, status)
LAWS = [
    ("최저임금 고시", "2026년 적용 최저임금 고시", "EFFECTIVE", "2025-08-05", "2026-01-01",
     "https://www.moel.go.kr", "고용노동부",
     "최저임금위원회 의결에 따른 2026년 적용 최저임금 결정 (샘플 요약 — 원문 대조 필요)",
     "최저임금법 적용 사업장의 모든 근로자", "수습 3개월 이내 감액 규정은 종전과 같음",
     [("고시 제1호", "2025년 1월 1일부터 2025년 12월 31일까지 적용되는 최저임금은 시간급 10,030원으로 한다.",
       "2026년 1월 1일부터 2026년 12월 31일까지 적용되는 최저임금은 시간급 10,320원으로 한다.")],
     [("고시 제1호", "min_wage.hourly", "10030", "10320", "2026-01-01",
       "최저임금은 시간급 10,320원으로 한다.", 0, None, "CONFIRMED")]),
    ("국민연금법", "국민연금법 일부개정 (연금보험료율 단계적 인상)", "EFFECTIVE", "2025-04-02", "2026-01-01",
     LAW, "국가법령정보센터",
     "연금 재정 안정화를 위한 보험료율 단계적 인상 (샘플 요약 — 원문 대조 필요)",
     "사업장가입자 및 지역가입자", "부칙에 따라 2026년부터 매년 0.5%p씩 인상(2033년 13%)",
     [("제88조", "연금보험료는 기준소득월액의 100분의 9로 하며, 사업장가입자는 사용자와 각각 그 절반을 부담한다.",
       "연금보험료는 기준소득월액의 100분의 9.5로 하며, 사업장가입자는 사용자와 각각 그 절반을 부담한다."),
      ("부칙 제2조", "", "2027년 1월 1일부터 2027년 12월 31일까지의 연금보험료율은 100분의 10으로 한다.")],
     [("제88조", "ins.np.rate", "9.0", "9.5", "2026-01-01",
       "연금보험료는 기준소득월액의 100분의 9.5로 하며", 0, None, "CONFIRMED"),
      ("부칙 제2조", "ins.np.rate", "9.5", "10.0", "2027-01-01",
       "2027년 1월 1일부터 2027년 12월 31일까지의 연금보험료율은 100분의 10으로 한다.", 0, None, "CONFIRMED")]),
    ("국민건강보험법 시행령", "국민건강보험법 시행령 일부개정 (2026년 보험료율)", "EFFECTIVE", "2025-12-30", "2026-01-01",
     LAW, "국가법령정보센터",
     "건강보험정책심의위원회 의결 보험료율 반영 (샘플 요약 — 원문 대조 필요)",
     "직장가입자", None,
     [("제44조 제1항", "직장가입자의 보험료율은 1만분의 709로 한다.", "직장가입자의 보험료율은 1만분의 719로 한다."),
      ("장기요양보험료율 고시", "장기요양보험료는 건강보험료의 100분의 12.95로 한다.",
       "장기요양보험료는 건강보험료의 100분의 13.14로 한다.")],
     [("제44조 제1항", "ins.hi.rate", "7.09", "7.19", "2026-01-01",
       "직장가입자의 보험료율은 1만분의 719로 한다.", 0, None, "CONFIRMED"),
      ("장기요양보험료율 고시", "ins.ltc.ratio", "12.95", "13.14", "2026-01-01",
       "장기요양보험료는 건강보험료의 100분의 13.14로 한다.", 0, None, "CONFIRMED")]),
    ("통상임금 노사지도 지침", "통상임금 노사지도 지침 개정 (재직조건부 상여금 등)", "EFFECTIVE", "2025-02-06", "2024-12-19",
     "https://www.moel.go.kr", "고용노동부",
     "대법원 전원합의체 판결(2024.12.19.)로 '고정성' 요건이 폐기됨에 따른 지침 개정 (샘플 요약 — 원문 대조 필요)",
     "재직조건·근무일수 조건이 붙은 정기상여금 등을 지급하는 사업장", "판결일 이후 산정 사유가 발생하는 분부터 적용(소급 제한)",
     [("지침 Ⅱ-2", "통상임금은 소정근로의 대가로서 정기적·일률적·고정적으로 지급되는 임금을 말한다.",
       "통상임금은 소정근로의 대가로서 정기적·일률적으로 지급되는 임금을 말하며, 재직 조건이나 일정 근무일수 조건이 부가되어 있다는 사정만으로 통상임금성이 부정되지 않는다.")],
     [("지침 Ⅱ-2", "wage.ordinary.scope", None, None, "2024-12-19",
       "재직 조건이나 일정 근무일수 조건이 부가되어 있다는 사정만으로 통상임금성이 부정되지 않는다.", 1,
       "고객사별 상여 지급 조건과 성과 연동 여부에 따라 판단이 갈림", "CONFIRMED")]),
    ("소득세법 시행령", "(가상 시나리오) 소득세법 시행령 개정안 — 식대 비과세 한도 상향", "PREANNOUNCE", None, "2027-07-01",
     LAW, "국가법령정보센터(입법예고 화면)",
     "※ 시스템 시연을 위한 가상 개정안입니다. 실제 입법예고가 아닙니다.",
     "식사를 제공받지 않는 근로자", "시행일 이후 지급하는 분부터 적용",
     [("제12조 제3호 러목", "근로자가 사내급식이나 이와 유사한 방법으로 제공받는 식사 기타 음식물을 제공받지 아니하는 근로자가 받는 월 20만원 이하의 식사대",
       "근로자가 사내급식이나 이와 유사한 방법으로 제공받는 식사 기타 음식물을 제공받지 아니하는 근로자가 받는 월 25만원 이하의 식사대")],
     []),
]


def _allow(name, amount, code="", ordinary=True):
    return {"name": name, "amount": amount, "nontax_code": code, "in_ordinary": ordinary}


S_ALL_2026 = {"min_wage.hourly": "10320", "ins.np.rate": "9.5", "ins.hi.rate": "7.19", "ins.ltc.ratio": "13.14",
              "ins.ei.employee_rate": "0.9", "nontax.meal.limit": "200000"}

CLIENTS = [
    dict(code="C001", name="(가상) 한빛정밀제조", size_band="300인이상", headcount=420, industry="제조업",
         work_types="정규직,교대제", pay_day=10, pay_period_rule="익월", erp_product="더존 iCUBE", erp_version="2025",
         notes="생산직 교대 3조 2교대. 정기상여 연 400%(짝수월 지급, 지급일 재직자 한정).",
         settings=S_ALL_2026 | {"ins.ia.rate": "1.13", "nontax.car.limit": "200000"},
         pays=[("A01", "기본급", "기본급", 0, ""), ("B01", "식대", "복리후생", 200000, "meal"),
               ("B02", "교대수당", "수당", 150000, ""), ("C01", "정기상여", "상여", 0, "", 0, "지급일 재직자 한정")],
         rules=[("OVERTIME", "연장근로 시 통상임금의 50% 가산", {"rate": "50"}),
                ("NIGHT", "22시~06시 야간근로 통상임금의 50% 가산", {"rate": "50"}),
                ("ORDINARY_WAGE", "통상임금 = 기본급 + 교대수당 + 식대 (정기상여 제외)", {})],
         cases=[("생산직 사원", 2100000, [_allow("교대수당", 150000), _allow("식대", 200000, "meal")], 2, 260),
                ("사무직 대리", 3500000, [_allow("식대", 200000, "meal")], 3, 120),
                ("관리직 과장", 5200000, [_allow("식대", 200000, "meal")], 4, 40)],
         assignee="consult1"),
    dict(code="C002", name="(가상) 누리소프트", size_band="30~299인", headcount=85, industry="소프트웨어 개발",
         work_types="정규직,계약직", pay_day=25, pay_period_rule="당월", erp_product="SAP SuccessFactors", erp_version="H1",
         notes="연구소 운영(연구보조비 비과세). 자가운전보조금 지급.",
         settings=S_ALL_2026 | {"ins.np.rate": "9.0", "ins.ia.rate": "0.66", "nontax.car.limit": "200000"},
         pays=[("A01", "기본급", "기본급", 0, ""), ("B01", "식대", "복리후생", 200000, "meal"),
               ("B02", "자가운전보조금", "복리후생", 200000, "car"), ("B03", "직책수당", "수당", 300000, "")],
         rules=[("OVERTIME", "포괄임금 아님. 연장근로 50% 가산", {"rate": "50"})],
         cases=[("개발자 주임", 3800000, [_allow("식대", 200000, "meal"), _allow("자가운전보조금", 200000, "car", False)], 2, 50),
                ("팀장", 6500000, [_allow("식대", 200000, "meal"), _allow("직책수당", 300000)], 4, 10)],
         assignee="consult1"),
    dict(code="C003", name="(가상) 다온물류", size_band="30~299인", headcount=160, industry="운수·창고업",
         work_types="정규직,교대제", pay_day=5, pay_period_rule="익월", erp_product="영림원 K-System", erp_version="7.2",
         notes="ERP 요율 갱신이 늦은 편. 상하차 인력 최저임금 근접.",
         settings={"min_wage.hourly": "10030", "ins.np.rate": "9.5", "ins.hi.rate": "7.09", "ins.ltc.ratio": "12.95",
                   "ins.ei.employee_rate": "0.9", "nontax.meal.limit": "200000", "ins.ia.rate": "1.86"},
         pays=[("A01", "기본급", "기본급", 0, ""), ("B01", "식대", "복리후생", 100000, "meal")],
         rules=[("OVERTIME", "연장근로 50% 가산", {"rate": "50"})],
         cases=[("상하차 사원", 2000000, [_allow("식대", 100000, "meal")], 1, 110),
                ("배차 대리", 3100000, [_allow("식대", 100000, "meal")], 3, 30)],
         assignee="consult1"),
    dict(code="C004", name="(가상) 미소카페", size_band="5~29인", headcount=18, industry="음식점업",
         work_types="정규직,단시간", pay_day=10, pay_period_rule="당월", erp_product="엑셀 급여대장", erp_version="-",
         notes="단시간 근로자 다수(주 24시간).",
         settings={"min_wage.hourly": "10320", "ins.np.rate": "9.5", "ins.hi.rate": "7.19", "ins.ltc.ratio": "13.14",
                   "ins.ei.employee_rate": "0.9", "ins.ia.rate": "0.9"},
         pays=[("A01", "기본급(시급제)", "기본급", 0, ""), ("B01", "식대", "복리후생", 100000, "meal")],
         rules=[],
         cases=[("파트타이머(주24h)", 1073280, [], 1, 12),
                ("점장", 2600000, [_allow("식대", 100000, "meal")], 2, 2)],
         case_hours={"파트타이머(주24h)": 104},
         assignee="consult2"),
    dict(code="C005", name="(가상) 세움건설", size_band="30~299인", headcount=120, industry="건설업",
         work_types="정규직,계약직", pay_day=20, pay_period_rule="당월", erp_product="더존 Amaranth 10", erp_version="2024",
         notes="현장 일용직은 별도 시스템(범위 외). 국민연금 요율 설정 정보 미수령.",
         settings={"min_wage.hourly": "10320", "ins.hi.rate": "7.19", "ins.ltc.ratio": "13.14",
                   "ins.ei.employee_rate": "0.9", "nontax.meal.limit": "200000", "ins.ia.rate": "3.56"},
         pays=[("A01", "기본급", "기본급", 0, ""), ("B01", "식대", "복리후생", 200000, "meal"),
               ("B02", "현장수당", "수당", 400000, "")],
         rules=[("OVERTIME", "연장근로 50% 가산", {"rate": "50"})],
         cases=[("현장 기사", 3300000, [_allow("식대", 200000, "meal"), _allow("현장수당", 400000)], 2, 80),
                ("본사 과장", 4800000, [_allow("식대", 200000, "meal")], 3, 40)],
         assignee="consult2"),
    dict(code="C006", name="(가상) 하람의료재단", size_band="300인이상", headcount=650, industry="보건업",
         work_types="정규직,교대제,계약직", pay_day=21, pay_period_rule="당월", erp_product="자체 개발 HIS-HR", erp_version="3.0",
         notes="간호 3교대. 명절상여(지급일 재직자 한정) 통상임금 제외 운영 중.",
         settings=S_ALL_2026 | {"ins.ia.rate": "0.76"},
         pays=[("A01", "기본급", "기본급", 0, ""), ("B01", "식대", "복리후생", 200000, "meal"),
               ("B02", "야간근무수당", "수당", 250000, ""), ("C01", "명절상여", "상여", 0, "", 0, "지급일 재직자 한정")],
         rules=[("OVERTIME", "연장근로 50% 가산", {"rate": "50"}), ("NIGHT", "야간근로 50% 가산", {"rate": "50"})],
         cases=[("간호사", 3400000, [_allow("식대", 200000, "meal"), _allow("야간근무수당", 250000)], 1, 400),
                ("행정 주임", 3000000, [_allow("식대", 200000, "meal")], 2, 150)],
         assignee="consult2"),
]


def run():
    if User.query.first():
        print("이미 데이터가 있어 시드를 건너뜁니다. 다시 만들려면 flask --app run seed --reset")
        return
    users = {}
    for emp, name, role in USERS:
        u = User(employee_no=emp, name=name, role=role, email=None)
        u.set_password(DEMO_PASSWORD)
        db.session.add(u)
        users[emp] = u
    for law_name, typ, ministry, tags in LAW_SOURCES:
        db.session.add(LawSource(law_name=law_name, law_type=typ, ministry=ministry, domain_tags=tags))
    for key, val, frm, url, note in RATES:
        db.session.add(RateTable(key=key, value=val, valid_from=frm, source_url=url, note=note))
    db.session.flush()

    reviewer = users["review1"]
    item_ids = []
    for (src, title, stage, prom, eff, url, org, reason, scope, trans, arts, items) in LAWS:
        s = LawSource.query.filter_by(law_name=src).first()
        am = LawAmendment(source_id=s.id, title=title, stage=stage, promulgated_on=prom, effective_on=eff,
                          source_url=url, source_org=org, reason=reason, target_scope=scope, transitional=trans,
                          collect_method="MANUAL", review_status="APPROVED" if items else "NEW",
                          created_by=users["consult1"].id)
        for ref, b, a in arts:
            am.articles.append(LawArticle(article_ref=ref, text_before=b, text_after=a))
        db.session.add(am)
        db.session.flush()
        for a in am.articles:
            rag.index_article(a)
        by_ref = {a.article_ref: a for a in am.articles}
        for ref, key, vb, va, ieff, quote, expert, ereason, status in items:
            from app.services import catalog
            meta = catalog.CATALOG.get(key, {})
            it = LawChangeItem(amendment_id=am.id, article_id=by_ref[ref].id, target_key=key,
                               description=(f"{meta.get('label', key)} {vb} → {va}" if va
                                            else f"{meta.get('label', key)} 해석 변경"),
                               value_before=vb, value_after=va, unit=meta.get("unit"), domain=meta.get("domain", "PAYROLL"),
                               condition_json='{"size_bands": []}', effective_on=ieff, relevance="HIGH",
                               needs_expert=expert, expert_reason=ereason, confidence=1.0, citation_quote=quote,
                               status=status, created_by=users["consult1"].id,
                               approved_by=reviewer.id if status == "CONFIRMED" else None,
                               approved_at=now() if status == "CONFIRMED" else None,
                               review_comment="시드 데이터 — 원문 대조 필요" if status == "CONFIRMED" else None)
            db.session.add(it)
            db.session.flush()
            item_ids.append(it.id)
        am.ai_domains = ",".join(sorted({ci.domain for ci in am.change_items})) or None
        am.ai_summary = ("시드 샘플: " + "; ".join(ci.description for ci in am.change_items)) if am.change_items else None

    clients = []
    for spec in CLIENTS:
        c = Client(**{k: spec[k] for k in ("code", "name", "size_band", "headcount", "industry", "work_types",
                                            "pay_day", "pay_period_rule", "erp_product", "erp_version", "notes")})
        db.session.add(c)
        db.session.flush()
        for k, v in spec["settings"].items():
            c.erp_settings.append(ErpSetting(setting_key=k, setting_value=v, verified_on="2026-11-30"))
        for p in spec["pays"]:
            code, name, cat, amt, nt = p[:5]
            ordinary = p[5] if len(p) > 5 else 1
            cond = p[6] if len(p) > 6 else None
            c.pay_items.append(PayItem(code=code, name=name, category=cat, amount=amt, nontax_code=nt,
                                       is_taxable=0 if nt else 1, in_ordinary_wage=ordinary, pay_condition=cond))
        for rt, txt, params in spec["rules"]:
            c.rules.append(ClientRule(rule_type=rt, content_text=txt, params_json=json.dumps(params, ensure_ascii=False)))
        for label, base, allows, deps, w in spec["cases"]:
            hours = spec.get("case_hours", {}).get(label, 209)
            c.sample_cases.append(SampleCase(label=label, dependents=deps, headcount_weight=w,
                                             pay_json=json.dumps({"base": base, "monthly_hours": hours,
                                                                  "allowances": allows}, ensure_ascii=False)))
        db.session.add(ClientAssignment(user_id=users[spec["assignee"]].id, client_id=c.id))
        db.session.flush()
        c.version_no = 0
        importer.save_version(c, users["admin"].id, "시드 초기 등록")
        clients.append(c)
    db.session.flush()
    for c in clients:
        db.session.refresh(c)
    matcher.run(item_ids, clients, users["consult1"].id)
    db.session.commit()
    print(f"사용자 {len(USERS)} · 고객사 {len(clients)} · 개정 {len(LAWS)} · 확정 변경 항목 {len(item_ids)} 생성")
