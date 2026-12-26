"""Task-aware, evidence-preserving retrieval decisions and reviewed adoption."""

from collections import Counter

TASK_VIEWS = {
    "structured": "select_required_fields", "execution_log": "index_then_diagnostics",
    "repeated_inspection": "verify_source_and_evidence_availability", "search": "paths_or_counts_then_required_hits",
    "regression": "preserve_test_tally_then_read_diagnostics", "scientific_data": "validate_schema_then_measure_selected_data",
    "repository_audit": "scope_search_and_verify_original_evidence", "manuscript": "retain_governing_and_review_evidence",
    "presentation_media": "retain_brief_and_quality_artifacts",
}
ADOPTION_STATES = (
    "no_eligible_opportunity", "verified_cro_adoption", "verified_equivalent_non_cro", "verified_miss",
    "conditional", "full_evidence", "capability_limitation", "insufficient_evidence", "telemetry_gap",
)
HISTORICAL_STATES = {
    "not_applicable": "no_eligible_opportunity", "unproven": "insufficient_evidence",
    "verified_reuse": "conditional", "verified_boundary_overlap": "conditional",
}


def task_guidance(request):
    if not isinstance(request, dict) or type(request.get("schema")) is not int or request["schema"] != 1:
        raise ValueError("expected adaptive guidance schema 1")
    allowed = {"schema", "task", "full_evidence", "source_bytes", "source_unchanged", "prior_evidence_available",
               "prior_evidence_sufficient", "bounded_evidence_sufficient", "overhead_exceeds_benefit",
               "capture_incomplete"}
    if request.keys() - allowed or not isinstance(request.get("task"), str) or request["task"] not in TASK_VIEWS:
        raise ValueError("invalid adaptive task or field")
    size = request.get("source_bytes")
    if size is not None and (type(size) is not int or size < 0):
        raise ValueError("invalid source size")
    for key in allowed - {"schema", "task", "source_bytes"}:
        if request.get(key) is not None and type(request[key]) is not bool:
            raise ValueError("invalid evidence assertion")
    if request.get("full_evidence") is True:
        view = "read_required_full_evidence"
    elif request.get("capture_incomplete") is True:
        view = "recover_required_omitted_evidence"
    elif request.get("bounded_evidence_sufficient") is False:
        view = "read_required_full_evidence"
    elif all(request.get(k) is True for k in ("source_unchanged", "prior_evidence_available", "prior_evidence_sufficient")):
        view = "reuse_verified_evidence"
    elif (size is not None and size < 16384) or request.get("overhead_exceeds_benefit") is True:
        view = "read_directly"
    elif request["task"] == "repeated_inspection" and request.get("source_unchanged") is False:
        view = "retrieve_current_required_evidence"
    else:
        view = TASK_VIEWS[request["task"]]
    return {"schema": 1, "strategy": view, "verified_adoption": None, "preserve_substantive_output": True,
            "requires_equivalent_evidence": True, "automatic": False}


def reviewed_adoption(record):
    state = record.get("eligibility")
    evidence = record.get("equivalent_evidence_comparison")
    comparison = evidence if isinstance(evidence, dict) else {}
    diff = comparison.get("byte_difference")
    if state == "verified_miss":
        if (record.get("policy_loaded_verified") is True and record.get("eligible_nonuse_verified") is True
            and type(diff) is int and diff >= 0):
            return state
        return "insufficient_evidence"
    if state in ("verified_cro_adoption", "verified_equivalent_non_cro"):
        if (record.get("completed_chain_verified") is True and record.get("equivalent_evidence_verified") is True
                and type(diff) is int and diff >= 0 and record.get("eligible_verified") is True):
            return state
        return "insufficient_evidence"
    if state in ADOPTION_STATES:
        return state
    return HISTORICAL_STATES.get(state, "insufficient_evidence")


def adoption_summary(reviewed, candidate_ids, recorded_controls):
    known = set()
    outcome, measured = Counter(), Counter()
    for record in reviewed:
        known.add(record["observed_event_key"])
        state=reviewed_adoption(record)
        outcome[state] += 1
        if state in ("verified_cro_adoption","verified_equivalent_non_cro"):
            measured[state] += record["equivalent_evidence_comparison"]["byte_difference"]
    return {"states": {key: outcome[key] for key in ADOPTION_STATES},
            "candidate_count": len(candidate_ids), "reviewed_candidates_within_capture": len(known & candidate_ids),
            "unreviewed_candidates": len(candidate_ids - known), "control_invocations_excluded": recorded_controls,
            "verified_eligible": sum(outcome[key] for key in ("verified_cro_adoption","verified_equivalent_non_cro","verified_miss")),
            "review_verified_saved_bytes":{state:measured[state] if outcome[state] else None
                                           for state in ("verified_cro_adoption","verified_equivalent_non_cro")},
            "coverage_beyond_observed_candidates": None}
