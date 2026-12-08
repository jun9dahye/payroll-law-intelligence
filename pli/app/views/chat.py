from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import ChatMessage, ChatSession
from ..services import ai, chatbot
from ..services.audit import log

bp = Blueprint("chat", __name__, url_prefix="/chat")


def _own(sid):
    s = db.session.get(ChatSession, sid) or abort(404)
    if s.user_id != current_user.id:
        abort(403)  # 대화 이력은 본인만
    return s


@bp.route("/")
@login_required
def index():
    sessions = ChatSession.query.filter_by(user_id=current_user.id).order_by(ChatSession.id.desc()).limit(30).all()
    sid = request.args.get("s", type=int)
    cur = _own(sid) if sid else None
    msgs = ChatMessage.query.filter_by(session_id=cur.id).order_by(ChatMessage.id).all() if cur else []
    kw = (request.args.get("q") or "").strip()
    found = []
    if kw:
        found = (ChatMessage.query.join(ChatSession).filter(ChatSession.user_id == current_user.id,
                                                            ChatMessage.content.contains(kw))
                 .order_by(ChatMessage.id.desc()).limit(30).all())
    return render_template("chat.html", sessions=sessions, cur=cur, msgs=msgs, suggested=chatbot.SUGGESTED,
                           provider=ai.provider_name(), kw=kw, found=found)


@bp.route("/ask", methods=["POST"])
@login_required
def ask():
    text = (request.form.get("q") or "").strip()
    if not text:
        return redirect(url_for("chat.index"))
    sid = request.form.get("sid", type=int)
    s = _own(sid) if sid else chatbot.new_session(current_user)
    chatbot.ask(current_user, s, text)
    log("CHAT", "chat_session", s.id, after={"len": len(text)})
    db.session.commit()
    return redirect(url_for("chat.index", s=s.id) + "#end")


@bp.route("/<int:sid>/delete", methods=["POST"])
@login_required
def delete(sid):
    s = _own(sid)
    ChatMessage.query.filter_by(session_id=s.id).delete()
    db.session.delete(s)
    db.session.commit()
    flash("대화를 삭제했습니다.", "info")
    return redirect(url_for("chat.index"))
