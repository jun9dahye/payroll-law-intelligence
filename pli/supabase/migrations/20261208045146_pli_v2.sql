-- PLI v2 델타 마이그레이션 (scripts/make_supabase_delta.py 로 생성)
-- 기존 테이블·데이터는 삭제하지 않는다. 새 테이블/컬럼 추가와 제약 확장만 수행.

ALTER TABLE pli.clients ADD COLUMN IF NOT EXISTS profile_json TEXT;
ALTER TABLE pli.clients ADD COLUMN IF NOT EXISTS close_day INTEGER;
CREATE TABLE IF NOT EXISTS pli.collect_sources (
	id SERIAL NOT NULL, 
	code VARCHAR(30) NOT NULL, 
	name VARCHAR(80) NOT NULL, 
	org VARCHAR(60) NOT NULL, 
	method VARCHAR(8) NOT NULL, 
	url VARCHAR(500), 
	target VARCHAR(20), 
	query VARCHAR(200), 
	needs_key VARCHAR(30), 
	is_enabled INTEGER, 
	note VARCHAR(300), 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (code)
);

CREATE TABLE IF NOT EXISTS pli.wht_table_rows (
	id SERIAL NOT NULL, 
	valid_from VARCHAR(10) NOT NULL, 
	pay_from INTEGER NOT NULL, 
	pay_to INTEGER NOT NULL, 
	dependents INTEGER NOT NULL, 
	tax INTEGER NOT NULL, 
	source_url VARCHAR(500), 
	PRIMARY KEY (id), 
	UNIQUE (valid_from, pay_from, dependents)
);

CREATE TABLE IF NOT EXISTS pli.chat_sessions (
	id SERIAL NOT NULL, 
	user_id INTEGER NOT NULL, 
	title VARCHAR(200), 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES pli.users (id)
);

CREATE TABLE IF NOT EXISTS pli.client_employees (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	emp_code VARCHAR(30) NOT NULL, 
	grade VARCHAR(30), 
	employment_type VARCHAR(10), 
	pay_type VARCHAR(10), 
	site VARCHAR(60), 
	base INTEGER, 
	allowances_json TEXT, 
	monthly_hours INTEGER, 
	dependents INTEGER, 
	overtime_hours FLOAT, 
	night_hours FLOAT, 
	holiday_hours FLOAT, 
	is_demo INTEGER, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (client_id, emp_code), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id)
);

CREATE TABLE IF NOT EXISTS pli.collection_runs (
	id SERIAL NOT NULL, 
	source_code VARCHAR(30) NOT NULL, 
	status VARCHAR(10) NOT NULL, 
	new_count INTEGER, 
	updated_count INTEGER, 
	dup_count INTEGER, 
	error TEXT, 
	attempt INTEGER, 
	retry_of INTEGER, 
	trigger VARCHAR(10), 
	triggered_by INTEGER, 
	started_at VARCHAR(19), 
	finished_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(triggered_by) REFERENCES pli.users (id), 
	FOREIGN KEY(retry_of) REFERENCES pli.collection_runs (id)
);

CREATE TABLE IF NOT EXISTS pli.erp_verifications (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	kind VARCHAR(10) NOT NULL, 
	reference_date VARCHAR(10) NOT NULL, 
	filename VARCHAR(200), 
	tolerance INTEGER, 
	summary_json TEXT, 
	status VARCHAR(10), 
	created_by INTEGER, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id)
);

CREATE TABLE IF NOT EXISTS pli.jobs (
	id SERIAL NOT NULL, 
	kind VARCHAR(30) NOT NULL, 
	dedup_key VARCHAR(120) NOT NULL, 
	params_json TEXT, 
	status VARCHAR(10), 
	progress INTEGER, 
	message VARCHAR(300), 
	result_json TEXT, 
	attempts INTEGER, 
	max_attempts INTEGER, 
	created_by INTEGER, 
	created_at VARCHAR(19), 
	started_at VARCHAR(19), 
	finished_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id)
);

CREATE TABLE IF NOT EXISTS pli.kpi_measurements (
	id SERIAL NOT NULL, 
	kpi_key VARCHAR(40) NOT NULL, 
	kind VARCHAR(10) NOT NULL, 
	period VARCHAR(10), 
	value FLOAT NOT NULL, 
	note VARCHAR(200), 
	created_by INTEGER, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id)
);

