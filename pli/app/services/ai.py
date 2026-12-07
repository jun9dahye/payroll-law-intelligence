"""AI 분석 서비스.

Provider
  - claude : Anthropic Claude API (구조화 출력 JSON Schema)
  - offline: 규칙·키워드 기반 추출 (API 자격증명이 없을 때, 테스트용)
모든 결과는 guardrails() 를 통과한다: 인용 원문 대조, 수치 교차검증, 확신도 임계값.
외부로 보내는 텍스트는 pii.mask() + assert_clean() 을 거친다.
"""
import hashlib
import json
import os
import re
import time
from pathlib import Path

from flask import current_app

from ..extensions import db
from ..models import DOMAINS, AiAnalysis, LawChangeItem
from . import catalog, pii, rag
from .textutil import numbers_in, sentences, value_in_text, verify_citation

PROMPT_DIR = Path(__file__).parent / "prompts"
PROMPT_VERSION = "law-analyze-v1"


class AiError(Exception):
    pass


# ---------------------------------------------------------------- provider 선택
def _has_claude_credentials():
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").exists()


def provider_name():
    mode = current_app.config.get("AI_MODE", "auto")
    if mode == "offline":
        return "offline"
    if mode == "claude":
        return "claude"
    return "claude" if _has_claude_credentials() else "offline"


def _prompt(name):
    return (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")


def _record(target_type, target_id, provider, payload, output=None, usage=None, latency=0, error=None,
            user_id=None, prompt_version=PROMPT_VERSION):
    db.session.add(AiAnalysis(
        target_type=target_type, target_id=target_id, provider=provider,
        model=current_app.config["AI_MODEL"] if provider == "claude" else "rule-based",
        prompt_version=prompt_version,
        input_hash=hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        output_json=json.dumps(output, ensure_ascii=False) if output is not None else None,
        tokens_in=getattr(usage, "input_tokens", None), tokens_out=getattr(usage, "output_tokens", None),
        latency_ms=latency, masked=1, error=error, created_by=user_id))


def claude_json(system, user_text, schema, max_tokens=16000):
    """Claude 호출 → 스키마에 맞는 dict. 거절(refusal)·자격증명 오류는 AiError."""
    import anthropic

    masked, _ = pii.mask(user_text)
    pii.assert_clean(masked)
    client = anthropic.Anthropic()
    params = dict(
        model=current_app.config["AI_MODEL"],
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": masked}],
        output_config={"effort": current_app.config["AI_EFFORT"],
                       "format": {"type": "json_schema", "schema": schema}},
    )
    t0 = time.time()
    try:
        try:  # 안전 분류기 거절 시 서버 측 폴백 모델로 재시도 (beta)
            resp = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                               fallbacks="default", **params)
        except TypeError:  # 설치된 SDK 가 fallbacks 인자를 모를 때
            resp = client.messages.create(**params)
    except anthropic.AuthenticationError as e:
        raise AiError("Claude API 인증 실패: `ant auth login` 또는 ANTHROPIC_API_KEY 설정을 확인하세요.") from e
    except anthropic.RateLimitError as e:
        raise AiError("Claude API 요청 한도 초과. 잠시 후 다시 시도하세요.") from e
    except anthropic.APIStatusError as e:
        raise AiError(f"Claude API 오류({e.status_code}): {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise AiError("Claude API 연결 실패(네트워크 확인).") from e
    latency = int((time.time() - t0) * 1000)
    if resp.stop_reason == "refusal":
        raise AiError("AI가 요청을 거절했습니다. 전문가 검토로 처리하세요.")
    if resp.stop_reason == "max_tokens":
        raise AiError("AI 응답이 길이 제한으로 잘렸습니다.")
    text_block = next((b.text for b in resp.content if b.type == "text"), None)
    if not text_block:
        raise AiError("AI 응답에 결과가 없습니다.")
    return json.loads(text_block), resp.usage, latency, masked


# ---------------------------------------------------------------- 법령 분석
ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "target_key": {"type": ["string", "null"]},
        "description": {"type": "string"},
        "value_before": {"type": ["string", "null"]},
        "value_after": {"type": ["string", "null"]},
        "unit": {"type": ["string", "null"]},
        "domain": {"type": "string", "enum": list(DOMAINS)},
        "size_bands": {"type": "array", "items": {"type": "string"}},
        "effective_on": {"type": ["string", "null"]},
        "article_ref": {"type": "string"},
        "citation_quote": {"type": "string"},
        "confidence": {"type": "number"},
        "needs_expert": {"type": "boolean"},
        "expert_reason": {"type": ["string", "null"]},
    },
    "required": ["target_key", "description", "value_before", "value_after", "unit", "domain", "size_bands",
                 "effective_on", "article_ref", "citation_quote", "confidence", "needs_expert",
                 "expert_reason"],
    "additionalProperties": False,
}
ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "payroll_relevance": {"type": "string", "enum": ["HIGH", "MID", "LOW", "NONE"]},
        "domains": {"type": "array", "items": {"type": "string"}},
        "change_items": {"type": "array", "items": ITEM_SCHEMA},
    },
    "required": ["summary", "payroll_relevance", "domains", "change_items"],
    "additionalProperties": False,
}


