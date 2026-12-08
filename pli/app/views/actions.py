from pathlib import Path
from datetime import date

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request,
                   send_from_directory, url_for)
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from ..extensions import db
from ..models import ACTION_STATUSES, VERDICTS, VERIFY_CHECKLIST, ActionItem, User
from ..security import require_client, role_required, visible_client_ids
from ..services import workflow
from ..services.audit import log

bp = Blueprint("actions", __name__, url_prefix="/actions")


def _query():
    ids = visible_client_ids(current_user)
    q = ActionItem.query
    if ids is not None:
        q = q.filter(ActionItem.client_id.in_(ids or {-1}))
    return q


@bp.route("/")
@login_required
def index():
    view = request.args.get("view", "board")
    f = request.args
    rows = _query().all()
    if f.get("assignee"):
        rows = [a for a in rows if str(a.assignee_id) == f["assignee"]]
    if f.get("verdict"):
        rows = [a for a in rows if a.impact.verdict == f["verdict"]]
    if f.get("client"):
        rows = [a for a in rows if str(a.client_id) == f["client"]]
    if f.get("overdue"):
        today = date.today().isoformat()
        rows = [a for a in rows if a.status != "VERIFIED" and a.due_on and a.due_on < today]
    if f.get("status"):
        rows = [a for a in rows if a.status == f["status"]]
    if not f.get("all"):
        rows = [a for a in rows if a.impact.verdict not in ("NOT_APPLICABLE", "COMPLIANT")]
    rows.sort(key=lambda a: ("HML".index(a.impact.priority or "M"), a.due_on or "9999"))
    cols = {s: [a for a in rows if a.status == s] for s in ACTION_STATUSES}
    staff = User.query.filter(User.role.in_(("CONSULTANT", "REVIEWER", "ADMIN"))).all()
    clients = sorted({a.client for a in _query().all()}, key=lambda c: c.name)
    return render_template("actions/index.html", view=view, rows=rows, cols=cols, staff=staff, clients=clients,
                           ACTION_STATUSES=ACTION_STATUSES, VERDICTS=VERDICTS, f=f)


@bp.route("/<int:aid>")
@login_required
def detail(aid):
    a = db.session.get(ActionItem, aid) or abort(404)
    require_client(a.client_id)
    staff = User.query.filter(User.role.in_(("CONSULTANT", "REVIEWER", "ADMIN"))).all()
    return render_template("actions/detail.html", a=a, staff=staff, targets=workflow.allowed_targets(a, current_user),
                           ACTION_STATUSES=ACTION_STATUSES, CHECKLIST=VERIFY_CHECKLIST)


@bp.route("/<int:aid>/transition", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def transition(aid):
    a = db.session.get(ActionItem, aid) or abort(404)
    require_client(a.client_id)
    att = None
    f = request.files.get("attachment")
    if f and f.filename:
        name = secure_filename(f.filename) or "attachment"
        rel = f"action{a.id}_{len(a.logs) + 1}_{name}"
        f.save(current_app.config["UPLOAD_DIR"] / rel)
        att = rel
    checklist = {k: bool(request.form.get(k)) for k, _ in VERIFY_CHECKLIST}
    try:
        workflow.transition(a, request.form.get("to"), current_user, request.form.get("comment", ""), checklist, att)
        db.session.commit()
        flash(f"상태 변경: {a.status_label}", "success")
    except workflow.WorkflowError as e:
        db.session.rollback()
        flash(str(e), "danger")
    return redirect(request.form.get("next") or url_for("actions.detail", aid=aid))


@bp.route("/<int:aid>/assign", methods=["POST"])
@role_required("ADMIN", "CONSULTANT", "REVIEWER")
def assign(aid):
    a = db.session.get(ActionItem, aid) or abort(404)
    require_client(a.client_id)
    before = {"assignee": a.assignee_id, "due_on": a.due_on}
    a.assignee_id = int(request.form["assignee_id"]) if request.form.get("assignee_id") else None
    a.due_on = request.form.get("due_on") or a.due_on
    log("ASSIGN", "action_item", a.id, before=before, after={"assignee": a.assignee_id, "due_on": a.due_on})
    db.session.commit()
    flash("담당자·기한을 저장했습니다.", "success")
    return redirect(url_for("actions.detail", aid=aid))


@bp.route("/bulk-assign", methods=["POST"])
@role_required("ADMIN", "REVIEWER", "CONSULTANT")
def bulk_assign():
    ids = [int(i) for i in request.form.getlist("ids")]
    n = 0
    for a in ActionItem.query.filter(ActionItem.id.in_(ids or [-1])).all():
        require_client(a.client_id)
        if request.form.get("assignee_id"):
            a.assignee_id = int(request.form["assignee_id"])
        if request.form.get("due_on"):
            a.due_on = request.form["due_on"]
        log("ASSIGN", "action_item", a.id, after={"assignee": a.assignee_id, "due_on": a.due_on})
        n += 1
    db.session.commit()
    flash(f"{n}건 일괄 지정했습니다.", "success")
    return redirect(url_for("actions.index", view="list"))


@bp.route("/attachments/<path:name>")
@login_required
def attachment(name):
    aid = int(name.split("_")[0].replace("action", "") or 0)
    a = db.session.get(ActionItem, aid) or abort(404)
    require_client(a.client_id)
    return send_from_directory(Path(current_app.config["UPLOAD_DIR"]), name, as_attachment=True)
