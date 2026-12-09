"""v2 기능 통합 테스트: 법령 단계·수집·구조화 분석·재분석·통합 시뮬레이션·명부·ERP 검증·커뮤니케이션·챗봇·연동."""
import io
import json

from openpyxl import Workbook

from app.extensions import db
from app.models import (ActionItem, ChatMessage, Client, ClientEmployee, CollectionRun, Communication, ErpVerification,
                        ImpactHistory, ImpactResult, LawAmendment, LawAnalysisReport, LawChangeItem, LawStageHistory,
                        Notification, NotificationPref, SimScenario, User)
from app.services import calc, matcher, multisim, notify
from app.services.rates import as_of

NEW_PAGES = ["/laws/monitor", "/laws/1/download?fmt=txt", "/laws/1/download?fmt=docx", "/calendar/",
             "/calendar/?view=week", "/calendar/?view=list", "/chat/", "/erp/", "/comms/", "/kpi/", "/cases/",
             "/cases/?open=1", "/search/?q=최저임금", "/notifications/prefs", "/simulation/", "/impact/?stale=1",
             "/impact/?category=IMMEDIATE", "/erp/sample/settings.xlsx", "/erp/sample/payroll.xlsx",
             "/clients/roster-template.xlsx"]


def _xlsx(rows):
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def test_new_pages_render_for_each_role(as_user):
    for emp in ("admin", "consult1", "review1", "viewer1"):
        c = as_user(emp)
        for p in NEW_PAGES:
            r = c.get(p)
            assert r.status_code == 200, (emp, p, r.status_code)
    c = as_user("admin")
    assert c.get("/admin/integrations").status_code == 200
    assert c.get("/clients/2?tab=roster").status_code == 200
    c = as_user("consult1")
    assert c.get("/admin/integrations").status_code == 403


def test_stage_change_history_and_stale(as_user):
    c = as_user("consult1")
    np_law = LawAmendment.query.filter(LawAmendment.title.contains("국민연금")).one()
    before = ImpactResult.query.join(LawChangeItem).filter(LawChangeItem.amendment_id == np_law.id,
                                                           ImpactResult.stale == 1).count()
    assert before == 0
    r = c.post(f"/laws/{np_law.id}/stage", data={"stage": "EFFECTIVE", "effective_on": "2026-02-01", "note": "시행일 연기"})
    assert r.status_code == 302
    h = LawStageHistory.query.filter_by(amendment_id=np_law.id).order_by(LawStageHistory.id.desc()).first()
    assert h.effective_before == "2026-01-01" and h.effective_after == "2026-02-01"
    assert ImpactResult.query.join(LawChangeItem).filter(LawChangeItem.amendment_id == np_law.id,
                                                         ImpactResult.stale == 1).count() > 0
    # 재분석: 이전 결과는 스냅샷으로 남고 stale 해제
    as_user("admin").post("/impact/rerun-stale")  # 관리자는 전체 고객사 범위
    assert ImpactResult.query.filter_by(stale=1).count() == 0
    assert ImpactHistory.query.count() > 0


def test_duplicate_law_registration_blocked(as_user):
    c = as_user("consult1")
    am = LawAmendment.query.filter(LawAmendment.promulgation_no.isnot(None)).first()
    n = LawAmendment.query.count()
    if am is None:  # 시드에 공포번호가 없으면 하나 만든다
        am = LawAmendment.query.first()
        am.promulgation_no = "제1234호"
        db.session.commit()
    data = {"law_name": am.source.law_name, "title": "중복 테스트", "stage": "PROMULGATED",
            "promulgation_no": am.promulgation_no, "source_url": "https://www.law.go.kr", "source_org": "국가법령정보센터",
            "article_ref": ["제1조"], "text_before": ["a"], "text_after": ["b"]}
    c.post("/laws/new", data=data)
    assert LawAmendment.query.count() == (n if am.promulgation_no else n)
    assert not LawAmendment.query.filter_by(title="중복 테스트").first()