def _amendment_payload(am):
    lines = [f"[법령] {am.title}", f"[진행상태] {am.stage_label} (확정 여부: {'확정' if am.is_confirmed else '미확정'})",
             f"[공포일] {am.promulgated_on or '-'}  [시행일] {am.effective_on or '-'}",
             f"[개정사유] {am.reason or '-'}", f"[적용대상] {am.target_scope or '-'}",
             f"[예외] {am.exceptions or '-'}", f"[경과조치] {am.transitional or '-'}", ""]
    for a in am.articles:
        lines += [f"<article ref=\"{a.article_ref}\">", "<before>", a.text_before or "(신설)", "</before>",
                  "<after>", a.text_after or "(삭제)", "</after>", "</article>"]
    related = rag.search(" ".join([am.title] + [a.text_after or "" for a in am.articles])[:400], k=3)
    rel = [r for r in related if r["article_id"] not in {a.id for a in am.articles}]
    if rel:
        lines.append("\n<related_context note=\"참고용. 인용은 위 article 원문에서만 할 것\">")
        lines += [f"- {r['article_ref']}: {r['text'][:300]}" for r in rel]
        lines.append("</related_context>")
    keys = "\n".join(f"- {k}: {v['label']} ({v['unit']})" for k, v in catalog.CATALOG.items())
    lines.append(f"\n<target_keys>\n{keys}\n</target_keys>")
    return "\n".join(lines)


def offline_analyze(am):
    items = []
    for a in am.articles:
        txt = f"{a.text_before}\n{a.text_after}"
        key, score = catalog.guess_key(txt)
        nb, na = numbers_in(a.text_before), numbers_in(a.text_after)
        added = [n for n in _ordered_numbers(a.text_after) if n not in nb]
        removed = [n for n in _ordered_numbers(a.text_before) if n not in na]
        eff = _date_in(a.text_after) or am.effective_on
        meta = catalog.CATALOG.get(key, {})
        if key and meta.get("kind") != "scope" and added:
            v_after, v_before = added[0], (removed[0] if removed else None)
            quote = next((s for s in sentences(a.text_after) if value_in_text(v_after, s)), a.text_after[:120])
            items.append(dict(target_key=key, description=f"{meta['label']} {v_before or '-'} → {v_after}",
                              value_before=v_before, value_after=v_after, unit=meta.get("unit"),
                              domain=meta.get("domain", "PAYROLL"), size_bands=[], effective_on=eff,
                              article_ref=a.article_ref, citation_quote=quote,
                              confidence=0.75 if score >= 2 else 0.7, needs_expert=False, expert_reason=None))
        else:
            quote = (sentences(a.text_after) or sentences(a.text_before) or [a.article_ref])[0]
            items.append(dict(target_key=key if meta.get("kind") == "scope" else None,
                              description=f"{a.article_ref} 문언 변경 — 수치 변경 없음, 해석 필요",
                              value_before=None, value_after=None, unit=None,
                              domain=meta.get("domain", "PAYROLL"), size_bands=[], effective_on=eff,
                              article_ref=a.article_ref, citation_quote=quote, confidence=0.4,
                              needs_expert=True, expert_reason="규칙 기반 추출로 판단할 수 없는 서술형 변경"))
    domains = sorted({i["domain"] for i in items})
    rel = "HIGH" if any(i["target_key"] for i in items) else ("MID" if items else "NONE")
    summary = f"{am.title}: " + "; ".join(i["description"] for i in items) if items else f"{am.title}: 변경 조문 없음"
    return {"summary": summary + " (오프라인 규칙 분석 — 담당자 확인 필요)", "payroll_relevance": rel,
            "domains": domains, "change_items": items}


def _ordered_numbers(text):
    seen, out = set(), []
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?\s*(?:만\s*원|천\s*원|원|퍼센트|%)?", text or ""):
        for n in numbers_in(m.group(0)):
            if n not in seen and not re.fullmatch(r"(19|20)\d\d", n):
                seen.add(n)
                out.append(n)
    return out


def _date_in(text):
    m = re.search(r"(20\d\d)년\s*(\d{1,2})월\s*(\d{1,2})일", text or "")
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else None


