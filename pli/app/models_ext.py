"""PLI 2차 고도화 테이블.

법령 진행 이력·수집 이력, 구조화 AI 분석, 영향 분석 이력, 복수 법령 시나리오, 임직원 명부(가명),
간이세액표, ERP 검증·급여 교차검증, 고객사 커뮤니케이션, 알림 설정, 챗봇, KPI, 비동기 작업, 즐겨찾기.
"""
from sqlalchemy import UniqueConstraint

from .extensions import db
from .models import JsonMixin, TimestampMixin, now


# ---------------------------------------------------------------- 법령 진행 이력 · 수집
class LawStageHistory(db.Model):
    __tablename__ = "law_stage_history"
    id = db.Column(db.Integer, primary_key=True)
    amendment_id = db.Column(db.Integer, db.ForeignKey("law_amendments.id"), nullable=False)
    from_stage = db.Column(db.String(12))
    to_stage = db.Column(db.String(12), nullable=False)
    effective_before = db.Column(db.String(10))
    effective_after = db.Column(db.String(10))
    note = db.Column(db.String(300))
    source = db.Column(db.String(20), default="MANUAL")  # MANUAL / COLLECT
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.String(19), default=now)
    actor = db.relationship("User")


COLLECT_METHODS = {"MCP": "법제처 MCP(인증키 불필요)", "API": "공식 Open API", "RSS": "공식 RSS(허용 확인 필요)", "MANUAL": "담당자 수동 등록"}


class CollectSource(TimestampMixin, db.Model):
    """수집 대상 기관·채널. API 키·허용 여부가 확인된 채널만 자동 수집한다."""
    __tablename__ = "collect_sources"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(30), unique=True, nullable=False)
    name = db.Column(db.String(80), nullable=False)
    org = db.Column(db.String(60), nullable=False)
    method = db.Column(db.String(8), nullable=False, default="MANUAL")
    url = db.Column(db.String(500))
    target = db.Column(db.String(20))  # DRF target(law/oldAndNew/admrul/prec)
    search_query = db.Column("query", db.String(200))  # 판례 검색어 등 (속성명이 query 면 Model.query 를 가린다)
    needs_key = db.Column(db.String(30))  # 필요한 설정 키 (예: LAW_API_OC)
    is_enabled = db.Column(db.Integer, default=1)
    note = db.Column(db.String(300))


class CollectionRun(db.Model):
    __tablename__ = "collection_runs"
    id = db.Column(db.Integer, primary_key=True)
    source_code = db.Column(db.String(30), nullable=False)
    status = db.Column(db.String(10), nullable=False)  # SUCCESS / FAILED / SKIPPED / RUNNING
    new_count = db.Column(db.Integer, default=0)
    updated_count = db.Column(db.Integer, default=0)
    dup_count = db.Column(db.Integer, default=0)
    error = db.Column(db.Text)
    attempt = db.Column(db.Integer, default=1)
    retry_of = db.Column(db.Integer, db.ForeignKey("collection_runs.id"))
    trigger = db.Column(db.String(10), default="MANUAL")  # MANUAL / SCHEDULE / RETRY
    triggered_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    started_at = db.Column(db.String(19), default=now)
    finished_at = db.Column(db.String(19))


class CollectedNotice(TimestampMixin, db.Model):
    """API가 개정 정보를 직접 주지 않는 기관의 공지·판례 후보. 담당자가 검토해 개정 건으로 등록한다."""
    __tablename__ = "collected_notices"
    id = db.Column(db.Integer, primary_key=True)
    source_code = db.Column(db.String(30), nullable=False)
    title = db.Column(db.String(300), nullable=False)
    url = db.Column(db.String(500))
    published_on = db.Column(db.String(10))
    summary = db.Column(db.Text)
    ext_id = db.Column(db.String(80))
    status = db.Column(db.String(10), default="NEW")  # NEW / REGISTERED / IGNORED
    amendment_id = db.Column(db.Integer, db.ForeignKey("law_amendments.id"))
    __table_args__ = (UniqueConstraint("source_code", "ext_id"),)


# ---------------------------------------------------------------- 구조화 AI 분석
ANALYSIS_FIELDS = [
    ("background", "개정 배경 및 목적"),
    ("key_changes", "핵심 변경사항"),
    ("before_rule", "개정 전 기준"),
    ("after_rule", "개정 후 기준"),
    ("effective_period", "시행일 및 적용 대상 기간"),
    ("target_workplaces", "적용 대상 사업장"),
    ("target_workers", "적용 대상 근로자"),
    ("exclusions", "적용 제외 대상"),
    ("transitional", "경과조치 및 예외사항"),
    ("payroll_impact", "급여 계산 영향"),
    ("cost_impact", "기업 인건비 영향"),
    ("erp_items", "ERP 변경 필요 항목"),
    ("actions", "담당자 조치사항"),
    ("deadline", "조치 완료 권장 기한"),
    ("legal_basis", "법적 근거 및 공식 출처"),
    ("expert_review", "추가 전문가 검토 필요 여부"),
]


