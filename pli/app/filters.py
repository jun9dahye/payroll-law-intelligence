"""Jinja 필터."""
from markupsafe import Markup

from .services import catalog

VERDICT_CLASS = {
    "CHANGE_REQUIRED": "v-req", "CHANGE_RECOMMENDED": "v-rec", "COMPLIANT": "v-ok",
    "NOT_APPLICABLE": "v-na", "NEEDS_EXPERT": "v-exp",
}
STATUS_CLASS = {
    "UNREVIEWED": "s-un", "IN_REVIEW": "s-rev", "CHANGE_REQUESTED": "s-req", "APPLIED": "s-app",
    "VERIFIED": "s-ver",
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

    @app.template_filter("sclass")
    def sclass(v):
        return STATUS_CLASS.get(v, "")
