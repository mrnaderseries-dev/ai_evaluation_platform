"""The tests a broker-backed / database-backed CI job must actually execute.

Why an explicit list instead of a count or a grep
-------------------------------------------------
A total test count cannot tell "the Kafka module ran" from "the Kafka module
was deleted and 300 other tests happened to pass". An explicit list of node
ids is the only contract that distinguishes a required test that was skipped,
deselected, renamed or removed from one that never existed.

Node ids use pytest's own notation (``path::Class::test``), and
``tools.ci.junit_gate`` reconstructs them from the JUnit ``classname``/``name``
pair, so the manifest stays readable and reviewable.
"""

from __future__ import annotations

KAFKA_MODULE = "tests/integration/test_real_kafka_integration.py"

#: Every test in the real-broker module. These require a live broker *and* the
#: ``confluent-kafka`` client; CI must prove all of them executed and passed.
REQUIRED_KAFKA_TESTS: tuple[str, ...] = (
    f"{KAFKA_MODULE}::TestA_NormalPath::test_publish_and_consume_round_trip",
    f"{KAFKA_MODULE}::TestA_NormalPath::test_committed_offset_is_record_offset_plus_one",
    f"{KAFKA_MODULE}::TestA_NormalPath::test_uncommitted_record_is_redelivered_to_a_new_group",
    f"{KAFKA_MODULE}::TestC_DLQ::test_dlq_record_persists_with_provenance",
    f"{KAFKA_MODULE}::TestE_ProducerFailure::test_publish_to_unknown_topic_raises_publish_error",
    f"{KAFKA_MODULE}::TestH_GroupAssignment::"
    "test_partition_assignment_rebalances_across_two_consumers",
)

E2E_MODULE = "tests/e2e/test_kafka_to_postgres.py"

#: Every end-to-end scenario. They start the installed console scripts against a
#: real broker and a real database; a skip on Linux means the CI environment, not
#: the code, failed to provide one of the two.
REQUIRED_E2E_TESTS: tuple[str, ...] = (
    f"{E2E_MODULE}::test_a_valid_event_is_persisted_and_its_offset_committed",
    f"{E2E_MODULE}::test_a_duplicate_delivery_creates_exactly_one_row",
    f"{E2E_MODULE}::"
    "test_an_invalid_event_reaches_the_dlq_and_does_not_block_the_next_event",
    f"{E2E_MODULE}::"
    "test_sigterm_finishes_the_in_flight_record_and_hands_the_rest_to_the_"
    "next_instance",
    f"{E2E_MODULE}::"
    "test_a_failed_database_write_is_retried_after_the_database_recovers",
    f"{E2E_MODULE}::"
    "test_the_relay_publishes_a_pending_row_and_a_restart_keeps_it",
    f"{E2E_MODULE}::test_a_wrong_topic_name_exits_2_for_every_runtime",
)

#: Files whose tests cannot run without PostgreSQL. A skip inside any of them
#: means the job's database is not what it claims to be, whatever the skip
#: message happens to say. This replaces matching on the words "PostgreSQL" or
#: "DATABASE_URL": the reason text is not part of the contract.
POSTGRES_REQUIRED_FILE_PATTERNS: tuple[str, ...] = (
    "tests/integration/test_postgres_*.py",
    "tests/integration/test_idempotent_insert_counting.py",
    "tests/storage/test_postgres_integration.py",
    "tests/storage/test_run_lifecycle_postgres.py",
)

__all__ = [
    "E2E_MODULE",
    "KAFKA_MODULE",
    "POSTGRES_REQUIRED_FILE_PATTERNS",
    "REQUIRED_E2E_TESTS",
    "REQUIRED_KAFKA_TESTS",
]
