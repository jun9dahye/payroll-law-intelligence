"""AI 가드레일, PII 마스킹, 영향 분석 판정, 시뮬레이션."""
import pytest

from app.extensions import db
from app.models import AuditLog, Client, ImpactResult, LawAmendment, LawChangeItem
from app.services import ai, matcher, pii, simulation
from app.services.textutil import numbers_in, verify_citation


def test_pii_mask_and_block():
    text = "성명: 홍길동 주민번호 900101-1234567 계좌 110-123-456789 연락처 010-1234-5678"
    masked, n = pii.mask(text)
    assert "900101" not in masked and "1234567" not in masked and "010-1234" not in masked
    assert n >= 4
    assert pii.assert_clean(masked)
    with pytest.raises(ValueError):
        pii.assert_clean("주민번호 900101-1234567")


def test_numbers_and_citation():
    assert "200000" in numbers_in("월 20만원 이하의 식사대")
    assert "9.5" in numbers_in("100분의 9.5로 한다")
    assert verify_citation("월 25만원 이하의  식사대", "…받는 월 25만원 이하의 식사대")
    assert not verify_citation("월 30만원 이하", "월 25만원 이하의 식사대")


def test_offline_analysis_extracts_meal_limit(app):
    am = LawAmendment.query.filter(LawAmendment.title.contains("가상 시나리오")).one()
    provider, n, _ = ai.analyze_amendment(am, None)
    db.session.commit()
    assert provider == "offline" and n == 1
    it = am.change_items[0]
    assert it.target_key == "nontax.meal.limit"
    assert (it.value_before, it.value_after) == ("200000", "250000")
    assert it.status == "DRAFT"
    assert verify_citation(it.citation_quote, it.article.text_after)


def test_guardrail_flags_bad_citation(app):
    am = LawAmendment.query.filter(LawAmendment.title.contains("가상 시나리오")).one()
    fake = {"change_items": [{"target_key": "nontax.meal.limit", "value_after": "300000", "article_ref": "제12조 제3호 러목",
                              "citation_quote": "월 30만원 이하의 식사대", "confidence": 0.95, "needs_expert": False}]}
    out = ai.guardrails(am, fake, 0.7)
    assert out[0]["needs_expert"] is True
    assert "인용문" in out[0]["expert_reason"] and "수치" in out[0]["expert_reason"]


def _result(name, desc_part):
    c = Client.query.filter(Client.name.contains(name)).one()
    return (ImpactResult.query.join(LawChangeItem).filter(ImpactResult.client_id == c.id,
                                                          LawChangeItem.description.contains(desc_part)).one())


def test_seeded_verdicts(app):
    assert _result("누리소프트", "9.0 → 9.5").verdict == "CHANGE_REQUIRED"
    assert _result("한빛정밀", "9.0 → 9.5").verdict == "COMPLIANT"
    assert _result("다온물류", "최저임금").verdict == "CHANGE_REQUIRED"
    assert _result("세움건설", "9.0 → 9.5").verdict == "INSUFFICIENT_INFO"  # ERP 설정 미등록 → 정보 부족
    assert _result("하람의료", "통상임금").verdict == "NEEDS_EXPERT"
    assert _result("미소카페", "통상임금").verdict == "NOT_APPLICABLE"


def test_meal_limit_verdicts_after_analysis(app):
    am = LawAmendment.query.filter(LawAmendment.title.contains("가상 시나리오")).one()
    ai.analyze_amendment(am, None)
    db.session.flush()
    it = LawChangeItem.query.filter_by(amendment_id=am.id).one()
    matcher.run([it.id], Client.query.all(), None)
    db.session.commit()
    by = {r.client.name: r for r in ImpactResult.query.filter_by(change_item_id=it.id).all()}
    assert by["(가상) 한빛정밀제조"].verdict == "CHANGE_RECOMMENDED"   # 식대 20만원: 신·구 한도 이내
    assert by["(가상) 다온물류"].verdict == "CHANGE_RECOMMENDED"       # 식대 10만원, 세액 영향 없음
    assert by["(가상) 미소카페"].verdict == "INSUFFICIENT_INFO"        # ERP 한도 설정 미등록 → 정보 부족
    assert all(r.is_tentative for r in by.values())                     # 입법예고 → 예정
    # 식대 23만원이면 한도 변경 구간(20만~25만)에 걸쳐 과세소득이 달라진다 → 변경 필요
    hanbit = Client.query.filter(Client.name.contains("한빛정밀")).one()
    meal = next(p for p in hanbit.pay_items if p.nontax_code == "meal")
    meal.amount = 230000
    assert matcher.evaluate(hanbit, it)["verdict"] == "CHANGE_REQUIRED"


def test_simulation_np_increase(app):
    c = Client.query.filter(Client.name.contains("한빛정밀")).one()
    it = LawChangeItem.query.filter(LawChangeItem.description.contains("9.5 → 10.0")).one()
    sim = simulation.run(c, it, None)
    db.session.commit()
    res = sim.result
    assert res["rates_before"]["ins.np.rate"] == "9.5" and res["rates_after"]["ins.np.rate"] == "10.0"
    assert res["totals_monthly"]["employee_burden"] > 0 and res["totals_monthly"]["net_pay"] < 0
    assert sim.total_annual_delta == sim.total_monthly_delta * 12


def test_audit_log_is_insert_only(app):
    from sqlalchemy import text
    from sqlalchemy.exc import DatabaseError
    assert AuditLog.query.count() > 0
    with pytest.raises(DatabaseError):
        db.session.execute(text("UPDATE audit_logs SET action='X'"))
    db.session.rollback()
    with pytest.raises(DatabaseError):
        db.session.execute(text("DELETE FROM audit_logs"))
    db.session.rollback()
