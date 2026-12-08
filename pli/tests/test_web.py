"""권한·워크플로·화면 통합 테스트."""
from app.extensions import db
from seeds.seed_data import DEMO_PASSWORD
from app.models import ActionItem, Client, Document, ImpactResult, LawAmendment, LawChangeItem

PAGES = ["/", "/laws/", "/clients/", "/impact/", "/simulation/", "/reports/", "/actions/", "/actions/?view=list",
         "/notifications"]


def test_all_pages_render_for_each_role(as_user):
    for emp in ("admin", "consult1", "review1", "viewer1"):
        c = as_user(emp)
        for p in PAGES:
            r = c.get(p)
            assert r.status_code == 200, (emp, p, r.status_code)
    c = as_user("admin")
    for p in ("/admin/", "/admin/audit", "/laws/1", "/clients/1", "/clients/1?tab=pay", "/clients/1?tab=erp",
              "/clients/1?tab=cases", "/clients/1?tab=rules", "/clients/1?tab=versions", "/impact/1", "/actions/1"):
        assert c.get(p).status_code == 200, p


def test_login_lockout(client):
    for _ in range(5):
        client.post("/login", data={"employee_no": "consult1", "password": "wrong"})
    r = client.post("/login", data={"employee_no": "consult1", "password": DEMO_PASSWORD})
    assert r.status_code == 423


def test_consultant_cannot_access_unassigned_client(as_user):
    c = as_user("consult1")
    other = Client.query.filter_by(code="C004").one()  # consult2 담당
    assert c.get(f"/clients/{other.id}").status_code == 403
    r = c.post("/api/impact/run", json={"change_item_ids": [1], "client_ids": [other.id]})
    assert r.status_code == 403
    names = [x["name"] for x in c.get("/api/clients").get_json()]
    assert "(가상) 미소카페" not in names and "(가상) 한빛정밀제조" in names


def test_viewer_cannot_modify(as_user):
    c = as_user("viewer1")
    assert c.post("/impact/run", data={"item_ids": ["1"]}).status_code == 403
    assert c.get("/laws/new").status_code == 403


def test_self_approval_blocked_and_review_flow(as_user):
    am = LawAmendment.query.filter(LawAmendment.title.contains("가상 시나리오")).one()
    c = as_user("review1")  # 검토자가 분석을 실행하면 본인은 승인할 수 없다
    c.post(f"/laws/{am.id}/analyze")
    it = LawChangeItem.query.filter_by(amendment_id=am.id).one()
    c.post(f"/laws/items/{it.id}/review", data={"decision": "approve", "comment": "ok"})
    db.session.refresh(it)
    assert it.status == "DRAFT"
    c = as_user("consult1")
    c.post(f"/laws/{am.id}/analyze")
    it = LawChangeItem.query.filter_by(amendment_id=am.id).one()
    c = as_user("review1")
    c.post(f"/laws/items/{it.id}/review", data={"decision": "approve", "comment": ""})
    db.session.refresh(it)
    assert it.status == "DRAFT"  # 의견 필수
    c.post(f"/laws/items/{it.id}/review", data={"decision": "approve", "comment": "원문 대조 완료"})
    db.session.refresh(it)
    assert it.status == "CONFIRMED" and it.approved_by is not None


def test_action_workflow_with_checklist_and_self_verify_block(as_user):
    c1 = Client.query.filter_by(code="C002").one()
    a = (ActionItem.query.join(ImpactResult).filter(ActionItem.client_id == c1.id,
                                                    ImpactResult.verdict == "CHANGE_REQUIRED").first())
    c = as_user("consult1")
    for to in ("ANALYZING", "REVIEW_REQUESTED"):
        c.post(f"/actions/{a.id}/transition", data={"to": to, "comment": "진행"})
    c.post(f"/actions/{a.id}/transition", data={"to": "IN_REVIEW"})  # 검토 착수는 검토자만
    db.session.refresh(a)
    assert a.status == "REVIEW_REQUESTED"
    c = as_user("review1")
    for to in ("IN_REVIEW", "APPROVED"):
        c.post(f"/actions/{a.id}/transition", data={"to": to, "comment": "검토"})
    db.session.refresh(a)
    assert a.status == "APPROVED"
    c = as_user("consult1")
    for to in ("CLIENT_NOTIFIED", "CHANGE_REQUESTED", "APPLIED"):
        c.post(f"/actions/{a.id}/transition", data={"to": to, "comment": "진행"})
    db.session.refresh(a)
    assert a.status == "APPLIED"
    c.post(f"/actions/{a.id}/transition", data={"to": "VERIFIED"})  # 컨설턴트는 최종 완료 불가
    db.session.refresh(a)
    assert a.status == "APPLIED"
    c = as_user("review1")
    c.post(f"/actions/{a.id}/transition", data={"to": "VERIFIED", "erp_applied": "1"})  # 체크리스트 미완
    db.session.refresh(a)
    assert a.status == "APPLIED"
    c.post(f"/actions/{a.id}/transition", data={"to": "VERIFIED", "erp_applied": "1", "test_payroll": "1",
                                                 "client_notified": "1"})
    db.session.refresh(a)
    assert a.status == "VERIFIED" and len(a.logs) == 8
    c.post(f"/actions/{a.id}/transition", data={"to": "APPLIED"})  # 되돌릴 때 사유 필수
    db.session.refresh(a)
    assert a.status == "VERIFIED"