class LawAnalysisReport(db.Model, JsonMixin):
    """법령별 구조화 분석(버전). content=AI/규칙 최초 결과, edited=검토자 수정본."""
    __tablename__ = "law_analysis_reports"
    id = db.Column(db.Integer, primary_key=True)
    amendment_id = db.Column(db.Integer, db.ForeignKey("law_amendments.id"), nullable=False)
    version_no = db.Column(db.Integer, nullable=False)
    provider = db.Column(db.String(10), nullable=False)  # claude / offline
    model = db.Column(db.String(40))
    law_version_hash = db.Column(db.String(64), nullable=False)  # 분석 당시 법령 원문·시행일 해시
    law_snapshot_json = db.Column(db.Text)  # 분석 당시 진행상태·시행일
    content_json = db.Column(db.Text, nullable=False)
    edited_json = db.Column(db.Text)
    status = db.Column(db.String(10), default="DRAFT")  # DRAFT / REVIEWED / SUPERSEDED
    error = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.String(19), default=now)
    edited_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    edited_at = db.Column(db.String(19))
    amendment = db.relationship("LawAmendment")
    __table_args__ = (UniqueConstraint("amendment_id", "version_no"),)

    @property
    def content(self):
        return self._load(self.content_json)

    @property
    def edited(self):
        return self._load(self.edited_json)

    @property
    def effective(self):
        """검토자 수정본이 있으면 필드 단위로 우선."""
        out = dict(self.content)
        for k, v in self.edited.items():
            out[k] = v
        return out


class ImpactHistory(db.Model):
    """영향 분석 결과가 덮어써지기 전 스냅샷 (승인·조치 이력 보존용)."""
    __tablename__ = "impact_history"
    id = db.Column(db.Integer, primary_key=True)
    impact_result_id = db.Column(db.Integer, db.ForeignKey("impact_results.id"), nullable=False)
    snapshot_json = db.Column(db.Text, nullable=False)
    reason = db.Column(db.String(300))
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.String(19), default=now)


# ---------------------------------------------------------------- 시뮬레이션 데이터
EMPLOYMENT_TYPES = ("정규직", "계약직", "일용직", "단시간", "외국인")
PAY_TYPES = ("월급제", "연봉제", "시급제")


class ClientEmployee(TimestampMixin, JsonMixin, db.Model):
    """가명 임직원 명부 (시뮬레이션용). 이름·주민번호·계좌 등 식별정보 컬럼을 두지 않는다."""
    __tablename__ = "client_employees"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    emp_code = db.Column(db.String(30), nullable=False)  # 가명 코드 (예: E0001)
    grade = db.Column(db.String(30))
    employment_type = db.Column(db.String(10), default="정규직")
    pay_type = db.Column(db.String(10), default="월급제")
    site = db.Column(db.String(60))
    base = db.Column(db.Integer, default=0)
    allowances_json = db.Column(db.Text)
    monthly_hours = db.Column(db.Integer, default=209)
    dependents = db.Column(db.Integer, default=1)
    overtime_hours = db.Column(db.Float, default=0)
    night_hours = db.Column(db.Float, default=0)
    holiday_hours = db.Column(db.Float, default=0)
    is_demo = db.Column(db.Integer, default=0)
    client = db.relationship("Client")
    __table_args__ = (UniqueConstraint("client_id", "emp_code"),)

    @property
    def pay(self):
        return {"base": self.base or 0, "monthly_hours": self.monthly_hours or 209,
                "allowances": self._load(self.allowances_json, []),
                "overtime_hours": self.overtime_hours or 0, "night_hours": self.night_hours or 0,
                "holiday_hours": self.holiday_hours or 0}


class SimScenario(db.Model, JsonMixin):
    """복수 법령 통합 시뮬레이션 시나리오."""
    __tablename__ = "sim_scenarios"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    year = db.Column(db.Integer, nullable=False)
    item_ids_json = db.Column(db.Text, nullable=False)
    basis = db.Column(db.String(10))  # ACTUAL(명부) / ESTIMATE(대표 케이스)
    result_json = db.Column(db.Text)
    annual_delta = db.Column(db.Integer)
    engine_version = db.Column(db.String(10))
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.String(19), default=now)
    client = db.relationship("Client")

    @property
    def item_ids(self):
        return self._load(self.item_ids_json, [])

    @property
    def result(self):
        return self._load(self.result_json)