def test_collect_without_key_is_skipped_and_retry(as_user):
    c = as_user("admin")
    c.post("/laws/collect")
    runs = CollectionRun.query.all()
    others = [r for r in runs if r.source_code != "LAW_MCP"]
    assert others and all(r.status == "SKIPPED" for r in others)
    assert any("LAW_API_OC" in (r.error or "") for r in others)
    mcp_run = next(r for r in runs if r.source_code == "LAW_MCP")
    assert mcp_run.status == "FAILED" and "네트워크 차단" in mcp_run.error  # 연결 실패는 실패로 기록 → 재시도 가능
    c.post(f"/laws/collect/{others[0].id}/retry")
    assert CollectionRun.query.filter_by(retry_of=others[0].id).one().attempt == 2
    c.post("/laws/collect/settings", data={"mode": "INTERVAL", "interval_hours": "6", "enabled": ["LAW_GO_KR"]})
    from app.services.collector import interval_hours, schedule_mode
    assert interval_hours() == 6 and schedule_mode() == "INTERVAL"
    c = as_user("consult1")
    assert c.post("/laws/collect").status_code == 403


def test_analysis_report_versions_edit_and_citation_check(as_user):
    c = as_user("consult1")
    am = LawAmendment.query.filter(LawAmendment.title.contains("국민연금")).one()
    c.post(f"/laws/{am.id}/report")
    c.post(f"/laws/{am.id}/report")
    reps = LawAnalysisReport.query.filter_by(amendment_id=am.id).order_by(LawAnalysisReport.version_no).all()
    assert [r.version_no for r in reps] == [1, 2] and reps[0].status == "SUPERSEDED"
    rep = reps[1]
    content = rep.content
    assert len(content) == 16 and all(f["status"] in ("CONFIRMED", "REGISTERED", "INTERPRETATION", "HOLD")
                                      for f in content.values())
    assert rep.provider == "offline"
    for f in content.values():  # 인용문은 모두 원문 부분 문자열
        for b in f["basis"]:
            art = next(a for a in am.articles if a.article_ref == b["article_ref"])
            assert b["quote"].replace(" ", "") in (art.text_after + art.text_before).replace(" ", "")
    # 원문에 없는 인용 → 저장 거부
    c.post(f"/laws/reports/{rep.id}/edit", data={"background_text": "임의 문장", "background_ref": "제88조",
                                                 "background_quote": "존재하지 않는 문장입니다"})
    db.session.refresh(rep)
    assert not rep.edited_json
    c.post(f"/laws/reports/{rep.id}/edit", data={"background_text": "재정 안정화 목적(검토자 확인)",
                                                 "background_status": "INTERPRETATION"})
    db.session.refresh(rep)
    assert rep.edited["background"]["text"].startswith("재정") and rep.content["background"]["text"] != rep.edited["background"]["text"]
    assert c.get(f"/laws/reports/{rep.id}?vs={reps[0].id}").status_code == 200


def test_premium_pay_uses_verified_rates_and_min_wage_separate(app):
    rates, src = as_of("2026-06-01")
    assert rates["wage.overtime.rate"] == "50" and "근로기준법" in src["wage.overtime.rate"].source_url
    pay = {"base": 2_090_000, "monthly_hours": 209, "overtime_hours": 10,
           "allowances": [{"name": "정기상여", "amount": 500_000, "in_ordinary": True, "in_min_wage": False}]}
    r = calc.calc(pay, rates, 1, "0", size_band="30~299인")
    hourly = (2_090_000 + 500_000) / 209  # 통상임금에는 포함
    assert abs(r["premium_pay"] - int(hourly * 1.5 * 10)) <= 10
    assert r["min_wage_hourly"] == 10000  # 최저임금 산입에서는 제외 → 기본급만
    r5 = calc.calc(pay, rates, 1, "0", size_band="5인미만")
    assert abs(r5["premium_pay"] - int(hourly * 1.0 * 10)) <= 10  # 5인 미만: 통상시급×시간만, 가산 없음


