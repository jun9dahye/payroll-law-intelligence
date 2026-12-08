"""Jinja 필터."""
from markupsafe import Markup

from .services import catalog

VERDICT_CLASS = {
    "CHANGE_REQUIRED": "v-req", "CHANGE_RECOMMENDED": "v-rec", "COMPLIANT": "v-ok",
    "NOT_APPLICABLE": "v-na", "NEEDS_EXPERT": "v-exp", "INSUFFICIENT_INFO": "v-info",
}
CATEGORY_CLASS = {"IMMEDIATE": "v-req", "BEFORE_EFFECTIVE": "v-rec", "EXPERT": "v-exp", "NONE": "v-na",
                  "INSUFFICIENT": "v-info"}
STATUS_CLASS = {
    "UNREVIEWED": "s-un", "ANALYZING": "s-un", "REVIEW_REQUESTED": "s-rev", "IN_REVIEW": "s-rev",
    "REVISION_REQUESTED": "s-rj", "APPROVED": "s-ok", "CLIENT_NOTIFIED": "s-ok",
    "CHANGE_REQUESTED": "s-req", "APPLIED": "s-app", "VERIFIED": "s-ver",
}


def register_filters(app):
    @app.template_filter("won")
    def won(v):
        try:
            return f"{int(v):,}"
        except (TypeError, ValueError):
            return v if v not in (None, "") else "-"

    @app.template_filter("signed")
    def signed(v):
        try:
            v = int(v)
        except (TypeError, ValueError):
            return "-"
        cls = "up" if v > 0 else ("down" if v < 0 else "")
        return Markup(f'<span class="delta {cls}">{v:+,}</span>')

    @app.template_filter("keylabel")
    def keylabel(k):
        return catalog.label(k)

    @app.template_filter("vclass")
    def vclass(v):
        return VERDICT_CLASS.get(v, "")

    @app.template_filter("cclass")
    def cclass(v):
        return CATEGORY_CLASS.get(v, "")

    @app.template_filter("fromjson")
    def fromjson(v):
        import json
        try:
            return json.loads(v) if v else {}
        except ValueError:
            return {}

    @app.template_filter("sclass")
    def sclass(v):
        return STATUS_CLASS.get(v, "")