ALTER TABLE pli.law_amendments ADD COLUMN IF NOT EXISTS law_key VARCHAR(160);
ALTER TABLE pli.law_amendments ADD COLUMN IF NOT EXISTS stage_changed_at VARCHAR(19);
ALTER TABLE pli.law_amendments DROP CONSTRAINT IF EXISTS ck_amend_stage;
ALTER TABLE pli.law_amendments ADD CONSTRAINT ck_amend_stage CHECK (stage IN ('PREANNOUNCE', 'DELIBERATION', 'PASSED', 'PROMULGATED', 'EFFECTIVE', 'REPEALED'));
CREATE TABLE IF NOT EXISTS pli.notification_prefs (
	user_id INTEGER NOT NULL, 
	type VARCHAR(20) NOT NULL, 
	enabled INTEGER NOT NULL, 
	PRIMARY KEY (user_id, type), 
	FOREIGN KEY(user_id) REFERENCES pli.users (id)
);

ALTER TABLE pli.pay_items ADD COLUMN IF NOT EXISTS in_min_wage INTEGER DEFAULT 1;
CREATE TABLE IF NOT EXISTS pli.sim_scenarios (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	year INTEGER NOT NULL, 
	item_ids_json TEXT NOT NULL, 
	basis VARCHAR(10), 
	result_json TEXT, 
	annual_delta INTEGER, 
	engine_version VARCHAR(10), 
	created_by INTEGER, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id)
);

CREATE TABLE IF NOT EXISTS pli.user_favorites (
	id SERIAL NOT NULL, 
	user_id INTEGER NOT NULL, 
	kind VARCHAR(10) NOT NULL, 
	ref_id INTEGER NOT NULL, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES pli.users (id), 
	UNIQUE (user_id, kind, ref_id)
);

CREATE TABLE IF NOT EXISTS pli.chat_messages (
	id SERIAL NOT NULL, 
	session_id INTEGER NOT NULL, 
	role VARCHAR(10) NOT NULL, 
	content TEXT NOT NULL, 
	meta_json TEXT, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(session_id) REFERENCES pli.chat_sessions (id)
);

CREATE TABLE IF NOT EXISTS pli.collected_notices (
	id SERIAL NOT NULL, 
	source_code VARCHAR(30) NOT NULL, 
	title VARCHAR(300) NOT NULL, 
	url VARCHAR(500), 
	published_on VARCHAR(10), 
	summary TEXT, 
	ext_id VARCHAR(80), 
	status VARCHAR(10), 
	amendment_id INTEGER, 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(amendment_id) REFERENCES pli.law_amendments (id), 
	UNIQUE (source_code, ext_id)
);

CREATE TABLE IF NOT EXISTS pli.communications (
	id SERIAL NOT NULL, 
	client_id INTEGER NOT NULL, 
	amendment_id INTEGER, 
	channel VARCHAR(10), 
	subject VARCHAR(200) NOT NULL, 
	body TEXT NOT NULL, 
	recipient VARCHAR(200), 
	attachments_json TEXT, 
	status VARCHAR(12), 
	planned_on VARCHAR(10), 
	sent_on VARCHAR(10), 
	reply_status VARCHAR(10), 
	reply_note TEXT, 
	followup TEXT, 
	created_by INTEGER, 
	approved_by INTEGER, 
	approved_at VARCHAR(19), 
	created_at VARCHAR(19) NOT NULL, 
	updated_at VARCHAR(19) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(approved_by) REFERENCES pli.users (id), 
	FOREIGN KEY(amendment_id) REFERENCES pli.law_amendments (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id), 
	FOREIGN KEY(client_id) REFERENCES pli.clients (id)
);

CREATE TABLE IF NOT EXISTS pli.law_analysis_reports (
	id SERIAL NOT NULL, 
	amendment_id INTEGER NOT NULL, 
	version_no INTEGER NOT NULL, 
	provider VARCHAR(10) NOT NULL, 
	model VARCHAR(40), 
	law_version_hash VARCHAR(64) NOT NULL, 
	law_snapshot_json TEXT, 
	content_json TEXT NOT NULL, 
	edited_json TEXT, 
	status VARCHAR(10), 
	error TEXT, 
	created_by INTEGER, 
	created_at VARCHAR(19), 
	edited_by INTEGER, 
	edited_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(amendment_id) REFERENCES pli.law_amendments (id), 
	UNIQUE (amendment_id, version_no), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id), 
	FOREIGN KEY(edited_by) REFERENCES pli.users (id)
);

CREATE TABLE IF NOT EXISTS pli.law_stage_history (
	id SERIAL NOT NULL, 
	amendment_id INTEGER NOT NULL, 
	from_stage VARCHAR(12), 
	to_stage VARCHAR(12) NOT NULL, 
	effective_before VARCHAR(10), 
	effective_after VARCHAR(10), 
	note VARCHAR(300), 
	source VARCHAR(20), 
	actor_id INTEGER, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(amendment_id) REFERENCES pli.law_amendments (id), 
	FOREIGN KEY(actor_id) REFERENCES pli.users (id)
);

