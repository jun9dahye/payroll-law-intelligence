"""대응 문서 생성·내보내기.

본문 = Jinja 템플릿(수치·날짜·조항은 DB 값) + AI 설명 문단(숫자 미포함 지시).
내보내기: DOCX(python-docx), XLSX(openpyxl, 문서 속 표), PDF 는 인쇄 화면(브라우저 PDF 저장).
"""
import io
from html.parser import HTMLParser
from pathlib import Path

from docx import Document as Docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from flask import current_app, render_template
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from ..models import DOC_TYPES, ImpactResult
from . import ai, catalog

ORANGE = RGBColor(0xF2, 0x6F, 0x30)
DISCLAIMER = ("본 문서는 AI 분석을 포함한 업무 참고자료로, 최종 판단은 담당 전문가의 검토를 거쳐야 합니다.")


class DocError(Exception):
    pass


def latest_impacts(client, amendment):
    ids = [ci.id for ci in amendment.change_items if ci.status != "REJECTED"]
    rows = ImpactResult.query.filter(ImpactResult.client_id == client.id,
                                     ImpactResult.change_item_id.in_(ids or [-1])).all()
    best = {}
    for r in rows:
        if r.change_item_id not in best or r.profile_version > best[r.change_item_id].profile_version:
            best[r.change_item_id] = r
    return sorted(best.values(), key=lambda r: ("HML".index(r.priority or "M"), r.id))


def generate(doc_type, client, amendment, user_id=None):
    if doc_type not in DOC_TYPES:
        raise DocError("알 수 없는 문서 유형")
    if doc_type == "ERP_REQUEST" and not amendment.is_confirmed:
        raise DocError("입법예고·국회통과 단계(미확정) 법령으로는 ERP 변경 요청서를 만들 수 없습니다.")
    impacts = latest_impacts(client, amendment)
    if not impacts:
        raise DocError("이 고객사·법령의 영향 분석 결과가 없습니다. 영향 분석을 먼저 실행하세요.")
    if doc_type == "ERP_REQUEST" and any(i.change_item.status != "CONFIRMED" for i in impacts
                                         if i.verdict in ("CHANGE_REQUIRED", "CHANGE_RECOMMENDED")):
        raise DocError("검토자 승인 전 변경 항목이 있어 ERP 변경 요청서를 만들 수 없습니다.")
    need = [i for i in impacts if i.verdict in ("CHANGE_REQUIRED", "CHANGE_RECOMMENDED", "NEEDS_EXPERT", "INSUFFICIENT_INFO")]
    fallback = (f"{amendment.title} 관련 개정사항을 안내드립니다. 귀사의 현재 급여 규정 및 ERP 설정과 비교한 결과, "
                f"아래 표의 항목에 대해 확인 및 조치가 필요합니다. 세부 적용 방안은 담당 컨설턴트와 협의 후 확정됩니다."
                if need else f"{amendment.title} 관련 개정사항을 검토한 결과, 귀사의 현재 설정으로 대응이 가능한 것으로 확인되었습니다.")
    paragraph = fallback
    if doc_type in ("NOTICE", "IMPACT_REPORT", "RULE_REVIEW"):
        ctx = (f"법령: {amendment.title} ({amendment.stage_label})\n요약: {amendment.ai_summary or ''}\n"
               f"고객사 업종: {client.industry}, 규모: {client.size_band}\n"
               + "\n".join(f"- {catalog.label(i.change_item.target_key)}: {i.verdict_label}" for i in impacts))
        paragraph = ai.draft_paragraph(ctx, fallback, user_id)
    extra = _extra_context(doc_type, client, amendment, impacts)
    html = render_template(f"docs/{doc_type.lower()}.html", client=client, am=amendment, impacts=impacts,
                           need=need, paragraph=paragraph, label=catalog.label, disclaimer=DISCLAIMER, **extra)
    title = f"[{client.name}] {DOC_TYPES[doc_type]} - {amendment.title}"
    return title[:200], html


def _extra_context(doc_type, client, amendment, impacts):
    """신규 문서 유형용 데이터. 없으면 DocError(빈 보고서를 만들지 않음)."""
    from ..models import (ActionItem, ErpVerification, LawAnalysisReport, SimScenario)
    item_ids = {i.change_item_id for i in impacts}
    if doc_type in ("SIM_REPORT", "ANNUAL_COST"):
        scen = next((sc for sc in SimScenario.query.filter_by(client_id=client.id).order_by(SimScenario.id.desc())
                     if item_ids & set(sc.item_ids)), None)
        if not scen:
            raise DocError("이 법령 항목이 포함된 저장 시뮬레이션 시나리오가 없습니다. 급여 시뮬레이션을 먼저 실행하세요.")
        return {"scen": scen, "res": scen.result, "FIELDS": __import__("app.services.calc", fromlist=["x"]).COMPARE_FIELDS}
    if doc_type == "ERP_VERIFY":
        v = ErpVerification.query.filter_by(client_id=client.id).order_by(ErpVerification.id.desc()).first()
        if not v:
            raise DocError("ERP 반영 검증 결과가 없습니다. 'ERP 반영 검증'에서 파일을 먼저 검증하세요.")
        return {"ver": v}
    if doc_type in ("INTERNAL", "COMPLETION"):
        acts = ActionItem.query.filter(ActionItem.impact_result_id.in_([i.id for i in impacts] or [-1])).all()
        if doc_type == "COMPLETION" and not any(a.status == "VERIFIED" for a in acts):
            raise DocError("최종 완료(검증 완료)된 조치가 없어 완료 보고서를 만들 수 없습니다.")
        rep = (LawAnalysisReport.query.filter_by(amendment_id=amendment.id)
               .order_by(LawAnalysisReport.version_no.desc()).first())
        return {"acts": acts, "rep": rep}
    return {}


