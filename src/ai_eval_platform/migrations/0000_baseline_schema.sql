-- Baseline schema: the base tables every later migration patches.
--
-- 0001-0007 are patches: they ALTER these tables, but no migration in this
-- repository created them, so a fresh install could not bootstrap from
-- migrations alone. This file closes that gap.
--
-- Shape: ORM metadata *minus* everything added by 0001-0007, so the patches
-- still apply. Generated from the ORM rather than handwritten to keep column
-- types, nullability, defaults, foreign keys, unique and CHECK constraints
-- identical to `Base.metadata.create_all()`.
--
-- Repeatable: every statement is CREATE TABLE/INDEX IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS agents (
	agent_id VARCHAR(64) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	description TEXT, 
	status VARCHAR(32) NOT NULL, 
	metadata JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (agent_id)
);
CREATE INDEX IF NOT EXISTS ix_agents_name ON agents (name);

CREATE TABLE IF NOT EXISTS datasets (
	dataset_id VARCHAR(64) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	description TEXT, 
	source VARCHAR(512), 
	metadata JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (dataset_id), 
	UNIQUE (name)
);

CREATE TABLE IF NOT EXISTS experiments (
	experiment_id VARCHAR(64) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	hypothesis TEXT, 
	description TEXT, 
	parameters JSON NOT NULL, 
	tags JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (experiment_id)
);
CREATE INDEX IF NOT EXISTS ix_experiments_name ON experiments (name);

CREATE TABLE IF NOT EXISTS ml_models (
	ml_model_id VARCHAR(64) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	model_type VARCHAR(100) NOT NULL, 
	task VARCHAR(255), 
	description TEXT, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (ml_model_id), 
	UNIQUE (name)
);
CREATE INDEX IF NOT EXISTS ix_ml_models_model_type ON ml_models (model_type);

CREATE TABLE IF NOT EXISTS pipeline_versions (
	pipeline_version_id VARCHAR(64) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	version VARCHAR(100) NOT NULL, 
	definition JSON NOT NULL, 
	code_hash VARCHAR(128), 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (pipeline_version_id), 
	CONSTRAINT uq_pipeline_version UNIQUE (name, version)
);

CREATE TABLE IF NOT EXISTS policies (
	policy_id VARCHAR(64) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	description TEXT, 
	policy_type VARCHAR(100) NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	owner VARCHAR(255), 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (policy_id), 
	UNIQUE (name)
);
CREATE INDEX IF NOT EXISTS ix_policies_policy_type ON policies (policy_type);

