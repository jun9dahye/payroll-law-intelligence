"""가명 임직원 명부(시뮬레이션용) Excel 업로드.

개인정보 원칙: 이름·주민등록번호·계좌·연락처 열은 읽지 않는다. 그런 열이 있으면 경고만 남기고 무시한다.
가명 코드가 주민번호·전화번호 형식이면 그 행을 거부한다.
"""
import io
import re

from openpyxl import Workbook, load_workbook

from ..extensions import db
from ..models import EMPLOYMENT_TYPES, NONTAX_CODES, PAY_TYPES, ClientEmployee

COLUMNS = [("emp_code", "가명코드*"), ("grade", "직급"), ("employment_type", "고용형태"), ("pay_type", "급여형태"),
           ("site", "사업장"), ("base", "기본급(월)*"), ("monthly_hours", "소정근로시간(월)"), ("dependents", "공제가족수"),
           ("overtime_hours", "연장근로시간(월)"), ("night_hours", "야간근로시간(월)"), ("holiday_hours", "휴일근로시간(월)"),
           ("allowances", "수당(항목:금액:비과세코드:통상Y/N:최저Y/N ; 구분)")]
FORBIDDEN = ("이름", "성명", "주민", "계좌", "연락처", "전화", "휴대", "주소", "이메일")
_RRN = re.compile(r"\d{6}-?[1-4]\d{6}")
_PHONE = re.compile(r"01\d-?\d{3,4}-?\d{4}")


def template_xlsx():
    wb = Workbook()
    ws = wb.active
    ws.title = "명부"
    ws.append([lbl for _, lbl in COLUMNS])
    ws.append(["E0001", "사원", "정규직", "월급제", "본사", 2600000, 209, 1, 10, 0, 0, "식대:200000:meal:N:N; 직책수당:100000::Y:Y"])
    ws2 = wb.create_sheet("작성 안내")
    for line in ("실명·주민번호·계좌·연락처는 넣지 마세요(가명코드만).",
                 f"고용형태: {', '.join(EMPLOYMENT_TYPES)} / 급여형태: {', '.join(PAY_TYPES)}",
                 f"비과세코드: {', '.join(k for k in NONTAX_CODES if k)} (없으면 비움)",
                 "통상Y/N: 통상임금 포함 여부, 최저Y/N: 최저임금 산입 여부 (둘은 서로 다른 기준)"):
        ws2.append([line])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _int(v, default=0):
    try:
        return int(float(str(v).replace(",", ""))) if v not in (None, "") else default
    except ValueError:
        raise ValueError(f"숫자가 아님: {v}")


def _float(v):
    try:
        return float(str(v).replace(",", "")) if v not in (None, "") else 0.0
    except ValueError:
        raise ValueError(f"숫자가 아님: {v}")


def parse_allowances(text):
    out = []
    for part in str(text or "").split(";"):
        bits = [b.strip() for b in part.split(":")]
        if not bits[0]:
            continue
        if len(bits) < 2:
            raise ValueError(f"수당 형식 오류: {part}")
        code = bits[2] if len(bits) > 2 else ""
        if code not in NONTAX_CODES:
            raise ValueError(f"알 수 없는 비과세코드: {code}")
        out.append({"name": bits[0], "amount": _int(bits[1]), "nontax_code": code,
                    "in_ordinary": (bits[3].upper() != "N") if len(bits) > 3 and bits[3] else True,
                    "in_min_wage": (bits[4].upper() != "N") if len(bits) > 4 and bits[4] else True})
    return out


def parse(fh):
    """(rows, errors, warnings). rows 는 dict 목록."""
    wb = load_workbook(fh, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    it = ws.iter_rows(values_only=True)
    header = [str(h or "").strip() for h in next(it, [])]
    warnings, errors, rows = [], [], []
    bad_cols = [h for h in header if any(f in h for f in FORBIDDEN)]
    if bad_cols:
        warnings.append(f"개인정보로 보이는 열은 읽지 않았습니다: {', '.join(bad_cols)}")
    idx = {}
    for key, lbl in COLUMNS:
        base = lbl.split("(")[0].rstrip("*")
        for i, h in enumerate(header):
            if h.split("(")[0].rstrip("*") == base:
                idx[key] = i
    if "emp_code" not in idx or "base" not in idx:
        raise ValueError("필수 열(가명코드, 기본급)이 없습니다. 명부 템플릿을 사용하세요.")
    seen = set()
    for n, raw in enumerate(it, start=2):
        if not raw or all(v in (None, "") for v in raw):
            continue
        get = lambda k: raw[idx[k]] if k in idx and idx[k] < len(raw) else None  # noqa: E731
        code = str(get("emp_code") or "").strip()
        try:
            if not code:
                raise ValueError("가명코드 없음")
            if _RRN.search(code) or _PHONE.search(code):
                raise ValueError("가명코드가 주민번호·전화번호 형식입니다")
            if code in seen:
                raise ValueError("가명코드 중복")
            et = str(get("employment_type") or "정규직").strip()
            pt = str(get("pay_type") or "월급제").strip()
            if et not in EMPLOYMENT_TYPES:
                raise ValueError(f"고용형태 값 오류: {et}")
            if pt not in PAY_TYPES:
                raise ValueError(f"급여형태 값 오류: {pt}")
            row = {"emp_code": code[:30], "grade": str(get("grade") or "")[:30] or None, "employment_type": et,
                   "pay_type": pt, "site": str(get("site") or "")[:60] or None, "base": _int(get("base")),
                   "monthly_hours": _int(get("monthly_hours"), 209) or 209, "dependents": _int(get("dependents"), 1) or 1,
                   "overtime_hours": _float(get("overtime_hours")), "night_hours": _float(get("night_hours")),
                   "holiday_hours": _float(get("holiday_hours")), "allowances": parse_allowances(get("allowances"))}
            if row["base"] <= 0:
                raise ValueError("기본급은 0보다 커야 합니다")
            seen.add(code)
            rows.append(row)
        except ValueError as e:
            errors.append(f"{n}행: {e}")
    return rows, errors, warnings


def replace(client, rows):
    """명부 전체 교체(업로드 기준). 이전 명부는 감사 로그에 건수만 남긴다."""
    import json
    old = ClientEmployee.query.filter_by(client_id=client.id).count()
    ClientEmployee.query.filter_by(client_id=client.id).delete()
    for r in rows:
        al = r.pop("allowances")
        db.session.add(ClientEmployee(client_id=client.id, allowances_json=json.dumps(al, ensure_ascii=False), **r))
    return old
