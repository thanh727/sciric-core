"""Canonical accounting over deduplicated, retained CRO invocation records."""

from collections import Counter

CLASSIFICATION_REVISION = 1


def classify(data, identity=None, controlled_event=None):
    """Report intent and outcome independently, using only affirmative evidence."""
    if data.get("command") == "read_receipt":
        return "receipt", "receipt", "explicit_receipt"
    exit_code = data.get("exit")
    outcome = ("success" if exit_code == 0 else "diagnostic" if exit_code == 2 else
               "unsuccessful" if type(exit_code) is int else "unknown")
    if controlled_event and identity == controlled_event:
        return "controlled", outcome, "tracked_control"
    intent = data.get("invocation_class")
    if intent in ("controlled", "routine"):
        basis = {"direct": "direct_metadata", "rollout_cli": "literal_command"}.get(data.get("evidence"),
                                                                                  "recorded_class")
        return intent, outcome, basis
    return "unknown", outcome, "legacy_unclassified"


def invocation_summary(rows, control=None):
    counts, provenance, outcomes = Counter(), Counter(), Counter()
    for row in rows:
        purpose, outcome, source = classify(row["data"], row.get("identity"), control)
        counts[purpose] += 1
        provenance[source] += 1
        if purpose != "receipt":
            outcomes[outcome] += 1
            if outcome == "success":
                counts[purpose + "_successes"] += 1
    return dict(revision=CLASSIFICATION_REVISION, routine=counts["routine"], controlled=counts["controlled"],
                unknown=counts["unknown"], receipts=counts["receipt"], routine_successes=counts["routine_successes"],
                controlled_successes=counts["controlled_successes"], unknown_successes=counts["unknown_successes"],
                diagnostic=outcomes["diagnostic"], unsuccessful=outcomes["unsuccessful"],
                unknown_outcome=outcomes["unknown"], covered=counts["routine"]+counts["controlled"],
                provenance=dict(sorted(provenance.items())))