def guardrails(am, result, min_conf):
    """AI/규칙 결과 검증. 문제 항목은 버리지 않고 전문가 검토로 돌린다."""
    by_ref = {a.article_ref: a for a in am.articles}
    out = []
    for it in result.get("change_items", []):
        art = by_ref.get(it.get("article_ref")) or (am.articles[0] if am.articles else None)
        if art is None:
            continue
        reasons = []
        quote = it.get("citation_quote") or ""
        if not verify_citation(quote, art.text_after, art.text_before):
            reasons.append("인용문이 원문과 일치하지 않음")
            quote = (sentences(art.text_after) or [art.article_ref])[0]
        if it.get("value_after") and not value_in_text(it["value_after"], art.text_after):
            reasons.append("개정 후 수치가 원문에서 확인되지 않음")
        if it.get("target_key") and it["target_key"] not in catalog.CATALOG:
            reasons.append(f"표준 키 아님({it['target_key']})")
            it["target_key"] = None
        if float(it.get("confidence") or 0) < min_conf:
            reasons.append(f"확신도 {it.get('confidence')} < {min_conf}")
        if catalog.CATALOG.get(it.get("target_key"), {}).get("kind") == "scope":
            reasons.append("해석이 필요한 범위 변경")
        it["citation_quote"] = quote
        it["article"] = art
        if reasons:
            it["needs_expert"] = True
            it["expert_reason"] = "; ".join(filter(None, [it.get("expert_reason")] + reasons))
        out.append(it)
    return out


def analyze_amendment(am, user_id=None):
    """개정 법령 분석 → DRAFT 변경 항목 생성. (provider, 항목 수, 경고)"""
    if not am.articles:
        raise AiError("분석할 조문(개정 전/후)이 없습니다. 조문을 먼저 입력하세요.")
    provider = provider_name()
    payload = _amendment_payload(am)
    warning = None
    try:
        if provider == "claude":
            result, usage, latency, masked = claude_json(_prompt("law_analyze"), payload, ANALYSIS_SCHEMA)
            _record("amendment", am.id, "claude", masked, result, usage, latency, user_id=user_id)
        else:
            raise AiError("offline")
    except AiError as e:
        if provider == "claude":
            warning = f"{e} → 오프라인 규칙 분석으로 대체했습니다."
            _record("amendment", am.id, "claude", payload, error=str(e), user_id=user_id)
        result = offline_analyze(am)
        provider = "offline"
        _record("amendment", am.id, "offline", payload, result, user_id=user_id)

    items = guardrails(am, result, current_app.config["AI_CONFIDENCE_MIN"])
    # 기존 DRAFT 는 교체, 확정된 항목은 보존
    for ci in list(am.change_items):
        if ci.status == "DRAFT":
            db.session.delete(ci)
    db.session.flush()
    for it in items:
        db.session.add(LawChangeItem(
            amendment_id=am.id, article_id=it["article"].id, domain=it.get("domain") or "PAYROLL",
            target_key=it.get("target_key"), description=(it.get("description") or "")[:300],
            value_before=it.get("value_before"), value_after=it.get("value_after"), unit=it.get("unit"),
            condition_json=json.dumps({"size_bands": it.get("size_bands") or []}, ensure_ascii=False),
            effective_on=it.get("effective_on") or am.effective_on,
            relevance=result.get("payroll_relevance", "MID"), needs_expert=int(bool(it.get("needs_expert"))),
            expert_reason=(it.get("expert_reason") or None), confidence=it.get("confidence"),
            citation_quote=it["citation_quote"], status="DRAFT", created_by=user_id))
    am.ai_summary = result.get("summary")
    am.ai_relevance = result.get("payroll_relevance")
    am.ai_domains = ",".join(sorted(set(result.get("domains") or []) | {i.get("domain") for i in items if i.get("domain")}))
    am.review_status = "ANALYZED"
    return provider, len(items), warning


# ---------------------------------------------------------------- 서술형 규정 매칭 (보조)
MATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["CHANGE_REQUIRED", "CHANGE_RECOMMENDED", "COMPLIANT",
                                               "NOT_APPLICABLE", "NEEDS_EXPERT"]},
        "rationale": {"type": "string"},
        "affected_pay_items": {"type": "array", "items": {"type": "string"}},
        "recommended_action": {"type": "string"},
    },
    "required": ["verdict", "rationale", "affected_pay_items", "recommended_action"],
    "additionalProperties": False,
}


