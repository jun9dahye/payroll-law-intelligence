"""ERP 반영 검증 · 급여 교차검증 (읽기 전용).

원칙: 고객사가 내려받아 준 ERP 자료(엑셀/CSV)를 읽어 비교만 한다. 실제 ERP 는 변경하지 않는다.

1) 설정값 검증(SETTINGS): 파일 열 = 설정키, 설정값, 적용시작일
   기대값 = 검증 기준일에 유효한 법정 기준표 값(확정 법령만) / 기대 적용일 = 해당 변경 항목 시행일
   결과 6종: 정상 반영 · 미반영(개정 전 값) · 잘못된 값 · 적용일 불일치 · 검증 자료 부족 · 추가 검토 필요
2) 급여 교차검증(PAYROLL): 파일 열 = 가명코드, 총지급, 국민연금, 건강보험, 장기요양, 고용보험, 소득세, 지방소득세, 실수령
   계산 엔진 결과와 허용 오차(원) 이상 차이가 나면 '잘못된 값'
"""
import csv
import io
import json

from openpyxl import Workbook, load_workbook

from ..extensions import db
from ..models import (ActionItem, ClientEmployee, ErpVerification, ErpVerificationItem, ImpactResult,
                      LawChangeItem)
from . import calc, catalog
from .audit import log
from .rates import as_of, wht_lookup

SETTING_COLS = ("설정키", "설정값", "적용시작일")
PAYROLL_COLS = ("가명코드", "총지급", "국민연금", "건강보험", "장기요양", "고용보험", "소득세", "지방소득세", "실수령")
PAYROLL_MAP = {"총지급": ("gross",), "국민연금": ("np_employee",), "건강보험": ("hi_employee",),
               "장기요양": ("ltc_employee",), "고용보험": ("ei_employee",), "소득세": ("income_tax",),
               "지방소득세": ("local_tax",), "실수령": ("net_pay",)}
CHECK_KINDS = ("rate", "limit", "floor", "multiplier")
FAIL = ("NOT_APPLIED", "WRONG_VALUE", "DATE_MISMATCH")


def sample_file(kind):
    wb = Workbook()
    ws = wb.active
    if kind == "PAYROLL":
        ws.append(list(PAYROLL_COLS))
        ws.append(["D0001", 4000000, 171000, 143800, 18890, 36000, 0, 0, 0])
        ws.append(["(실제 값은 ERP 급여대장에서 가명코드 기준으로 내려받아 입력)"])
    else:
        ws.append(list(SETTING_COLS))
        for k in ("ins.np.rate", "ins.hi.rate", "min_wage.hourly", "nontax.meal.limit"):
            ws.append([k, "", ""])
        ws2 = wb.create_sheet("표준 키 목록")
        for k, m in catalog.CATALOG.items():
            if m["kind"] in CHECK_KINDS:
                ws2.append([k, m["label"], m["unit"]])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def read_rows(fh, filename):
    """xlsx / csv → (header, rows)"""
    if filename.lower().endswith(".csv"):
        text = fh.read().decode("utf-8-sig", errors="replace")
        rows = [r for r in csv.reader(io.StringIO(text))]
    else:
        wb = load_workbook(fh, read_only=True, data_only=True)
        rows = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    rows = [r for r in rows if r and any(v not in (None, "") for v in r)]
    if not rows:
        raise ValueError("빈 파일입니다.")
    return [str(h or "").strip() for h in rows[0]], rows[1:]


def _num(v):
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def _date(v):
    if v in (None, ""):
        return None
    s = str(v)[:10].replace(".", "-").replace("/", "-")
    return s if len(s) == 10 else None


def _changed_keys(client, ref):
    """검증 기준일까지 시행된 '확정' 변경 항목 중 이 고객사에 영향 분석된 키 → (item, action)."""
    out = {}
    rows = (ImpactResult.query.join(LawChangeItem).filter(ImpactResult.client_id == client.id,
                                                          LawChangeItem.status == "CONFIRMED").all())
    for r in rows:
        it = r.change_item
        if not it.target_key or not it.amendment.is_confirmed or (it.effective_on or "9999") > ref:
            continue
        prev = out.get(it.target_key)
        if not prev or (it.effective_on or "") > (prev[0].effective_on or ""):
            act = ActionItem.query.filter_by(impact_result_id=r.id).first()
            out[it.target_key] = (it, act)
    return out


