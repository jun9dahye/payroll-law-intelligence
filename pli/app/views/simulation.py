import io
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from ..extensions import db
from ..models import LawChangeItem, SimScenario, Simulation
from ..security import require_client, role_required, visible_client_ids, visible_clients_query
from ..services import calc, multisim, simulation
from ..services.audit import log

bp = Blueprint("simulation", __name__, url_prefix="/simulation")
GROUP_LABELS = {"grade": "직급", "employment_type": "고용형태", "site": "사업장", "pay_band": "급여 구간"}


@bp.route("/")
@login_required
def index():
    clients = visible_clients_query(current_user).all()
    items = LawChangeItem.query.filter(LawChangeItem.status != "REJECTED",
                                       LawChangeItem.target_key.isnot(None),
                                       LawChangeItem.value_after.isnot(None)).all()
    ids = visible_client_ids(current_user)
    q = Simulation.query
    if ids is not None:
        q = q.filter(Simulation.client_id.in_(ids or {-1}))
    history = q.order_by(Simulation.id.desc()).limit(20).all()
    sq = SimScenario.query
    if ids is not None:
        sq = sq.filter(SimScenario.client_id.in_(ids or {-1}))
    scenarios = sq.order_by(SimScenario.id.desc()).limit(30).all()
    all_items = (LawChangeItem.query.filter(LawChangeItem.status != "REJECTED")
                 .order_by(LawChangeItem.effective_on).all())
    return render_template("simulation/index.html", clients=clients, items=items, history=history,
                           scenarios=scenarios, all_items=all_items, this_year=date.today().year)