def match_text(client, item, user_id=None):
    """규칙으로 판정 불가한 항목의 보조 판정. 오프라인이면 None (→ 전문가 검토)."""
    if provider_name() != "claude":
        return None
    rules = "\n".join(f"- [{r.type_label}] {r.content_text}" for r in client.rules)
    pays = "\n".join(f"- {p.name}({p.category}) 통상임금포함={'Y' if p.in_ordinary_wage else 'N'} "
                     f"지급조건={p.pay_condition or '-'}" for p in client.pay_items)
    payload = (f"<change>\n{item.description}\n근거: {item.article.article_ref} \"{item.citation_quote}\"\n</change>\n"
               f"<client size=\"{client.size_band}\" industry=\"{client.industry}\">\n<pay_items>\n{pays}\n</pay_items>\n"
               f"<rules>\n{rules}\n</rules>\n</client>")
    try:
        out, usage, latency, masked = claude_json(_prompt("impact_match"), payload, MATCH_SCHEMA, max_tokens=4000)
        _record("impact", item.id, "claude", masked, out, usage, latency, user_id=user_id,
                prompt_version="impact-match-v1")
        return out
    except AiError as e:
        _record("impact", item.id, "claude", payload, error=str(e), user_id=user_id, prompt_version="impact-match-v1")
        return None


# ---------------------------------------------------------------- 문서 설명문 초안
TEXT_SCHEMA = {"type": "object", "properties": {"paragraph": {"type": "string"}},
               "required": ["paragraph"], "additionalProperties": False}


def draft_paragraph(context_text, fallback, user_id=None):
    """안내문 설명 문장 초안. 수치는 템플릿이 채우므로 AI 문장에는 숫자를 쓰지 않게 지시한다."""
    if provider_name() != "claude":
        return fallback
    try:
        out, usage, latency, masked = claude_json(_prompt("doc_paragraph"), context_text, TEXT_SCHEMA, 4000)
        _record("document", None, "claude", masked, out, usage, latency, user_id=user_id,
                prompt_version="doc-paragraph-v1")
        para = out.get("paragraph", "").strip()
        return para or fallback
    except AiError:
        return fallback


# ---------------------------------------------------------------- 급여규정 PDF 추출
EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "pay_items": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "category": {"type": "string"}, "amount": {"type": ["integer", "null"]},
            "nontax_code": {"type": "string"}, "in_ordinary_wage": {"type": "boolean"},
            "pay_condition": {"type": ["string", "null"]}, "evidence": {"type": "string"}},
            "required": ["name", "category", "amount", "nontax_code", "in_ordinary_wage", "pay_condition",
                         "evidence"], "additionalProperties": False}},
        "settings": {"type": "array", "items": {"type": "object", "properties": {
            "setting_key": {"type": "string"}, "value": {"type": "string"}, "evidence": {"type": "string"}},
            "required": ["setting_key", "value", "evidence"], "additionalProperties": False}},
    },
    "required": ["pay_items", "settings"],
    "additionalProperties": False,
}


def offline_extract(text):
    pay_items, settings = [], []
    for name, code in (("식대", "meal"), ("식사대", "meal"), ("자가운전보조금", "car"), ("보육수당", "childcare")):
        m = re.search(name + r"[^\n\d]{0,20}?([\d,]+)\s*(만\s*원|원)", text)
        if m:
            amt = int(float(m.group(1).replace(",", "")) * (10000 if "만" in m.group(2) else 1))
            pay_items.append(dict(name=name, category="복리후생", amount=amt, nontax_code=code,
                                  in_ordinary_wage=True, pay_condition=None, evidence=m.group(0)))
    m = re.search(r"연장근로[^\n]{0,40}?(\d{2,3})\s*(%|퍼센트)", text)
    if m:
        settings.append(dict(setting_key="wage.overtime.rate", value=m.group(1), evidence=m.group(0)))
    m = re.search(r"(상여금?|정기상여)[^\n]{0,60}", text)
    if m:
        cond = "재직자 지급" if "재직" in m.group(0) else None
        pay_items.append(dict(name="정기상여", category="상여", amount=None, nontax_code="",
                              in_ordinary_wage="재직" not in m.group(0), pay_condition=cond, evidence=m.group(0)))
    return {"pay_items": pay_items, "settings": settings}


def extract_client_info(text, user_id=None):
    masked, n = pii.mask(text)
    if provider_name() == "claude":
        try:
            out, usage, latency, sent = claude_json(_prompt("rule_extract"), masked[:60000], EXTRACT_SCHEMA)
            _record("import", None, "claude", sent, out, usage, latency, user_id=user_id,
                    prompt_version="rule-extract-v1")
            return out, "claude", None
        except AiError as e:
            return offline_extract(masked), "offline", f"{e} → 오프라인 추출로 대체"
    return offline_extract(masked), "offline", None