def test_multi_law_simulation_months_and_contributions(app):
    c = Client.query.filter_by(code="C001").one()
    items = LawChangeItem.query.filter(LawChangeItem.target_key.in_(("ins.np.rate", "min_wage.hourly")),
                                       LawChangeItem.effective_on.like("2026%")).all()
    assert len(items) >= 2
    res, scen = multisim.simulate(c, items, 2026, persist=True, name="테스트")
    db.session.commit()
    assert res["basis"] == "ESTIMATE" and all(i["months_applied"] == 12 for i in res["items"])
    tot = res["totals"]["employer_cost"]
    assert tot["delta"] == sum(m["delta"] for m in res["monthly"])
    assert tot["delta"] == sum(x["annual_delta"] for x in res["contributions"]) + res["interaction"]
    # 시행일이 7월 1일이면 6개월만 반영
    assert multisim.start_month("2026-07-01", 2026) == 7 and multisim.start_month("2026-07-15", 2026) == 8
    assert scen.annual_delta == tot["delta"]


def test_scenario_pages_and_exports(as_user):
    c = as_user("consult1")
    cl = Client.query.filter_by(code="C002").one()  # 데모 명부(실인원) 고객사
    ids = [i.id for i in LawChangeItem.query.filter(LawChangeItem.target_key.isnot(None)).limit(3)]
    c.post("/simulation/multi", data={"client_id": cl.id, "item_ids": ids, "year": "2026", "name": "A안"})
    c.post("/simulation/multi", data={"client_id": cl.id, "item_ids": ids[:1], "year": "2026", "name": "B안"})
    a, b = SimScenario.query.order_by(SimScenario.id).all()[-2:]
    assert a.basis == "ACTUAL" and a.result["headcount"] == ClientEmployee.query.filter_by(client_id=cl.id).count()
    assert set(a.result["groups"]["site"]) <= {"판교 본사", "연구소"}
    for p in (f"/simulation/scenarios/{a.id}", f"/simulation/scenarios/{a.id}/print",
              f"/simulation/compare?ids={a.id}&ids={b.id}"):
        assert c.get(p).status_code == 200, p
    r = c.get(f"/simulation/scenarios/{a.id}/export.xlsx")
    assert r.status_code == 200 and r.data[:2] == b"PK"
    other = Client.query.filter_by(code="C004").one()  # 비배정 고객사
    c.post("/simulation/multi", data={"client_id": other.id, "item_ids": ids, "year": "2026"})
    assert not SimScenario.query.filter_by(client_id=other.id).first()


def test_roster_upload_validation(as_user):
    c = as_user("consult1")
    cl = Client.query.filter_by(code="C001").one()
    bad = _xlsx([["가명코드*", "성명", "기본급(월)*"], ["900101-1234567", "홍길동", 3000000]])
    c.post(f"/clients/{cl.id}/roster", data={"file": (bad, "r.xlsx")}, content_type="multipart/form-data")
    assert ClientEmployee.query.filter_by(client_id=cl.id).count() == 0
    good = _xlsx([["가명코드*", "직급", "고용형태", "사업장", "기본급(월)*", "수당(항목:금액:비과세코드:통상Y/N:최저Y/N ; 구분)"],
                  ["E1", "사원", "정규직", "본사", 2500000, "식대:200000:meal:N:N"],
                  ["E2", "대리", "계약직", "공장", 3200000, ""]])
    v0 = cl.version_no
    c.post(f"/clients/{cl.id}/roster", data={"file": (good, "r.xlsx")}, content_type="multipart/form-data")
    assert ClientEmployee.query.filter_by(client_id=cl.id).count() == 2
    db.session.refresh(cl)
    assert cl.version_no == v0 + 1
    assert matcher.basis_of(cl) == "ACTUAL"
    fake = io.BytesIO(b"not a zip file at all")
    c.post(f"/clients/{cl.id}/roster", data={"file": (fake, "x.xlsx")}, content_type="multipart/form-data")
    assert ClientEmployee.query.filter_by(client_id=cl.id).count() == 2  # 매직바이트 불일치 거부


