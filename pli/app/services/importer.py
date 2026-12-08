"""고객사 급여 규정 업로드 (Excel 표준 템플릿 / PDF) → 초안 → 담당자 확인 후 반영."""
import io
import json

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from ..extensions import db
from ..models import ClientProfileVersion, ErpSetting, ImportJob, PayItem
from . import ai, catalog, pii
from .audit import log

PAY_COLS = ["code", "name", "category", "amount", "is_taxable", "nontax_code", "in_ordinary_wage",
            "pay_condition", "formula"]
SET_COLS = ["setting_key", "setting_value", "erp_native_key"]


def template_xlsx():
    wb = Workbook()
    ws = wb.active
    ws.title = "급여항목"
    ws.append(PAY_COLS)
    ws.append(["A01", "기본급", "기본급", 3000000, 1, "", 1, "", ""])
    ws.append(["B01", "식대", "복리후생", 200000, 1, "meal", 1, "", ""])
    ws2 = wb.create_sheet("ERP설정")
    ws2.append(SET_COLS)
    for k in catalog.CATALOG:
        if catalog.CATALOG[k]["kind"] in ("rate", "limit", "floor", "client"):
            ws2.append([k, "", ""])
    ws3 = wb.create_sheet("키설명")
    ws3.append(["setting_key", "설명", "단위"])
    for k, v in catalog.CATALOG.items():
        ws3.append([k, v["label"], v["unit"]])
    ws3.append([])
    ws3.append(["nontax_code", "meal=식대, childcare=출산·보육, car=자가운전, research=연구보조비, 빈칸=과세"])
    fill = PatternFill("solid", fgColor="268096")
    for s in wb.worksheets:
        for c in s[1]:
            c.fill, c.font = fill, Font(color="FFFFFF", bold=True)
        for col in s.columns:
            s.column_dimensions[col[0].column_letter].width = 22
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _rows(ws, cols):
    header = [str(c.value).strip() if c.value else "" for c in ws[1]]
    out, errors = [], []
    for i, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not any(v not in (None, "") for v in row):
            continue
        rec = {h: v for h, v in zip(header, row) if h in cols}
        out.append(rec | {"_row": i})
    missing = [c for c in cols[:2] if c not in header]
    if missing:
        errors.append(f"{ws.title}: 필수 열 누락 {missing}")
    return out, errors


def parse_xlsx(fileobj):
    wb = load_workbook(fileobj, data_only=True)
    draft, errors = {"pay_items": [], "settings": []}, []
    if "급여항목" in wb.sheetnames:
        rows, e = _rows(wb["급여항목"], PAY_COLS)
        errors += e
        for r in rows:
            err = []
            if not r.get("name"):
                err.append("name 비어 있음")
            if r.get("nontax_code") and r["nontax_code"] not in ("meal", "childcare", "car", "research"):
                err.append(f"nontax_code 오류({r['nontax_code']})")
            try:
                r["amount"] = int(r.get("amount") or 0)
            except (TypeError, ValueError):
                err.append("amount 숫자 아님")
            r["errors"] = err
            draft["pay_items"].append(r)
    if "ERP설정" in wb.sheetnames:
        rows, e = _rows(wb["ERP설정"], SET_COLS)
        errors += e
        for r in rows:
            if r.get("setting_value") in (None, ""):
                continue
            err = [] if r.get("setting_key") in catalog.CATALOG else [f"알 수 없는 키 {r.get('setting_key')}"]
            r["setting_value"] = str(r["setting_value"])
            r["errors"] = err
            draft["settings"].append(r)
    return draft, errors


def parse_pdf(fileobj, user_id=None):
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise ValueError("PDF 처리를 위해 pypdf 설치가 필요합니다: pip install pypdf") from e
    reader = PdfReader(fileobj)
    raw = "\n".join((p.extract_text() or "") for p in reader.pages)
    if not raw.strip():
        raise ValueError("PDF에서 텍스트를 추출하지 못했습니다. 스캔 이미지 PDF는 OCR 이 필요하며, "
                         "OCR 엔진이 없으면 이미지(PNG/JPG) 업로드도 거부됩니다. 텍스트 PDF·Word·엑셀로 올리거나 직접 입력하세요.")
    return parse_text(raw, user_id)


def parse_docx(fileobj, user_id=None):
    """Word(.docx) 급여규정: 본문 문단 + 표 셀 텍스트를 추출해 같은 추출 절차를 거친다."""
    import docx
    d = docx.Document(fileobj)
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    raw = "\n".join(parts)
    if not raw.strip():
        raise ValueError("Word 문서에서 텍스트를 찾지 못했습니다.")
    return parse_text(raw, user_id)


