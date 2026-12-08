from datetime import datetime, timedelta

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from ..extensions import db
from ..models import NOTIFY_TYPES, Notification, NotificationPref, User
from ..services.audit import log

bp = Blueprint("auth", __name__)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    if request.method == "POST":
        emp = request.form.get("employee_no", "").strip()
        pw = request.form.get("password", "")
        user = User.query.filter_by(employee_no=emp).first()
        now = datetime.now()
        if user and user.locked_until and datetime.fromisoformat(user.locked_until) > now:
            flash("로그인 5회 실패로 계정이 잠겼습니다. 15분 후 다시 시도하거나 관리자에게 문의하세요.", "danger")
            return render_template("login.html"), 423
        if user and user.is_active and user.check_password(pw):
            if is_production() and _is_demo_password(pw):
                log("LOGIN_BLOCKED", "user", user.id, after={"reason": "demo password in production"}, actor_id=user.id)
                db.session.commit()
                flash("운영 환경에서는 개발용 공통 비밀번호로 로그인할 수 없습니다. 관리자에게 비밀번호 재설정을 요청하세요.",
                      "danger")
                return render_template("login.html"), 403
            user.failed_login, user.locked_until = 0, None
            session.permanent = True
            login_user(user)
            log("LOGIN", "user", user.id, actor_id=user.id)
            db.session.commit()
            nxt = request.args.get("next")
            return redirect(nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") else url_for("dashboard.index"))
        if user:
            user.failed_login += 1
            from flask import current_app
            if user.failed_login >= current_app.config["LOGIN_MAX_FAIL"]:
                user.locked_until = (now + timedelta(minutes=15)).isoformat(timespec="seconds")
            log("LOGIN_FAIL", "user", user.id, after={"count": user.failed_login}, actor_id=user.id)
            db.session.commit()
        flash("사번 또는 비밀번호가 올바르지 않습니다.", "danger")
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    return redirect(url_for("auth.login"))


@bp.route("/notifications")
@login_required
def notifications():
    rows = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.id.desc()).limit(100).all()
    return render_template("notifications.html", rows=rows)


@bp.route("/notifications/<int:nid>/read", methods=["POST"])
@login_required
def read_notification(nid):
    n = Notification.query.filter_by(id=nid, user_id=current_user.id).first_or_404()
    n.is_read = 1
    db.session.commit()
    return redirect(n.link or url_for("auth.notifications"))


@bp.route("/notifications/read-all", methods=["POST"])
@login_required
def read_all():
    Notification.query.filter_by(user_id=current_user.id, is_read=0).update({"is_read": 1})
    db.session.commit()
    return redirect(url_for("auth.notifications"))


def is_production():
    import os
    return os.environ.get("PLI_ENV", "development").lower() == "production"


def _is_demo_password(pw):
    try:
        from seeds.seed_data import DEMO_PASSWORD
    except ImportError:
        return False
    return pw == DEMO_PASSWORD


@bp.route("/notifications/prefs", methods=["GET", "POST"])
@login_required
def notification_prefs():
    if request.method == "POST":
        on = set(request.form.getlist("types"))
        for t in NOTIFY_TYPES:
            p = db.session.get(NotificationPref, (current_user.id, t)) or NotificationPref(user_id=current_user.id, type=t)
            p.enabled = int(t in on)
            db.session.add(p)
        log("SETTINGS", "notification_prefs", current_user.id, after={"enabled": sorted(on)})
        db.session.commit()
        flash("알림 수신 설정을 저장했습니다.", "success")
        return redirect(url_for("auth.notification_prefs"))
    prefs = {p.type: p.enabled for p in NotificationPref.query.filter_by(user_id=current_user.id)}
    return render_template("notification_prefs.html", prefs=prefs, NOTIFY_TYPES=NOTIFY_TYPES)
