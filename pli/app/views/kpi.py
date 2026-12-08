"""성과 KPI. 실측(시스템 자동 집계·담당자 입력)과 목표·도입 전 기준·데모 예시값을 섞지 않고 구분해 보여준다."""
from datetime import datetime

from flask import Blueprint, render_template
from flask_login import current_user, login_required

from ..models import (KPI_DEFS, KPI_KINDS, ActionItem, Client, ErpVerificationItem, ImpactResult, KpiMeasurement,
                      LawAmendment, LawChangeItem)
from ..security import visible_client_ids

bp = Blueprint("kpi", __name__, url_prefix="/kpi")


def _minutes(a, b):
    try:
        return (datetime.fromisoformat(b[:19]) - datetime.fromisoformat(a[:19])).total_seconds() / 60
    except (TypeError, ValueError):
        return None


def auto_metrics(user):
    """시스템 데이터에서 계산 가능한 실측 지표만. 표본이 없으면 None(값을 만들지 않음)."""
    ids = visible_client_ids(user)
    acts = ActionItem.query.all()
    if ids is not None:
        acts = [a for a in acts if a.client_id in ids]
    out = []
    lag = []
    for am in LawAmendment.query.all():
        first = (LawChangeItem.query.filter_by(amendment_id=am.id).order_by(LawChangeItem.created_at).first())
        if first and am.created_at:
            m = _minutes(am.created_at, first.created_at)
            if m is not None and m >= 0:
                lag.append(m)
    out.append(("법령 등록 → 변경 항목 추출 평균 소요", f"{sum(lag) / len(lag):.1f}분" if lag else None, len(lag),
                "law_amendments.created_at → 첫 law_change_items.created_at", "/laws/"))
    done = [a for a in acts if a.status == "VERIFIED" and a.completed_at]
    days = [_minutes(a.created_at, a.completed_at) / 1440 for a in done if _minutes(a.created_at, a.completed_at) is not None]
    out.append(("조치 생성 → 최종 완료 평균", f"{sum(days) / len(days):.1f}일" if days else None, len(days),
                "action_items.created_at → completed_at (최종 완료 건)", "/actions/?view=list&all=1"))
    with_due = [a for a in done if a.due_on]
    ontime = [a for a in with_due if a.completed_at[:10] <= a.due_on]
    out.append(("기한 내 완료율", f"{len(ontime) * 100 / len(with_due):.0f}%" if with_due else None, len(with_due),
                "최종 완료 건 중 완료일 ≤ 조치 기한", "/actions/?view=list&all=1"))
    clients = Client.query.filter_by(is_active=1).all()
    if ids is not None:
        clients = [c for c in clients if c.id in ids]
    analyzed = {r.client_id for r in ImpactResult.query.all()}
    out.append(("영향 분석 고객사 커버리지", f"{sum(1 for c in clients if c.id in analyzed)}/{len(clients)}곳" if clients else None,
                len(clients), "영향 분석 결과가 1건 이상 있는 활성 고객사", "/impact/"))
    items = ErpVerificationItem.query.filter(ErpVerificationItem.item_key.notlike("%:%")).all()
    judged = [i for i in items if i.result in ("OK", "NOT_APPLIED", "WRONG_VALUE", "DATE_MISMATCH")]
    out.append(("ERP 설정 정상 반영률", f"{sum(1 for i in judged if i.result == 'OK') * 100 / len(judged):.0f}%" if judged else None,
                len(judged), "ERP 설정값 검증 항목 중 '정상 반영' 비율(자료 부족·검토 필요 제외)", "/erp/"))
    stale = ImpactResult.query.filter_by(stale=1).count()
    out.append(("재검토 대기 영향 분석", f"{stale}건", stale, "stale=1 인 영향 분석 결과", "/impact/?stale=1"))
    return out


@bp.route("/")
@login_required
def index():
    rows = KpiMeasurement.query.order_by(KpiMeasurement.kpi_key, KpiMeasurement.created_at).all()
    table = {k: {kind: [] for kind in KPI_KINDS} for k in KPI_DEFS}
    for m in rows:
        if m.kpi_key in table:
            table[m.kpi_key][m.kind].append(m)
    return render_template("kpi.html", auto=auto_metrics(current_user), table=table, KPI_DEFS=KPI_DEFS,
                           KPI_KINDS=KPI_KINDS)
