"""Resource scheduling for a trusted specialized-plugin client.

The plugin owns the graph and its quality procedures. The host owns execution
capabilities and identity. A descriptor or model reply cannot register either.
"""

from dataclasses import asdict, dataclass, replace
import os

from cro_platform import exclusive_lock
from pathlib import Path
from time import time

from cro_manifest import private_dir
from cro_model_policy import EFFORT_LADDER, SOL, execution_effort, next_effort
from cro_observe_store import atomic_write
from cro_workflow import decode, digest, encode, opaque, read_regular


@dataclass(frozen=True)
class Task:
    id: str
    objective: str
    needs: tuple[str, ...]
    options: tuple[str, ...]
    skills: tuple[str, ...]
    criteria: tuple[str, ...]
    complexity: str = "medium"
    risk: str = "medium"
    independent: bool = False
    correction: str | None = None


@dataclass(frozen=True)
class Capability:
    id: str
    method: str
    actor: str
    skills: tuple[str, ...]
    independent: bool = False


@dataclass(frozen=True)
class Decision:
    task: str
    attempt: int
    capability: str
    method: str
    actor: str
    skills: tuple[str, ...]
    settings: dict | None
    corrective: bool = False


# Keep dispatch result and plugin verification separate. The host reports
# what executed, while the plugin judges the exact delivered artifacts.
@dataclass(frozen=True)
class Execution:
    status: str  # COMPLETED, BLOCKED (no side effect) or UNCERTAIN
    artifacts: dict
    receipt: dict


@dataclass(frozen=True)
class Review:
    verdict: str  # PASS, REVISE or HOLD
    criteria: dict
    evidence: dict
    reason: str = ""
    escalate: bool = False


def _sequence(values):
    return isinstance(values, tuple) and all(opaque(x) for x in values) and len(set(values)) == len(values)


def validate_graph(tasks, capabilities):
    graph = {t.id: t for t in tasks}
    if not tasks or len(graph) != len(tasks) or len(tasks) > 128:
        raise ValueError("workflow requires unique task IDs and at most 128 tasks")
    for task in tasks:
        if (not opaque(task.id) or not isinstance(task.objective, str) or not task.objective.strip()
                or len(task.objective.encode()) > 2048
                or any(not _sequence(x) for x in (task.needs, task.options, task.skills, task.criteria))
                or not task.options or not task.criteria or set(task.needs) - graph.keys()
                or task.complexity not in ("low", "medium", "high")
                or task.risk not in ("low", "medium", "high")
                or type(task.independent) is not bool):
            raise ValueError(f"invalid workflow task: {task.id}")
        for option in task.options:
            cap = capabilities.get(option)
            if cap is None or cap.independent != task.independent or not set(task.skills) <= set(cap.skills):
                raise ValueError(f"unsupported specialist or skill for {task.id}: {option}")
        if task.correction is not None:
            cap = capabilities.get(task.correction)
            if cap is None or cap.independent:
                raise ValueError(f"correction must name an available producer: {task.id}")
    remaining = set(graph)
    done = set()
    while remaining:
        ready = {key for key in remaining if set(graph[key].needs) <= done}
        if not ready:
            raise ValueError("workflow graph contains a cycle")
        remaining -= ready
        done |= ready
    return graph


def _task_from_json(row):
    return Task(**(row | {key: tuple(row[key]) for key in ("needs", "options", "skills", "criteria")}))


def _decision(task, capabilities, attempt, *, corrective=False, prior=None, escalate=False, excluded=(), hints=None):
    options = (task.correction,) if corrective else task.options
    ranking = {"local": 0, "foreground": 1, "model": 2}
    eligible = [capabilities[key] for key in options if capabilities[key].actor not in excluded]
    if not eligible:
        return None
    cap = min(eligible, key=lambda x: ranking[x.method])
    settings = None
    if cap.method == "model":
        effort = execution_effort({"complexity": task.complexity, "risk": task.risk}, hints)
        if escalate and prior and prior.settings and prior.capability == cap.id:
            effort = next_effort(prior.settings["reasoning"], EFFORT_LADDER) or prior.settings["reasoning"]
        settings = {"model": SOL, "reasoning": effort}
    return Decision(task.id, attempt, cap.id, cap.method, cap.actor,
                    cap.skills if corrective else task.skills, settings, corrective)


def _checked_review(task, review):
    if (review.verdict not in ("PASS", "REVISE", "HOLD")
            or set(review.criteria) != set(task.criteria)
            or not all(type(ok) is bool for ok in review.criteria.values())
            or (review.verdict == "PASS" and (not all(review.criteria.values()) or not review.evidence))
            or (review.verdict != "PASS" and not review.reason)):
        raise ValueError("invalid plugin quality verdict")
    return review


