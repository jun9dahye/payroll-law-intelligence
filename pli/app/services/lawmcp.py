"""법제처 국가법령정보 MCP(https://www.law.go.kr/lawmcp) 클라이언트.

- 인증키·로그인 없이 쓰는 공개 MCP 서버 (법제처 안내: "별도 로그인·인증키 불필요").
- MCP Streamable HTTP(JSON-RPC 2.0) 를 표준 라이브러리로 직접 호출한다. 세션 없이 요청마다 응답한다.
- 도구 결과는 content[0].text 안의 JSON 문자열이다.
"""
import json
import time
import urllib.error
import urllib.request

MCP_URL = "https://www.law.go.kr/lawmcp"
HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
           "User-Agent": "PLI-collector/2.0"}


class McpError(Exception):
    pass


def _post(payload, timeout=60):
    req = urllib.request.Request(MCP_URL, data=json.dumps(payload).encode("utf-8"), headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8")
        ctype = r.headers.get("Content-Type", "")
    if "text/event-stream" in ctype:  # SSE 로 오면 마지막 data 줄이 응답
        datas = [ln[5:].strip() for ln in raw.splitlines() if ln.startswith("data:")]
        raw = datas[-1] if datas else "{}"
    try:
        return json.loads(raw)
    except ValueError as e:
        raise McpError(f"MCP 응답 형식 오류: {raw[:120]}") from e


def call(tool, arguments, retries=2):
    """도구 호출 → 결과 JSON(dict). 네트워크 오류는 잠깐 쉬고 재시도."""
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    last = None
    for attempt in range(retries + 1):
        try:
            data = _post(payload)
            break
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    else:
        raise McpError(f"MCP 서버 연결 실패: {last}")
    if "error" in data:
        raise McpError(f"MCP 오류: {data['error'].get('message', data['error'])}")
    res = data.get("result") or {}
    text = "".join(c.get("text", "") for c in res.get("content") or [] if c.get("type") == "text")
    if res.get("isError"):
        raise McpError(f"{tool} 실패: {text[:200]}")
    if res.get("structuredContent"):
        return res["structuredContent"]
    try:
        return json.loads(text)
    except ValueError:
        return {"text": text}


def ping():
    data = _post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                             "clientInfo": {"name": "pli-collector", "version": "2.0"}}}, timeout=20)
    return (data.get("result") or {}).get("serverInfo", {})


def law_info(law_name):
    return call("get_law_info", {"law_name": law_name})


def upcoming_changes(law_name, ef_yd=None):
    args = {"law_name": law_name}
    if ef_yd:
        args["ef_yd"] = ef_yd
    return call("get_upcoming_changes", args)


def current_changes(law_name, date=None):
    args = {"law_name": law_name}
    if date:
        args["date"] = date
    return call("compare_law_versions", args)


def diff_note(diff):
    """대비 결과가 조문 목록이 아닐 때 그 사유(예: '확인 불가'). 정상이면 None."""
    dv = (diff or {}).get("대비")
    return None if isinstance(dv, dict) else (str(dv) if dv else "대비 정보 없음")


def same_name(a, b):
    norm = lambda s: (s or "").replace("ㆍ", "·").replace(" ", "")  # noqa: E731
    return norm(a) == norm(b)


def articles_from(diff):
    """'대비.변경조문' → [(조문 번호, 조 제목, 개정 전, 개정 후, 구분)]"""
    import re
    out = []
    dv = (diff or {}).get("대비")
    if not isinstance(dv, dict):  # 법제처가 '확인 불가' 등 문자열로 주는 경우: 조문 없이 원문 링크로 확인
        return out
    for x in dv.get("변경조문") or []:
        if not isinstance(x, dict):
            continue
        title = x.get("조문") or ""
        m = re.match(r"(제\d+조(?:의\d+)?)", title)
        ref = m.group(1) if m else title[:30] or "조문"
        parts = [p for p in (x.get("바뀐_부분") or []) if isinstance(p, dict)]
        if parts:
            before = "\n".join(f"[{p.get('위치', '')}] {p.get('구') or '(없음)'}" for p in parts)
            after = "\n".join(f"[{p.get('위치', '')}] {p.get('신') or '(삭제)'}" for p in parts)
        else:
            full = x.get("조문_전문") or {}
            before = x.get("구") or (full.get("구") if isinstance(full, dict) else "") or ""
            after = x.get("신") or (full.get("신") if isinstance(full, dict) else "") or ""
        if isinstance(before, (list, dict)):
            before = json.dumps(before, ensure_ascii=False)
        if isinstance(after, (list, dict)):
            after = json.dumps(after, ensure_ascii=False)
        out.append((ref, title, (before or "").strip(), (after or "").strip(), x.get("구분") or "개정"))
    return out
