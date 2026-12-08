-- Payroll Law Intelligence (PLI) 스키마
-- scripts/make_supabase_migration.py 로 생성. 모델을 바꾸면 새 마이그레이션을 만들 것.
create schema if not exists pli;
revoke all on schema pli from public, anon, authenticated;

CREATE TABLE pli.app_meta (
	key VARCHAR(40) NOT NULL, 
	value VARCHAR(200), 
	PRIMARY KEY (key)
);

CREATE TABLE pli.clients (
	id SERIAL NOT NULL, 
	code VARCHAR(20) NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	size_band VARCHAR(10) NOT NULL, 
	headcount INTEGER, 
	industry VARCHAR(50), 
	work_types VARCHAR(100), 
	pay_day INTEGER, 
	pay_period_rule VARCHAR(4), 
	erp_product VARCHAR(60), 
	erp_version VARCHAR(30), 
	notes TEXT, 
	version_no INTEGER NOT NULL, 
	is_active INTEGER, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (code)
);

CREATE TABLE pli.law_sources (
	id SERIAL NOT NULL, 
	law_name VARCHAR(120) NOT NULL, 
	law_type VARCHAR(20), 
	api_law_id VARCHAR(30), 
	ministry VARCHAR(50), 
	domain_tags VARCHAR(120), 
	is_active INTEGER, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (law_name)
);

CREATE TABLE pli.users (
	id SERIAL NOT NULL, 
	employee_no VARCHAR(20) NOT NULL, 
	name VARCHAR(50) NOT NULL, 
	email VARCHAR(120), 
	password_hash VARCHAR(255) NOT NULL, 
	role VARCHAR(12) NOT NULL, 
	is_active_flag INTEGER NOT NULL, 
	failed_login INTEGER NOT NULL, 
	locked_until VARCHAR(19), 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (employee_no), 
	CONSTRAINT ck_user_role CHECK (role IN ('ADMIN', 'CONSULTANT', 'REVIEWER', 'VIEWER'))
);

CREATE TABLE pli.ai_analyses (
	id SERIAL NOT NULL, 
	target_type VARCHAR(20), 
	target_id INTEGER, 
	provider VARCHAR(20), 
	model VARCHAR(40), 
	prompt_version VARCHAR(20), 
	input_hash VARCHAR(64), 
	output_json TEXT, 
	tokens_in INTEGER, 
	tokens_out INTEGER, 
	latency_ms INTEGER, 
	masked INTEGER, 
	error TEXT, 
	created_by INTEGER, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id)
);

CREATE TABLE pli.audit_logs (
	id SERIAL NOT NULL, 
	actor_id INTEGER, 
	action VARCHAR(20) NOT NULL, 
	entity VARCHAR(40), 
	entity_id INTEGER, 
	before_json TEXT, 
	after_json TEXT, 
	ip VARCHAR(45), 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(actor_id) REFERENCES pli.users (id)
);

CREATE TABLE pli.client_assignments (
	user_id INTEGER NOT NULL, 
	client_id INTEGER NOT NULL, 
	role_in_client VARCHAR(20), 
	PRIMARY KEY (user_id, client_id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id), 
	FOREIGN KEY(user_id) REFERENCES pli.users (id)
);

CREATE TABLE pli.client_profile_versions (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	version_no INTEGER NOT NULL, 
	snapshot_json TEXT NOT NULL, 
	changed_by INTEGER, 
	change_reason VARCHAR(200), 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id), 
	FOREIGN KEY(changed_by) REFERENCES pli.users (id), 
	UNIQUE (client_id, version_no)
);

CREATE TABLE pli.client_rules (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	rule_type VARCHAR(16) NOT NULL, 
	content_text TEXT, 
	params_json TEXT, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id)
);

CREATE TABLE pli.erp_settings (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	setting_key VARCHAR(60) NOT NULL, 
	setting_value VARCHAR(60) NOT NULL, 
	erp_native_key VARCHAR(100), 
	verified_on VARCHAR(10), 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id), 
	UNIQUE (client_id, setting_key)
);

CREATE TABLE pli.import_jobs (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	kind VARCHAR(6), 
	filename VARCHAR(200), 
	masked_text TEXT, 
	mask_count INTEGER, 
	draft_json TEXT, 
	status VARCHAR(10), 
	created_by INTEGER, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id)
);

CREATE TABLE pli.law_amendments (
	id SERIAL NOT NULL, 
	source_id INTEGER, 
	title VARCHAR(200) NOT NULL, 
	promulgation_no VARCHAR(40), 
	stage VARCHAR(12) NOT NULL, 
	promulgated_on VARCHAR(10), 
	effective_on VARCHAR(10), 
	reason TEXT, 
	target_scope TEXT, 
	exceptions TEXT, 
	transitional TEXT, 
	source_url VARCHAR(500) NOT NULL, 
	source_org VARCHAR(80) NOT NULL, 
	collect_method VARCHAR(10), 
	review_status VARCHAR(10), 
	ai_summary TEXT, 
	ai_relevance VARCHAR(6), 
	ai_domains VARCHAR(200), 
	created_by INTEGER, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id), 
	CONSTRAINT ck_amend_source CHECK (length(trim(source_url)) > 0), 
	FOREIGN KEY(source_id) REFERENCES pli.law_sources (id), 
	CONSTRAINT ck_amend_stage CHECK (stage IN ('PREANNOUNCE', 'PASSED', 'PROMULGATED', 'EFFECTIVE'))
);