def verify_settings(client, ref, header, rows):
    idx = {h: i for i, h in enumerate(header)}
    if not all(c in idx for c in SETTING_COLS[:2]):
        raise ValueError(f"필수 열이 없습니다: {', '.join(SETTING_COLS[:2])} (샘플 파일 참고)")
    rates, src = as_of(ref)
    changed = _changed_keys(client, ref)
    got = {}
    unknown = []
    for r in rows:
        key = str(r[idx["설정키"]] or "").strip()
        if not key:
            continue
        val = r[idx["설정값"]] if idx["설정값"] < len(r) else None
        frm = _date(r[idx["적용시작일"]]) if "적용시작일" in idx and idx["적용시작일"] < len(r) else None
        if key in catalog.CATALOG:
            got[key] = (val, frm)
        else:
            unknown.append((key, val, frm))
    expected_keys = [k for k in catalog.CATALOG if catalog.CATALOG[k]["kind"] in CHECK_KINDS
                     and (k in changed or client.setting(k) is not None or k in got)]
    items = []
    for k in expected_keys:
        meta = catalog.CATALOG[k]
        exp = rates.get(k)
        it, act = changed.get(k, (None, None))
        exp_from = it.effective_on if it else (src[k].valid_from if k in src else None)
        row = ErpVerificationItem(item_key=k, label=meta["label"], expected_value=exp, expected_from=exp_from,
                                  source_url=src[k].source_url if k in src else None,
                                  action_item_id=act.id if act else None)
        if k not in got:
            row.result, row.note = "NO_DATA", "제출 자료에 해당 설정이 없습니다."
        elif exp is None:
            row.actual_value = str(got[k][0])
            row.result, row.note = "REVIEW", "기준표에 기대값이 없어 판단할 수 없습니다(임의 기준 사용 안 함)."
        else:
            val, frm = got[k]
            row.actual_value, row.actual_from = (str(val) if val is not None else None), frm
            a, e = _num(val), _num(exp)
            before = _num(it.value_before) if it else None
            if a is None:
                row.result, row.note = "REVIEW", "설정값이 숫자가 아닙니다."
            else:
                ok = (a >= e) if meta["kind"] in ("floor", "multiplier") else abs(a - e) < 1e-9
                row.diff = round(a - e, 4)
                if ok:
                    if frm and exp_from and frm > exp_from:
                        row.result, row.note = "DATE_MISMATCH", f"적용 시작일이 시행일({exp_from})보다 늦습니다."
                    else:
                        row.result = "OK"
                        if not frm:
                            row.note = "적용 시작일 미제출 — 값만 확인"
                elif before is not None and abs(a - before) < 1e-9:
                    row.result, row.note = "NOT_APPLIED", "개정 전 값이 그대로 있습니다."
                else:
                    row.result, row.note = "WRONG_VALUE", f"기대값 {exp} 와 다릅니다."
        items.append(row)
    for key, val, frm in unknown:
        items.append(ErpVerificationItem(item_key=key[:80], label="(표준 키 아님)", actual_value=str(val)[:60],
                                         actual_from=frm, result="REVIEW",
                                         note="표준 키와 연결되지 않은 ERP 항목 — 담당자 확인 필요"))
    return items


def verify_payroll(client, ref, header, rows, tolerance):
    idx = {h: i for i, h in enumerate(header)}
    if "가명코드" not in idx:
        raise ValueError("필수 열 '가명코드'가 없습니다 (샘플 파일 참고).")
    cols = [c for c in PAYROLL_COLS[1:] if c in idx]
    if not cols:
        raise ValueError("비교할 금액 열(총지급·국민연금·소득세 등)이 없습니다.")
    roster = {e.emp_code: e for e in ClientEmployee.query.filter_by(client_id=client.id)}
    if not roster:
        raise ValueError("가명 명부가 없어 급여 교차검증을 할 수 없습니다. 고객사 > 가명 명부를 먼저 올리세요.")
    rates, _ = as_of(ref)
    wht = wht_lookup(ref)
    ia = client.setting("ins.ia.rate")
    items = []
    for r in rows:
        code = str(r[idx["가명코드"]] or "").strip()
        if not code or code.startswith("("):
            continue
        e = roster.get(code)
        if not e:
            items.append(ErpVerificationItem(item_key=f"{code}:*", label=code, result="NO_DATA",
                                             note="명부에 없는 가명코드"))
            continue
        res = calc.calc(e.pay, rates, e.dependents, ia.setting_value if ia else "0", wht=wht,
                        size_band=client.size_band)
        for c in cols:
            v = _num(r[idx[c]] if idx[c] < len(r) else None)
            exp = res[PAYROLL_MAP[c][0]]
            row = ErpVerificationItem(item_key=f"{code}:{c}", label=f"{code} {c}", expected_value=str(exp))
            if v is None:
                row.result, row.note = "NO_DATA", "값 없음"
            else:
                row.actual_value, row.diff = str(int(v)), v - exp
                if abs(v - exp) <= tolerance:
                    row.result = "OK"
                elif c == "소득세" and res["tax_method"] == "APPROX":
                    row.result, row.note = "REVIEW", "간이세액표 미등록(근사 산식) — 소득세는 확정 비교 불가"
                else:
                    row.result, row.note = "WRONG_VALUE", f"허용 오차 {tolerance}원 초과 ({v - exp:+,.0f}원)"
            items.append(row)
    return items


