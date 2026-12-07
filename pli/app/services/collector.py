"""국가법령정보 공동활용 Open API 수집.

lawSearch.do(target=law)로 대상 법령의 최신 공포·시행 정보를 조회해, 처음 보는 공포번호이면
'신규' 개정 건으로 등록한다. 신구 조문은 API 응답 구조가 법령마다 달라 담당자가 상세 화면에서
보완한다(원문 링크 제공).
"""
import json
import urllib.parse
import urllib.request
from datetime import date

from flask import current_app

from ..extensions import db
from ..models import LawAmendment, LawSource
from .audit import log

SEARCH_URL = "https://www.law.go.kr/DRF/lawSearch.do"


class CollectError(Exception):
    pass


def _fmt(d8):
    d8 = (d8 or "").strip()
    return f"{d8[:4]}-{d8[4:6]}-{d8[6:8]}" if len(d8) == 8 else None


def fetch(law_name, oc):
    q = urllib.parse.urlencode({"OC": oc, "target": "law", "type": "JSON", "query": law_name, "display": 5})
    req = urllib.request.Request(f"{SEARCH_URL}?{q}", headers={"User-Agent": "PLI-collector/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    laws = data.get("LawSearch", {}).get("law", [])
    if isinstance(laws, dict):
        laws = [laws]
    return [x for x in laws if x.get("법령명한글") == law_name]


def collect(user_id=None):
    oc = current_app.config.get("LAW_API_OC")
    if not oc:
        raise CollectError("LAW_API_OC(국가법령정보 Open API 인증키)가 설정되지 않았습니다. .env 를 확인하세요.")
    new, errors = 0, []
    for src in LawSource.query.filter_by(is_active=1).all():
        if src.law_type in ("고시", "행정해석"):
            continue  # API 미제공 → 수동 등록
        try:
            rows = fetch(src.law_name, oc)
        except Exception as e:  # 네트워크·형식 오류는 다음 법령 계속
            errors.append(f"{src.law_name}: {e}")
            continue
        for x in rows:
            no = x.get("공포번호")
            if not no or LawAmendment.query.filter_by(source_id=src.id, promulgation_no=str(no)).first():
                continue
            eff = _fmt(x.get("시행일자"))
            link = x.get("법령상세링크") or ""
            am = LawAmendment(
                source_id=src.id, title=f"{src.law_name} {x.get('제개정구분명', '개정')}",
                promulgation_no=str(no), promulgated_on=_fmt(x.get("공포일자")), effective_on=eff,
                stage="EFFECTIVE" if eff and eff <= date.today().isoformat() else "PROMULGATED",
                source_url=("https://www.law.go.kr" + link) if link.startswith("/") else (link or "https://www.law.go.kr"),
                source_org="국가법령정보센터", collect_method="API", review_status="NEW",
                reason="API 자동 수집 — 신구 조문을 원문 링크에서 확인해 입력하세요.", created_by=user_id)
            db.session.add(am)
            new += 1
    log("COLLECT", "law_amendment", None, after={"new": new, "errors": errors}, actor_id=user_id)
    db.session.commit()
    return new, errors
