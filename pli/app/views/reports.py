from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import DOC_TYPES, Document, DocumentVersion, LawAmendment, now
from ..security import require_client, role_required, visible_client_ids, visible_clients_query
from ..services import docgen
from ..services.audit import log

bp = Blueprint("reports", __name__, url_prefix="/reports")


def _get(did, edit=False):
    d = db.session.get(Document, did) or abort(404)
    require_client(d.client_id, edit=edit and not current_user.has_role("REVIEWER"))
    return d


@bp.route("/")
@login_required
def index():
    ids = visible_client_ids(current_user)
    q = Document.query
    if ids is not None:
        q = q.filter(Document.client_id.in_(ids or {-1}))
    if current_user.has_role("VIEWER"):
        q = q.filter(Document.status.in_(("APPROVED", "SENT")))
    docs = q.order_by(Document.id.desc()).all()
    return render_template("reports/index.html", docs=docs, clients=visible_clients_query(current_user).all(),
                           amendments=LawAmendment.query.order_by(LawAmendment.effective_on.desc()).all(),
                           DOC_TYPES=DOC_TYPES)


@bp.route("/new", methods=["POST"])
@role_required("ADMIN", "CONSULTANT")
def new():
    c = require_client(int(request.form.get("client_id") or 0), edit=True)
    am = db.session.get(LawAmendment, int(request.form.get("amendment_id") or 0)) or abort(404)
    doc_type = request.form.get("doc_type")
    try:
        title, html = docgen.generate(doc_type, c, am, current_user.id)
    except docgen.DocError as e:
        flash(str(e), "danger")
        return redirect(url_for("reports.index"))
    d = Document(client_id=c.id, amendment_id=am.id, doc_type=doc_type, title=title, content_html=html,
                 status="DRAFT", created_by=current_user.id)
    db.session.add(d)
    db.session.flush()
    db.session.add(DocumentVersion(document_id=d.id, version_no=1, content_html=html, edited_by=current_user.id))
    log("CREATE", "document", d.id, after={"type": doc_type, "client": c.id})
    db.session.commit()
    flash("문서 초안을 생성했습니다. 내용을 확인·수정한 뒤 검토 요청하세요.", "success")
    return redirect(url_for("reports.edit", did=d.id))


@bp.route("/<int:did>", methods=["GET", "POST"])
@login_required
def edit(did):
    d = _get(did)
    if request.method == "POST":
        require_client(d.client_id, edit=True)
        if d.status in ("APPROVED", "SENT"):
            flash("승인된 문서는 수정할 수 없습니다. 새 문서를 생성하세요.", "danger")
            return redirect(url_for("reports.edit", did=did))
        d.content_html = request.form.get("content_html", d.content_html)
        d.version_no += 1
        d.status = "DRAFT"
        db.session.add(DocumentVersion(document_id=d.id, version_no=d.version_no, content_html=d.content_html,
                                       edited_by=current_user.id))
        log("UPDATE", "document", d.id, after={"version": d.version_no})
        db.session.commit()
        flash(f"저장했습니다 (v{d.version_no}).", "success")
        return redirect(url_for("reports.edit", did=did))
    versions = DocumentVersion.query.filter_by(document_id=did).order_by(DocumentVersion.version_no.desc()).all()
    return render_template("reports/edit.html", d=d, versions=versions)


@bp.route("/<int:did>/status", methods=["POST"])
@login_required
def status(did):
    d = _get(did)
    to = request.form.get("to")
    ok = False
    if to == "REQUESTED" and d.status == "DRAFT" and current_user.has_role("ADMIN", "CONSULTANT"):
        ok = True
    elif to == "APPROVED" and d.status == "REQUESTED" and current_user.has_role("REVIEWER", "ADMIN"):
        if d.created_by == current_user.id:
            flash("작성자 본인은 승인할 수 없습니다(자기 승인 금지).", "danger")
            return redirect(url_for("reports.edit", did=did))
        d.approved_by, d.approved_at = current_user.id, now()
        ok = True
    elif to == "DRAFT" and d.status == "REQUESTED" and current_user.has_role("REVIEWER", "ADMIN"):
        if not (request.form.get("comment") or "").strip():
            flash("반려 사유를 입력하세요.", "danger")
            return redirect(url_for("reports.edit", did=did))
        ok = True
    elif to == "SENT" and d.status == "APPROVED" and current_user.has_role("ADMIN", "CONSULTANT"):
        ok = True
    if not ok:
        flash("이 상태로 변경할 권한이 없거나 허용되지 않는 단계입니다.", "danger")
        return redirect(url_for("reports.edit", did=did))
    before = d.status
    d.status = to
    log("APPROVE" if to == "APPROVED" else "STATUS", "document", d.id, before={"status": before},
        after={"status": to, "comment": request.form.get("comment")})
    db.session.commit()
    flash(f"문서 상태: {d.status_label}", "success")
    return redirect(url_for("reports.edit", did=did))


@bp.route("/<int:did>/print")
@login_required
def print_view(did):
    d = _get(did)
    log("EXPORT", "document", d.id, after={"fmt": "print"})
    db.session.commit()
    return render_template("reports/print.html", d=d, disclaimer=docgen.DISCLAIMER)


@bp.route("/<int:did>/export")
@login_required
def export(did):
    d = _get(did)
    fmt = request.args.get("fmt", "docx")
    log("EXPORT", "document", d.id, after={"fmt": fmt})
    db.session.commit()
    safe = f"{d.type_label}_{d.client.code}_v{d.version_no}"
    if fmt == "xlsx":
        return send_file(docgen.to_xlsx(d), as_attachment=True, download_name=f"{safe}.xlsx")
    return send_file(docgen.to_docx(d), as_attachment=True, download_name=f"{safe}.docx")
