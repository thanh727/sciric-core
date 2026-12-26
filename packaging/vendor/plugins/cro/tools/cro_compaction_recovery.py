"""Durable, conservative recovery for one foreground native compaction request."""

from copy import deepcopy
from datetime import datetime
import json
import sqlite3

from cro_checkpoint import workspace_binding
from cro_execution import MODEL
from cro_execution_authority import authorized, intent_digest
from cro_native_compaction import run, verify_restoration
from cro_report_clock import ensure_clock

TERMINAL = ("RECOVERY_VERIFIED", "PAUSED_AFTER_FAILURE")
PROGRESS = (
    "RESERVED", "COMPACTION_RECOMMENDED", "COMPACTION_AUTHORIZED", "COMPACTION_REQUESTED",
    "COMPACTION_ACKNOWLEDGED", "COMPACTION_OBSERVED", "CHECKPOINT_REVALIDATED",
    "CONTEXT_RESTORED", "RECOVERY_VERIFIED",
)
TRANSITIONS = {state: {following, "RECOVERY_REQUIRED"}
               for state, following in zip(PROGRESS, PROGRESS[1:])}
TRANSITIONS["RECOVERY_REQUIRED"] = {"PAUSED_AFTER_FAILURE"}


def safe_deferred(reason):
    return {"status": "SAFE_DEFERRED", "reason": reason, "native_compaction": "unchanged"}



class RecoveryJournal:
    """A companion table in the existing owner-only execution ledger."""

    def __init__(self, ledger):
        self.ledger = ledger
        with ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS compaction_requests (
                scope TEXT NOT NULL, execution TEXT NOT NULL, request INTEGER NOT NULL,
                PRIMARY KEY(scope,execution), UNIQUE(scope,request)
            ) WITHOUT ROWID""")
            db.execute("""CREATE TABLE IF NOT EXISTS compaction_events (
                seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, execution TEXT NOT NULL,
                state TEXT NOT NULL, metadata TEXT NOT NULL, UNIQUE(scope,execution,state)
            )""")
            ensure_clock(db, "compaction_events")

    def record_safe_deferred(self, scope, execution, reason):
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS compaction_advice (
                scope TEXT NOT NULL, execution TEXT NOT NULL, reason TEXT NOT NULL,
                recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(scope,execution,reason)
            ) WITHOUT ROWID""")
            db.execute("CREATE INDEX IF NOT EXISTS compaction_advice_report_clock ON compaction_advice(recorded_at)")
            db.execute("INSERT OR IGNORE INTO compaction_advice(scope,execution,reason) VALUES (?,?,?)",
                       (scope, execution, reason))

    def reserve(self, scope, execution, request, *, binding=None):
        if (any(not isinstance(value, str) or not MODEL.fullmatch(value) for value in (scope, execution))
                or type(request) is not int or not 0 < request < 2**63):
            raise ValueError("invalid recovery request identity")
        if binding is not None and (
                not isinstance(binding, str) or len(binding) != 64
                or any(c not in "0123456789abcdef" for c in binding)):
            raise ValueError("invalid recovery request binding")
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            latest = db.execute(
                "SELECT state FROM compaction_events WHERE scope=? ORDER BY seq DESC LIMIT 1",
                (scope,),
            ).fetchone()
            if latest is not None and latest[0] != "RECOVERY_VERIFIED":
                return False
            inserted = db.execute("INSERT OR IGNORE INTO compaction_requests VALUES (?,?,?)",
                                  (scope, execution, request))
            if inserted.rowcount != 1:
                return False
            db.execute("INSERT INTO compaction_events(scope,execution,state,metadata,recorded_at) VALUES (?,?,?,?,CURRENT_TIMESTAMP)",
                       (scope, execution, "RESERVED", json.dumps({"request": request, "intent_sha256": binding})))
        return True

    def _last(self, db, scope, execution):
        row = db.execute("""
            SELECT seq,state FROM compaction_events
            WHERE scope=? AND execution=? ORDER BY seq DESC LIMIT 1
        """, (scope, execution)).fetchone()
        return tuple(row) if row is not None else None

    def _owns(self, db, scope, execution, request, binding):
        root = db.execute("""
            SELECT metadata FROM compaction_events WHERE scope=? AND execution=? AND state='RESERVED'
        """, (scope, execution)).fetchone()
        if root is None:
            return False
        metadata = json.loads(root[0])
        if metadata.get("intent_sha256") is None:
            return request is None and binding is None
        return (type(request) is int and request == metadata["request"]
                and binding == metadata["intent_sha256"])

    def _append(self, db, scope, execution, state, metadata=None):
        db.execute("INSERT INTO compaction_events(scope,execution,state,metadata,recorded_at) VALUES (?,?,?,?,CURRENT_TIMESTAMP)",
                   (scope, execution, state, json.dumps(metadata or {}, separators=(",", ":"), allow_nan=False)))

    def append(self, scope, execution, state, metadata=None, *, request=None, binding=None):
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            last = self._last(db, scope, execution)
            if (last is None or state not in TRANSITIONS.get(last[1], ())
                    or not self._owns(db, scope, execution, request, binding)):
                return False
            self._append(db, scope, execution, state, metadata)
            return True

    def _pause(self, db, scope, execution, last):
        if last[1] != "RECOVERY_REQUIRED":
            self._append(db, scope, execution, "RECOVERY_REQUIRED")
        self._append(db, scope, execution, "PAUSED_AFTER_FAILURE")
        return "PAUSED_AFTER_FAILURE"

    def pause(self, scope, execution, *, request, binding):
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            last = self._last(db, scope, execution)
            if last is None or not self._owns(db, scope, execution, request, binding):
                return "UNKNOWN"
            if last[1] in TERMINAL:
                return last[1]
            return self._pause(db, scope, execution, last)

    def history(self, scope, execution):
        with self.ledger.connect() as db:
            return db.execute(
                "SELECT state,metadata FROM compaction_events WHERE scope=? AND execution=? ORDER BY seq",
                (scope, execution),
            ).fetchall()

    def reconcile(self, scope, execution, *, confirmed_owner_inactive):
        """Pause an interrupted request without resubmitting or inventing completion."""
        with self.ledger.connect() as db:
            observed = self._last(db, scope, execution)
        if observed is None:
            return "UNKNOWN"
        if observed[1] in TERMINAL:
            return observed[1]
        if confirmed_owner_inactive(scope, execution) is not True:
            return "OWNER_ACTIVITY_UNKNOWN"
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self._last(db, scope, execution)
            if current != observed:
                return current[1] if current is not None and current[1] in TERMINAL else "STATE_CHANGED"
            return self._pause(db, scope, execution, current)