# ---------------------------------------------------------------- HTML → DOCX
class _Html2Docx(HTMLParser):
    def __init__(self, doc):
        super().__init__()
        self.doc, self.p, self.table, self.row, self.cell_text = doc, None, None, None, None
        self.rows, self.bold, self.heading = [], False, None

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2", "h3"):
            self.heading = int(tag[1])
            self.p = self.doc.add_heading("", level=self.heading)
        elif tag in ("p", "div") and self.cell_text is None:
            self.p = self.doc.add_paragraph()
        elif tag == "li" and self.cell_text is None:
            self.p = self.doc.add_paragraph(style="List Bullet")
        elif tag == "table":
            self.rows = []
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.cell_text = []
        elif tag in ("b", "strong"):
            self.bold = True
        elif tag == "br" and self.p is not None:
            self.p.add_run().add_break()

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3", "p", "li", "div") and self.cell_text is None:
            self.p, self.heading = None, None
        elif tag in ("td", "th"):
            self.row.append(("".join(self.cell_text).strip(), tag == "th"))
            self.cell_text = None
        elif tag == "tr":
            self.rows.append(self.row)
        elif tag == "table" and self.rows:
            ncol = max(len(r) for r in self.rows)
            t = self.doc.add_table(rows=len(self.rows), cols=ncol)
            t.style = "Table Grid"
            for i, r in enumerate(self.rows):
                for j, (txt, is_th) in enumerate(r):
                    c = t.cell(i, j)
                    c.text = txt
                    if is_th:
                        shd = OxmlElement("w:shd")
                        shd.set(qn("w:fill"), "268096")
                        c._tc.get_or_add_tcPr().append(shd)
                        for run in c.paragraphs[0].runs:
                            run.font.bold = True
                            run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            self.rows = []
        elif tag in ("b", "strong"):
            self.bold = False

    def handle_data(self, data):
        if self.cell_text is not None:
            self.cell_text.append(data)
            return
        txt = " ".join(data.split())
        if not txt:
            return
        if self.p is None:
            self.p = self.doc.add_paragraph()
        run = self.p.add_run(txt + " ")
        run.bold = self.bold


def to_docx(document):
    doc = Docx()
    st = doc.styles["Normal"]
    st.font.name = "맑은 고딕"
    st.element.rPr.rFonts.set(qn("w:eastAsia"), "맑은 고딕")
    st.font.size = Pt(10)
    sec = doc.sections[0]
    logo = Path(current_app.static_folder) / "img" / "ci" / "etners_logo.png"
    hp = sec.header.paragraphs[0]
    if logo.exists():
        hp.add_run().add_picture(str(logo), height=Pt(16))
    if document.status not in ("APPROVED", "SENT"):
        r = hp.add_run("    [검토 전 초안 - 대외 발송 금지]")
        r.font.color.rgb = RGBColor(0xC0, 0x39, 0x1B)
        r.bold = True
    _Html2Docx(doc).feed(document.content_html or "")
    fp = sec.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fr = fp.add_run(f"etners Payroll · {document.type_label} v{document.version_no} · {DISCLAIMER}")
    fr.font.size = Pt(7.5)
    fr.font.color.rgb = ORANGE
    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables, self.cur, self.row, self.cell = [], None, None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.cur = []
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.cur is not None:
            self.cur.append(self.row)
        elif tag == "table" and self.cur is not None:
            self.tables.append(self.cur)
            self.cur = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(" ".join(data.split()))


def to_xlsx(document):
    p = _Tables()
    p.feed(document.content_html or "")
    wb = Workbook()
    wb.remove(wb.active)
    head = PatternFill("solid", fgColor="268096")
    for n, t in enumerate(p.tables or [[["(표 없음)"]]], 1):
        ws = wb.create_sheet(f"표{n}")
        for r in t:
            ws.append(r)
        for c in ws[1]:
            c.fill, c.font = head, Font(color="FFFFFF", bold=True)
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = min(60, max(10, *(len(str(c.value or "")) for c in col)))
    if document.status not in ("APPROVED", "SENT"):
        wb.worksheets[0].insert_rows(1)
        wb.worksheets[0]["A1"] = "[검토 전 초안 - 대외 발송 금지]"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
