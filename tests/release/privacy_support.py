from __future__ import annotations

import json
from datetime import timedelta

from sqlalchemy import inspect, select, text

from ai_eval_platform.datasets.lifecycle import compute_content_hash
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
from ai_eval_platform.storage.models import DatasetVersion, EvaluationCase
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.release.conftest import DATASET_VERSION_ID
from tests.release.semantics4_support import TENANT, Invoker, JudgeModel, evaluators, seed

MARKER = "zqx7marker"
CASE_PLACE = ("evaluation_cases", "question")


class RecordingJudge(JudgeModel):
    def __init__(self):
        super().__init__()
        self.prompts = []

    def generate(self, prompt, **options):
        self.prompts.append(prompt)
        return super().generate(prompt, **options)


class ToolInvoker(Invoker):
    def __init__(self, **answer):
        super().__init__()
        self.extra = answer
        self.questions = []

    def invoke(self, **kwargs):
        self.questions.append(kwargs["question"])
        answer = super().invoke(**kwargs)
        return type(answer)(**{**answer.__dict__, **self.extra})


def declare(session_factory, data_class):
    with session_factory() as session:
        row = session.get(DatasetVersion, DATASET_VERSION_ID)
        metadata = {key: value for key, value in row.metadata_json.items() if key != "data_class"}
        row.metadata_json = metadata if data_class is None else {**metadata, "data_class": data_class}


def question(index):
    return f"What is {index} + {index}? \"{MARKER}\" for case {index}"


def seed_marked(session_factory, data_class, *, n=8, tenant_id=TENANT):
    seed(session_factory, n=n, tenant_id=tenant_id)
    with session_factory() as session:
        cases = list(session.scalars(select(EvaluationCase)))
        for case in cases:
            case.question = question(int(case.case_id.split("-")[1]))
        session.flush()
        session.get(DatasetVersion, DATASET_VERSION_ID).content_hash = compute_content_hash(cases)
    declare(session_factory, data_class)


def run_release(session_factory, plan, rules, invoker, *, judge=None):
    service = ApiTriggerService(
        session_factory=session_factory, invoker=invoker, evaluators=evaluators(judge), rules=rules
    )
    start = service.begin(plan, tenant_id=TENANT)
    report = EvaluationWorker(
        session_factory=session_factory, service=service, retry_delay_seconds=timedelta(hours=1).total_seconds()
    ).run_once()
    return start.execution_id, report


def places(bind, marker=MARKER):
    found = {}
    names = inspect(bind).get_table_names()
    quote = bind.dialect.identifier_preparer.quote
    with bind.connect() as connection:
        for table in names:
            for row in connection.execute(text(f"SELECT * FROM {quote(table)}")).mappings():
                for column, value in row.items():
                    if marker in (value if isinstance(value, str) else json.dumps(value, default=str)):
                        key = (table, column)
                        if table == "events":
                            key += (row["event_type"],)
                        found[key] = found.get(key, 0) + 1
    return found


def span_text(exporter):
    return json.dumps(
        [
            [span.name, dict(span.attributes or {}), str(span.status.description),
             [[event.name, dict(event.attributes or {})] for event in span.events]]
            for span in exporter.get_finished_spans()
        ],
        default=str,
    )
