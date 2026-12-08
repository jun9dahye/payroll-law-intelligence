from flask import render_template


def register_blueprints(app):
    from . import (actions, admin, api, auth, calendar, cases, chat, clients, comms, dashboard, erp, impact, kpi, laws,
                   reports, search, simulation)

    for m in (auth, dashboard, laws, clients, impact, simulation, reports, actions, admin, api, calendar, cases, chat,
              comms, erp, kpi, search):
        app.register_blueprint(m.bp)

    @app.errorhandler(403)
    def forbidden(e):
        return render_template("error.html", code=403, msg="이 화면 또는 고객사에 접근할 권한이 없습니다."), 403

    @app.errorhandler(404)
    def not_found(e):
        return render_template("error.html", code=404, msg="요청한 항목을 찾을 수 없습니다."), 404