class WhtTableRow(db.Model):
    """근로소득 간이세액표 (국세청 공식 표를 관리자가 업로드). 행이 없으면 근사 산식 사용."""
    __tablename__ = "wht_table_rows"
    id = db.Column(db.Integer, primary_key=True)
    valid_from = db.Column(db.String(10), nullable=False)
    pay_from = db.Column(db.Integer, nullable=False)  # 월급여(비과세 제외) 이상, 원
    pay_to = db.Column(db.Integer, nullable=False)  # 미만, 원
    dependents = db.Column(db.Integer, nullable=False)
    tax = db.Column(db.Integer, nullable=False)
    source_url = db.Column(db.String(500))
    __table_args__ = (UniqueConstraint("valid_from", "pay_from", "dependents"),)


# ---------------------------------------------------------------- ERP 검증 · 교차검증
ERP_VERIFY_RESULTS = {
    "OK": "정상 반영",
    "NOT_APPLIED": "미반영",
    "WRONG_VALUE": "잘못된 값 반영",
    "DATE_MISMATCH": "적용일 불일치",
    "NO_DATA": "검증 자료 부족",
    "REVIEW": "추가 검토 필요",
}


class ErpVerification(db.Model, JsonMixin):
    __tablename__ = "erp_verifications"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    kind = db.Column(db.String(10), nullable=False, default="SETTINGS")  # SETTINGS / PAYROLL
    reference_date = db.Column(db.String(10), nullable=False)
    filename = db.Column(db.String(200))
    tolerance = db.Column(db.Integer, default=10)  # 급여 교차검증 허용 오차(원)
    summary_json = db.Column(db.Text)
    status = db.Column(db.String(10), default="DONE")  # DONE / APPLIED(설정현황 반영)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.String(19), default=now)
    client = db.relationship("Client")
    items = db.relationship("ErpVerificationItem", back_populates="verification", cascade="all, delete-orphan",
                            order_by="ErpVerificationItem.id")

    @property
    def summary(self):
        return self._load(self.summary_json)


class ErpVerificationItem(db.Model):
    __tablename__ = "erp_verification_items"
    id = db.Column(db.Integer, primary_key=True)
    verification_id = db.Column(db.Integer, db.ForeignKey("erp_verifications.id"), nullable=False)
    item_key = db.Column(db.String(80), nullable=False)  # setting_key 또는 "케이스:항목"
    label = db.Column(db.String(120))
    expected_value = db.Column(db.String(60))
    actual_value = db.Column(db.String(60))
    expected_from = db.Column(db.String(10))
    actual_from = db.Column(db.String(10))
    diff = db.Column(db.Float)
    result = db.Column(db.String(14), nullable=False)
    note = db.Column(db.String(300))
    source_url = db.Column(db.String(500))
    action_item_id = db.Column(db.Integer, db.ForeignKey("action_items.id"))
    verification = db.relationship("ErpVerification", back_populates="items")

    @property
    def result_label(self):
        return ERP_VERIFY_RESULTS.get(self.result, self.result)


# ---------------------------------------------------------------- 커뮤니케이션 · 알림 설정
COMM_STATUSES = {"DRAFT": "초안", "REQUESTED": "검토 요청", "APPROVED": "승인(발송 가능)",
                 "SENT_MANUAL": "발송 기록(외부 메일)", "REJECTED": "반려"}
REPLY_STATUSES = {"NONE": "회신 대기", "REPLIED": "회신 받음", "NOT_NEEDED": "회신 불필요"}


class Communication(TimestampMixin, db.Model):
    """고객사 안내 메일 초안·발송 기록. 시스템은 메일을 직접 보내지 않는다(메일 연동 미구축)."""
    __tablename__ = "communications"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    amendment_id = db.Column(db.Integer, db.ForeignKey("law_amendments.id"))
    channel = db.Column(db.String(10), default="EMAIL")
    subject = db.Column(db.String(200), nullable=False)
    body = db.Column(db.Text, nullable=False)
    recipient = db.Column(db.String(200))  # 고객사 담당자 (데모: 가상)
    attachments_json = db.Column(db.Text)  # 문서 id 목록
    status = db.Column(db.String(12), default="DRAFT")
    planned_on = db.Column(db.String(10))
    sent_on = db.Column(db.String(10))
    reply_status = db.Column(db.String(10), default="NONE")
    reply_note = db.Column(db.Text)
    followup = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_at = db.Column(db.String(19))
    client = db.relationship("Client")
    amendment = db.relationship("LawAmendment")
    creator = db.relationship("User", foreign_keys=[created_by])

    @property
    def status_label(self):
        return COMM_STATUSES.get(self.status, self.status)


