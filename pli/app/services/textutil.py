"""조문 비교(diff), 숫자 추출, 인용 검증."""
import difflib
import html
import re


def norm(s):
    return re.sub(r"\s+", "", s or "")


def diff_html(before, after):
    """단어 단위 diff. 삭제=del, 추가=ins."""
    a, b = re.split(r"(\s+)", before or ""), re.split(r"(\s+)", after or "")
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    left, right = [], []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        A = html.escape("".join(a[i1:i2]))
        B = html.escape("".join(b[j1:j2]))
        if op == "equal":
            left.append(A)
            right.append(B)
        else:
            if A:
                left.append(f"<del>{A}</del>")
            if B:
                right.append(f"<ins>{B}</ins>")
    return "".join(left).replace("\n", "<br>"), "".join(right).replace("\n", "<br>")


_NUM = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(만\s*원|천\s*원|원|퍼센트|%|분의)?")


def numbers_in(text):
    """텍스트 속 숫자를 정규화된 문자열 집합으로. '20만원' → '200000', '9.5퍼센트' → '9.5'"""
    out = set()
    for m in _NUM.finditer(text or ""):
        raw, unit = m.group(1).replace(",", ""), (m.group(2) or "").replace(" ", "")
        try:
            v = float(raw)
        except ValueError:
            continue
        if unit == "만원":
            v *= 10000
        elif unit == "천원":
            v *= 1000
        out.add(fmt_num(v))
    return out


def fmt_num(v):
    v = float(v)
    return str(int(v)) if v.is_integer() else f"{v:.4f}".rstrip("0").rstrip(".")


def verify_citation(quote, *sources):
    """인용문이 원문(공백 무시)의 부분 문자열인지."""
    q = norm(quote)
    return bool(q) and any(q in norm(s) for s in sources if s)


def value_in_text(value, text):
    if value in (None, ""):
        return True
    try:
        return fmt_num(float(str(value).replace(",", ""))) in numbers_in(text)
    except ValueError:
        return norm(str(value)) in norm(text)


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.다])\s+|\n", text or "") if s.strip()]


def _ordered_nums(text):
    out = []
    for m in _NUM.finditer(text or ""):
        raw, unit = m.group(1).replace(",", ""), (m.group(2) or "").replace(" ", "")
        try:
            v = float(raw)
        except ValueError:
            continue
        if unit == "만원":
            v *= 10000
        elif unit == "천원":
            v *= 1000
        out.append((fmt_num(v), m.group(0).strip()))
    return out


def numeric_changes(before, after):
    """개정 전·후 조문의 수치 변경(금액·비율·기간)을 순서대로 짝지어 반환. 원문 표기를 그대로 보여준다.
    [{'before': '1천분의 90', 'after': '1천분의 95', 'kind': '변경'}, ...]"""
    b, a = _ordered_nums(before), _ordered_nums(after)
    bset, aset = {x[0] for x in b}, {x[0] for x in a}
    only_b = [x for x in b if x[0] not in aset]
    only_a = [x for x in a if x[0] not in bset]
    rows = []
    for i in range(max(len(only_b), len(only_a))):
        ob = only_b[i][1] if i < len(only_b) else None
        oa = only_a[i][1] if i < len(only_a) else None
        rows.append({"before": ob, "after": oa, "kind": "변경" if ob and oa else ("신설" if oa else "삭제")})
    return rows