CREATE TABLE pli.notifications (
	id SERIAL NOT NULL, 
	user_id INTEGER NOT NULL, 
	type VARCHAR(20), 
	message VARCHAR(300), 
	link VARCHAR(200), 
	dedup_key VARCHAR(120), 
	is_read INTEGER, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	UNIQUE (user_id, dedup_key), 
	FOREIGN KEY(user_id) REFERENCES pli.users (id)
);

CREATE TABLE pli.pay_items (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	code VARCHAR(20) NOT NULL, 
	name VARCHAR(50) NOT NULL, 
	category VARCHAR(10), 
	amount INTEGER, 
	amount_rule VARCHAR(200), 
	is_taxable INTEGER, 
	nontax_code VARCHAR(20), 
	in_ordinary_wage INTEGER, 
	pay_condition VARCHAR(200), 
	formula VARCHAR(200), 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id)
);

CREATE TABLE pli.sample_cases (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	label VARCHAR(60) NOT NULL, 
	pay_json TEXT NOT NULL, 
	dependents INTEGER, 
	headcount_weight INTEGER, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id)
);

CREATE TABLE pli.documents (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	amendment_id INTEGER NOT NULL, 
	doc_type VARCHAR(14) NOT NULL, 
	title VARCHAR(200), 
	version_no INTEGER, 
	content_html TEXT, 
	status VARCHAR(10), 
	created_by INTEGER, 
	approved_by INTEGER, 
	approved_at VARCHAR(19), 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(amendment_id) REFERENCES pli.law_amendments (id), 
	FOREIGN KEY(approved_by) REFERENCES pli.users (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id)
);

CREATE TABLE pli.law_articles (
	id SERIAL NOT NULL, 
	amendment_id INTEGER NOT NULL, 
	article_ref VARCHAR(60) NOT NULL, 
	text_before TEXT, 
	text_after TEXT, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(amendment_id) REFERENCES pli.law_amendments (id), 
	UNIQUE (amendment_id, article_ref)
);

CREATE TABLE pli.document_versions (
	id SERIAL NOT NULL, 
	document_id INTEGER NOT NULL, 
	version_no INTEGER NOT NULL, 
	content_html TEXT, 
	edited_by INTEGER, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(document_id) REFERENCES pli.documents (id), 
	FOREIGN KEY(edited_by) REFERENCES pli.users (id)
);

CREATE TABLE pli.law_change_items (
	id SERIAL NOT NULL, 
	amendment_id INTEGER NOT NULL, 
	article_id INTEGER NOT NULL, 
	domain VARCHAR(12), 
	target_key VARCHAR(60), 
	description VARCHAR(300), 
	value_before VARCHAR(40), 
	value_after VARCHAR(40), 
	unit VARCHAR(20), 
	condition_json TEXT, 
	effective_on VARCHAR(10), 
	relevance VARCHAR(6), 
	needs_expert INTEGER, 
	expert_reason VARCHAR(300), 
	confidence FLOAT, 
	citation_quote TEXT NOT NULL, 
	status VARCHAR(10), 
	created_by INTEGER, 
	approved_by INTEGER, 
	approved_at VARCHAR(19), 
	review_comment VARCHAR(500), 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_item_citation CHECK (length(trim(citation_quote)) > 0), 
	FOREIGN KEY(amendment_id) REFERENCES pli.law_amendments (id), 
	FOREIGN KEY(approved_by) REFERENCES pli.users (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id), 
	FOREIGN KEY(article_id) REFERENCES pli.law_articles (id)
);

CREATE TABLE pli.impact_results (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	change_item_id INTEGER NOT NULL, 
	profile_version INTEGER NOT NULL, 
	verdict VARCHAR(20) NOT NULL, 
	current_value VARCHAR(60), 
	required_value VARCHAR(60), 
	recommended_setting VARCHAR(300), 
	affected_pay_items TEXT, 
	first_pay_month VARCHAR(7), 
	first_pay_date VARCHAR(10), 
	action_summary TEXT, 
	priority VARCHAR(1), 
	match_method VARCHAR(6), 
	rationale TEXT, 
	citation_ids TEXT NOT NULL, 
	needs_expert INTEGER, 
	is_tentative INTEGER, 
	created_by INTEGER, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id), 
	CONSTRAINT ck_impact_verdict CHECK (verdict IN ('CHANGE_REQUIRED', 'CHANGE_RECOMMENDED', 'COMPLIANT', 'NOT_APPLICABLE', 'NEEDS_EXPERT')), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id), 
	UNIQUE (client_id, change_item_id, profile_version), 
	FOREIGN KEY(change_item_id) REFERENCES pli.law_change_items (id), 
	CONSTRAINT ck_impact_citation CHECK (citation_ids <> '[]' AND length(citation_ids) > 2)
);

