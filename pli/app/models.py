"""PLI 데이터 모델 (SQLite).

금액은 INTEGER(원), 요율·값은 TEXT(Decimal 문자열)로 저장한다.
"""
import json
from datetime import datetime

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, UniqueConstraint, text
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db


def now():
    return datetime.now().isoformat(timespec="seconds")


class TimestampMixin:
    created_at = db.Column(db.String(19), default=now, nullable=False)
    updated_at = db.Column(db.String(19), default=now, onupdate=now, nullable=False)


class JsonMixin:
    @staticmethod
    def _load(v, default=None):
        if not v:
            return default if default is not None else {}
        try:
            return json.loads(v)
        except (TypeError, ValueError):
            return default if default is not None else {}


# ---------------------------------------------------------------- 사용자 · 권한
ROLES = ("ADMIN", "CONSULTANT", "REVIEWER", "VIEWER")
ROLE_LABELS = {"ADMIN": "관리자", "CONSULTANT": "컨설턴트", "REVIEWER": "검토자", "VIEWER": "조회자"}


class User(UserMixin, TimestampMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    employee_no = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(50), nullable=False)
    email = db.Column(db.String(120))
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(12), nullable=False, default="CONSULTANT")
    is_active_flag = db.Column(db.Integer, default=1, nullable=False)
    failed_login = db.Column(db.Integer, default=0, nullable=False)
    locked_until = db.Column(db.String(19))
    __table_args__ = (CheckConstraint(f"role IN {ROLES}", name="ck_user_role"),)

    def set_password(self, pw):
        self.password_hash = generate_password_hash(pw)

    def check_password(self, pw):
        return check_password_hash(self.password_hash, pw)

    @property
    def is_active(self):
        return bool(self.is_active_flag)

    @property
    def role_label(self):
        return ROLE_LABELS.get(self.role, self.role)

    def has_role(self, *roles):
        return self.role in roles


class ClientAssignment(db.Model):
    __tablename__ = "client_assignments"
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), primary_key=True)
    role_in_client = db.Column(db.String(20), default="담당")
    user = db.relationship("User")
    client = db.relationship("Client", back_populates="assignments")


# ---------------------------------------------------------------- 법령
LAW_STAGES = {
    "PREANNOUNCE": "입법예고",
    "PASSED": "국회통과",
    "PROMULGATED": "공포",
    "EFFECTIVE": "시행",
}
DOMAINS = {
    "PAYROLL": "급여",
    "WHT": "원천세",
    "INSURANCE": "4대보험",
    "ATTENDANCE": "근태",
    "SEVERANCE": "퇴직금",
    "YEAR_END": "연말정산",
    "LEAVE": "휴가·휴직",
}


class LawSource(TimestampMixin, db.Model):
    __tablename__ = "law_sources"
    id = db.Column(db.Integer, primary_key=True)
    law_name = db.Column(db.String(120), nullable=False, unique=True)
    law_type = db.Column(db.String(20), default="법률")  # 법률/시행령/시행규칙/고시/행정해석
    api_law_id = db.Column(db.String(30))
    ministry = db.Column(db.String(50))
    domain_tags = db.Column(db.String(120))
    is_active = db.Column(db.Integer, default=1)