def test_self_approval_blocked(as_user):
    a = ActionItem.query.join(ImpactResult).filter(ImpactResult.verdict == "CHANGE_REQUIRED").first()
    c = as_user("review1")
    for to in ("ANALYZING", "REVIEW_REQUESTED", "IN_REVIEW", "APPROVED"):
        c.post(f"/actions/{a.id}/transition", data={"to": to, "comment": "x"})
    db.session.refresh(a)
    assert a.status == "IN_REVIEW"  # 검토 요청자 본인 승인 금지
    c.post(f"/actions/{a.id}/transition", data={"to": "REVISION_REQUESTED"})  # 사유 없으면 불가
    db.session.refresh(a)
    assert a.status == "IN_REVIEW"


def test_documents_generation_and_erp_request_block(as_user):
    c = as_user("consult1")
    cl = Client.query.filter_by(code="C001").one()
    np_law = LawAmendment.query.filter(LawAmendment.title.contains("국민연금")).one()
    for t in ("NOTICE", "IMPACT_REPORT", "ERP_REQUEST", "RULE_REVIEW", "CHECKLIST", "COMPARE"):
        r = c.post("/reports/new", data={"client_id": cl.id, "amendment_id": np_law.id, "doc_type": t})
        assert r.status_code == 302
    assert Document.query.count() == 6
    d = Document.query.filter_by(doc_type="ERP_REQUEST").one()
    assert "10%" in d.content_html
    for fmt in ("docx", "xlsx"):
        r = c.get(f"/reports/{d.id}/export?fmt={fmt}")
        assert r.status_code == 200 and len(r.data) > 1000
    assert c.get(f"/reports/{d.id}/print").status_code == 200
    # 입법예고(미확정) 법령으로는 ERP 변경 요청서 불가
    fake = LawAmendment.query.filter(LawAmendment.title.contains("가상 시나리오")).one()
    c.post("/reports/new", data={"client_id": cl.id, "amendment_id": fake.id, "doc_type": "ERP_REQUEST"})
    assert Document.query.count() == 6
    # 작성자 본인 승인 금지
    c.post(f"/reports/{d.id}/status", data={"to": "REQUESTED"})
    c = as_user("admin")
    c.post(f"/reports/{d.id}/status", data={"to": "APPROVED"})
    db.session.refresh(d)
    assert d.status == "APPROVED"


def test_simulation_page_and_export(as_user):
    c = as_user("consult1")
    cl = Client.query.filter_by(code="C003").one()
    it = LawChangeItem.query.filter(LawChangeItem.target_key == "min_wage.hourly").one()
    r = c.post("/simulation/run", data={"client_id": cl.id, "item_id": it.id})
    assert r.status_code == 302
    sid = r.headers["Location"].rstrip("/").split("/")[-1]
    page = c.get(f"/simulation/{sid}")
    assert page.status_code == 200 and "최저임금 충족".encode() in page.data
    assert c.get(f"/simulation/{sid}/export.xlsx").status_code == 200


def test_excel_template_roundtrip(as_user):
    c = as_user("consult1")
    cl = Client.query.filter_by(code="C001").one()
    tpl = c.get("/clients/template.xlsx").data
    import io
    r = c.post(f"/clients/{cl.id}/import", data={"file": (io.BytesIO(tpl), "t.xlsx")},
               content_type="multipart/form-data")
    assert r.status_code == 302
    before = cl.version_no
    c.post(r.headers["Location"], data={"pay": ["0", "1"]})
    db.session.refresh(cl)
    assert cl.version_no == before + 1


def test_api_endpoints(as_user):
    c = as_user("consult1")
    assert c.get("/api/laws").status_code == 200
    data = c.get("/api/impact?verdict=CHANGE_REQUIRED").get_json()
    assert data and all(d["citations"] and d["law"]["source_url"] for d in data)
    s = c.get("/api/dashboard/summary").get_json()
    assert s["change_required"] >= 1