CREATE TABLE pli.rate_tables (
	id SERIAL NOT NULL, 
	key VARCHAR(60) NOT NULL, 
	value VARCHAR(40) NOT NULL, 
	valid_from VARCHAR(10) NOT NULL, 
	valid_to VARCHAR(10), 
	source_url VARCHAR(500), 
	note VARCHAR(200), 
	change_item_id INTEGER, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(change_item_id) REFERENCES pli.law_change_items (id), 
	UNIQUE (key, valid_from)
);

CREATE TABLE pli.action_items (
	id SERIAL NOT NULL, 
	impact_result_id INTEGER NOT NULL, 
	client_id INTEGER NOT NULL, 
	assignee_id INTEGER, 
	due_on VARCHAR(10), 
	status VARCHAR(18) NOT NULL, 
	checklist_json TEXT, 
	completed_at VARCHAR(19), 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (impact_result_id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id), 
	FOREIGN KEY(assignee_id) REFERENCES pli.users (id), 
	CONSTRAINT ck_action_status CHECK (status IN ('UNREVIEWED', 'IN_REVIEW', 'CHANGE_REQUESTED', 'APPLIED', 'VERIFIED')), 
	FOREIGN KEY(impact_result_id) REFERENCES pli.impact_results (id)
);

CREATE TABLE pli.simulations (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	change_item_id INTEGER NOT NULL, 
	impact_result_id INTEGER, 
	base_date VARCHAR(10), 
	input_json TEXT, 
	result_json TEXT, 
	total_monthly_delta INTEGER, 
	total_annual_delta INTEGER, 
	engine_version VARCHAR(10), 
	created_by INTEGER, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(impact_result_id) REFERENCES pli.impact_results (id), 
	FOREIGN KEY(change_item_id) REFERENCES pli.law_change_items (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id)
);

CREATE TABLE pli.action_logs (
	id SERIAL NOT NULL, 
	action_item_id INTEGER NOT NULL, 
	from_status VARCHAR(18), 
	to_status VARCHAR(18), 
	actor_id INTEGER, 
	comment TEXT, 
	attachment_path VARCHAR(300), 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(actor_id) REFERENCES pli.users (id), 
	FOREIGN KEY(action_item_id) REFERENCES pli.action_items (id)
);

set search_path to pli;
CREATE OR REPLACE FUNCTION audit_logs_insert_only() RETURNS trigger
       LANGUAGE plpgsql SET search_path = '' AS $$
       BEGIN RAISE EXCEPTION 'audit_logs is insert-only'; END; $$;
CREATE TRIGGER audit_no_update_delete BEFORE UPDATE OR DELETE ON audit_logs
       FOR EACH ROW EXECUTE FUNCTION audit_logs_insert_only();
CREATE TRIGGER audit_no_truncate BEFORE TRUNCATE ON audit_logs
       FOR EACH STATEMENT EXECUTE FUNCTION audit_logs_insert_only();
CREATE TABLE IF NOT EXISTS rag_fts (
         id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
         text text NOT NULL, article_ref varchar(80), source_type varchar(20) NOT NULL, source_id varchar(40) NOT NULL,
         tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED);
CREATE INDEX IF NOT EXISTS rag_fts_tsv_idx ON rag_fts USING gin (tsv);
CREATE INDEX IF NOT EXISTS rag_fts_source_idx ON rag_fts (source_type, source_id);

-- RLS: 정책 없음 = anon/authenticated 접근 불가 (pli 스키마는 Data API 에도 노출하지 않음)
alter table pli.app_meta enable row level security;
alter table pli.clients enable row level security;
alter table pli.law_sources enable row level security;
alter table pli.users enable row level security;
alter table pli.ai_analyses enable row level security;
alter table pli.audit_logs enable row level security;
alter table pli.client_assignments enable row level security;
alter table pli.client_profile_versions enable row level security;
alter table pli.client_rules enable row level security;
alter table pli.erp_settings enable row level security;
alter table pli.import_jobs enable row level security;
alter table pli.law_amendments enable row level security;
alter table pli.notifications enable row level security;
alter table pli.pay_items enable row level security;
alter table pli.sample_cases enable row level security;
alter table pli.documents enable row level security;
alter table pli.law_articles enable row level security;
alter table pli.document_versions enable row level security;
alter table pli.law_change_items enable row level security;
alter table pli.impact_results enable row level security;
alter table pli.rate_tables enable row level security;
alter table pli.action_items enable row level security;
alter table pli.simulations enable row level security;
alter table pli.action_logs enable row level security;
alter table pli.rag_fts enable row level security;
revoke all on all tables in schema pli from anon, authenticated;
revoke all on all sequences in schema pli from anon, authenticated;
reset search_path;