class LawAmendment(TimestampMixin, JsonMixin, db.Model):
    __tablename__ = "law_amendments"
    id = db.Column(db.Integer, primary_key=True)
    source_id = db.Column(db.Integer, db.ForeignKey("law_sources.id"))
    title = db.Column(db.String(200), nullable=False)
    promulgation_no = db.Column(db.String(40))
    stage = db.Column(db.String(12), nullable=False, default="PROMULGATED")
    promulgated_on = db.Column(db.String(10))
    effective_on = db.Column(db.String(10))
    reason = db.Column(db.Text)
    target_scope = db.Column(db.Text)
    exceptions = db.Column(db.Text)
    transitional = db.Column(db.Text)
    source_url = db.Column(db.String(500), nullable=False)
    source_org = db.Column(db.String(80), nullable=False)
    collect_method = db.Column(db.String(10), default="MANUAL")  # API / MANUAL
    review_status = db.Column(db.String(10), default="NEW")  # NEW/ANALYZED/APPROVED/REJECTED
    ai_summary = db.Column(db.Text)
    ai_relevance = db.Column(db.String(6))
    ai_domains = db.Column(db.String(200))
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    source = db.relationship("LawSource")
    articles = db.relationship("LawArticle", back_populates="amendment", cascade="all, delete-orphan",
                               order_by="LawArticle.id")
    change_items = db.relationship("LawChangeItem", back_populates="amendment", cascade="all, delete-orphan",
                                   order_by="LawChangeItem.id")
    __table_args__ = (
        CheckConstraint("length(trim(source_url)) > 0", name="ck_amend_source"),
        CheckConstraint(f"stage IN {tuple(LAW_STAGES)}", name="ck_amend_stage"),
    )

    @property
    def is_confirmed(self):
        return self.stage in ("PROMULGATED", "EFFECTIVE")

    @property
    def stage_label(self):
        return LAW_STAGES.get(self.stage, self.stage)

    @property
    def domain_list(self):
        return [d for d in (self.ai_domains or "").split(",") if d]


class LawArticle(TimestampMixin, db.Model):
    __tablename__ = "law_articles"
    id = db.Column(db.Integer, primary_key=True)
    amendment_id = db.Column(db.Integer, db.ForeignKey("law_amendments.id"), nullable=False)
    article_ref = db.Column(db.String(60), nullable=False)
    text_before = db.Column(db.Text, default="")
    text_after = db.Column(db.Text, default="")
    amendment = db.relationship("LawAmendment", back_populates="articles")
    __table_args__ = (UniqueConstraint("amendment_id", "article_ref"),)


class LawChangeItem(TimestampMixin, JsonMixin, db.Model):
    __tablename__ = "law_change_items"
    id = db.Column(db.Integer, primary_key=True)
    amendment_id = db.Column(db.Integer, db.ForeignKey("law_amendments.id"), nullable=False)
    article_id = db.Column(db.Integer, db.ForeignKey("law_articles.id"), nullable=False)
    domain = db.Column(db.String(12), default="PAYROLL")
    target_key = db.Column(db.String(60))
    description = db.Column(db.String(300))
    value_before = db.Column(db.String(40))
    value_after = db.Column(db.String(40))
    unit = db.Column(db.String(20))
    condition_json = db.Column(db.Text)
    effective_on = db.Column(db.String(10))
    relevance = db.Column(db.String(6), default="HIGH")
    needs_expert = db.Column(db.Integer, default=0)
    expert_reason = db.Column(db.String(300))
    confidence = db.Column(db.Float)
    citation_quote = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(10), default="DRAFT")  # DRAFT/CONFIRMED/REJECTED
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_at = db.Column(db.String(19))
    review_comment = db.Column(db.String(500))
    amendment = db.relationship("LawAmendment", back_populates="change_items")
    article = db.relationship("LawArticle")
    approver = db.relationship("User", foreign_keys=[approved_by])
    __table_args__ = (CheckConstraint("length(trim(citation_quote)) > 0", name="ck_item_citation"),)

    @property
    def conditions(self):
        return self._load(self.condition_json)


# ---------------------------------------------------------------- 고객사
SIZE_BANDS = ("5인미만", "5~29인", "30~299인", "300인이상")
WORK_TYPES = ("정규직", "계약직", "단시간", "교대제")