CREATE TABLE IF NOT EXISTS agent_versions (
	agent_version_id VARCHAR(64) NOT NULL, 
	agent_id VARCHAR(64) NOT NULL, 
	version VARCHAR(100) NOT NULL, 
	code_hash VARCHAR(128), 
	config JSON NOT NULL, 
	prompt_version VARCHAR(100), 
	model_provider VARCHAR(100), 
	model_name VARCHAR(255), 
	status VARCHAR(32) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (agent_version_id), 
	CONSTRAINT uq_agent_version UNIQUE (agent_id, version), 
	FOREIGN KEY(agent_id) REFERENCES agents (agent_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_agent_versions_agent_id ON agent_versions (agent_id);

CREATE TABLE IF NOT EXISTS dataset_versions (
	dataset_version_id VARCHAR(64) NOT NULL, 
	dataset_id VARCHAR(64) NOT NULL, 
	version VARCHAR(100) NOT NULL, 
	content_hash VARCHAR(128), 
	case_count INTEGER NOT NULL, 
	storage_uri VARCHAR(1024), 
	metadata JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (dataset_version_id), 
	CONSTRAINT uq_dataset_version UNIQUE (dataset_id, version), 
	FOREIGN KEY(dataset_id) REFERENCES datasets (dataset_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_dataset_versions_dataset_id ON dataset_versions (dataset_id);

CREATE TABLE IF NOT EXISTS model_versions (
	model_version_id VARCHAR(64) NOT NULL, 
	ml_model_id VARCHAR(64) NOT NULL, 
	version VARCHAR(100) NOT NULL, 
	artifact_uri VARCHAR(1024), 
	artifact_hash VARCHAR(128), 
	framework VARCHAR(100), 
	parameters JSON NOT NULL, 
	metrics JSON NOT NULL, 
	stage VARCHAR(50) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (model_version_id), 
	CONSTRAINT uq_ml_model_version UNIQUE (ml_model_id, version), 
	FOREIGN KEY(ml_model_id) REFERENCES ml_models (ml_model_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_model_versions_ml_model_id ON model_versions (ml_model_id);
CREATE INDEX IF NOT EXISTS ix_model_versions_stage ON model_versions (stage);

CREATE TABLE IF NOT EXISTS pipeline_components (
	pipeline_component_id VARCHAR(64) NOT NULL, 
	pipeline_version_id VARCHAR(64) NOT NULL, 
	component_key VARCHAR(255) NOT NULL, 
	component_type VARCHAR(100) NOT NULL, 
	component_version VARCHAR(100), 
	configuration JSON NOT NULL, 
	input_keys JSON NOT NULL, 
	output_keys JSON NOT NULL, 
	PRIMARY KEY (pipeline_component_id), 
	CONSTRAINT uq_pipeline_component_key UNIQUE (pipeline_version_id, component_key), 
	FOREIGN KEY(pipeline_version_id) REFERENCES pipeline_versions (pipeline_version_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_pipeline_components_pipeline_version_id ON pipeline_components (pipeline_version_id);

CREATE TABLE IF NOT EXISTS policy_versions (
	policy_version_id VARCHAR(64) NOT NULL, 
	policy_id VARCHAR(64) NOT NULL, 
	version VARCHAR(100) NOT NULL, 
	rules JSON NOT NULL, 
	content_hash VARCHAR(128), 
	change_summary TEXT, 
	created_by VARCHAR(255), 
	is_active BOOLEAN NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (policy_version_id), 
	CONSTRAINT uq_policy_version UNIQUE (policy_id, version), 
	FOREIGN KEY(policy_id) REFERENCES policies (policy_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_policy_versions_is_active ON policy_versions (is_active);
CREATE INDEX IF NOT EXISTS ix_policy_versions_policy_id ON policy_versions (policy_id);

CREATE TABLE IF NOT EXISTS agent_policies (
	agent_policy_id VARCHAR(64) NOT NULL, 
	agent_id VARCHAR(64) NOT NULL, 
	policy_version_id VARCHAR(64) NOT NULL, 
	effective_from TIMESTAMP WITH TIME ZONE NOT NULL, 
	effective_to TIMESTAMP WITH TIME ZONE, 
	enabled BOOLEAN NOT NULL, 
	configuration_override JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (agent_policy_id), 
	CONSTRAINT uq_agent_policy_binding UNIQUE (agent_id, policy_version_id, effective_from), 
	FOREIGN KEY(agent_id) REFERENCES agents (agent_id) ON DELETE CASCADE, 
	FOREIGN KEY(policy_version_id) REFERENCES policy_versions (policy_version_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_agent_policies_effective ON agent_policies (agent_id, effective_from, effective_to);

CREATE TABLE IF NOT EXISTS evaluation_cases (
	case_id VARCHAR(64) NOT NULL, 
	dataset_version_id VARCHAR(64) NOT NULL, 
	external_case_id VARCHAR(255), 
	question TEXT NOT NULL, 
	expected_answer TEXT, 
	task_type VARCHAR(100), 
	difficulty VARCHAR(50), 
	metadata JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (case_id), 
	CONSTRAINT uq_case_external_id_per_version UNIQUE (dataset_version_id, external_case_id), 
	FOREIGN KEY(dataset_version_id) REFERENCES dataset_versions (dataset_version_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_evaluation_cases_dataset_version_id ON evaluation_cases (dataset_version_id);
CREATE INDEX IF NOT EXISTS ix_evaluation_cases_task_type ON evaluation_cases (task_type);

CREATE TABLE IF NOT EXISTS evaluation_runs (
	evaluation_run_id VARCHAR(64) NOT NULL, 
	dataset_version_id VARCHAR(64), 
	agent_version_id VARCHAR(64) NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	evaluator_version VARCHAR(100), 
	started_at TIMESTAMP WITH TIME ZONE, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	total_cases INTEGER NOT NULL, 
	passed_cases INTEGER NOT NULL, 
	failed_cases INTEGER NOT NULL, 
	metrics JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (evaluation_run_id), 
	FOREIGN KEY(dataset_version_id) REFERENCES dataset_versions (dataset_version_id) ON DELETE RESTRICT, 
	FOREIGN KEY(agent_version_id) REFERENCES agent_versions (agent_version_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_evaluation_runs_agent_version_id ON evaluation_runs (agent_version_id);
CREATE INDEX IF NOT EXISTS ix_evaluation_runs_dataset_version_id ON evaluation_runs (dataset_version_id);
CREATE INDEX IF NOT EXISTS ix_evaluation_runs_status ON evaluation_runs (status);
CREATE INDEX IF NOT EXISTS ix_evaluation_runs_status_created ON evaluation_runs (status, created_at);

CREATE TABLE IF NOT EXISTS runs (
	run_id VARCHAR(64) NOT NULL, 
	agent_id VARCHAR(64) NOT NULL, 
	agent_version_id VARCHAR(64), 
	external_run_id VARCHAR(255), 
	status VARCHAR(32) NOT NULL, 
	input_text TEXT, 
	final_answer TEXT, 
	started_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	duration_ms INTEGER, 
	error_type VARCHAR(255), 
	error_message TEXT, 
	trace_id VARCHAR(128), 
	metadata JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (run_id), 
	FOREIGN KEY(agent_id) REFERENCES agents (agent_id) ON DELETE RESTRICT, 
	FOREIGN KEY(agent_version_id) REFERENCES agent_versions (agent_version_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_runs_agent_id ON runs (agent_id);
CREATE INDEX IF NOT EXISTS ix_runs_agent_started ON runs (agent_id, started_at);
CREATE INDEX IF NOT EXISTS ix_runs_agent_version_id ON runs (agent_version_id);
CREATE INDEX IF NOT EXISTS ix_runs_external_run_id ON runs (external_run_id);
CREATE INDEX IF NOT EXISTS ix_runs_status ON runs (status);
CREATE INDEX IF NOT EXISTS ix_runs_status_started ON runs (status, started_at);
CREATE INDEX IF NOT EXISTS ix_runs_trace_id ON runs (trace_id);

CREATE TABLE IF NOT EXISTS training_runs (
	training_run_id VARCHAR(64) NOT NULL, 
	experiment_id VARCHAR(64), 
	model_version_id VARCHAR(64), 
	pipeline_version_id VARCHAR(64), 
	status VARCHAR(32) NOT NULL, 
	started_at TIMESTAMP WITH TIME ZONE, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	parameters JSON NOT NULL, 
	metrics JSON NOT NULL, 
	logs_uri VARCHAR(1024), 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (training_run_id), 
	FOREIGN KEY(experiment_id) REFERENCES experiments (experiment_id) ON DELETE SET NULL, 
	FOREIGN KEY(model_version_id) REFERENCES model_versions (model_version_id) ON DELETE SET NULL, 
	FOREIGN KEY(pipeline_version_id) REFERENCES pipeline_versions (pipeline_version_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_training_runs_experiment_id ON training_runs (experiment_id);
CREATE INDEX IF NOT EXISTS ix_training_runs_model_version_id ON training_runs (model_version_id);
CREATE INDEX IF NOT EXISTS ix_training_runs_pipeline_version_id ON training_runs (pipeline_version_id);
CREATE INDEX IF NOT EXISTS ix_training_runs_status ON training_runs (status);
CREATE INDEX IF NOT EXISTS ix_training_runs_status_started ON training_runs (status, started_at);

CREATE TABLE IF NOT EXISTS analyses (
	analysis_id VARCHAR(64) NOT NULL, 
	analysis_type VARCHAR(100) NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	source_evaluation_run_id VARCHAR(64), 
	summary TEXT, 
	findings JSON NOT NULL, 
	metrics JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (analysis_id), 
	FOREIGN KEY(source_evaluation_run_id) REFERENCES evaluation_runs (evaluation_run_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_analyses_analysis_type ON analyses (analysis_type);
CREATE INDEX IF NOT EXISTS ix_analyses_source_evaluation_run_id ON analyses (source_evaluation_run_id);

CREATE TABLE IF NOT EXISTS artifacts (
	artifact_id VARCHAR(64) NOT NULL, 
	artifact_type VARCHAR(100) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	uri VARCHAR(2048) NOT NULL, 
	content_hash VARCHAR(128), 
	size_bytes INTEGER, 
	media_type VARCHAR(255), 
	created_by_run_id VARCHAR(64), 
	metadata JSON NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (artifact_id), 
	FOREIGN KEY(created_by_run_id) REFERENCES runs (run_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_artifacts_artifact_type ON artifacts (artifact_type);
CREATE INDEX IF NOT EXISTS ix_artifacts_content_hash ON artifacts (content_hash);
CREATE INDEX IF NOT EXISTS ix_artifacts_created_by_run_id ON artifacts (created_by_run_id);
CREATE INDEX IF NOT EXISTS ix_artifacts_type_created ON artifacts (artifact_type, created_at);

CREATE TABLE IF NOT EXISTS evaluation_results (
	evaluation_result_id VARCHAR(64) NOT NULL, 
	evaluation_run_id VARCHAR(64), 
	case_id VARCHAR(64), 
	run_id VARCHAR(64) NOT NULL, 
	metric_name VARCHAR(100) NOT NULL, 
	predicted_answer TEXT, 
	passed BOOLEAN, 
	score FLOAT, 
	latency_ms INTEGER, 
	token_usage JSON NOT NULL, 
	evaluator_feedback TEXT, 
	failure_category VARCHAR(100), 
	metrics JSON NOT NULL, 
	PRIMARY KEY (evaluation_result_id), 
	CONSTRAINT ck_evaluation_result_case_requires_run CHECK (evaluation_run_id IS NOT NULL OR case_id IS NULL), 
	FOREIGN KEY(evaluation_run_id) REFERENCES evaluation_runs (evaluation_run_id) ON DELETE CASCADE, 
	FOREIGN KEY(case_id) REFERENCES evaluation_cases (case_id) ON DELETE RESTRICT, 
	FOREIGN KEY(run_id) REFERENCES runs (run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_evaluation_results_case_id ON evaluation_results (case_id);
CREATE INDEX IF NOT EXISTS ix_evaluation_results_evaluation_run_id ON evaluation_results (evaluation_run_id);
CREATE INDEX IF NOT EXISTS ix_evaluation_results_failure_category ON evaluation_results (failure_category);
CREATE INDEX IF NOT EXISTS ix_evaluation_results_metric_name ON evaluation_results (metric_name);
CREATE INDEX IF NOT EXISTS ix_evaluation_results_passed ON evaluation_results (passed);
CREATE INDEX IF NOT EXISTS ix_evaluation_results_run_id ON evaluation_results (run_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_evaluation_result_benchmark ON evaluation_results (evaluation_run_id, case_id, metric_name) WHERE evaluation_run_id IS NOT NULL AND case_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_evaluation_result_offline ON evaluation_results (evaluation_run_id, run_id, metric_name) WHERE evaluation_run_id IS NOT NULL AND case_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_evaluation_result_online ON evaluation_results (run_id, metric_name) WHERE evaluation_run_id IS NULL AND case_id IS NULL;

CREATE TABLE IF NOT EXISTS events (
	event_id VARCHAR(64) NOT NULL, 
	schema_version VARCHAR(32) NOT NULL, 
	system_id VARCHAR(255) NOT NULL, 
	system_version VARCHAR(100), 
	run_id VARCHAR(64) NOT NULL, 
	sequence_number INTEGER NOT NULL, 
	event_type VARCHAR(150) NOT NULL, 
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	parent_event_id VARCHAR(64), 
	correlation_id VARCHAR(128), 
	causation_id VARCHAR(64), 
	step_id VARCHAR(128), 
	payload JSON NOT NULL, 
	PRIMARY KEY (event_id), 
	CONSTRAINT uq_event_run_sequence UNIQUE (run_id, sequence_number), 
	FOREIGN KEY(run_id) REFERENCES runs (run_id) ON DELETE CASCADE, 
	FOREIGN KEY(parent_event_id) REFERENCES events (event_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_events_correlation ON events (correlation_id);
CREATE INDEX IF NOT EXISTS ix_events_event_type ON events (event_type);
CREATE INDEX IF NOT EXISTS ix_events_parent_event_id ON events (parent_event_id);
CREATE INDEX IF NOT EXISTS ix_events_run_time ON events (run_id, occurred_at);
CREATE INDEX IF NOT EXISTS ix_events_step_id ON events (step_id);
CREATE INDEX IF NOT EXISTS ix_events_type_time ON events (event_type, occurred_at);

CREATE TABLE IF NOT EXISTS agent_behavior_events (
	event_id VARCHAR(64) NOT NULL, 
	behavior_type VARCHAR(100) NOT NULL, 
	action VARCHAR(255), 
	decision_summary TEXT, 
	rationale TEXT, 
	confidence FLOAT, 
	outcome VARCHAR(100), 
	related_event_ids JSON NOT NULL, 
	details JSON NOT NULL, 
	PRIMARY KEY (event_id), 
	FOREIGN KEY(event_id) REFERENCES events (event_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_agent_behavior_events_behavior_type ON agent_behavior_events (behavior_type);

CREATE TABLE IF NOT EXISTS context_events (
	event_id VARCHAR(64) NOT NULL, 
	context_type VARCHAR(100) NOT NULL, 
	query_text TEXT, 
	resource_count INTEGER NOT NULL, 
	selected_resource_count INTEGER NOT NULL, 
	included_resource_count INTEGER NOT NULL, 
	token_count INTEGER, 
	context_hash VARCHAR(128), 
	details JSON NOT NULL, 
	PRIMARY KEY (event_id), 
	FOREIGN KEY(event_id) REFERENCES events (event_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS differential_analyses (
	differential_analysis_id VARCHAR(64) NOT NULL, 
	analysis_id VARCHAR(64) NOT NULL, 
	baseline_evaluation_run_id VARCHAR(64) NOT NULL, 
	candidate_evaluation_run_id VARCHAR(64) NOT NULL, 
	metric_deltas JSON NOT NULL, 
	slice_deltas JSON NOT NULL, 
	statistical_tests JSON NOT NULL, 
	PRIMARY KEY (differential_analysis_id), 
	UNIQUE (analysis_id), 
	FOREIGN KEY(analysis_id) REFERENCES analyses (analysis_id) ON DELETE CASCADE, 
	FOREIGN KEY(baseline_evaluation_run_id) REFERENCES evaluation_runs (evaluation_run_id) ON DELETE RESTRICT, 
	FOREIGN KEY(candidate_evaluation_run_id) REFERENCES evaluation_runs (evaluation_run_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS drift_analyses (
	drift_analysis_id VARCHAR(64) NOT NULL, 
	analysis_id VARCHAR(64) NOT NULL, 
	drift_type VARCHAR(100) NOT NULL, 
	reference_window JSON NOT NULL, 
	current_window JSON NOT NULL, 
	drift_metrics JSON NOT NULL, 
	detected BOOLEAN NOT NULL, 
	PRIMARY KEY (drift_analysis_id), 
	UNIQUE (analysis_id), 
	FOREIGN KEY(analysis_id) REFERENCES analyses (analysis_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS event_observations (
	observation_id VARCHAR(64) NOT NULL, 
	source_event_id VARCHAR(64) NOT NULL, 
	projection_version VARCHAR(32) NOT NULL, 
	agent_id VARCHAR(64) NOT NULL, 
	run_id VARCHAR(64) NOT NULL, 
	event_type VARCHAR(150) NOT NULL, 
	system_id VARCHAR(255) NOT NULL, 
	system_version VARCHAR(100), 
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	observed_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	sequence_number INTEGER NOT NULL, 
	parent_event_id VARCHAR(64), 
	correlation_id VARCHAR(128), 
	causation_id VARCHAR(64), 
	step_id VARCHAR(128), 
	attributes JSON NOT NULL, 
	PRIMARY KEY (observation_id), 
	CONSTRAINT uq_observation_source_projection UNIQUE (source_event_id, projection_version), 
	FOREIGN KEY(source_event_id) REFERENCES events (event_id) ON DELETE CASCADE, 
	FOREIGN KEY(agent_id) REFERENCES agents (agent_id) ON DELETE RESTRICT, 
	FOREIGN KEY(run_id) REFERENCES runs (run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_event_observations_agent_id ON event_observations (agent_id);
CREATE INDEX IF NOT EXISTS ix_event_observations_run_id ON event_observations (run_id);
CREATE INDEX IF NOT EXISTS ix_event_observations_source_event_id ON event_observations (source_event_id);
CREATE INDEX IF NOT EXISTS ix_observations_agent_time ON event_observations (agent_id, observed_at);
CREATE INDEX IF NOT EXISTS ix_observations_run_sequence ON event_observations (run_id, sequence_number);
CREATE INDEX IF NOT EXISTS ix_observations_type_time ON event_observations (event_type, occurred_at);

CREATE TABLE IF NOT EXISTS execution_events (
	event_id VARCHAR(64) NOT NULL, 
	execution_type VARCHAR(100) NOT NULL, 
	tool_name VARCHAR(255), 
	operation VARCHAR(255), 
	status VARCHAR(32), 
	attempt_number INTEGER, 
	started_at TIMESTAMP WITH TIME ZONE, 
	finished_at TIMESTAMP WITH TIME ZONE, 
	duration_ms INTEGER, 
	input_hash VARCHAR(128), 
	output_hash VARCHAR(128), 
	error_type VARCHAR(255), 
	error_message TEXT, 
	details JSON NOT NULL, 
	PRIMARY KEY (event_id), 
	FOREIGN KEY(event_id) REFERENCES events (event_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_execution_events_execution_type ON execution_events (execution_type);
CREATE INDEX IF NOT EXISTS ix_execution_events_status ON execution_events (status);
CREATE INDEX IF NOT EXISTS ix_execution_events_tool_name ON execution_events (tool_name);
CREATE INDEX IF NOT EXISTS ix_execution_tool_time ON execution_events (tool_name, started_at);

CREATE TABLE IF NOT EXISTS lineage (
	lineage_id VARCHAR(64) NOT NULL, 
	input_artifact_id VARCHAR(64) NOT NULL, 
	output_artifact_id VARCHAR(64) NOT NULL, 
	transformation VARCHAR(255) NOT NULL, 
	run_id VARCHAR(64), 
	metadata JSON NOT NULL, 
	PRIMARY KEY (lineage_id), 
	CONSTRAINT uq_lineage_edge UNIQUE (input_artifact_id, output_artifact_id, transformation), 
	FOREIGN KEY(input_artifact_id) REFERENCES artifacts (artifact_id) ON DELETE CASCADE, 
	FOREIGN KEY(output_artifact_id) REFERENCES artifacts (artifact_id) ON DELETE CASCADE, 
	FOREIGN KEY(run_id) REFERENCES runs (run_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_lineage_output ON lineage (output_artifact_id);
CREATE INDEX IF NOT EXISTS ix_lineage_run_id ON lineage (run_id);

CREATE TABLE IF NOT EXISTS policy_decisions (
	policy_decision_id VARCHAR(64) NOT NULL, 
	event_id VARCHAR(64), 
	run_id VARCHAR(64), 
	policy_version_id VARCHAR(64) NOT NULL, 
	outcome VARCHAR(32) NOT NULL, 
	rule_id VARCHAR(255), 
	reason TEXT, 
	action VARCHAR(255), 
	decided_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	human_review_required BOOLEAN NOT NULL, 
	human_review_outcome VARCHAR(100), 
	details JSON NOT NULL, 
	PRIMARY KEY (policy_decision_id), 
	FOREIGN KEY(event_id) REFERENCES events (event_id) ON DELETE SET NULL, 
	FOREIGN KEY(run_id) REFERENCES runs (run_id) ON DELETE CASCADE, 
	FOREIGN KEY(policy_version_id) REFERENCES policy_versions (policy_version_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_policy_decisions_event_id ON policy_decisions (event_id);
CREATE INDEX IF NOT EXISTS ix_policy_decisions_outcome ON policy_decisions (outcome);
CREATE INDEX IF NOT EXISTS ix_policy_decisions_outcome_time ON policy_decisions (outcome, decided_at);
CREATE INDEX IF NOT EXISTS ix_policy_decisions_policy_time ON policy_decisions (policy_version_id, decided_at);
CREATE INDEX IF NOT EXISTS ix_policy_decisions_policy_version_id ON policy_decisions (policy_version_id);
CREATE INDEX IF NOT EXISTS ix_policy_decisions_run_id ON policy_decisions (run_id);

CREATE TABLE IF NOT EXISTS root_cause_analyses (
	root_cause_analysis_id VARCHAR(64) NOT NULL, 
	analysis_id VARCHAR(64) NOT NULL, 
	investigation_id VARCHAR(64), 
	trigger_type VARCHAR(32), 
	status VARCHAR(32), 
	schema_version VARCHAR(8), 
	evidence_fingerprint VARCHAR(128), 
	summary TEXT, 
	report JSON NOT NULL, 
	suspected_causes JSON NOT NULL, 
	evidence_event_ids JSON NOT NULL, 
	affected_slices JSON NOT NULL, 
	confidence FLOAT, 
	conclusion TEXT, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (root_cause_analysis_id), 
	UNIQUE (analysis_id), 
	FOREIGN KEY(analysis_id) REFERENCES analyses (analysis_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_root_cause_analyses_fingerprint ON root_cause_analyses (evidence_fingerprint);
CREATE UNIQUE INDEX IF NOT EXISTS uq_root_cause_analyses_investigation ON root_cause_analyses (investigation_id);

CREATE TABLE IF NOT EXISTS context_resources (
	context_resource_id VARCHAR(64) NOT NULL, 
	context_event_id VARCHAR(64) NOT NULL, 
	resource_type VARCHAR(100) NOT NULL, 
	resource_id VARCHAR(512) NOT NULL, 
	resource_version VARCHAR(255), 
	source VARCHAR(255), 
	rank INTEGER, 
	relevance_score FLOAT, 
	retrieved BOOLEAN NOT NULL, 
	selected BOOLEAN NOT NULL, 
	included_in_prompt BOOLEAN NOT NULL, 
	content_hash VARCHAR(128), 
	token_count INTEGER, 
	metadata JSON NOT NULL, 
	PRIMARY KEY (context_resource_id), 
	CONSTRAINT ck_context_resource_rank_nonnegative CHECK (rank IS NULL OR rank >= 0), 
	FOREIGN KEY(context_event_id) REFERENCES context_events (event_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_context_resource_identity ON context_resources (resource_type, resource_id, resource_version);
CREATE INDEX IF NOT EXISTS ix_context_resources_context_event_id ON context_resources (context_event_id);
CREATE INDEX IF NOT EXISTS ix_context_resources_included_in_prompt ON context_resources (included_in_prompt);

CREATE TABLE IF NOT EXISTS persisted_signals (
	signal_id VARCHAR(64) NOT NULL, 
	origin VARCHAR(32) DEFAULT 'detector' NOT NULL, 
	source_event_id VARCHAR(64), 
	source_observation_id VARCHAR(64), 
	projection_version VARCHAR(32), 
	agent_id VARCHAR(64) NOT NULL, 
	signal_type VARCHAR(100) NOT NULL, 
	scope VARCHAR(32) NOT NULL, 
	run_id VARCHAR(64), 
	evaluation_run_id VARCHAR(64), 
	window_start TIMESTAMP WITH TIME ZONE, 
	window_end TIMESTAMP WITH TIME ZONE, 
	detected_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	payload JSON NOT NULL, 
	payload_type VARCHAR(100) NOT NULL, 
	detector_name VARCHAR(255), 
	PRIMARY KEY (signal_id), 
	CONSTRAINT ck_persisted_signal_scope CHECK (scope IN ('run', 'evaluation', 'window')), 
	CONSTRAINT ck_persisted_signal_shape CHECK ((scope <> 'run' OR (run_id IS NOT NULL AND evaluation_run_id IS NULL AND window_start IS NULL AND window_end IS NULL)) AND (scope <> 'evaluation' OR (evaluation_run_id IS NOT NULL AND run_id IS NULL AND window_start IS NULL AND window_end IS NULL)) AND (scope <> 'window' OR (window_start IS NOT NULL AND window_end IS NOT NULL AND window_start < window_end AND run_id IS NULL))), 
	FOREIGN KEY(source_event_id) REFERENCES events (event_id) ON DELETE CASCADE, 
	FOREIGN KEY(source_observation_id) REFERENCES event_observations (observation_id) ON DELETE CASCADE, 
	FOREIGN KEY(agent_id) REFERENCES agents (agent_id) ON DELETE RESTRICT, 
	FOREIGN KEY(run_id) REFERENCES runs (run_id) ON DELETE CASCADE, 
	FOREIGN KEY(evaluation_run_id) REFERENCES evaluation_runs (evaluation_run_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_persisted_signals_agent_id ON persisted_signals (agent_id);
CREATE INDEX IF NOT EXISTS ix_persisted_signals_agent_time ON persisted_signals (agent_id, detected_at);
CREATE INDEX IF NOT EXISTS ix_persisted_signals_evaluation_run_id ON persisted_signals (evaluation_run_id);
CREATE INDEX IF NOT EXISTS ix_persisted_signals_origin ON persisted_signals (origin);
CREATE INDEX IF NOT EXISTS ix_persisted_signals_run_id ON persisted_signals (run_id);
CREATE INDEX IF NOT EXISTS ix_persisted_signals_scope ON persisted_signals (scope);
CREATE INDEX IF NOT EXISTS ix_persisted_signals_signal_type ON persisted_signals (signal_type);
CREATE INDEX IF NOT EXISTS ix_persisted_signals_source_event_id ON persisted_signals (source_event_id);
CREATE INDEX IF NOT EXISTS ix_persisted_signals_source_observation_id ON persisted_signals (source_observation_id);
CREATE INDEX IF NOT EXISTS ix_persisted_signals_type_time ON persisted_signals (signal_type, detected_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_persisted_signal_source_projection ON persisted_signals (source_event_id, origin, projection_version);