def _finish(state, write, status, reason=None):
    state["status"] = status
    state["reason"] = reason
    write()
    return state


def orchestrate(client, state_dir, *, max_dispatches, deadline, clock=time, existing_input=None):
    """Advance a scoped workflow until PASS, a resumable HOLD, or uncertainty.

    The client implements tasks, capabilities, revision, execute, validate,
    discover, reopen and evidence_valid. Hold evidence may arrive between invocations.
    A pending or uncertain dispatch is never automatically repeated.
    """
    directory = private_dir(Path(state_dir))
    if type(max_dispatches) is not int or not 1 <= max_dispatches <= 1024 or deadline <= clock():
        raise ValueError("an unexpired deadline and a positive dispatch budget are required")
    with exclusive_lock(directory / "plugin-workflow.lock"):
        return _orchestrate(client, directory, max_dispatches, deadline, clock, existing_input)


def _orchestrate(client, directory, max_dispatches, deadline, clock, existing_input):
    capabilities = {cap.id: cap for cap in client.capabilities}
    if (len(capabilities) != len(client.capabilities)
            or any(not opaque(cap.id) or not opaque(cap.actor) or not _sequence(cap.skills)
                   or cap.method not in ("local", "foreground", "model")
                   or type(cap.independent) is not bool for cap in capabilities.values())):
        raise ValueError("invalid host capability registry")
    initial = tuple(client.tasks)
    validate_graph(initial, capabilities)
    identity = digest(encode({"revision": client.revision,
                              "graph": [asdict(t) for t in initial],
                              "capabilities": [asdict(x) for x in capabilities.values()]}))
    path = directory / "plugin-workflow.json"
    try:
        state = decode(read_regular(path, 8 * 1024 * 1024, private=True))
    except FileNotFoundError:
        state = {"identity": identity, "deadline": deadline, "max_dispatches": max_dispatches, "events": [],
                 "accepted": {}, "added": [], "pending": None, "work": {}, "attempts": {},
                 "rerun_feedback": {}, "count": 0, "started_at": clock()}
    if (state["identity"] != identity or state["max_dispatches"] != max_dispatches
            or state["deadline"] != deadline):
        raise ValueError("workflow scope or authorized budget changed")

    def write():
        state["updated_at"] = clock()
        atomic_write(path, encode(state))

    if existing_input is not None and state.get("status") == "UNCERTAIN":
        prior = next((event for event in reversed(state["events"]) if event["kind"] == "dispatch"), None)
        if prior is None or prior["status"] != "UNCERTAIN":
            raise ValueError("missing committed dispatch receipt for existing-input recovery")
        key, recovered = accept_existing_input(client, state["accepted"], prior["decision"],
                                                prior["receipt"], existing_input)
        state["accepted"][key] = recovered
        state["work"].pop(key, None)
        state["pending"] = None
        state["events"].append({"kind": "existing-input", "task": key, "turn_id": prior["receipt"]["turn_id"],
                                "prior_outcome": "UNCERTAIN", "artifacts": recovered["artifacts"]})
        _finish(state, write, "RUNNING")

    if state["pending"] or state.get("status") == "UNCERTAIN":
        return _finish(state, write, "UNCERTAIN", "unreconciled dispatch; inspect the native receipt")
    if not all(client.evidence_valid(item) for item in state["accepted"].values()):
        return _finish(state, write, "HOLD", "accepted artifact or evidence changed; preserve this revision")
    if state.get("status") == "COMPLETE":
        return state
    graph = validate_graph(initial + tuple(_task_from_json(t) for t in state["added"]), capabilities)
    while len(state["accepted"]) < len(graph):
        if getattr(client, "cancelled", lambda: False)():
            return _finish(state, write, "HOLD", "cancelled before next dispatch")
        if clock() >= deadline:
            return _finish(state, write, "HOLD", "time budget reached")
        task = next(t for t in graph.values() if t.id not in state["accepted"]
                    and set(t.needs) <= state["accepted"].keys())
        deps = {key: state["accepted"][key] for key in task.needs}
        work = state["work"].setdefault(task.id, {"attempt": state["attempts"].get(task.id, 0) + 1})
        if task.id in state["rerun_feedback"]:
            work.setdefault("feedback", state["rerun_feedback"][task.id])
        execution = work.get("execution")
        if execution is None:
            if state["count"] >= max_dispatches:
                return _finish(state, write, "HOLD", "dispatch budget reached")
            prior = Decision(**work["prior"]) if "prior" in work else None
            corrective = work.get("corrective", False)
            producer_actors = {cap.actor for cap in capabilities.values() if not cap.independent}
            hint_provider = getattr(client, "resource_hints", None)
            hints = hint_provider(task, work.get("feedback")) if hint_provider else None
            choices = getattr(client, "eligible_capabilities", None)
            eligible = choices(task) if choices is not None and not corrective else None
            scheduled = task if eligible is None else replace(
                task, options=tuple(option for option in task.options if option in eligible))
            decision = _decision(scheduled, capabilities, work["attempt"], corrective=corrective,
                                 prior=prior, escalate=corrective and work.get("escalate", False),
                                 excluded=producer_actors if task.independent and not corrective else (), hints=hints)
            if decision is None:
                reason = "independent specialist unavailable" if task.independent else "eligible authorized specialist unavailable"
                return _finish(state, write, "HOLD", reason)
            feedback = work.get("feedback")
            if "correction" in work:
                feedback = (feedback or {}) | {"correction": work["correction"]}
            prepare_context = getattr(client, "prepare_context", None)
            if prepare_context is not None:
                try:
                    context = prepare_context(task, decision, deps, feedback)
                except (OSError, ValueError):
                    return _finish(state, write, "HOLD", "authorized task context could not be verified")
                feedback = (feedback or {}) | {"task_context": context}
            recorded = asdict(decision)
            state["pending"] = recorded
            state["count"] += 1
            state["attempts"][task.id] = work["attempt"]
            write()
            start = clock()
            result = client.execute(task, decision, deps, feedback, deadline)
            result_data = asdict(result)
            _verify_receipt(decision, result)
            state["events"].append({"kind": "dispatch", "decision": recorded, "receipt": result.receipt,
                                    "seconds": clock() - start, "status": result.status})
            state["pending"] = None
            if result.status == "UNCERTAIN":
                return _finish(state, write, "UNCERTAIN", "runtime could not establish the outcome")
            if result.status == "BLOCKED":
                state["count"] -= 1
                return _finish(state, write, "HOLD", result.receipt.get("reason", "runtime capability blocked"))
            work["execution"] = execution = result_data
            work["decision"] = recorded
            write()

        decision = Decision(**work["decision"])
        if decision.corrective and decision.capability not in task.options:
            targets = tuple(client.reopen(task, execution, deps))
            if targets:
                _reopen(graph, task, targets, execution, state)
            else:
                work.update(corrective=False, correction=execution, prior_correction=work["decision"])
                del work["execution"]
            write()
            continue

        review_start = clock()
        review = _checked_review(task, client.validate(task, execution, deps, work.get("correction")))
        state["events"].append({"kind": "quality", "task": task.id, "attempt": work["attempt"],
                                "verdict": review.verdict, "criteria": review.criteria, "reason": review.reason,
                                "seconds": clock() - review_start})
        if review.verdict == "HOLD":
            return _finish(state, write, "HOLD", review.reason)
        if review.verdict == "REVISE":
            if task.correction is None:
                return _finish(state, write, "HOLD", "plugin supplied no authorized correction")
            work.update(attempt=work["attempt"] + 1, corrective=True, prior=work.get("prior_correction", work["decision"]),
                        escalate=review.escalate, feedback={"reason": review.reason,
                        "evidence": review.evidence, "artifacts": execution["artifacts"]})
            del work["execution"]
            write()
            continue

        result = {"artifacts": execution["artifacts"], "review": asdict(review), "decision": work["decision"]}
        if not client.evidence_valid(result):
            return _finish(state, write, "HOLD", "plugin approval evidence could not be verified")
        new_tasks = tuple(client.discover(task, result))
        graph = validate_graph(tuple(graph.values()) + new_tasks, capabilities)
        state["accepted"][task.id] = result
        del state["work"][task.id]
        state["rerun_feedback"].pop(task.id, None)
        state["added"].extend(asdict(t) for t in new_tasks)
        write()
    return _finish(state, write, "COMPLETE")