class Client(TimestampMixin, JsonMixin, db.Model):
    __tablename__ = "clients"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(100), nullable=False)
    size_band = db.Column(db.String(10), nullable=False, default="30~299인")
    headcount = db.Column(db.Integer, default=0)
    industry = db.Column(db.String(50))
    work_types = db.Column(db.String(100), default="정규직")
    pay_day = db.Column(db.Integer, default=25)
    pay_period_rule = db.Column(db.String(4), default="당월")  # 당월 / 익월
    erp_product = db.Column(db.String(60))
    erp_version = db.Column(db.String(30))
    notes = db.Column(db.Text)
    version_no = db.Column(db.Integer, default=1, nullable=False)
    is_active = db.Column(db.Integer, default=1)
    assignments = db.relationship("ClientAssignment", back_populates="client", cascade="all, delete-orphan")
    pay_items = db.relationship("PayItem", back_populates="client", cascade="all, delete-orphan",
                                order_by="PayItem.id")
    rules = db.relationship("ClientRule", back_populates="client", cascade="all, delete-orphan",
                            order_by="ClientRule.id")
    erp_settings = db.relationship("ErpSetting", back_populates="client", cascade="all, delete-orphan",
                                   order_by="ErpSetting.setting_key")
    sample_cases = db.relationship("SampleCase", back_populates="client", cascade="all, delete-orphan",
                                   order_by="SampleCase.id")

    @property
    def work_type_list(self):
        return [w for w in (self.work_types or "").split(",") if w]

    def setting(self, key):
        for s in self.erp_settings:
            if s.setting_key == key:
                return s
        return None

    def snapshot(self):
        return {
            "client": {c: getattr(self, c) for c in (
                "code", "name", "size_band", "headcount", "industry", "work_types",
                "pay_day", "pay_period_rule", "erp_product", "erp_version", "notes")},
            "pay_items": [p.to_dict() for p in self.pay_items],
            "rules": [{"rule_type": r.rule_type, "content_text": r.content_text, "params": r.params}
                      for r in self.rules],
            "erp_settings": {s.setting_key: s.setting_value for s in self.erp_settings},
            "sample_cases": [{"label": c.label, "pay": c.pay, "dependents": c.dependents,
                              "headcount_weight": c.headcount_weight} for c in self.sample_cases],
        }


class ClientProfileVersion(db.Model):
    __tablename__ = "client_profile_versions"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    version_no = db.Column(db.Integer, nullable=False)
    snapshot_json = db.Column(db.Text, nullable=False)
    changed_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    change_reason = db.Column(db.String(200))
    created_at = db.Column(db.String(19), default=now)
    user = db.relationship("User")
    __table_args__ = (UniqueConstraint("client_id", "version_no"),)


PAY_CATEGORIES = ("기본급", "수당", "상여", "복리후생")
NONTAX_CODES = {
    "": "과세",
    "meal": "식대",
    "childcare": "출산·보육수당",
    "car": "자가운전보조금",
    "research": "연구보조비",
}


class PayItem(TimestampMixin, db.Model):
    __tablename__ = "pay_items"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    code = db.Column(db.String(20), nullable=False)
    name = db.Column(db.String(50), nullable=False)
    category = db.Column(db.String(10), default="수당")
    amount = db.Column(db.Integer, default=0)  # 기준 월 지급액(원, 대표값)
    amount_rule = db.Column(db.String(200))
    is_taxable = db.Column(db.Integer, default=1)
    nontax_code = db.Column(db.String(20), default="")
    in_ordinary_wage = db.Column(db.Integer, default=1)
    pay_condition = db.Column(db.String(200))  # 예: 재직자 지급, 근무일수 조건
    formula = db.Column(db.String(200))
    client = db.relationship("Client", back_populates="pay_items")

    def to_dict(self):
        return {k: getattr(self, k) for k in (
            "code", "name", "category", "amount", "amount_rule", "is_taxable", "nontax_code",
            "in_ordinary_wage", "pay_condition", "formula")}


RULE_TYPES = {
    "ORDINARY_WAGE": "통상임금 산정",
    "OVERTIME": "연장근로수당",
    "NIGHT": "야간근로수당",
    "HOLIDAY": "휴일근로수당",
    "INSURANCE": "4대보험 적용",
    "LEAVE": "휴가·휴직",
    "ETC": "기타·특이사항",
}


