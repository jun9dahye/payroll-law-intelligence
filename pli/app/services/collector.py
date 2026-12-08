"""법령·고시·판례 수집.

채널(collect_sources)
  API    국가법령정보 공동활용 Open API(DRF) — 법령(target=law), 신구법(oldAndNew), 행정규칙(admrul), 판례(prec)
         · 인증키(LAW_API_OC) 필요. 키가 없으면 실행하지 않고 SKIPPED 로 기록한다.
  RSS    기관이 공개한 RSS 주소(관리자가 허용 여부를 확인하고 등록한 경우에만) → 수집 후보(collected_notices)
  MANUAL 자동 수집 불가 기관 — 담당자가 '개정 법령 등록' 화면에서 직접 등록
모든 실행은 collection_runs 에 성공·실패·건수와 함께 기록되며, 실패 건은 재시도할 수 있다.
동일 법령(법령ID+공포번호)은 중복 등록하지 않고 진행 상태·시행일 변경을 이력으로 남긴다.
"""
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime

from flask import current_app

from ..extensions import db
from ..models import (AppMeta, CollectedNotice, CollectionRun, CollectSource, LawAmendment, LawArticle,
                      LawSource, User, now)
from .audit import log

DRF_SEARCH = "https://www.law.go.kr/DRF/lawSearch.do"
DRF_SERVICE = "https://www.law.go.kr/DRF/lawService.do"
UA = {"User-Agent": "PLI-collector/2.0"}

DEFAULT_SOURCES = [
    # code, name, org, method, url, target, query, needs_key, note
    ("LAW_GO_KR", "현행 법령(개정 이력)", "국가법령정보센터", "API", DRF_SEARCH, "law", None, "LAW_API_OC",
     "법령 목록 → 공포번호 변경 시 신규 개정으로 등록, 신구법 비교 본문 조회"),
    ("LAW_ADMRUL", "행정규칙(고시·지침)", "국가법령정보센터", "API", DRF_SEARCH, "admrul", None, "LAW_API_OC",
     "최저임금 고시·보험료율 고시 등 행정규칙 → 수집 후보"),
    ("SCOURT_PREC", "노동·급여 판례", "대법원(국가법령정보센터 판례 API)", "API", DRF_SEARCH, "prec",
     "통상임금,최저임금,퇴직금,연장근로", "LAW_API_OC", "검색어별 최신 판례 → 수집 후보"),
    ("MOEL", "고용노동부 법령·지침", "고용노동부", "MANUAL", "https://www.moel.go.kr", None, None, None,
     "공식 Open API 미확인 → 담당자 등록. RSS 허용 확인 시 RSS 로 전환 가능"),
    ("NTS", "국세청 원천세·연말정산 안내", "국세청", "MANUAL", "https://www.nts.go.kr", None, None, None,
     "공식 Open API 미확인 → 담당자 등록"),
    ("NPS", "국민연금 보험료율·기준소득월액", "국민연금공단", "MANUAL", "https://www.nps.or.kr", None, None, None,
     "공식 Open API 미확인 → 담당자 등록"),
    ("NHIS", "건강보험·장기요양 보험료율", "국민건강보험공단", "MANUAL", "https://www.nhis.or.kr", None, None, None,
     "공식 Open API 미확인 → 담당자 등록"),
    ("COMWEL", "고용·산재보험 요율", "근로복지공단", "MANUAL", "https://www.comwel.or.kr", None, None, None,
     "공식 Open API 미확인 → 담당자 등록"),
    ("MOEF", "세법 개정안", "기획재정부", "MANUAL", "https://www.moef.go.kr", None, None, None,
     "세법개정안 발표·입법예고 → 담당자 등록"),
]


class CollectError(Exception):
    pass


def ensure_sources():
    for code, name, org, method, url, target, query, key, note in DEFAULT_SOURCES:
        if not CollectSource.query.filter_by(code=code).first():
            db.session.add(CollectSource(code=code, name=name, org=org, method=method, url=url, target=target,
                                         search_query=query, needs_key=key, note=note))
    db.session.flush()


def _fmt(d8):
    d8 = re.sub(r"\D", "", str(d8 or ""))
    return f"{d8[:4]}-{d8[4:6]}-{d8[6:8]}" if len(d8) == 8 else None


def _get_json(url, params):
    q = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{url}?{q}", headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read().decode("utf-8")
    try:
        return json.loads(raw)
    except ValueError as e:
        raise CollectError(f"응답 형식 오류(JSON 아님): {raw[:120]}") from e


def _as_list(v):
    return v if isinstance(v, list) else ([v] if v else [])


# ---------------------------------------------------------------- 실행 단위
def interval_hours():
    m = db.session.get(AppMeta, "collect_interval_hours")
    try:
        return max(1, int(m.value)) if m and m.value else 24
    except ValueError:
        return 24


def set_interval_hours(h):
    m = db.session.get(AppMeta, "collect_interval_hours") or AppMeta(key="collect_interval_hours")
    m.value = str(max(1, int(h)))
    db.session.add(m)