def ocr_available():
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def parse_image(fileobj, user_id=None):
    """이미지 OCR. pytesseract + Tesseract(kor) 가 설치된 경우에만 동작한다. 없으면 솔직하게 거부한다."""
    if not ocr_available():
        raise ValueError("OCR 엔진(Tesseract)이 설치되어 있지 않아 이미지 문서를 읽을 수 없습니다. "
                         "관리자가 Tesseract(한국어 데이터)와 pytesseract 를 설치하면 사용할 수 있습니다. "
                         "지금은 텍스트 PDF·Word·엑셀로 올려 주세요.")
    import pytesseract
    from PIL import Image
    raw = pytesseract.image_to_string(Image.open(fileobj), lang="kor+eng")
    if not raw.strip():
        raise ValueError("이미지에서 글자를 인식하지 못했습니다.")
    return parse_text(raw, user_id)


def parse_text(raw, user_id=None):
    """문서 텍스트 → 개인정보 마스킹 → 항목 추출 초안(담당자 확인 전에는 고객사 설정에 반영되지 않음)."""
    masked, n = pii.mask(raw)
    out, provider, warn = ai.extract_client_info(masked, user_id)
    draft = {"pay_items": [], "settings": [], "provider": provider}
    for p in out.get("pay_items", []):
        draft["pay_items"].append({"code": "", "name": p.get("name"), "category": p.get("category") or "수당",
                                   "amount": p.get("amount") or 0, "is_taxable": 1,
                                   "nontax_code": p.get("nontax_code") or "",
                                   "in_ordinary_wage": int(bool(p.get("in_ordinary_wage", True))),
                                   "pay_condition": p.get("pay_condition"), "evidence": p.get("evidence"),
                                   "errors": []})
    for s in out.get("settings", []):
        draft["settings"].append({"setting_key": s.get("setting_key"), "setting_value": s.get("value"),
                                  "evidence": s.get("evidence"),
                                  "errors": [] if s.get("setting_key") in catalog.CATALOG else ["알 수 없는 키"]})
    return masked, n, draft, warn


def save_version(client, user_id, reason):
    """현재 프로필 스냅샷 저장 후 버전 증가. 분석 당시 기준 재현용."""
    client.version_no = (client.version_no or 0) + 1
    db.session.add(ClientProfileVersion(client_id=client.id, version_no=client.version_no,
                                        snapshot_json=json.dumps(client.snapshot(), ensure_ascii=False),
                                        changed_by=user_id, change_reason=reason))
    if client.version_no > 1:  # 프로필이 바뀌면 이전 버전 기준 영향 분석은 재검토 대상
        from .reanalysis import mark_client
        db.session.flush()
        mark_client(client, reason, user_id)


def apply(job, selected_pay, selected_set, user_id):
    client = job.client
    before = client.snapshot()
    d = job.draft
    for idx in selected_pay:
        r = d["pay_items"][idx]
        if r.get("errors"):
            continue
        existing = next((p for p in client.pay_items if (r.get("code") and p.code == r["code"]) or p.name == r["name"]), None)
        p = existing or PayItem(client_id=client.id, code=r.get("code") or f"U{len(client.pay_items) + 1:02d}")
        p.name, p.category = r["name"], r.get("category") or "수당"
        p.amount = int(r.get("amount") or 0)
        p.is_taxable = int(r.get("is_taxable", 1) or 0)
        p.nontax_code = r.get("nontax_code") or ""
        p.in_ordinary_wage = int(r.get("in_ordinary_wage", 1) or 0)
        p.pay_condition, p.formula = r.get("pay_condition"), r.get("formula")
        if not existing:
            client.pay_items.append(p)
    for idx in selected_set:
        r = d["settings"][idx]
        if r.get("errors"):
            continue
        s = client.setting(r["setting_key"])
        if s is None:
            s = ErpSetting(client_id=client.id, setting_key=r["setting_key"], setting_value="")
            client.erp_settings.append(s)
        s.setting_value = str(r["setting_value"])
        s.erp_native_key = r.get("erp_native_key") or s.erp_native_key
    job.status = "APPLIED"
    db.session.flush()
    save_version(client, user_id, f"업로드 반영 #{job.id} ({job.filename})")
    log("IMPORT_APPLY", "client", client.id, before=before, after=client.snapshot(), actor_id=user_id)


def new_job(client, kind, filename, draft, user_id, masked_text=None, mask_count=0):
    job = ImportJob(client_id=client.id, kind=kind, filename=filename, masked_text=masked_text,
                    mask_count=mask_count, draft_json=json.dumps(draft, ensure_ascii=False, default=str),
                    created_by=user_id)
    db.session.add(job)
    return job