class CommunicationLog(db.Model):
    __tablename__ = "communication_logs"
    id = db.Column(db.Integer, primary_key=True)
    communication_id = db.Column(db.Integer, db.ForeignKey("communications.id"), nullable=False)
    kind = db.Column(db.String(12))  # STATUS / REPLY / REQUEST / ANSWER / FOLLOWUP
    content = db.Column(db.Text)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.String(19), default=now)
    actor = db.relationship("User")


NOTIFY_TYPES = {
    "NEW_LAW": "신규 법령 등록",
    "IMPACT": "담당 고객사 영향 분석",
    "EFFECTIVE": "시행 D-30/14/7/1",
    "CLOSE": "급여 마감일 임박",
    "PAYDAY": "급여 지급일 임박",
    "REVIEW": "검토 요청·반려",
    "OVERDUE": "업무 기한 초과",
    "ERP_ERROR": "ERP 변경 오류",
    "REANALYSIS": "기존 분석 재검토",
    "COLLECT": "법령 수집 결과",
}


class NotificationPref(db.Model):
    __tablename__ = "notification_prefs"
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    type = db.Column(db.String(20), primary_key=True)
    enabled = db.Column(db.Integer, default=1, nullable=False)


# ---------------------------------------------------------------- 챗봇 · KPI · 작업 · 즐겨찾기
class ChatSession(db.Model):
    __tablename__ = "chat_sessions"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    title = db.Column(db.String(200))
    created_at = db.Column(db.String(19), default=now)
    messages = db.relationship("ChatMessage", back_populates="session", order_by="ChatMessage.id",
                               cascade="all, delete-orphan")


class ChatMessage(db.Model, JsonMixin):
    __tablename__ = "chat_messages"
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("chat_sessions.id"), nullable=False)
    role = db.Column(db.String(10), nullable=False)  # user / assistant
    content = db.Column(db.Text, nullable=False)
    meta_json = db.Column(db.Text)  # 출처·기준일·provider·intent
    created_at = db.Column(db.String(19), default=now)
    session = db.relationship("ChatSession", back_populates="messages")

    @property
    def meta(self):
        return self._load(self.meta_json)


KPI_DEFS = {
    "research_minutes": ("법령 조사 소요시간(건당, 분)", "lower"),
    "analysis_minutes": ("법령 분석 소요시간(건당, 분)", "lower"),
    "impact_minutes": ("고객사별 영향 분석 소요시간(건당, 분)", "lower"),
    "doc_minutes": ("문서 작성 소요시간(건당, 분)", "lower"),
}
KPI_KINDS = {"ACTUAL": "실측", "BASELINE": "도입 전 기준", "TARGET": "목표", "DEMO": "데모 예시값"}


class KpiMeasurement(db.Model):
    """수기 측정값(도입 전 기준·목표·데모). 자동 측정 지표는 DB에서 계산한다."""
    __tablename__ = "kpi_measurements"
    id = db.Column(db.Integer, primary_key=True)
    kpi_key = db.Column(db.String(40), nullable=False)
    kind = db.Column(db.String(10), nullable=False)
    period = db.Column(db.String(10))  # 2026-12 / 2026-Q4 등
    value = db.Column(db.Float, nullable=False)
    note = db.Column(db.String(200))
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.String(19), default=now)


class Job(db.Model, JsonMixin):
    """비동기 작업 대기열 (AI 분석·대량 영향 분석·수집). 서버 재시작 시 RUNNING → 재대기."""
    __tablename__ = "jobs"
    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(30), nullable=False)
    dedup_key = db.Column(db.String(120), nullable=False)
    params_json = db.Column(db.Text)
    status = db.Column(db.String(10), default="QUEUED")  # QUEUED / RUNNING / DONE / FAILED
    progress = db.Column(db.Integer, default=0)
    message = db.Column(db.String(300))
    result_json = db.Column(db.Text)
    attempts = db.Column(db.Integer, default=0)
    max_attempts = db.Column(db.Integer, default=2)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.String(19), default=now)
    started_at = db.Column(db.String(19))
    finished_at = db.Column(db.String(19))

    @property
    def params(self):
        return self._load(self.params_json)

    @property
    def result(self):
        return self._load(self.result_json)


class UserFavorite(db.Model):
    __tablename__ = "user_favorites"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    kind = db.Column(db.String(10), nullable=False)  # client / law
    ref_id = db.Column(db.Integer, nullable=False)
    created_at = db.Column(db.String(19), default=now)
    __table_args__ = (UniqueConstraint("user_id", "kind", "ref_id"),)
