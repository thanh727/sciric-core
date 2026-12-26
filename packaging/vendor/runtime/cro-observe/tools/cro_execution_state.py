"""Durable single-attempt orchestration and independent result acceptance."""

import hashlib
import json
import os
from pathlib import Path
import sqlite3

from cro_platform import open_regular, private_directory, private_regular
from contextlib import closing, contextmanager

from cro_execution import MODEL
from cro_report_clock import ensure_clock

TRANSITIONS = {
    "PLANNED": {"AUTHORIZED", "BLOCKED", "BUDGET_BLOCKED", "CANCELLED"},
    "AUTHORIZED": {"DISPATCHED", "CANCELLED", "UNAVAILABLE", "RECOVERY_REQUIRED"},
    "DISPATCHED": {"RUNNING", "RECOVERY_REQUIRED"},
    "RUNNING": {"COMPLETED", "TIMEOUT", "CANCELLED", "UNAVAILABLE", "RECOVERY_REQUIRED",
                "SETTINGS_MISMATCH", "BLOCKED"},
    "COMPLETED": {"VERIFIED", "SETTINGS_MISMATCH", "SETTINGS_UNVERIFIED", "QUALITY_REJECTED", "REVIEW_REQUIRED",
                  "ESCALATION_REQUIRED"},
    "RECOVERY_REQUIRED": {"UNAVAILABLE"},
    "UNAVAILABLE": {"ESCALATION_REQUIRED"},
    "QUALITY_REJECTED": {"ESCALATION_REQUIRED"},
    "REVIEW_REQUIRED": {"RESULT_ACCEPTED"},
    "SETTINGS_UNVERIFIED": {"RESULT_ACCEPTED"},
}