class ClientRule(TimestampMixin, JsonMixin, db.Model):
    __tablename__ = "client_rules"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    rule_type = db.Column(db.String(16), nullable=False)
    content_text = db.Column(db.Text)
    params_json = db.Column(db.Text)
    client = db.relationship("Client", back_populates="rules")

    @property
    def params(self):
        return self._load(self.params_json)

    @property
    def type_label(self):
        return RULE_TYPES.get(self.rule_type, self.rule_type)


class ErpSetting(TimestampMixin, db.Model):
    __tablename__ = "erp_settings"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    setting_key = db.Column(db.String(60), nullable=False)
    setting_value = db.Column(db.String(60), nullable=False)
    erp_native_key = db.Column(db.String(100))
    verified_on = db.Column(db.String(10))
    client = db.relationship("Client", back_populates="erp_settings")
    __table_args__ = (UniqueConstraint("client_id", "setting_key"),)


class SampleCase(TimestampMixin, JsonMixin, db.Model):
    """시뮬레이션용 대표 케이스. 실명·주민번호 등 개인 식별정보 필드를 두지 않는다."""
    __tablename__ = "sample_cases"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    label = db.Column(db.String(60), nullable=False)
    pay_json = db.Column(db.Text, nullable=False)  # {"base":..., "allowances":[...], "monthly_hours":209}
    dependents = db.Column(db.Integer, default=1)  # 본인 포함 공제대상 가족 수
    headcount_weight = db.Column(db.Integer, default=1)
    client = db.relationship("Client", back_populates="sample_cases")

    @property
    def pay(self):
        return self._load(self.pay_json)


class ImportJob(TimestampMixin, JsonMixin, db.Model):
    __tablename__ = "import_jobs"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    kind = db.Column(db.String(6))  # XLSX / PDF
    filename = db.Column(db.String(200))
    masked_text = db.Column(db.Text)
    mask_count = db.Column(db.Integer, default=0)
    draft_json = db.Column(db.Text)
    status = db.Column(db.String(10), default="DRAFT")  # DRAFT / APPLIED / DISCARDED
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    client = db.relationship("Client")

    @property
    def draft(self):
        return self._load(self.draft_json)


# ---------------------------------------------------------------- 영향 분석 · 시뮬레이션 · 조치
VERDICTS = {
    "CHANGE_REQUIRED": "변경 필요",
    "CHANGE_RECOMMENDED": "변경 권고",
    "COMPLIANT": "기존 설정 적합",
    "NOT_APPLICABLE": "적용 대상 아님",
    "NEEDS_EXPERT": "정보 부족·전문가 검토",
}


class ImpactResult(TimestampMixin, JsonMixin, db.Model):
    __tablename__ = "impact_results"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    change_item_id = db.Column(db.Integer, db.ForeignKey("law_change_items.id"), nullable=False)
    profile_version = db.Column(db.Integer, nullable=False)
    verdict = db.Column(db.String(20), nullable=False)
    current_value = db.Column(db.String(60))
    required_value = db.Column(db.String(60))
    recommended_setting = db.Column(db.String(300))
    affected_pay_items = db.Column(db.Text)  # JSON list
    first_pay_month = db.Column(db.String(7))
    first_pay_date = db.Column(db.String(10))
    action_summary = db.Column(db.Text)
    priority = db.Column(db.String(1), default="M")
    match_method = db.Column(db.String(6), default="RULE")
    rationale = db.Column(db.Text)
    citation_ids = db.Column(db.Text, nullable=False)  # JSON list of article ids
    needs_expert = db.Column(db.Integer, default=0)
    is_tentative = db.Column(db.Integer, default=0)  # 미확정 법령 기반
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    client = db.relationship("Client")
    change_item = db.relationship("LawChangeItem")
    __table_args__ = (
        UniqueConstraint("client_id", "change_item_id", "profile_version"),
        CheckConstraint("citation_ids <> '[]' AND length(citation_ids) > 2", name="ck_impact_citation"),
        CheckConstraint(f"verdict IN {tuple(VERDICTS)}", name="ck_impact_verdict"),
    )

    @property
    def verdict_label(self):
        return VERDICTS.get(self.verdict, self.verdict)

    @property
    def affected_list(self):
        return self._load(self.affected_pay_items, [])