def test_headcount_never_invented(app):
    c = Client.query.filter_by(code="C005").one()
    item = LawChangeItem.query.filter_by(target_key="ins.np.rate").first()
    for s in list(c.sample_cases):
        db.session.delete(s)
    db.session.flush()
    db.session.expire(c)
    n, basis = matcher.headcount_for(c, item, "CHANGE_REQUIRED")
    assert n is None and basis == "UNKNOWN"


def test_erp_settings_verification_and_rework(as_user):
    c = as_user("consult1")
    cl = Client.query.filter_by(code="C002").one()  # 국민연금 9.0 미반영 고객사
    f = _xlsx([["설정키", "설정값", "적용시작일"], ["ins.np.rate", "9.0", "2025-01-01"], ["ins.hi.rate", "7.19", "2026-01-01"],
               ["min_wage.hourly", "10320", "2026-01-01"], ["custom.erp.code", "X", ""]])
    c.post("/erp/run", data={"client_id": cl.id, "kind": "SETTINGS", "reference_date": "2026-03-01",
                             "file": (f, "erp.xlsx")}, content_type="multipart/form-data")
    v = ErpVerification.query.order_by(ErpVerification.id.desc()).first()
    res = {i.item_key: i.result for i in v.items}
    assert res["ins.np.rate"] == "NOT_APPLIED" and res["ins.hi.rate"] == "OK" and res["custom.erp.code"] == "REVIEW"
    assert "nontax.meal.limit" in res and res["nontax.meal.limit"] == "NO_DATA"
    bad = next(i for i in v.items if i.item_key == "ins.np.rate")
    act = db.session.get(ActionItem, bad.action_item_id)
    act.status = "APPLIED"
    db.session.commit()
    c.post(f"/erp/items/{bad.id}/rework")
    db.session.refresh(act)
    assert act.status == "CHANGE_REQUESTED" and "[재조치]" in act.logs[-1].comment
    assert Notification.query.filter_by(type="ERP_ERROR").count() > 0


def test_payroll_cross_check(as_user):
    c = as_user("consult1")
    cl = Client.query.filter_by(code="C002").one()
    e = ClientEmployee.query.filter_by(client_id=cl.id).first()
    rates, _ = as_of("2026-03-01")
    ia = cl.setting("ins.ia.rate")
    exp = calc.calc(e.pay, rates, e.dependents, ia.setting_value, size_band=cl.size_band)
    f = _xlsx([["가명코드", "총지급", "국민연금", "건강보험"], [e.emp_code, exp["gross"], exp["np_employee"] + 5, exp["hi_employee"] + 500],
               ["ZZZ", 1, 1, 1]])
    c.post("/erp/run", data={"client_id": cl.id, "kind": "PAYROLL", "reference_date": "2026-03-01", "tolerance": "10",
                             "file": (f, "pay.xlsx")}, content_type="multipart/form-data")
    v = ErpVerification.query.order_by(ErpVerification.id.desc()).first()
    res = {i.item_key: i.result for i in v.items}
    assert res[f"{e.emp_code}:총지급"] == "OK" and res[f"{e.emp_code}:국민연금"] == "OK"
    assert res[f"{e.emp_code}:건강보험"] == "WRONG_VALUE" and res["ZZZ:*"] == "NO_DATA"