def last_run():
    return CollectionRun.query.order_by(CollectionRun.id.desc()).first()


def run_source(src, user_id=None, trigger="MANUAL", retry_of=None):
    run = CollectionRun(source_code=src.code, status="RUNNING", trigger=trigger, triggered_by=user_id,
                        retry_of=retry_of.id if retry_of else None,
                        attempt=(retry_of.attempt + 1) if retry_of else 1)
    db.session.add(run)
    db.session.flush()
    try:
        if not src.is_enabled:
            raise _Skip("비활성화된 채널")
        if src.method == "MANUAL":
            raise _Skip("자동 수집 불가 채널 — 담당자 직접 등록")
        if src.needs_key and not current_app.config.get(src.needs_key):
            raise _Skip(f"{src.needs_key} 미설정 (.env) — 인증키 발급 후 자동 수집 가능")
        if src.method == "API":
            new, upd, dup = _run_drf(src, user_id)
        elif src.method == "RSS":
            new, upd, dup = _run_rss(src)
        else:
            raise _Skip("알 수 없는 방식")
        run.status, run.new_count, run.updated_count, run.dup_count = "SUCCESS", new, upd, dup
    except _Skip as e:
        run.status, run.error = "SKIPPED", str(e)
    except Exception as e:  # 네트워크·형식 오류: 실패 기록 후 재시도 가능
        run.status, run.error = "FAILED", f"{type(e).__name__}: {e}"[:1000]
    run.finished_at = now()
    if run.status == "SUCCESS" and (run.new_count or run.updated_count):
        _notify_new(src, run)
    log("COLLECT", "collection_run", run.id, after={"source": src.code, "status": run.status,
                                                    "new": run.new_count, "updated": run.updated_count},
        actor_id=user_id)
    return run


class _Skip(Exception):
    pass


def collect(user_id=None, trigger="MANUAL", codes=None):
    """활성 채널 전체(또는 codes) 실행. (신규 합계, 실행 기록 목록)."""
    ensure_sources()
    q = CollectSource.query.filter_by(is_enabled=1)
    if codes:
        q = q.filter(CollectSource.code.in_(codes))
    runs = [run_source(s, user_id, trigger) for s in q.order_by(CollectSource.id).all()]
    meta = db.session.get(AppMeta, "collect_last_run") or AppMeta(key="collect_last_run")
    meta.value = now()
    db.session.add(meta)
    db.session.commit()
    return sum(r.new_count or 0 for r in runs), runs


def retry(run_id, user_id=None):
    prev = db.session.get(CollectionRun, run_id)
    if not prev or prev.status not in ("FAILED", "SKIPPED"):
        raise CollectError("재시도할 수 있는 실패·건너뜀 기록이 아닙니다.")
    src = CollectSource.query.filter_by(code=prev.source_code).first()
    run = run_source(src, user_id, "RETRY", prev)
    db.session.commit()
    return run


def _notify_new(src, run):
    from .notify import add
    for u in User.query.filter(User.role.in_(("ADMIN", "CONSULTANT", "REVIEWER")), User.is_active_flag == 1).all():
        add(u.id, "NEW_LAW", f"[법령 수집] {src.name}: 신규 {run.new_count}건 · 변경 {run.updated_count}건",
            "/laws/?collected=1", f"collect-{run.id}")


# ---------------------------------------------------------------- DRF (국가법령정보)
def _run_drf(src, user_id):
    oc = current_app.config.get("LAW_API_OC")
    if src.target == "law":
        return _collect_laws(oc, user_id)
    if src.target == "admrul":
        return _collect_candidates(src, oc, "admrul", [s.law_name for s in LawSource.query.filter_by(law_type="고시")]
                                   or ["최저임금", "보험료율"])
    if src.target == "prec":
        return _collect_candidates(src, oc, "prec", [q.strip() for q in (src.search_query or "").split(",") if q.strip()])
    raise _Skip(f"지원하지 않는 target: {src.target}")


def law_key(api_id, prom_no):
    return f"law:{api_id}:{prom_no}"