class Simulation(TimestampMixin, JsonMixin, db.Model):
    __tablename__ = "simulations"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    change_item_id = db.Column(db.Integer, db.ForeignKey("law_change_items.id"), nullable=False)
    impact_result_id = db.Column(db.Integer, db.ForeignKey("impact_results.id"))
    base_date = db.Column(db.String(10))
    input_json = db.Column(db.Text)
    result_json = db.Column(db.Text)
    total_monthly_delta = db.Column(db.Integer)
    total_annual_delta = db.Column(db.Integer)
    engine_version = db.Column(db.String(10))
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    client = db.relationship("Client")
    change_item = db.relationship("LawChangeItem")

    @property
    def result(self):
        return self._load(self.result_json)


ACTION_STATUSES = {
    "UNREVIEWED": "미검토",
    "IN_REVIEW": "검토 중",
    "CHANGE_REQUESTED": "변경 요청",
    "APPLIED": "적용 완료",
    "VERIFIED": "검수 완료",
}
VERIFY_CHECKLIST = [
    ("erp_applied", "ERP 설정값 반영 확인"),
    ("test_payroll", "테스트 급여 계산 결과 대조"),
    ("client_notified", "고객사 안내 완료"),
]


class ActionItem(TimestampMixin, JsonMixin, db.Model):
    __tablename__ = "action_items"
    id = db.Column(db.Integer, primary_key=True)
    impact_result_id = db.Column(db.Integer, db.ForeignKey("impact_results.id"), nullable=False, unique=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    assignee_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    due_on = db.Column(db.String(10))
    status = db.Column(db.String(18), default="UNREVIEWED", nullable=False)
    checklist_json = db.Column(db.Text)
    completed_at = db.Column(db.String(19))
    impact = db.relationship("ImpactResult")
    client = db.relationship("Client")
    assignee = db.relationship("User")
    logs = db.relationship("ActionLog", back_populates="action", order_by="ActionLog.id",
                           cascade="all, delete-orphan")
    __table_args__ = (CheckConstraint(f"status IN {tuple(ACTION_STATUSES)}", name="ck_action_status"),)

    @property
    def status_label(self):
        return ACTION_STATUSES.get(self.status, self.status)

    @property
    def checklist(self):
        return self._load(self.checklist_json)


class ActionLog(db.Model):
    __tablename__ = "action_logs"
    id = db.Column(db.Integer, primary_key=True)
    action_item_id = db.Column(db.Integer, db.ForeignKey("action_items.id"), nullable=False)
    from_status = db.Column(db.String(18))
    to_status = db.Column(db.String(18))
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    comment = db.Column(db.Text)
    attachment_path = db.Column(db.String(300))
    created_at = db.Column(db.String(19), default=now)
    action = db.relationship("ActionItem", back_populates="logs")
    actor = db.relationship("User")


# ---------------------------------------------------------------- 문서 · 기준표 · AI · 감사
DOC_TYPES = {
    "NOTICE": "고객사 법령 개정 안내문",
    "IMPACT_REPORT": "고객사별 영향 분석 보고서",
    "ERP_REQUEST": "ERP 변경 요청서",
    "RULE_REVIEW": "급여 규정 변경 검토안",
    "CHECKLIST": "Payroll 담당자 업무 체크리스트",
    "COMPARE": "개정 전후 비교표",
}
DOC_STATUSES = {"DRAFT": "초안", "REQUESTED": "검토 요청", "APPROVED": "승인", "SENT": "발송 완료"}


class Document(TimestampMixin, db.Model):
    __tablename__ = "documents"
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id"), nullable=False)
    amendment_id = db.Column(db.Integer, db.ForeignKey("law_amendments.id"), nullable=False)
    doc_type = db.Column(db.String(14), nullable=False)
    title = db.Column(db.String(200))
    version_no = db.Column(db.Integer, default=1)
    content_html = db.Column(db.Text)
    status = db.Column(db.String(10), default="DRAFT")
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    approved_at = db.Column(db.String(19))
    client = db.relationship("Client")
    amendment = db.relationship("LawAmendment")
    creator = db.relationship("User", foreign_keys=[created_by])
    approver = db.relationship("User", foreign_keys=[approved_by])

    @property
    def type_label(self):
        return DOC_TYPES.get(self.doc_type, self.doc_type)

    @property
    def status_label(self):
        return DOC_STATUSES.get(self.status, self.status)


class DocumentVersion(db.Model):
    __tablename__ = "document_versions"
    id = db.Column(db.Integer, primary_key=True)
    document_id = db.Column(db.Integer, db.ForeignKey("documents.id"), nullable=False)
    version_no = db.Column(db.Integer, nullable=False)
    content_html = db.Column(db.Text)
    edited_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.String(19), default=now)