def test_communication_flow_no_real_send(as_user):
    c = as_user("consult1")
    cl = Client.query.filter_by(code="C002").one()
    am = LawAmendment.query.filter(LawAmendment.title.contains("국민연금")).one()
    c.post("/comms/new", data={"client_id": cl.id, "amendment_id": am.id})
    cm = Communication.query.order_by(Communication.id.desc()).first()
    assert "국민연금" in cm.body and cm.recipient == "hr@nuri.example"
    c.post(f"/comms/{cm.id}/status", data={"to": "APPROVED"})  # 컨설턴트 승인 불가
    db.session.refresh(cm)
    assert cm.status == "DRAFT"
    c.post(f"/comms/{cm.id}/status", data={"to": "REQUESTED"})
    c = as_user("review1")
    c.post(f"/comms/{cm.id}/status", data={"to": "APPROVED"})
    db.session.refresh(cm)
    assert cm.status == "APPROVED"
    c.post(f"/comms/{cm.id}/status", data={"to": "SENT_MANUAL", "sent_on": "2026-12-08"})
    c.post(f"/comms/{cm.id}/log", data={"kind": "REPLY", "reply_status": "REPLIED", "content": "확인했습니다"})
    db.session.refresh(cm)
    assert cm.status == "SENT_MANUAL" and cm.reply_status == "REPLIED" and cm.sent_on == "2026-12-08"
    c = as_user("viewer1")
    assert c.post(f"/comms/{cm.id}/log", data={"kind": "NOTE", "content": "x"}).status_code == 403


def test_chatbot_calc_rate_scope_and_law(as_user):
    c = as_user("consult1")
    c.post("/chat/ask", data={"q": "월급 300만원, 부양가족 2명이면 실수령액은?"})
    m = ChatMessage.query.filter_by(role="assistant").order_by(ChatMessage.id.desc()).first()
    meta = json.loads(m.meta_json)
    assert meta["intent"] == "CALC" and "실수령액" in m.content and meta["sources"]
    c.post("/chat/ask", data={"q": "미소카페에 영향 있는 법령은?"})  # consult1 비배정 고객사
    m = ChatMessage.query.filter_by(role="assistant").order_by(ChatMessage.id.desc()).first()
    assert json.loads(m.meta_json)["intent"] != "CLIENT"
    c.post("/chat/ask", data={"q": "한빛정밀 영향 알려줘"})
    m = ChatMessage.query.filter_by(role="assistant").order_by(ChatMessage.id.desc()).first()
    assert json.loads(m.meta_json)["intent"] == "CLIENT"
    c.post("/chat/ask", data={"q": "연금보험료 조문 내용"})
    m = ChatMessage.query.filter_by(role="assistant").order_by(ChatMessage.id.desc()).first()
    meta = json.loads(m.meta_json)
    assert meta["intent"] == "LAW" and any(s.get("article_ref") for s in meta["sources"])
    c = as_user("review1")  # 남의 대화는 볼 수 없음
    assert c.get(f"/chat/?s={m.session_id}").status_code == 403


def test_esrm_api_requires_key(client, monkeypatch):
    assert client.get("/api/v1/esrm/impacts").status_code == 503
    monkeypatch.setenv("ESRM_API_KEY", "k" * 32)
    assert client.get("/api/v1/esrm/impacts", headers={"X-API-Key": "wrong"}).status_code == 401
    r = client.get("/api/v1/esrm/impacts", headers={"X-API-Key": "k" * 32})
    assert r.status_code == 200 and r.get_json()["stage"] == "preparation"
    assert "name" not in json.dumps(r.get_json()["items"][0])


def test_notification_prefs_respected(as_user):
    c = as_user("consult1")
    u = User.query.filter_by(employee_no="consult1").one()
    c.post("/notifications/prefs", data={"types": ["REVIEW"]})
    assert db.session.get(NotificationPref, (u.id, "EFFECTIVE")).enabled == 0
    assert notify.add(u.id, "EFFECTIVE", "x", "/", "k1") == 0
    assert notify.add(u.id, "REVIEW", "x", "/", "k2") == 1


def test_kpi_separates_demo_from_actual(as_user):
    c = as_user("admin")
    html = c.get("/kpi/").get_data(as_text=True)
    assert "데모 예시값" in html and "측정 전" in html
    c.post("/admin/kpi", data={"kpi_key": "doc_minutes", "kind": "ACTUAL", "value": "35", "period": "2026-12"})
    assert "35" in c.get("/kpi/").get_data(as_text=True)


