"""Owner-approved SciRIC model policy for automatic CRO choices."""

SOL = "gpt-6.2-sol"
EFFORT_LADDER = ("low", "medium", "high", "xhigh")
ORDINARY = "medium"
POLICY = "sciric-sol-1"


def default_effort(task):
    if task["complexity"] == "high" or task["risk"] == "high":
        return "high"
    return "low" if task["complexity"] == "low" else ORDINARY


def execution_effort(task, hints=None):
    """Use domain risk and evidence requirements; a narrow repair is opt-in."""
    effort = default_effort(task)
    if not hints:
        return effort
    floor = hints.get("minimum_effort", "low")
    if floor not in EFFORT_LADDER or floor == "xhigh":
        raise ValueError("Invalid initial effort floor; Extra High requires escalation")
    if (hints.get("cross_section_synthesis") is True or hints.get("high_cost_of_error") is True
            or (hints.get("full_source") is True and hints.get("structured_evidence") is True)):
        effort = "high"
    elif (task["risk"] == "low" and hints.get("plugin_approved_component_repair") is True
          and hints.get("unresolved_complexity") == "low"):
        effort = "low"
    return max((effort, floor), key=EFFORT_LADDER.index)


def permitted(settings):
    """Exact model allowlist for automatic decisions, independent of catalog aliases."""
    return bool(settings and settings["model"] == SOL and settings["reasoning"] in EFFORT_LADDER)


def advisory_settings(task):
    requested = task["requested_worker"]
    if requested is not None:
        return requested if permitted(requested) else None
    return {"model": SOL, "reasoning": default_effort(task)}


def next_effort(current, advertised):
    """Advance by one verified step after the caller has established a need."""
    if current not in EFFORT_LADDER[:-1]:
        return None
    candidate = EFFORT_LADDER[EFFORT_LADDER.index(current) + 1]
    return candidate if candidate in advertised else None


def disallowed_explicit(settings):
    """Reject legacy Astra and above-ceiling handoffs at adapter boundaries."""
    return bool(settings and ("astra" in (settings["model"] or "").casefold()
                              or settings["reasoning"] in {"max", "ultra"}))