class RateTable(TimestampMixin, db.Model):
    """계산 엔진의 단일 기준표. key별 유효기간을 가진다."""
    __tablename__ = "rate_tables"
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(60), nullable=False)
    value = db.Column(db.String(40), nullable=False)
    valid_from = db.Column(db.String(10), nullable=False)
    valid_to = db.Column(db.String(10))
    source_url = db.Column(db.String(500))
    note = db.Column(db.String(200))
    change_item_id = db.Column(db.Integer, db.ForeignKey("law_change_items.id"))
    __table_args__ = (UniqueConstraint("key", "valid_from"),)


class AiAnalysis(db.Model):
    __tablename__ = "ai_analyses"
    id = db.Column(db.Integer, primary_key=True)
    target_type = db.Column(db.String(20))
    target_id = db.Column(db.Integer)
    provider = db.Column(db.String(20))
    model = db.Column(db.String(40))
    prompt_version = db.Column(db.String(20))
    input_hash = db.Column(db.String(64))
    output_json = db.Column(db.Text)
    tokens_in = db.Column(db.Integer)
    tokens_out = db.Column(db.Integer)
    latency_ms = db.Column(db.Integer)
    masked = db.Column(db.Integer, default=1)
    error = db.Column(db.Text)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.String(19), default=now)


class AuditLog(db.Model):
    """INSERT ONLY. UPDATE/DELETE 는 SQLite 트리거로 차단한다."""
    __tablename__ = "audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    action = db.Column(db.String(20), nullable=False)
    entity = db.Column(db.String(40))
    entity_id = db.Column(db.Integer)
    before_json = db.Column(db.Text)
    after_json = db.Column(db.Text)
    ip = db.Column(db.String(45))
    created_at = db.Column(db.String(19), default=now)
    actor = db.relationship("User")


class Notification(db.Model):
    __tablename__ = "notifications"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    type = db.Column(db.String(20))
    message = db.Column(db.String(300))
    link = db.Column(db.String(200))
    dedup_key = db.Column(db.String(120))
    is_read = db.Column(db.Integer, default=0)
    created_at = db.Column(db.String(19), default=now)
    __table_args__ = (UniqueConstraint("user_id", "dedup_key"),)


class AppMeta(db.Model):
    __tablename__ = "app_meta"
    key = db.Column(db.String(40), primary_key=True)
    value = db.Column(db.String(200))


# ---------------------------------------------------------------- SQLite 전용 DDL
SQLITE_DDL = [
    # 감사 로그 변경·삭제 금지
    """CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_logs
       BEGIN SELECT RAISE(ABORT, 'audit_logs is insert-only'); END;""",
    """CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_logs
       BEGIN SELECT RAISE(ABORT, 'audit_logs is insert-only'); END;""",
    # RAG 키워드 색인 (FTS5)
    """CREATE VIRTUAL TABLE IF NOT EXISTS rag_fts USING fts5(
         text, article_ref UNINDEXED, source_type UNINDEXED, source_id UNINDEXED,
         tokenize='unicode61')""",
]


def install_sqlite_extras():
    for ddl in SQLITE_DDL:
        db.session.execute(text(ddl))
    db.session.commit()