def test_production_blocks_demo_password(client, monkeypatch):
    from seeds.seed_data import DEMO_PASSWORD
    monkeypatch.setenv("PLI_ENV", "production")
    r = client.post("/login", data={"employee_no": "admin", "password": DEMO_PASSWORD})
    assert r.status_code == 403


def test_new_document_types(as_user):
    c = as_user("consult1")
    cl = Client.query.filter_by(code="C002").one()
    am = LawAmendment.query.filter(LawAmendment.title.contains("국민연금")).one()
    ids = [i.id for i in am.change_items]
    c.post("/simulation/multi", data={"client_id": cl.id, "item_ids": ids, "year": "2026"})
    from app.models import Document
    for t in ("SIM_REPORT", "ANNUAL_COST", "INTERNAL"):
        c.post("/reports/new", data={"client_id": cl.id, "amendment_id": am.id, "doc_type": t})
        assert Document.query.filter_by(doc_type=t).count() == 1, t
    c.post("/reports/new", data={"client_id": cl.id, "amendment_id": am.id, "doc_type": "COMPLETION"})
    assert Document.query.filter_by(doc_type="COMPLETION").count() == 0  # 완료 조치 없으면 생성 안 함


def test_word_import_and_ocr_honest(as_user):
    import docx
    from app.models import ImportJob
    c = as_user("consult1")
    cl = Client.query.filter_by(code="C001").one()
    d = docx.Document()
    d.add_paragraph("제5조(식대) 월 200,000원을 식대로 지급한다. 담당 홍길동 900101-1234567")
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "직책수당", "100,000원"
    buf = io.BytesIO()
    d.save(buf)
    buf.seek(0)
    c.post(f"/clients/{cl.id}/import", data={"file": (buf, "rule.docx")}, content_type="multipart/form-data")
    job = ImportJob.query.order_by(ImportJob.id.desc()).first()
    assert job.kind == "DOCX" and "900101-1234567" not in (job.masked_text or "")
    assert job.status != "APPLIED"  # 담당자 확인 전 자동 반영 금지
    n = ImportJob.query.count()
    png = io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    r = c.post(f"/clients/{cl.id}/import", data={"file": (png, "scan.png")}, content_type="multipart/form-data",
               follow_redirects=True)
    from app.services.importer import ocr_available
    if not ocr_available():
        assert ImportJob.query.count() == n and "OCR" in r.get_data(as_text=True)
    fake = io.BytesIO(b"hello")
    c.post(f"/clients/{cl.id}/import", data={"file": (fake, "x.pdf")}, content_type="multipart/form-data")
    assert ImportJob.query.count() == n


def test_dashboard_kpis_link_to_filtered_lists(as_user):
    c = as_user("consult1")
    html = c.get("/").get_data(as_text=True)
    for frag in ("/impact/?stale=1", "/impact/?category=IMMEDIATE", "overdue=1", "/erp/", "reply=NONE", "type=CLOSE"):
        assert frag in html, frag
    assert c.get("/actions/?view=list&overdue=1").status_code == 200
    assert c.get("/comms/?status=SENT_MANUAL&reply=NONE").status_code == 200


