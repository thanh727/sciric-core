"""Pinned local CEE contract adapter. The host supplies the trusted CEE package."""

from datetime import datetime
import json

from cro_cee_outbox import DIGEST, KEY, _matches, learning_reference

INBOUND = "cro.cee.outbox.v1"
RETURN = "cee.cro.learning.v1"
SCOPE = {"workspace", "package", "skill", "version", "source_digest"}
BASES = ("observed", "controlled", "historical", "synthetic")


def _scope(scope):
    if (not isinstance(scope, dict) or set(scope) != SCOPE
            or not _matches(DIGEST, scope["source_digest"])
            or not all(_matches(KEY, scope[key]) for key in SCOPE - {"source_digest"})):
        raise ValueError("exact CEE scope required")
    return scope.copy()


class LocalCEE:
    """Bind one CEE registry, actor, cohort and expiry to the host enrollment."""

    protocol = INBOUND

    def __init__(self, registry, *, scope, basis, actor, credential, expires_at, active, clock):
        from cee import cro008

        if cro008.INBOUND != INBOUND or cro008.RETURN != RETURN:
            raise ValueError("incompatible CEE exchange version")
        if (not _matches(KEY, actor) or basis not in BASES
                or not isinstance(expires_at, datetime) or expires_at.tzinfo is None):
            raise ValueError("invalid local CEE enrollment")
        self.scope = _scope(scope)
        self.basis = basis
        self.identity = actor
        self._credential = credential
        self._registry = registry
        self._active = active
        self._expires = expires_at
        self._clock = clock
        self._contract = cro008

    def permitted(self):
        now = self._clock()
        return isinstance(now, datetime) and now.tzinfo is not None and now < self._expires and self._active() is True

    def accept(self, event_id, evidence):
        from cee.store import scope_key

        if not self.permitted() or evidence.get("basis") != self.basis:
            raise ValueError("local CEE delivery authority unavailable")
        if self._contract.wire(evidence, event_id) != self.scope:
            raise ValueError("CEE delivery outside enrolled scope")
        signed = self._contract.sign_delivery(self.identity, event_id, evidence, self._credential)
        ack = self._contract.accept(self._registry, signed, self._credential)
        with self._registry.connection() as db:
            stored = db.execute(
                "SELECT acknowledgement,scope,basis FROM cro008_receipts WHERE id=?",
                (event_id,),
            ).fetchone()
        if (stored is None or tuple(stored[1:]) != (scope_key(self.scope), self.basis)
                or json.loads(stored[0]) != ack):
            raise ValueError("CEE acknowledgement not confirmed by committed receipt")
        return ack

    def queue_resource(self, outbox, evidence, *, at, category, receipt):
        """Queue reference and sanitized typed evidence in the same CRO transaction."""
        from cee.store import digest

        identity = digest(evidence)
        if (self._contract.wire(evidence, identity) != self.scope or evidence["basis"] != self.basis
                or category != self._contract.CATEGORIES[evidence["kind"]]):
            raise ValueError("resource receipt outside enrolled scope")
        record = resource_record(self.scope, actor=self.identity,
                                 identity=digest(["cro-resource-detail", identity]), basis=self.basis,
                                 at=at, category=category, reference=evidence["evidence_ref"], receipt=receipt)
        return outbox.enqueue(evidence, typed=record)

    def accept_with_resource(self, event_id, evidence, record):
        """Commit each CEE record idempotently before returning the original acknowledgment."""
        from cee.intake import check_payload, receive
        from cee.store import digest
        from cee.trust import sign

        if (not isinstance(record, dict) or not isinstance(record.get("payload"), dict)
                or record.get("kind") != "resource" or record.get("actor") != self.identity
                or record.get("scope") != self.scope or record.get("basis") != self.basis
                or record.get("id") != digest(["cro-resource-detail", event_id])
                or record["payload"].get("reference") != evidence["evidence_ref"]
                or record["payload"].get("category") != self._contract.CATEGORIES.get(evidence["kind"])):
            raise ValueError("typed material does not bind its reference")
        check_payload("resource", record["payload"])
        ack = self.accept(event_id, evidence)
        if ack["status"] == "accepted":
            if not self.permitted() or self._opted_out():
                raise ValueError("typed receipt authority no longer available")
            signed = sign(record, self._credential)
            receive(self._registry, record, signed, self._credential)
        return ack

    def _opted_out(self):
        from cee.selective import opted_out

        with self._registry.connection() as db:
            return opted_out(db, self.scope)

    def deliver(self, outbox):
        if not self.permitted():
            return {"status": "deferred", "reason": "local_cee_authority_unavailable"}
        return outbox.deliver_one(self.scope["workspace"], self,
                                  authorize=lambda *_: self.permitted(), now=int(self._clock().timestamp()),
                                  enrollment=tuple(self.scope[key] for key in ("package", "skill", "version",
                                                                               "source_digest")) + (self.basis,))


