"""Authorized text-only App Server execution for a specialized-plugin graph."""

from dataclasses import dataclass
from pathlib import Path
from time import time

from cro_plugin_workflow import Execution
from cro_execution_authority import OWNER_MANUSCRIPT
from cro_release_profile import installed_restricted
from cro_workflow import (TASK, digest, encode, execution_id, load_policy, model_prompt,
                          plan_stage, run_stage, worker_intent)


@dataclass(frozen=True)
class TextPacket:
    objective: str
    inputs: tuple[str, ...]
    keys: tuple[str, ...]


class ScopedTextWorker:
    """A host supplies reviewed public input packets and an independent grant lookup."""

    def __init__(self, state, workspace, workflow, governing_lookup=None, *, manuscript_scope=None):
        self.state = Path(state).resolve(strict=True)
        self.workspace = Path(workspace).resolve(strict=True)
        self.workflow = workflow
        self.governing_lookup = governing_lookup
        self.manuscript_scope = manuscript_scope

    def _plan(self, decision, packet):
        policy = load_policy(self.state)
        kind = "implementation" if decision.corrective else "interpretation"
        descriptor = {"schema": TASK, "workflow": self.workflow,
                      "id": f"{decision.task}-{decision.attempt}-{kind}",
                      "kind": kind, "objective": packet.objective, "inputs": list(packet.inputs),
                      "dependencies": {}, "skills": list(decision.skills), "signals": [],
                      "sensitivity": "public" if self.manuscript_scope is None else OWNER_MANUSCRIPT,
                      "result_keys": list(packet.keys),
                      "requires_review": False, "owner_effort": decision.settings["reasoning"]}
        plan, payloads = plan_stage(descriptor, policy, self.workspace, manuscript_scope=self.manuscript_scope)
        if plan["settings"] != decision.settings:
            raise ValueError("effective CRO policy cannot honor the graph allocation")
        return policy, plan, payloads

    def intent(self, decision, packet):
        policy, plan, payloads = self._plan(decision, packet)
        if policy["worker"] is None:
            raise ValueError("no authorized App Server binary")
        prompt = model_prompt(plan["task"], payloads)
        return worker_intent(plan, policy, self.state, self.workspace,
                             execution_id(plan["workspace_sha256"], plan["task"]), prompt, decision.settings)

    def run(self, decision, packet, deadline):
        def blocked(reason):
            return Execution("BLOCKED", {}, {"reason": reason})

        policy = load_policy(self.state)
        if installed_restricted() or policy["mode"] != "active" or policy["worker"] is None:
            return blocked("scoped Active Orchestration worker unavailable")
        if not callable(self.governing_lookup) and self.manuscript_scope is None:
            return blocked("independent governing host unavailable")
        if policy["timeout_seconds"] > deadline - time():
            return blocked("insufficient time for the authorized worker timeout")
        policy, plan, payloads = self._plan(decision, packet)
        approval = digest(encode(plan)) if self.manuscript_scope is None else None
        receipt = run_stage(self.state, self.workspace, plan["task"], approval,
                            governing_lookup=self.governing_lookup, manuscript_scope=self.manuscript_scope)
        native = receipt.get("dispatch")
        if native is None:
            if receipt["status"] == "BLOCKED":
                return blocked(receipt.get("reason", "worker did not dispatch"))
            return Execution("UNCERTAIN", {}, {"reason": receipt["status"]})
        detail = {key: native[key] for key in ("requested", "configured", "effective", "thread_id",
                  "turn_id", "usage", "native_usage_updates", "native_isolation_confirmed",
                  "duration_ms", "result_contract_passed", "terminal_status", "failure_kind",
                  "unexpected_item_type", "runtime_error_code", "native_event_count") if key in native}
        detail.update(actor=decision.actor, method="model", context_bytes=len(model_prompt(plan["task"], payloads).encode()),
                      skill_ids=list(decision.skills), skill_loading="only explicitly approved packet contents")
        if native.get("status") == "BLOCKED" and not native.get("turn_accepted"):
            # The inner ledger has already reserved this execution identity.
            return Execution("UNCERTAIN", {}, {"reason": native.get("reason", "reserved worker did not complete")})
        if (not native.get("native_isolation_confirmed") or native.get("configured") != decision.settings
                or not native.get("turn_id") or not native.get("usage")):
            return Execution("UNCERTAIN", {}, detail)
        if native.get("result") is None and native.get("result_contract_passed") is not False:
            return Execution("UNCERTAIN", {}, detail)
        # Hold the raw result in memory until the plugin writes and validates it.
        return Execution("COMPLETED", {"result": native.get("result")}, detail)