def run(client, kind, ref, fh, filename, user_id, tolerance=10):
    header, rows = read_rows(fh, filename)
    if kind == "PAYROLL":
        items = verify_payroll(client, ref, header, rows, tolerance)
    else:
        items = verify_settings(client, ref, header, rows)
    counts = {}
    for it in items:
        counts[it.result] = counts.get(it.result, 0) + 1
    v = ErpVerification(client_id=client.id, kind=kind, reference_date=ref, filename=filename[:200],
                        tolerance=tolerance, summary_json=json.dumps({"counts": counts, "rows": len(rows)},
                                                                     ensure_ascii=False), created_by=user_id)
    v.items = items
    db.session.add(v)
    db.session.flush()
    log("ERP_VERIFY", "erp_verification", v.id, after={"client": client.id, "kind": kind, "counts": counts},
        actor_id=user_id)
    if any(i.result in FAIL for i in items):
        from .notify import add
        for asg in client.assignments:
            add(asg.user_id, "ERP_ERROR", f"[ERP 검증 오류] {client.name}: 오류 "
                f"{sum(1 for i in items if i.result in FAIL)}건", f"/erp/{v.id}", f"erpv-{v.id}-{asg.user_id}")
    return v


def request_rework(item, user):
    """오류 항목 재조치: 연결된 조치 건을 'ERP 반영 중'으로 되돌리고 담당자에게 알림 (사람이 누를 때만)."""
    from .notify import add
    from .workflow import force_reopen
    if item.result not in FAIL:
        raise ValueError("오류 항목만 재조치를 요청할 수 있습니다.")
    act = db.session.get(ActionItem, item.action_item_id) if item.action_item_id else None
    reason = f"ERP 검증 #{item.verification_id} {item.label}: {item.result_label} (기대 {item.expected_value}, 실제 {item.actual_value})"
    reopened = force_reopen(act, user.id, reason) if act else False
    target = (act.assignee_id if act else None) or user.id
    add(target, "ERP_ERROR", f"[재조치 요청] {item.verification.client.name} · {reason}"[:300],
        f"/actions/{act.id}" if act else f"/erp/{item.verification_id}", f"rework-{item.id}")
    log("REWORK", "erp_verification_item", item.id, after={"action": act.id if act else None,
                                                          "reopened": reopened, "reason": reason})
    return act, reopened


def apply_to_settings(v, user_id):
    """검증된 실제값(정상·오류 무관, 사실 기록)을 PLI 의 고객사 'ERP 설정 현황'에 반영. 실제 ERP 는 건드리지 않음."""
    from ..models import ErpSetting
    from .importer import save_version
    c = v.client
    n = 0
    for it in v.items:
        if it.item_key in catalog.CATALOG and it.actual_value not in (None, ""):
            s = c.setting(it.item_key)
            if s is None:
                s = ErpSetting(client_id=c.id, setting_key=it.item_key, setting_value=it.actual_value)
                c.erp_settings.append(s)
            if s.setting_value != it.actual_value or not s.verified_on:
                s.setting_value, s.verified_on = it.actual_value, v.reference_date
                n += 1
    if n:
        save_version(c, user_id, f"ERP 검증 #{v.id} 결과로 설정 현황 갱신({n}건)")
    v.status = "APPLIED"
    log("ERP_VERIFY_APPLY", "erp_verification", v.id, after={"updated": n}, actor_id=user_id)
    return n