# ---------------------------------------------------------------- 법제처 MCP 수집 · 매일 정시 실행
def _fake_mcp(monkeypatch, today_iso):
    """국민연금법만 응답하는 가짜 MCP 서버 (실제 응답 구조를 따른 축약본)."""
    from app.services import lawmcp
    calls = []
    info = {"법령명": "국민연금법", "법령ID": "001781",
            "현행_시행본": {"시행일자": today_iso.replace("-", ""), "공포일자": "20261020", "공포번호": "22096",
                        "제개정구분": "일부개정", "mst": "291347"},
            "시행예정": [{"시행일자": "20270101", "공포일자": "20260526", "공포번호": "21689",
                      "제개정구분": "일부개정", "mst": "286165"},
                     {"시행일자": "20270101", "공포일자": "20261020", "공포번호": "22096",
                      "제개정구분": "일부개정", "mst": "291347"}]}
    diff = {"출처": "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=291347&efYd=20270101",
            "대비": {"요약": {"신설": 1, "개정": 1, "삭제": 0}, "변경조문": [
                {"구분": "개정", "조문": "제18조(군 복무기간에 대한 가입기간 추가 산입)",
                 "바뀐_부분": [{"위치": "제1항", "구": "복무기간(12개월을 초과하면 12개월로 한다)을 산입한다.",
                             "신": "복무기간을 산입한다."}]},
                {"구분": "신설", "조문": "제100조의6(연금보험료 지원금의 환수)", "신": "① 지원금을 환수할 수 있다."}]}}

    def fake_call(tool, args, retries=2):
        calls.append((tool, args))
        if args.get("law_name") != "국민연금법":
            raise lawmcp.McpError("법령 없음")
        return info if tool == "get_law_info" else diff
    monkeypatch.setattr(lawmcp, "call", fake_call)
    return info, calls


def test_mcp_collects_current_and_upcoming_without_key(app, monkeypatch):
    from datetime import date
    from app.services import collector
    _fake_mcp(monkeypatch, date.today().isoformat())
    new, runs = collector.collect(None, "SCHEDULE", codes=["LAW_MCP"])
    run = runs[0]
    assert run.status == "SUCCESS" and new == 2 and "일부 법령 조회 실패" in run.error
    up = LawAmendment.query.filter_by(law_key="mcp:001781:20270101").one()
    assert up.stage == "PROMULGATED" and up.promulgation_no == "21689,22096" and up.collect_method == "MCP"
    assert up.review_status == "NEW" and up.source_url.startswith("https://www.law.go.kr")
    refs = {a.article_ref: a for a in up.articles}
    assert set(refs) == {"제18조", "제100조의6"} and "12개월" in refs["제18조"].text_before
    assert refs["제100조의6"].text_after.startswith("①")
    assert not up.change_items  # 요율 등 변경 항목은 담당자 검토 전 자동 생성·반영하지 않음
    # 다시 실행해도 중복 등록 없음
    new2, runs2 = collector.collect(None, "SCHEDULE", codes=["LAW_MCP"])
    assert new2 == 0 and runs2[0].dup_count == 2
    assert LawAmendment.query.filter(LawAmendment.law_key.like("mcp:%")).count() == 2


def test_mcp_moves_stage_to_effective_when_date_passes(app, monkeypatch):
    from app.services import collector
    info, _ = _fake_mcp(monkeypatch, "2026-12-01")
    collector.collect(None, "SCHEDULE", codes=["LAW_MCP"])
    up = LawAmendment.query.filter_by(law_key="mcp:001781:20270101").one()
    # 시행일이 지나 현행 시행본이 된 상황
    info["현행_시행본"] = {**info["시행예정"][0]}
    info["시행예정"] = []
    import app.services.collector as col
    real_date = col.date

    class FakeDate(real_date):
        @classmethod
        def today(cls):
            return real_date(2027, 1, 2)
    monkeypatch.setattr(col, "date", FakeDate)
    _, runs = collector.collect(None, "SCHEDULE", codes=["LAW_MCP"])
    db.session.refresh(up)
    assert up.stage == "EFFECTIVE" and runs[0].updated_count == 1
    h = LawStageHistory.query.filter_by(amendment_id=up.id).order_by(LawStageHistory.id.desc()).first()
    assert h.from_stage == "PROMULGATED" and h.to_stage == "EFFECTIVE" and h.source == "COLLECT"