class ExecutionLedger:
    def __init__(self, directory):
        path = Path(directory).absolute()
        root = path.parent.resolve(strict=True) / path.name
        root.mkdir(mode=0o700, exist_ok=True)
        self.path = root / "execution.sqlite"
        try:
            private_directory(root)
            fd = open_regular(self.path, os.O_CREAT | os.O_RDWR)
            try:
                private_regular(self.path, fd)
            finally:
                os.close(fd)
        except PermissionError as exc:
            raise ValueError("execution ledger requires private state") from exc
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS execution_events (
                seq INTEGER PRIMARY KEY, execution TEXT NOT NULL, state TEXT NOT NULL,
                metadata TEXT NOT NULL, UNIQUE(execution, state)
            )""")
            ensure_clock(db, "execution_events")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db

    def append(self, execution, previous, state, metadata=None):
        if not isinstance(execution, str) or not MODEL.fullmatch(execution):
            raise ValueError("invalid execution identifier")
        if ((previous is None and state != "PLANNED")
                or (previous is not None and state not in TRANSITIONS.get(previous, ()))):
            raise ValueError("invalid execution transition")
        payload = json.dumps(metadata or {}, separators=(",", ":"), allow_nan=False)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT state FROM execution_events WHERE execution=? ORDER BY seq DESC LIMIT 1",
                (execution,),
            ).fetchone()
            if (row[0] if row else None) != previous:
                return False
            db.execute("INSERT INTO execution_events(execution,state,metadata,recorded_at) VALUES (?,?,?,CURRENT_TIMESTAMP)",
                       (execution, state, payload))
        return True

    def history(self, execution):
        with self.connect() as db:
            rows = db.execute(
                "SELECT state,metadata FROM execution_events WHERE execution=? ORDER BY seq", (execution,),
            ).fetchall()
        return [{"state": state, "metadata": json.loads(payload)} for state, payload in rows]

    def followup(self, execution):
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_chains'").fetchone():
                return None
            row = db.execute("SELECT execution FROM execution_chains WHERE parent=?", (execution,)).fetchone()
        return row[0] if row else None



def _settings(value):
    if not isinstance(value, dict):
        return None
    from cro_execution import validate_settings

    try:
        validate_settings(value.get("model"), value.get("reasoning"))
    except ValueError:
        return None
    return {"model": value["model"], "reasoning": value["reasoning"]}


def _receipt_metadata(receipt):
    usage = receipt.get("usage")
    keys = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens",
            "inputTokens", "cachedInputTokens", "outputTokens", "reasoningOutputTokens", "totalTokens")
    counts = {key: usage[key] for key in keys if type(usage.get(key)) is int and usage[key] >= 0} \
        if isinstance(usage, dict) else None
    duration = receipt.get("duration_ms")
    if type(duration) not in (int, float) or not 0 <= duration < float("inf"):
        duration = None
    adapter = receipt.get("adapter")
    if adapter not in ("local_verify_artifacts", "in_place", "codex_cli", "codex_app_server",
                       "native_agent", "native_imagegen"):
        adapter = None
    return {"usage": counts or None, "duration_ms": duration, "adapter": adapter,
            **({"native_usage_updates": receipt["native_usage_updates"]}
               if type(receipt.get("native_usage_updates")) is int and receipt["native_usage_updates"] >= 0 else {}),
            **({"result_sha256": receipt["result_sha256"]} if isinstance(receipt.get("result_sha256"), str)
               and len(receipt["result_sha256"]) == 64 else {}),
            **{field: receipt[field] for field in ("turn_accepted", "result_contract_passed", "rerouted", "review_pending",
                                                   "native_isolation_confirmed")
               if type(receipt.get(field)) is bool},
            **{field: receipt[field] for field in ("thread_id", "turn_id", "terminal_status", "failure_kind",
                                                   "unexpected_item_type", "runtime_error_code")
               if isinstance(receipt.get(field), str) and MODEL.fullmatch(receipt[field])},
            **{field: _settings(receipt.get(field)) for field in ("requested", "configured", "effective")}}


def _known_contract_failure(expected, receipt):
    return (receipt.get("result_contract_passed") is False and receipt.get("turn_accepted") is True
            and expected is not None and receipt.get("configured") == expected)

def execute_once(ledger, execution, *, plan, authorize, budget, dispatch, verify, chain_contract=None):
    """Execute one authorized attempt and preserve uncertain results for recovery.

    The plan is advisory. Trusted caller callbacks provide independent authority,
    a budget decision, a selected adapter and acceptance. No attempt is retried.
    """
    requirements = _contract_digest(chain_contract) if chain_contract is not None else None
    expected = plan.get("recommended_settings") or plan.get("requested_worker")
    if not ledger.append(execution, None, "PLANNED", {
        "chain_contract": requirements, "expected": _settings(expected),
        "delegated": plan.get("execution_mode") == "DELEGATE",
        "parent": _settings(plan.get("parent")),
        "requested_worker": _settings(plan.get("requested_worker")),
        "recommended_settings": _settings(plan.get("recommended_settings")),
    }):
        return {"status": "DUPLICATE"}
    if plan.get("execution_mode") not in ("LOCAL", "IN_PLACE", "DELEGATE") or authorize(plan) is not True:
        ledger.append(execution, "PLANNED", "BLOCKED")
        return {"status": "BLOCKED"}
    if budget(plan) is not True:
        ledger.append(execution, "PLANNED", "BUDGET_BLOCKED")
        return {"status": "BUDGET_BLOCKED"}

    for before, after in (("PLANNED", "AUTHORIZED"), ("AUTHORIZED", "DISPATCHED"), ("DISPATCHED", "RUNNING")):
        if not ledger.append(execution, before, after):
            return {"status": "RECOVERY_REQUIRED"}
    try:
        receipt = dispatch()
        if not isinstance(receipt, dict):
            raise ValueError("invalid adapter result")
    except (OSError, ValueError):
        ledger.append(execution, "RUNNING", "RECOVERY_REQUIRED")
        return {"status": "RECOVERY_REQUIRED"}
    reported = receipt.get("status")
    if not isinstance(reported, str) or reported not in TRANSITIONS["RUNNING"]:
        reported = "RECOVERY_REQUIRED"
    ledger.append(execution, "RUNNING", reported, _receipt_metadata(receipt))
    if reported != "COMPLETED":
        return receipt | {"status": reported}
    expected = plan.get("recommended_settings") or plan.get("requested_worker")
    effective = receipt.get("effective")
    if _known_contract_failure(expected, receipt):
        outcome = "QUALITY_REJECTED"
    elif plan.get("execution_mode") == "DELEGATE" and (expected is None or effective is None):
        outcome = "SETTINGS_UNVERIFIED"
    elif plan.get("execution_mode") == "DELEGATE" and effective != expected:
        outcome = "SETTINGS_MISMATCH"
    elif receipt.get("review_pending") is True:
        outcome = "REVIEW_REQUIRED"
    else:
        outcome = "VERIFIED" if verify(receipt) is True else "QUALITY_REJECTED"
    ledger.append(execution, "COMPLETED", outcome)
    return receipt | {"status": outcome}


def accept_stage_result(ledger, execution, result_sha256, *, independently_review):
    """Allow a trusted host to accept quality separately from runtime settings."""
    history = ledger.history(execution)
    if not history or history[-1]["state"] not in ("REVIEW_REQUIRED", "SETTINGS_UNVERIFIED"):
        return False
    previous = history[-1]["state"]
    completed = next((item["metadata"] for item in history if item["state"] == "COMPLETED"), {})
    if completed.get("result_sha256") != result_sha256 or completed.get("result_contract_passed") is not True:
        return False
    if independently_review(execution, result_sha256, completed) is not True:
        return False
    return ledger.append(execution, previous, "RESULT_ACCEPTED", {"result_sha256": result_sha256})


def _contract_digest(contract):
    encoded = json.dumps(contract, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def reserve_followup(ledger, *, chain, execution, parent, contract, reason, settings, authorize, budget,
                     followup_plan=None):
    """Reserve one bounded follow-up to a known terminal failure.

    An unresolved dispatch or potentially irreversible side effect cannot be retried.
    The initial attempt and follow-up share one immutable requirement contract.
    """
    if any(not isinstance(value, str) or not MODEL.fullmatch(value)
           for value in (chain, execution, parent, reason)):
        raise ValueError("invalid execution chain identity")
    if not isinstance(contract, dict) or contract.get("side_effects") != "repeat-safe":
        return False
    if settings is not None and settings != _settings(settings):
        return False
    encoded = _contract_digest(contract)
    if followup_plan is not None:
        if (not isinstance(followup_plan, dict)
                or any(followup_plan.get(field) != contract.get(field)
                       for field in ("capabilities", "quality_gates", "independent_review"))
                or not isinstance(followup_plan.get("selected_resource"), str)
                or type(followup_plan.get("remaining_budget_ms")) is not int
                or followup_plan["remaining_budget_ms"] <= 0
                or followup_plan.get("followup_kind") not in ("escalation", "fallback")):
            return False
    binding = (followup_plan,) if followup_plan is not None else ()
    if authorize(chain, parent, execution, contract, settings, *binding) is not True:
        return False
    if budget(chain, contract, settings, *binding) is not True:
        return False
    with ledger.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS execution_chains (
            execution TEXT PRIMARY KEY, chain TEXT NOT NULL, parent TEXT UNIQUE NOT NULL,
            requirements TEXT NOT NULL, reason TEXT NOT NULL, settings TEXT NOT NULL
        )""")
        ensure_clock(db, "execution_chains")
        root = db.execute("SELECT metadata FROM execution_events WHERE execution=? AND state='PLANNED'",
                          (chain,)).fetchone()
        if root is None or json.loads(root[0]).get("chain_contract") != encoded:
            return False
        existing = db.execute("SELECT 1 FROM execution_events WHERE execution=? LIMIT 1",
                              (execution,)).fetchone()
        if existing is not None:
            return False
        latest = db.execute("SELECT state FROM execution_events WHERE execution=? ORDER BY seq DESC LIMIT 1",
                            (parent,)).fetchone()
        if latest is None or latest[0] not in ("UNAVAILABLE", "QUALITY_REJECTED", "SETTINGS_MISMATCH"):
            return False
        rows = db.execute("SELECT execution,requirements FROM execution_chains WHERE chain=?", (chain,)).fetchall()
        if (not rows and parent != chain) or len(rows) >= 2:
            return False
        if rows and (parent, encoded) not in rows:
            return False
        if execution in (chain, parent):
            return False
        added = db.execute(
            "INSERT OR IGNORE INTO execution_chains(execution,chain,parent,requirements,reason,settings,recorded_at) VALUES (?,?,?,?,?,?,CURRENT_TIMESTAMP)",
            (execution, chain, parent, encoded, reason, json.dumps(
                settings if followup_plan is None else {"settings": settings, "plan": _contract_digest(followup_plan),
                                                        "prior_state": latest[0],
                                                        "kind": followup_plan["followup_kind"]},
                allow_nan=False,
            )),
        )
        return added.rowcount == 1