CREATE TABLE IF NOT EXISTS pli.communication_logs (
	id SERIAL NOT NULL, 
	communication_id INTEGER NOT NULL, 
	kind VARCHAR(12), 
	content TEXT, 
	actor_id INTEGER, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(actor_id) REFERENCES pli.users (id), 
	FOREIGN KEY(communication_id) REFERENCES pli.communications (id)
);

ALTER TABLE pli.impact_results ADD COLUMN IF NOT EXISTS stale INTEGER DEFAULT 0;
ALTER TABLE pli.impact_results ADD COLUMN IF NOT EXISTS stale_reason VARCHAR(300);
ALTER TABLE pli.impact_results ADD COLUMN IF NOT EXISTS affected_headcount INTEGER;
ALTER TABLE pli.impact_results ADD COLUMN IF NOT EXISTS headcount_basis VARCHAR(10);
ALTER TABLE pli.impact_results ADD COLUMN IF NOT EXISTS cost_delta_monthly INTEGER;
ALTER TABLE pli.impact_results DROP CONSTRAINT IF EXISTS ck_impact_verdict;
ALTER TABLE pli.impact_results ADD CONSTRAINT ck_impact_verdict CHECK (verdict IN ('CHANGE_REQUIRED', 'CHANGE_RECOMMENDED', 'COMPLIANT', 'NOT_APPLICABLE', 'NEEDS_EXPERT', 'INSUFFICIENT_INFO'));
ALTER TABLE pli.action_items DROP CONSTRAINT IF EXISTS ck_action_status;
ALTER TABLE pli.action_items ADD CONSTRAINT ck_action_status CHECK (status IN ('UNREVIEWED', 'ANALYZING', 'REVIEW_REQUESTED', 'IN_REVIEW', 'REVISION_REQUESTED', 'APPROVED', 'CLIENT_NOTIFIED', 'CHANGE_REQUESTED', 'APPLIED', 'VERIFIED'));
CREATE TABLE IF NOT EXISTS pli.impact_history (
	id SERIAL NOT NULL, 
	impact_result_id INTEGER NOT NULL, 
	snapshot_json TEXT NOT NULL, 
	reason VARCHAR(300), 
	created_by INTEGER, 
	created_at VARCHAR(19), 
	PRIMARY KEY (id), 
	FOREIGN KEY(created_by) REFERENCES pli.users (id), 
	FOREIGN KEY(impact_result_id) REFERENCES pli.impact_results (id)
);

CREATE TABLE IF NOT EXISTS pli.erp_verification_items (
	id SERIAL NOT NULL, 
	verification_id INTEGER NOT NULL, 
	item_key VARCHAR(80) NOT NULL, 
	label VARCHAR(120), 
	expected_value VARCHAR(60), 
	actual_value VARCHAR(60), 
	expected_from VARCHAR(10), 
	actual_from VARCHAR(10), 
	diff FLOAT, 
	result VARCHAR(14) NOT NULL, 
	note VARCHAR(300), 
	source_url VARCHAR(500), 
	action_item_id INTEGER, 
	PRIMARY KEY (id), 
	FOREIGN KEY(action_item_id) REFERENCES pli.action_items (id), 
	FOREIGN KEY(verification_id) REFERENCES pli.erp_verifications (id)
);


-- RLS: 새 테이블도 정책 없음 = anon/authenticated 접근 불가
alter table pli.collect_sources enable row level security;
alter table pli.wht_table_rows enable row level security;
alter table pli.chat_sessions enable row level security;
alter table pli.client_employees enable row level security;
alter table pli.collection_runs enable row level security;
alter table pli.erp_verifications enable row level security;
alter table pli.jobs enable row level security;
alter table pli.kpi_measurements enable row level security;
alter table pli.notification_prefs enable row level security;
alter table pli.sim_scenarios enable row level security;
alter table pli.user_favorites enable row level security;
alter table pli.chat_messages enable row level security;
alter table pli.collected_notices enable row level security;
alter table pli.communications enable row level security;
alter table pli.law_analysis_reports enable row level security;
alter table pli.law_stage_history enable row level security;
alter table pli.communication_logs enable row level security;
alter table pli.impact_history enable row level security;
alter table pli.erp_verification_items enable row level security;
revoke all on all tables in schema pli from anon, authenticated;
revoke all on all sequences in schema pli from anon, authenticated;