def test_daily_schedule_runs_once_at_six_and_catches_up(app):
    from datetime import datetime
    from app.models import AppMeta
    from app.services.collector import daily_at, schedule_mode
    from app.services.scheduler import collect_due
    assert schedule_mode() == "DAILY" and daily_at() == "06:00"  # 기본값

    def set_last(v):
        m = db.session.get(AppMeta, "collect_last_run") or AppMeta(key="collect_last_run")
        m.value = v
        db.session.add(m)
        db.session.commit()
    set_last("2026-12-08T06:00:30")
    assert not collect_due(datetime(2026, 12, 9, 5, 59))   # 6시 전: 실행 안 함
    assert collect_due(datetime(2026, 12, 9, 6, 0))        # 6시 정각: 실행
    set_last("2026-12-09T06:00:20")
    assert not collect_due(datetime(2026, 12, 9, 6, 1))    # 오늘 이미 실행: 다시 안 함
    assert not collect_due(datetime(2026, 12, 9, 23, 0))
    set_last("2026-12-07T06:00:00")
    assert collect_due(datetime(2026, 12, 9, 9, 30))       # 6시에 꺼져 있었으면 켜진 뒤 따라잡기


def test_schedule_settings_validation(as_user):
    c = as_user("admin")
    from app.services.collector import daily_at, schedule_label
    c.post("/laws/collect/settings", data={"mode": "DAILY", "daily_at": "07:30", "interval_hours": "24",
                                           "enabled": ["LAW_MCP"]})
    assert daily_at() == "07:30" and schedule_label() == "매일 07:30"
    c.post("/laws/collect/settings", data={"mode": "DAILY", "daily_at": "25:99", "interval_hours": "24",
                                           "enabled": ["LAW_MCP"]})
    assert daily_at() == "07:30"
    html = c.get("/laws/monitor").get_data(as_text=True)
    assert "매일 07:30" in html and "법제처 MCP" in html


def test_mcp_unusual_response_isolated_per_law(app, monkeypatch):
    """한 법령 응답이 '확인 불가'·이상 형식이어도 그 법령만 영향받고 나머지는 계속 수집한다."""
    from app.services import collector, lawmcp
    info, _ = _fake_mcp(monkeypatch, "2026-12-01")
    base = lawmcp.call

    def call2(tool, args, retries=2):
        if args.get("law_name") == "고용보험법":
            if tool == "get_law_info":
                return {"법령명": "고용보험법", "법령ID": "9", "현행_시행본": None,
                        "시행예정": [{"시행일자": "20280101", "공포번호": "1", "제개정구분": "일부개정"}]}
            return {"대비": "확인 불가"}
        if args.get("law_name") == "근로기준법":  # 첫 날짜는 정상, 둘째 날짜에서 예상 못 한 오류
            if tool == "get_law_info":
                return {"법령명": "근로기준법", "법령ID": "8", "시행예정": [
                    {"시행일자": "20270101", "공포번호": "2"}, {"시행일자": "20270610", "공포번호": "3"}]}
            if args.get("ef_yd") == "20270610":
                raise RuntimeError("예상 못 한 형식")
            return {"대비": {"변경조문": []}}
        if args.get("law_name") == "최저임금법":
            return {"법령명": "최저임금법", "법령ID": "7", "시행예정": "형식 오류"}
        return base(tool, args, retries)
    monkeypatch.setattr(lawmcp, "call", call2)
    new, runs = collector.collect(None, "SCHEDULE", codes=["LAW_MCP"])
    assert runs[0].status == "SUCCESS" and new == 3  # 국민연금법 현행·예정 + 고용보험법
    assert "근로기준법: RuntimeError" in runs[0].error
    assert not LawAmendment.query.filter(LawAmendment.law_key.like("mcp:8:%")).first()  # 근로기준법은 통째로 되돌림
    emp = LawAmendment.query.filter_by(law_key="mcp:9:20280101").one()
    assert not emp.articles and "확인 불가" in emp.reason
    assert LawAmendment.query.filter_by(law_key="mcp:001781:20270101").one()