def _collect_laws(oc, user_id):
    from .reanalysis import change_stage
    new = upd = dup = 0
    today = date.today().isoformat()
    for s in LawSource.query.filter_by(is_active=1).all():
        if s.law_type in ("고시", "행정해석"):
            continue
        data = _get_json(DRF_SEARCH, {"OC": oc, "target": "law", "type": "JSON", "query": s.law_name, "display": 5})
        rows = [x for x in _as_list(data.get("LawSearch", {}).get("law")) if x.get("법령명한글") == s.law_name]
        for x in rows:
            prom_no = str(x.get("공포번호") or "")
            api_id = str(x.get("법령ID") or x.get("법령일련번호") or "")
            if not prom_no:
                continue
            key = law_key(api_id, prom_no)
            eff = _fmt(x.get("시행일자"))
            stage = "EFFECTIVE" if eff and eff <= today else "PROMULGATED"
            am = (LawAmendment.query.filter_by(law_key=key).first()
                  or LawAmendment.query.filter_by(source_id=s.id, promulgation_no=prom_no).first())
            if am:
                am.law_key = am.law_key or key
                if change_stage(am, stage, user_id, "수집 결과 반영", "COLLECT", effective_on=eff):
                    upd += 1
                else:
                    dup += 1
                continue
            link = x.get("법령상세링크") or ""
            am = LawAmendment(
                source_id=s.id, law_key=key, title=f"{s.law_name} {x.get('제개정구분명', '개정')}",
                promulgation_no=prom_no, promulgated_on=_fmt(x.get("공포일자")), effective_on=eff, stage=stage,
                source_url=("https://www.law.go.kr" + link) if link.startswith("/") else (link or "https://www.law.go.kr"),
                source_org="국가법령정보센터", collect_method="API", review_status="NEW",
                reason="API 자동 수집 — 신구 조문은 신구법 비교 API에서 가져옵니다(실패 시 원문 링크로 보완).",
                created_by=user_id)
            db.session.add(am)
            db.session.flush()
            try:
                _fetch_old_new(am, oc, x.get("법령일련번호"))
            except Exception as e:  # 본문 조회 실패는 개정 건 등록을 막지 않음
                am.reason += f" [신구 조문 조회 실패: {e}]"
            new += 1
    return new, upd, dup


def _fetch_old_new(am, oc, mst):
    """신구법 비교 본문(target=oldAndNew) → 조문별 개정 전/후. 응답 구조가 다르면 예외."""
    if not mst:
        return 0
    data = _get_json(DRF_SERVICE, {"OC": oc, "target": "oldAndNew", "type": "JSON", "MST": mst})
    root = data.get("OldAndNewService") or data
    before = _as_list((root.get("구조문목록") or {}).get("조문"))
    after = _as_list((root.get("신조문목록") or {}).get("조문"))
    n = 0
    for i, a in enumerate(after):
        b = before[i] if i < len(before) else {}
        ta = a.get("content") if isinstance(a, dict) else str(a)
        tb = b.get("content") if isinstance(b, dict) else str(b or "")
        ref = (re.match(r"(제\d+조(?:의\d+)?)", ta or "") or re.match(r"(제\d+조(?:의\d+)?)", tb or ""))
        ref = ref.group(1) if ref else f"조문 {i + 1}"
        if (ta or "").strip() == (tb or "").strip():
            continue
        if not LawArticle.query.filter_by(amendment_id=am.id, article_ref=ref).first():
            am.articles.append(LawArticle(article_ref=ref, text_before=(tb or "").strip(), text_after=(ta or "").strip()))
            n += 1
    if n:
        from . import rag
        db.session.flush()
        for art in am.articles:
            rag.index_article(art)
    return n


def _collect_candidates(src, oc, target, queries):
    new = dup = 0
    for qword in queries:
        data = _get_json(DRF_SEARCH, {"OC": oc, "target": target, "type": "JSON", "query": qword, "display": 10})
        root = data.get("AdmRulSearch" if target == "admrul" else "PrecSearch", {})
        rows = _as_list(root.get("admrul" if target == "admrul" else "prec"))
        for x in rows:
            ext = str(x.get("행정규칙일련번호") or x.get("판례일련번호") or "")
            title = x.get("행정규칙명") or x.get("사건명") or ""
            if not ext or not title:
                continue
            if CollectedNotice.query.filter_by(source_code=src.code, ext_id=ext).first():
                dup += 1
                continue
            link = x.get("행정규칙상세링크") or x.get("판례상세링크") or ""
            db.session.add(CollectedNotice(
                source_code=src.code, ext_id=ext, title=title[:300],
                url=("https://www.law.go.kr" + link) if link.startswith("/") else link,
                published_on=_fmt(x.get("발령일자") or x.get("선고일자")),
                summary=" · ".join(filter(None, [x.get("소관부처명"), x.get("법원명"), x.get("사건번호"), qword]))))
            new += 1
    return new, 0, dup


# ---------------------------------------------------------------- RSS
def _run_rss(src):
    if not (src.url or "").startswith("https://"):
        raise _Skip("RSS 주소가 https 가 아님")
    req = urllib.request.Request(src.url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        root = ET.fromstring(r.read())
    new = dup = 0
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        if not title:
            continue
        ext = link or title
        if CollectedNotice.query.filter_by(source_code=src.code, ext_id=ext[:80]).first():
            dup += 1
            continue
        pub = it.findtext("pubDate") or ""
        try:
            pub = datetime.strptime(pub[:16], "%a, %d %b %Y").date().isoformat()
        except ValueError:
            pub = None
        db.session.add(CollectedNotice(source_code=src.code, ext_id=ext[:80], title=title[:300], url=link,
                                       published_on=pub, summary=(it.findtext("description") or "")[:500]))
        new += 1
    return new, 0, dup
