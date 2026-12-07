import io

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from ..extensions import db
from ..models import LawChangeItem, Simulation
from ..security import require_client, role_required, visible_client_ids, visible_clients_query
from ..services import calc, simulation
from ..services.audit import log

bp = Blueprint("simulation", __name__, url_prefix="/simulation")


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
    return render_template("simulation/index.html", clients=clients, items=items, history=history)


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
    return render_template("simulation/detail.html", sim=sim, res=sim.result, FIELDS=calc.COMPARE_FIELDS)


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