def compact(journal, connection, *, intent, thread_id, request_id, workspace, policy_sha256,
            snapshot_provider, governing_lookup, available, wall_clock, monotonic, event_matches,
            restore_context, attest, evidence_basis, observe_key=None):
    """Execute under an exclusive lease and persist each recovery stage.

    The host owns trust for snapshot acquisition, event matching and restoration.
    Unavailable measured context or incomplete blockers leave native policy alone.
    """
    if evidence_basis not in ("controlled", "observed") or type(request_id) is not int or request_id < 1:
        raise ValueError("invalid compaction evidence basis or request identifier")
    if evidence_basis == "observed":
        reason = "verified_host_snapshot_correlation_and_restoration_unavailable"
        try:
            # A reporting failure must never enable dispatch or obstruct native compaction.
            digest = intent_digest(intent)
            journal.record_safe_deferred(workspace_binding(workspace), digest, reason)
        except (OSError, ValueError, sqlite3.Error):
            pass
        return safe_deferred(reason)
    if observe_key is not None and (not isinstance(observe_key, bytes) or len(observe_key) != 32):
        raise ValueError("invalid Observe correlation key")
    if intent["adapter"] != "native_compaction" or intent["resource"] != thread_id:
        return {"status": "BLOCKED"}
    if not connection.owns_active_control(thread_id):
        return {"status": "BLOCKED"}
    if not authorized(intent, workspace=workspace, governing_lookup=governing_lookup,
                      available=available, now=wall_clock()):
        return {"status": "BLOCKED"}
    snapshot = deepcopy(snapshot_provider(connection, thread_id))
    if snapshot is None:
        return {"status": "INSUFFICIENT_EVIDENCE"}
    from cro_compaction import decide

    as_of = wall_clock()
    if not isinstance(as_of, datetime) or as_of.tzinfo is None:
        raise ValueError("compaction requires a trusted timestamp")
    if decide(snapshot, workspace=workspace, policy_sha256=policy_sha256,
              as_of=as_of.isoformat())["decision"] != "COMPACT_RECOMMENDED":
        return {"status": "DEFERRED"}
    if snapshot["checkpoint"]["state_sha256"] != intent["checkpoint_sha256"]:
        return {"status": "BLOCKED"}
    scope = workspace_binding(workspace)
    execution = intent["execution"]
    binding = intent_digest(intent)
    if not journal.reserve(scope, execution, request_id, binding=binding):
        return {"status": "PAUSED_OR_DUPLICATE"}

    def progress(state, *event):
        metadata = {"basis": evidence_basis}
        if state == "CHECKPOINT_REVALIDATED":
            metadata["checkpoint_sha256"] = snapshot["checkpoint"]["state_sha256"]
            metadata["lifecycle_reference"] = None
            if observe_key is not None:
                from cro_observe_store import pseudonym

                turn, item = event
                metadata["lifecycle_reference"] = {
                    "workspace": pseudonym(observe_key, "project", intent["workspace"]),
                    "session": pseudonym(observe_key, "session", thread_id),
                    "turn": pseudonym(observe_key, "turn", turn),
                    "item": pseudonym(observe_key, "item", item),
                }
        if not journal.append(scope, execution, state, metadata, request=request_id, binding=binding):
            raise RuntimeError("compaction journal no longer owns the request")

    def pause(*_):
        if journal.pause(scope, execution, request=request_id, binding=binding) != "PAUSED_AFTER_FAILURE":
            raise RuntimeError("compaction journal could not record a recovery pause")

    def approve_request(*_):
        if not authorized(intent, workspace=workspace, governing_lookup=governing_lookup,
                          available=available, now=wall_clock()):
            return False
        return snapshot_provider(connection, thread_id) == snapshot

    outcome = run(connection, thread_id=thread_id, request_id=request_id, snapshot=snapshot,
                  workspace=workspace, policy_sha256=policy_sha256, as_of=as_of.isoformat(),
                  authorize=approve_request,
                  now=monotonic, timeout=min(intent["budget_seconds"], 300),
                  progress=progress, event_matches=event_matches)
    if outcome["status"] != "CHECKPOINT_REVALIDATED":
        pause()
        return {"status": "PAUSED_AFTER_FAILURE", "basis": evidence_basis}
    def continuity_witness(expected):
        constraints = ("decisions_preserved", "constraints_preserved", "completed_work_preserved",
                       "review_requirements_preserved", "unresolved_preserved", "next_actions_preserved")
        complete = expected | dict.fromkeys(constraints, True)
        return expected if attest(complete.copy()) == complete else None

    recovered = verify_restoration(outcome, restore_context=restore_context, attest=continuity_witness,
                                   progress=progress, pause=pause)
    return recovered | {"basis": evidence_basis}