def accept_existing_input(client, accepted, decision, receipt, existing):
    """Use a separately verified prerequisite without treating a lost turn as complete."""
    key = decision["task"]
    task = next((task for task in client.tasks if task.id == key), None)
    if (task is None or task.independent or key in accepted or decision["method"] != "model"
            or not receipt.get("turn_id") or receipt["turn_id"] != existing.get("unresolved_turn_id")
            or receipt.get("thread_id") != existing.get("unresolved_thread_id")):
        raise ValueError("existing input does not match the unresolved production task")
    claimed_input = existing["artifacts"]
    deps = {dependency: accepted[dependency] for dependency in task.needs}
    review = _checked_review(task, client.validate(task, {"artifacts": claimed_input}, deps, None))
    recovered = {"artifacts": claimed_input, "review": asdict(review),
                 "decision": {"task": key, "method": "existing-approved-input", "settings": None,
                              "actor": existing["provider"], "skills": []}}
    if review.verdict != "PASS" or not client.evidence_valid(recovered):
        raise ValueError("substitute input did not satisfy the original quality contract")
    return key, recovered


def _reopen(graph, task, targets, execution, state):
    ancestors = set(task.needs)
    pending = list(ancestors)
    while pending:
        for dependency in graph[pending.pop()].needs:
            if dependency not in ancestors:
                ancestors.add(dependency)
                pending.append(dependency)
    if not set(targets) <= ancestors or not set(targets) <= state["accepted"].keys():
        raise ValueError("a correction may reopen only accepted prerequisites of its gate")
    affected = set(targets)
    while dependents := {item.id for item in graph.values() if set(item.needs) & affected} - affected:
        affected |= dependents
    for key in affected:
        state["work"].pop(key, None)
        state["accepted"].pop(key, None)
        state["rerun_feedback"].pop(key, None)
    for key in targets:
        state["rerun_feedback"][key] = {"gate": task.id, "correction": execution}
    state["events"].append({"kind": "reopen", "gate": task.id, "targets": sorted(targets),
                            "affected": sorted(affected)})