def advisory(registry, signed, credential, *, scope, policy, basis, task_family, environment, facts):
    """Recheck a signed current reference on every read; never execute lesson text."""
    from cee import cro008, learning

    scope = _scope(scope)
    if (not isinstance(signed, dict) or not _matches(KEY, task_family) or not _matches(KEY, environment)
            or not isinstance(facts, list) or len(facts) > 32 or not all(_matches(KEY, item) for item in facts)
            or not isinstance(signed.get("envelope"), dict)):
        return {"status": "invalid_reference"}
    exact = {"task_family": task_family, "environment": environment, "facts": facts}
    if (signed.get("scope") != scope or signed.get("basis") != basis
            or signed.get("applicability") != exact):
        return {"status": "out_of_scope"}
    try:
        result = learning_reference(
            signed["envelope"], workspace=scope["workspace"], policy_sha256=policy,
            validate=lambda _: cro008.verify_reference(registry, signed, credential, scope=scope,
                                                      policy=policy, basis=basis),
        )
    except (ValueError, OSError):
        return {"status": "invalid_reference"}
    if result["status"] != "reference_available":
        return result
    try:
        selected = learning.guidance(registry, scope, basis=basis, limit=50, **exact)
        item = next((item for item in selected["guidance"] if item["lesson"] == result["lesson_ref"]), None)
        if item is None or not cro008.verify_reference(registry, signed, credential, scope=scope,
                                                       policy=policy, basis=basis):
            return {"status": "validation_required"}
    except (ValueError, OSError):
        return {"status": "invalid_reference"}
    return result | {"scope": scope, "cohort": basis, "applicability": exact,
                     "evidence_sha256": signed["envelope"]["evidence_sha256"], "policy_sha256": policy,
                     "validation": item["state"], "revision": item["revision"], "category": item["kind"],
                     "guidance_reference": item["guidance"], "authority_reference": item["authority_reference"],
                     "limitations": item.get("limitations"), "confidence": "unknown"}


def resource_record(scope, *, actor, identity, basis, at, category, reference, receipt, attestation=None):
    """Project only fields represented by CEE's existing resource schema."""
    from cee.intake import check_payload

    if not _matches(KEY, actor) or not _matches(KEY, identity) or basis not in BASES:
        raise ValueError("invalid resource evidence identity")
    usage = receipt.get("usage")
    keys = ("input_tokens", "cached_input_tokens", "output_tokens", "retrieved_bytes", "source_bytes", "elapsed_ms", "count")
    metrics = {key: usage[key] for key in keys if isinstance(usage, dict)
               and type(usage.get(key)) is int and 0 <= usage[key] <= 2**53}
    status = {"FAILED": "failed", "COMPLETED": "completed", "VERIFIED": "completed", "QUALITY_REJECTED": "completed",
              "SETTINGS_UNVERIFIED": "completed", "SETTINGS_MISMATCH": "unknown"}.get(receipt.get("status"), "unknown")
    payload = {"category": category, "reference": reference, "effective_model": None,
               "model_basis": "unknown", "execution_status": status, "task_result": "unknown",
               "quality_acceptance": "unknown", "metrics": metrics, "protocol": INBOUND}
    if attestation is not None:
        if not isinstance(attestation, dict) or set(attestation) != {"effective_model", "quality_reference"}:
            raise ValueError("unexpected resource attestation")
        model, quality = attestation["effective_model"], attestation["quality_reference"]
        if model is not None:
            if not _matches(KEY, model):
                raise ValueError("invalid effective model attestation")
            payload["effective_model"], payload["model_basis"] = model, "attested_effective"
        if quality is not None:
            if not _matches(KEY, quality):
                raise ValueError("invalid independent quality reference")
            payload["quality_acceptance"] = "reported"
    check_payload("resource", payload)
    return {"schema": "cee.evidence.v2", "scope": _scope(scope), "actor": actor, "id": identity,
            "basis": basis, "at": at, "kind": "resource", "payload": payload}


def submit_resource(peer, *, identity, at, category, reference, receipt, verify_attestation=None):
    """Use the existing signed CEE intake for typed observations. The caller supplies a stable ID."""
    from cee.intake import receive
    from cee.store import digest
    from cee.trust import sign

    if not peer.permitted() or peer._opted_out():
        return {"status": "deferred", "reason": "local_cee_authority_unavailable"}
    attestation = verify_attestation(peer.scope.copy(), identity, reference) if verify_attestation else None
    event = resource_record(peer.scope, actor=peer.identity, identity=identity, basis=peer.basis,
                            at=at, category=category, reference=reference, receipt=receipt, attestation=attestation)
    credential = peer._credential
    result = receive(peer._registry, event, sign(event, credential), credential)
    if attestation is not None and attestation["quality_reference"] is not None:
        quality_ref = attestation["quality_reference"]
        quality = resource_record(
            peer.scope, actor=peer.identity,
            identity=digest(["cro-quality-reference", identity, quality_ref]), basis=peer.basis,
            at=at, category="quality", reference=quality_ref, receipt={}, attestation=attestation,
        )
        result = result | {"quality_reference": receive(peer._registry, quality, sign(quality, credential), credential)}
    return result

def advisory_with_receipt(registry, signed, credential, *, outbox, occurrence, **scope):
    """Record only the outcome of the existing local advisory check."""
    outcome = advisory(registry, signed, credential, **scope)
    outbox.record_advisory_observation(occurrence, scope["basis"], outcome["status"])
    return outcome