def execute_followup(ledger, execution, *, contract, plan, authorize, budget, dispatch, verify):
    """Dispatch a previously reserved attempt once, with fresh approval and budget."""
    if not isinstance(execution, str) or not MODEL.fullmatch(execution):
        raise ValueError("invalid follow-up execution identity")
    with ledger.connect() as db:
        table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_chains'"
        ).fetchone()
        if table is None:
            return {"status": "BLOCKED"}
        row = db.execute(
            "SELECT requirements, settings FROM execution_chains WHERE execution=?", (execution,),
        ).fetchone()
    if row is None or row[0] != _contract_digest(contract):
        return {"status": "BLOCKED"}
    expected = plan.get("recommended_settings") or plan.get("requested_worker")
    reserved = json.loads(row[1])
    if isinstance(reserved, dict) and "plan" in reserved:
        if reserved["plan"] != _contract_digest(plan):
            return {"status": "BLOCKED"}
        reserved = reserved["settings"]
    if reserved != expected:
        return {"status": "BLOCKED"}
    return execute_once(ledger, execution, plan=plan, authorize=authorize, budget=budget,
                        dispatch=dispatch, verify=verify, chain_contract=contract)

def reconcile_attempt(ledger, execution, *, owner_inactive, independently_accept):
    """Recover after interruption without sending a replacement operation."""
    history = ledger.history(execution)
    if not history:
        return "UNKNOWN"
    state = history[-1]["state"]
    if state in ("DISPATCHED", "RUNNING", "AUTHORIZED"):
        if owner_inactive(execution) is True:
            if ledger.append(execution, state, "RECOVERY_REQUIRED"):
                return "RECOVERY_REQUIRED"
            return ledger.history(execution)[-1]["state"]
        return "OWNER_ACTIVITY_UNKNOWN"
    if state == "PLANNED":
        if owner_inactive(execution) is True and ledger.append(execution, state, "CANCELLED"):
            return "CANCELLED"
        return "OWNER_ACTIVITY_UNKNOWN"
    if state != "COMPLETED":
        return state
    planned, recorded = history[0]["metadata"], history[-1]["metadata"]
    expected = planned.get("expected")
    if _known_contract_failure(expected, recorded):
        outcome = "QUALITY_REJECTED"
    elif planned.get("delegated") and (expected is None or recorded.get("effective") is None):
        outcome = "SETTINGS_UNVERIFIED"
    elif planned.get("delegated") and recorded["effective"] != expected:
        outcome = "SETTINGS_MISMATCH"
    elif recorded.get("review_pending") is True:
        outcome = "REVIEW_REQUIRED"
    else:
        verdict = independently_accept(execution, recorded)
        if type(verdict) is not bool:
            return "ACCEPTANCE_PENDING"
        outcome = "VERIFIED" if verdict else "QUALITY_REJECTED"
    if ledger.append(execution, "COMPLETED", outcome):
        return outcome
    return ledger.history(execution)[-1]["state"]