def _verify_receipt(decision, result):
    if result.status not in ("COMPLETED", "BLOCKED", "UNCERTAIN"):
        raise ValueError("invalid runtime status")
    if result.status != "COMPLETED":
        return
    if result.receipt.get("actor") != decision.actor or result.receipt.get("method") != decision.method:
        raise ValueError("runtime actor or method did not match the allocation")
    if decision.method == "model":
        if (result.receipt.get("configured") != decision.settings or not result.receipt.get("turn_id")
                or result.receipt.get("usage") is not None and not isinstance(result.receipt["usage"], dict)):
            raise ValueError("native worker settings or usage cannot be attributed")


def resource_summary(state, *, rates=None):
    """Attribute only observed native turn usage; a turn is not an API request count."""
    usage_fields = ("inputTokens", "cachedInputTokens", "outputTokens", "reasoningOutputTokens", "totalTokens")
    usage = {key: 0 for key in usage_fields}
    effort_turns = dict.fromkeys(EFFORT_LADDER, 0)
    elapsed = dict.fromkeys(("local", "foreground", "model", "quality"), 0.0)
    dispatches = dict.fromkeys(("local", "foreground", "model"), 0)
    turn_ids = set()
    simulated_turn_ids = set()
    actors, skills = set(), set()
    unknown_usage = 0
    for event in state["events"]:
        if event["kind"] == "quality":
            elapsed["quality"] += event["seconds"]
            continue
        if event["kind"] != "dispatch":
            continue
        decision, receipt = event["decision"], event["receipt"]
        method = decision["method"]
        elapsed[method] += event["seconds"]
        if event["status"] != "BLOCKED":
            dispatches[method] += 1
            actors.add(decision["actor"])
            skills.update(decision["skills"])
        if method != "model" or event["status"] == "BLOCKED":
            continue
        turn = receipt.get("turn_id")
        if receipt.get("usage_basis") == "simulated":
            if turn:
                simulated_turn_ids.add(turn)
            continue
        if not turn:
            unknown_usage += 1
            continue
        if turn in turn_ids:
            continue
        turn_ids.add(turn)
        settings = receipt.get("configured")
        if settings and settings.get("model") == SOL and settings.get("reasoning") in effort_turns:
            effort_turns[settings["reasoning"]] += 1
        counts = receipt.get("usage") or {}
        if not {"inputTokens", "cachedInputTokens", "outputTokens", "totalTokens"} <= counts.keys():
            unknown_usage += 1
        for name in usage_fields:
            if type(counts.get(name)) is int:
                usage[name] += counts[name]
    usage["uncachedInputTokens"] = usage["inputTokens"] - usage["cachedInputTokens"]
    weighted = {}
    if rates is not None:
        from cro_release_metrics import measurements
        weighted = {"resource_indicators": measurements(state["events"], rates)}
    return weighted | {"recorded_token_subtotals": usage, "turns_with_missing_or_unbound_usage": unknown_usage,
            "native_turns": len(turn_ids), "simulated_turns": len(simulated_turn_ids), "provider_request_count": None,
            "configured_turns_by_effort": effort_turns, "dispatches": dispatches, "seconds_by_stage_method": elapsed,
            "quality_checks": sum(event["kind"] == "quality" for event in state["events"]),
            "correction_dispatches": sum(event["kind"] == "dispatch" and event["decision"]["corrective"]
                                         and event["status"] != "BLOCKED" for event in state["events"]),
            "logical_actors": sorted(actors), "declared_skills": sorted(skills),
            "context_bytes": sum(event["receipt"].get("context_bytes", 0)
                                 for event in state["events"] if event["kind"] == "dispatch"),
            "wall_seconds_including_holds": state["updated_at"] - state["started_at"]}