@bp.route("/run", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def run():
    c = require_client(int(request.form.get("client_id") or 0))
    item = db.session.get(LawChangeItem, int(request.form.get("item_id") or 0)) or abort(404)
    if not c.sample_cases:
        flash("대표 케이스가 없습니다. 고객사 관리 > 대표 케이스에서 먼저 등록하세요.", "danger")
        return redirect(url_for("simulation.index"))
    sim = simulation.run(c, item, current_user.id)
    db.session.flush()
    log("SIMULATE", "simulation", sim.id, after={"client": c.id, "item": item.id, "monthly": sim.total_monthly_delta})
    db.session.commit()
    return redirect(url_for("simulation.detail", sid=sim.id))


@bp.route("/<int:sid>")
@login_required
def detail(sid):
    sim = db.session.get(Simulation, sid) or abort(404)
    require_client(sim.client_id)
    res = sim.result
    # v1 에 저장된 결과는 비교 항목이 적다 → 저장된 항목만 표시(기존 데이터 보존, 재계산하지 않음)
    rows = res.get("rows") or []
    fields = [f for f in calc.COMPARE_FIELDS if all(f[0] in r.get("delta", {}) for r in rows)] if rows else calc.COMPARE_FIELDS
    return render_template("simulation/detail.html", sim=sim, res=res, FIELDS=fields)


@bp.route("/<int:sid>/export.xlsx")
@login_required
def export(sid):
    sim = db.session.get(Simulation, sid) or abort(404)
    require_client(sim.client_id)
    res = sim.result
    wb = Workbook()
    ws = wb.active
    ws.title = "개정 전후 비교"
    head = ["대표 케이스", "인원 가중", "항목", "개정 전", "개정 후", "증감(월)"]
    ws.append([f"{sim.client.name} · {sim.change_item.description} · 기준일 {sim.base_date} · 엔진 v{sim.engine_version}"])
    ws.append(head)
    for row in res["rows"]:
        for k, lbl in calc.COMPARE_FIELDS:
            ws.append([row["label"], row["weight"], lbl, row["before"][k], row["after"][k], row["delta"][k]])
    ws.append([])
    ws.append(["합계(가중)", "", "항목", "", "월", "연"])
    for k, lbl in calc.COMPARE_FIELDS:
        if k in res["totals_monthly"]:
            ws.append(["", "", lbl, "", res["totals_monthly"][k], res["totals_annual"][k]])
    for cell in ws[2]:
        cell.fill, cell.font = PatternFill("solid", fgColor="268096"), Font(color="FFFFFF", bold=True)
    ws2 = wb.create_sheet("계산식")
    ws2.append(["대표 케이스", "구분", "항목", "산식", "값"])
    for row in res["rows"]:
        for tag in ("before", "after"):
            for t in row[tag]["trace"]:
                ws2.append([row["label"], "개정 전" if tag == "before" else "개정 후", *t])
    ws2.append([])
    ws2.append([res.get("note")])
    for s in wb.worksheets:
        for col in s.columns:
            s.column_dimensions[col[0].column_letter].width = 22
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    log("EXPORT", "simulation", sim.id)
    db.session.commit()
    return send_file(buf, as_attachment=True, download_name=f"시뮬레이션_{sim.id}.xlsx")


# ---------------------------------------------------------------- 복수 법령 통합 시뮬레이션 (시나리오)
def _erp_totals(res):
    out = {}
    for f in multisim.FIELDS:
        out[f] = sum(p["erp"][f] * p["weight"] for p in res["persons"])
    return out


@bp.route("/multi", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def multi():
    c = require_client(int(request.form.get("client_id") or 0))
    ids = [int(i) for i in request.form.getlist("item_ids")]
    year = int(request.form.get("year") or date.today().year)
    items = multisim.items_for(ids)
    if not items:
        flash("반영할 법령 변경 항목을 하나 이상 선택하세요.", "danger")
        return redirect(url_for("simulation.index", client=c.id))
    try:
        res, scen = multisim.simulate(c, items, year, persist=True, name=(request.form.get("name") or "").strip() or None,
                                      user_id=current_user.id)
    except ValueError as e:
        flash(str(e), "danger")
        return redirect(url_for("simulation.index", client=c.id))
    db.session.flush()
    log("SIMULATE", "sim_scenario", scen.id, after={"client": c.id, "items": ids, "year": year,
                                                    "annual_delta": scen.annual_delta})
    db.session.commit()
    return redirect(url_for("simulation.scenario", sid=scen.id))


def _scenario(sid):
    s = db.session.get(SimScenario, sid) or abort(404)
    require_client(s.client_id)
    return s


@bp.route("/scenarios/<int:sid>")
@login_required
def scenario(sid):
    s = _scenario(sid)
    res = s.result
    return render_template("simulation/scenario.html", s=s, res=res, erp_totals=_erp_totals(res),
                           FIELDS=calc.COMPARE_FIELDS, GROUPS=GROUP_LABELS,
                           others=SimScenario.query.filter(SimScenario.client_id == s.client_id,
                                                           SimScenario.id != s.id).order_by(SimScenario.id.desc()).all())


@bp.route("/scenarios/<int:sid>/rename", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def rename(sid):
    s = _scenario(sid)
    name = (request.form.get("name") or "").strip()
    if name:
        s.name = name[:120]
        log("UPDATE", "sim_scenario", s.id, after={"name": s.name})
        db.session.commit()
    return redirect(url_for("simulation.scenario", sid=sid))


@bp.route("/scenarios/<int:sid>/print")
@login_required
def scenario_print(sid):
    s = _scenario(sid)
    res = s.result
    log("EXPORT", "sim_scenario", s.id, after={"fmt": "print"})
    db.session.commit()
    return render_template("simulation/scenario_print.html", s=s, res=res, erp_totals=_erp_totals(res),
                           FIELDS=calc.COMPARE_FIELDS, GROUPS=GROUP_LABELS)


@bp.route("/scenarios/<int:sid>/export.xlsx")
@login_required
def scenario_export(sid):
    s = _scenario(sid)
    res = s.result
    erp = _erp_totals(res)
    wb = Workbook()
    head_fill, head_font = PatternFill("solid", fgColor="268096"), Font(color="FFFFFF", bold=True)

    def header(ws, row):
        ws.append(row)
        for cell in ws[ws.max_row]:
            cell.fill, cell.font = head_fill, head_font

    ws = wb.active
    ws.title = "요약"
    ws.append([f"{s.client.name} · {s.name} · {s.year}년 · 인원 기준 {'실제 명부' if s.basis == 'ACTUAL' else '대표 케이스 추정'}"
               f" · 엔진 v{s.engine_version} · 원천세 {res['wht_method']}"])
    header(ws, ["반영 법령", "기준값 변경", "시행일", "반영 시작월", "적용 개월", "확정 여부"])
    for it in res["items"]:
        ws.append([it["label"], f"{it['before'] or '-'} → {it['after'] or '-'}", it["effective_on"],
                   it["start_month"] or "-", it["months_applied"], "미확정(가정)" if it["tentative"] else "확정"])
    ws.append([])
    header(ws, ["항목", "현재 ERP 기준(월)", "개정 전 법정(연)", "개정 후 법정(연)", "연 증감", "증감률(%)", "변경 사유"])
    for k, lbl in calc.COMPARE_FIELDS:
        t = res["totals"][k]
        ws.append([lbl, erp[k], t["before"], t["after"], t["delta"], t["pct"], " / ".join(t["reasons"])])
    ws.append([])
    header(ws, ["법령별 기여(연 인건비)", "금액"])
    for c in res["contributions"]:
        ws.append([c["label"], c["annual_delta"]])
    ws.append(["복수 적용 상호작용", res["interaction"]])
    ws2 = wb.create_sheet("월별")
    header(ws2, ["월", "개정 전 인건비", "개정 후 인건비", "증감"])
    for m in res["monthly"]:
        ws2.append([m["month"], m["before"], m["after"], m["delta"]])
    ws3 = wb.create_sheet("그룹별")
    for g, lbl in GROUP_LABELS.items():
        header(ws3, [lbl, "인원", "월 증감(완전 적용)", "연 증감"])
        for key, v in res["groups"].get(g, {}).items():
            ws3.append([key, v["headcount"], v["monthly_delta"], v["annual_delta"]])
        ws3.append([])
    ws4 = wb.create_sheet("직원별")
    header(ws4, ["대상", "인원 가중", "직급", "고용형태", "사업장"] + [f"{lbl} 증감" for _, lbl in calc.COMPARE_FIELDS]
           + ["연 인건비 증감"])
    for p in res["persons"]:
        ws4.append([p["label"], p["weight"], p["group"]["grade"], p["group"]["employment_type"], p["group"]["site"]]
                   + [p["delta"][k] for k, _ in calc.COMPARE_FIELDS] + [p["annual_employer_delta"]])
    ws5 = wb.create_sheet("계산 근거")
    header(ws5, ["대상", "구분", "항목", "산식", "값"])
    for p in res["persons"][:200]:
        for tag, ttl in (("before", "개정 전"), ("after", "개정 후")):
            for t in p[tag]["trace"]:
                ws5.append([p["label"], ttl, *t])
    ws5.append([])
    header(ws5, ["기준 키", "개정 전", "개정 후", "현재 ERP", "기준표 적용일", "출처"])
    for k, v in res["rates_before"].items():
        src = res["rate_sources"].get(k, {})
        ws5.append([k, v, res["rates_after"].get(k), res["rates_erp"].get(k), src.get("valid_from"), src.get("source_url")])
    for n in res["notes"]:
        ws5.append([n])
    for w in wb.worksheets:
        for col in w.columns:
            w.column_dimensions[col[0].column_letter].width = 20
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    log("EXPORT", "sim_scenario", s.id, after={"fmt": "xlsx"})
    db.session.commit()
    return send_file(buf, as_attachment=True, download_name=f"scenario_{s.id}.xlsx")


@bp.route("/compare")
@login_required
def compare():
    ids = [int(i) for i in request.args.getlist("ids")][:4]
    rows = [_scenario(i) for i in ids]
    if len(rows) < 2:
        flash("비교할 시나리오를 두 개 이상 선택하세요.", "warning")
        return redirect(request.referrer or url_for("simulation.index"))
    return render_template("simulation/compare.html", rows=rows, FIELDS=calc.COMPARE_FIELDS)
