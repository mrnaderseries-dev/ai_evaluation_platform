p = 'src/ai_eval_platform/planning/integration.py'
s = open(p).read()
old = '''        # Step 4: build plan request and plan
        request = PlanRequest(
            agent=planning_agent,
            changes=changes,
            datasets=tuple(datasets),
            evidence=evidence,
            policy_version=policy_version or DEFAULT_POLICY_VERSION,
        )'''
new = '''        # Step 4: derive the routing-level candidate restriction.
        #
        # Routing's DatasetSelection names the dataset ids / version that the
        # routing strategy permits. Planning remains the sole final selector,
        # but it may only choose within this set (the candidate-set contract).
        # An empty selection leaves planning unrestricted.
        selection = routing_result.selection
        allowed_ids = tuple(
            sorted(
                {
                    item
                    for item in (
                        *selection.dataset_ids,
                        selection.dataset_version,
                    )
                    if item
                }
            )
        )

        # Surface routing limitations (and an explicit note when the routing
        # constraint cannot be satisfied by any provided dataset) on the plan.
        routing_limitations: list[str] = list(selection.limitations)
        provided_versions = {
            getattr(dataset, "dataset_version_id", None) for dataset in datasets
        }
        if datasets and allowed_ids and not (
            provided_versions & set(allowed_ids)
        ):
            routing_limitations.append(
                "Routing selection "
                + ", ".join(allowed_ids)
                + " did not match any provided dataset version; "
                "the routing constraint cannot be satisfied, so every "
                "requirement is reported as a coverage gap."
            )

        effective_changes = changes
        if routing_limitations:
            effective_changes = changes.model_copy(
                update={
                    "limitations": tuple(
                        list(changes.limitations) + routing_limitations
                    ),
                }
            )

        # Step 5: build plan request and plan
        request = PlanRequest(
            agent=planning_agent,
            changes=effective_changes,
            datasets=tuple(datasets),
            evidence=evidence,
            allowed_dataset_version_ids=allowed_ids,
            policy_version=policy_version or DEFAULT_POLICY_VERSION,
        )'''
assert old in s, 'step4 anchor not found'
s = s.replace(old, new, 1)
open(p, 'w').write(s)
print('ok')