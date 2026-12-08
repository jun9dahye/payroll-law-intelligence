"""통합 검색 · 최근 본 항목 · 즐겨찾기 (고객사 권한 범위 안에서만)."""
from flask import Blueprint, render_template, request, session
from flask_login import current_user, login_required

from ..extensions import db
from ..models import (ActionItem, Client, Communication, Document, LawAmendment, LawArticle, LawChangeItem,
                      UserFavorite)
from ..security import visible_client_ids, visible_clients_query
from ..services import rag

bp = Blueprint("search", __name__, url_prefix="/search")


def _ref(kind, rid):
    if kind == "law":
        x = db.session.get(LawAmendment, rid)
        return (x.title, f"/laws/{x.id}") if x else None
    if kind == "client":
        ids = visible_client_ids(current_user)
        x = db.session.get(Client, rid)
        return (x.name, f"/clients/{x.id}") if x and (ids is None or x.id in ids) else None
    return None


@bp.route("/")
@login_required
def index():
    q = (request.args.get("q") or "").strip()[:100]
    res = {"laws": [], "articles": [], "clients": [], "items": [], "docs": [], "actions": [], "comms": []}
    if q:
        ids = visible_client_ids(current_user)
        res["laws"] = LawAmendment.query.filter(LawAmendment.title.contains(q)).limit(20).all()
        seen = set()
        for r in rag.search(q, k=10):
            a = db.session.get(LawArticle, r["article_id"])
            if a and a.id not in seen:
                seen.add(a.id)
                res["articles"].append(a)
        res["clients"] = [c for c in visible_clients_query(current_user).all()
                          if q in c.name or q in (c.code or "") or q in (c.industry or "")]
        res["items"] = LawChangeItem.query.filter(LawChangeItem.description.contains(q)).limit(20).all()
        dq = Document.query.filter(Document.title.contains(q))
        cq = Communication.query.filter((Communication.subject.contains(q)) | (Communication.body.contains(q)))
        aq = ActionItem.query.join(ActionItem.client).filter(Client.name.contains(q))
        if ids is not None:
            dq = dq.filter(Document.client_id.in_(ids or {-1}))
            cq = cq.filter(Communication.client_id.in_(ids or {-1}))
            aq = aq.filter(ActionItem.client_id.in_(ids or {-1}))
        res["docs"], res["comms"], res["actions"] = dq.limit(20).all(), cq.limit(20).all(), aq.limit(20).all()
    favs = [x for x in (_ref(f.kind, f.ref_id) for f in
                        UserFavorite.query.filter_by(user_id=current_user.id).order_by(UserFavorite.id.desc())) if x]
    recent = [x for x in (_ref(k, i) for k, i in session.get("recent", [])) if x]
    total = sum(len(v) for v in res.values())
    return render_template("search.html", q=q, res=res, total=total, favs=favs, recent=recent)