def resolve_no_effect(ledger, execution, *, independently_verify):
    """An uncertain attempt can permit a follow-up only after affirmative proof."""
    history = ledger.history(execution)
    if not history or history[-1]["state"] != "RECOVERY_REQUIRED":
        return False
    if independently_verify(execution, tuple(row["state"] for row in history)) is not True:
        return False
    return ledger.append(execution, "RECOVERY_REQUIRED", "UNAVAILABLE", {"no_effect_verified": True})


def chain_receipt(ledger, root):
    """Return attempt receipts without imputing missing usage."""
    if not isinstance(root, str) or not MODEL.fullmatch(root):
        raise ValueError("invalid execution chain identity")
    with ledger.connect() as db:
        table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_chains'"
        ).fetchone()
        links = db.execute(
            "SELECT execution,parent,reason,settings FROM execution_chains WHERE chain=? ORDER BY rowid", (root,),
        ).fetchall() if table else ()
    attempts = []
    for execution, parent, reason, binding in ((root, None, None, None), *links):
        metadata = json.loads(binding) if binding else None
        kind = metadata.get("kind") if isinstance(metadata, dict) else None
        history = ledger.history(execution)
        receipt = next((row["metadata"] for row in reversed(history) if "usage" in row["metadata"]), {})
        attempts.append({"execution": execution, "parent": parent, "reason": reason, "followup_kind": kind,
                         "state": history[-1]["state"] if history else "RESERVED",
                         "receipt": receipt})
    return {"schema": "cro.execution.chain.v1", "chain": root, "attempts": attempts,
            "attempts_with_usage": sum(row["receipt"].get("usage") is not None for row in attempts)}
