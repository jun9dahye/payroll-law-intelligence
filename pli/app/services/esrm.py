"""외부 연동 현황 (ESRM · ERP · 메일 · 법령 API).

ESRM 연동은 '준비 단계'다: 상대 시스템 사양·인증 방식이 확정되지 않아 PLI → ESRM 으로 데이터를 보내지 않는다.
대신 ESRM 이 가져갈 수 있는 읽기 전용 내보내기 API(/api/v1/esrm/impacts)를 두고, ESRM_API_KEY 가 설정된 경우에만 응답한다.
개인정보(이름·주민번호·개인별 급여)는 포함하지 않는다.
"""
import hmac
import os


def status(config):
    esrm_key = bool(os.environ.get("ESRM_API_KEY"))
    return [
        {"name": "ESRM 연동", "state": "연동 준비(미연결)", "ok": False,
         "detail": "ESRM 쪽 수신 사양 미확정 → PLI 가 ESRM 으로 전송하지 않음. 읽기 전용 내보내기 API 준비됨 "
                   f"({'ESRM_API_KEY 설정됨 — 키 인증 시 응답' if esrm_key else 'ESRM_API_KEY 미설정 — API 비활성'})."},
        {"name": "고객사 ERP", "state": "파일 업로드 방식(실시간 연동 없음)", "ok": False,
         "detail": "ERP 직접 접속·변경 기능 없음. 고객사가 내려받은 설정·급여 자료를 'ERP 반영 검증'에서 읽기 전용으로 비교."},
        {"name": "메일 발송", "state": "미구축 — 초안·복사만", "ok": False,
         "detail": "SMTP·메일 API 연동 없음. 안내문은 승인 후 복사해 담당자가 직접 발송하고 발송 사실만 기록."},
        {"name": "국가법령정보 Open API", "state": "설정됨" if config.get("LAW_API_OC") else "인증키 미설정",
         "ok": bool(config.get("LAW_API_OC")), "detail": "LAW_API_OC 로 법령·행정규칙·판례 수집."},
        {"name": "Claude AI", "state": config.get("AI_MODE", "auto"), "ok": None,
         "detail": "AI 미설정·오류 시 오프라인 규칙 엔진으로 동작하며 화면에 '실제 AI 아님'으로 표시."},
    ]


def check_key(given):
    want = os.environ.get("ESRM_API_KEY", "")
    return bool(want) and bool(given) and hmac.compare_digest(want, given)


def export_impacts():
    """영향 분석 요약(최신 버전, 개인정보 없음)."""
    from ..models import ImpactResult
    best = {}
    for r in ImpactResult.query.all():
        k = (r.client_id, r.change_item_id)
        if k not in best or r.profile_version > best[k].profile_version:
            best[k] = r
    return [{"client_code": r.client.code, "law": r.change_item.amendment.title,
             "item": r.change_item.description, "effective_on": r.change_item.effective_on,
             "verdict": r.verdict, "category": r.category, "stale": bool(r.stale),
             "affected_headcount": r.affected_headcount, "headcount_basis": r.headcount_basis,
             "first_pay_month": r.first_pay_month, "tentative": bool(r.is_tentative)} for r in best.values()]
