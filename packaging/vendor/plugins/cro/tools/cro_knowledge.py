"""Additive, local knowledge records and durable observation history."""

from datetime import date
import json
import math
import re
from uuid import uuid4

KINDS = ("observed_finding", "confirmed_defect", "verified_pattern", "benchmark_result",
         "runtime_limitation", "rejected_approach", "resolved_improvement", "development_opportunity")
STATES = ("owner_review", "investigating", "confirmed", "dismissed", "resolved")
CONFIDENCE = ("unknown", "low", "medium", "high")
TRANSITIONS = {
    "owner_review": {"investigating", "confirmed", "dismissed"},
    "investigating": {"owner_review", "confirmed", "dismissed"},
    "confirmed": {"investigating", "resolved", "dismissed"},
    "dismissed": {"owner_review"},
    "resolved": {"owner_review"},
}
IMPACT_KEYS = {"source_bytes", "retrieved_bytes", "elapsed_ms", "operations", "observations",
               "diagnostic_count", "input_tokens", "output_tokens", "evidence_matches"}
VERSION = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}\Z")
LESSON_ID = re.compile(r"[a-z][a-z0-9-]{2,47}\Z")
DDL = (
    """CREATE TABLE IF NOT EXISTS knowledge (
       id TEXT PRIMARY KEY, data TEXT NOT NULL) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS knowledge_observations (
       id TEXT NOT NULL, day TEXT NOT NULL, frequency INTEGER NOT NULL, metrics TEXT NOT NULL,
       PRIMARY KEY(id,day)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS knowledge_actions (
       seq INTEGER PRIMARY KEY, id TEXT NOT NULL, day TEXT NOT NULL, status TEXT NOT NULL,
       verification TEXT NOT NULL, fixed_version TEXT)""",
)


def encoded(value):
    return json.dumps(value, allow_nan=False, ensure_ascii=True, separators=(",", ":"))


def observations(db, day, records, *, version="0.1.4"):
    for name, (count, details) in records.items():
        ident = "finding-" + name
        if not count:
            db.execute("DELETE FROM knowledge_observations WHERE id=? AND day=?", (ident, day))
            continue
        row = {
            "kind": "observed_finding", "discovery_source": "daily_observer",
            "affected_versions": [version] if version else [], "category": "codex_runtime",
            "status": "owner_review", "confidence": "unknown", "verification": "observed",
            "evidence_references": [name], "measured_impact": None,
            "suspected_impact": None, "recommended_action": None, "fixed_version": None,
        }
        db.execute("INSERT OR IGNORE INTO knowledge VALUES (?,?)", (ident, encoded(row)))
        current = json.loads(db.execute("SELECT data FROM knowledge WHERE id=?", (ident,)).fetchone()[0])
        if version and version not in current["affected_versions"]:
            current["affected_versions"].append(version)
            db.execute("UPDATE knowledge SET data=? WHERE id=?", (encoded(current), ident))
        # Auto findings only retain numeric evidence. No project pseudonyms,
        # local references or report contents are copied into long-lived state.
        metrics = {k: v for k, v in details.items() if type(v) is int and v >= 0}
        db.execute("INSERT OR REPLACE INTO knowledge_observations VALUES (?,?,?,?)",
                   (ident, day, count, encoded(metrics)))


def migrate(db):
    """Populate independent tables while preserving the v1 rollback ABI."""
    for statement in DDL:
        db.execute(statement)
    for row in db.execute("SELECT finding_id, day, frequency, evidence FROM findings"):
        observations(db, row["day"], {row["finding_id"]: (row["frequency"], json.loads(row["evidence"]))},
                     version="0.1.3")
    for row in db.execute("SELECT key,value FROM settings WHERE key LIKE 'triage:%'"):
        ident = "finding-" + row["key"].removeprefix("triage:")
        record = db.execute("SELECT data FROM knowledge WHERE id=?", (ident,)).fetchone()
        if record is None:
            continue
        triage = json.loads(row["value"])
        data = json.loads(record["data"])
        data["affected_versions"] = ["0.1.3"]
        status = triage.get("status")
        if status in STATES:
            data["status"] = status
        data["legacy_triage"] = True
        db.execute("UPDATE knowledge SET data=? WHERE id=?", (encoded(data), ident))
    db.execute("INSERT INTO settings VALUES ('knowledge_schema', '1')")


def _text(value, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError("knowledge text must be 1..512 characters")
    return value


def lesson_identifier(lesson):
    keys = {"key", "discovered_on", "reproducibility", "verification_criteria", "priority"}
    if not isinstance(lesson, dict) or set(lesson) != keys:
        raise ValueError("invalid lesson fields")
    key = lesson["key"]
    if not isinstance(key, str) or not LESSON_ID.fullmatch(key):
        raise ValueError("invalid lesson key")
    discovered = lesson["discovered_on"]
    if not isinstance(discovered, str) or date.fromisoformat(discovered).isoformat() != discovered:
        raise ValueError("lesson discovery date must be YYYY-MM-DD")
    if lesson["reproducibility"] not in ("reproduced", "partially_reproduced", "not_yet_reproduced"):
        raise ValueError("invalid lesson reproducibility")
    _text(lesson["verification_criteria"])
    priority = lesson["priority"]
    if (not isinstance(priority, dict) or set(priority) != {"impact", "effort", "risk"}
            or any(type(value) is not int or not 0 <= value <= 3 for value in priority.values())):
        raise ValueError("lesson priority scores must be integers from 0 through 3")
    return "lesson-" + key


def create(db, record, day):
    keys = {"kind", "discovery_source", "affected_versions", "category", "evidence_references",
            "confidence", "measured_impact", "suspected_impact", "recommended_action"}
    if not isinstance(record, dict) or set(record) - {"lesson"} != keys:
        raise ValueError("invalid knowledge record fields")
    if record["kind"] not in KINDS or record["confidence"] not in CONFIDENCE:
        raise ValueError("invalid knowledge classification")
    refs, versions = record["evidence_references"], record["affected_versions"]
    if not isinstance(refs, list) or not 1 <= len(refs) <= 8:
        raise ValueError("provide 1..8 local evidence references")
    for reference in refs:
        _text(reference)
    if not isinstance(versions, list) or not 1 <= len(versions) <= 8 or any(
            not isinstance(v, str) or not VERSION.fullmatch(v) for v in versions):
        raise ValueError("invalid affected versions")
    for field in ("discovery_source", "category", "recommended_action"):
        _text(record[field])
    _text(record["suspected_impact"], optional=True)
    impact = record["measured_impact"]
    if impact is not None and (not isinstance(impact, dict) or impact.keys() - IMPACT_KEYS or
            any(type(value) not in (int, float) or not 0 <= value <= 2**53-1 or not math.isfinite(value)
                for value in impact.values())):
        raise ValueError("invalid measured impact metrics")
    ident = lesson_identifier(record["lesson"]) if "lesson" in record else "kb-" + uuid4().hex
    existing = db.execute("SELECT data FROM knowledge WHERE id=?", (ident,)).fetchone()
    if existing:
        current = json.loads(existing["data"])
        if all(current.get(key) == value for key, value in record.items()):
            return ident
        raise ValueError("lesson key already has different evidence")
    data = record | {"status": "owner_review", "verification": "unverified", "fixed_version": None,
                    "created": day}
    db.execute("INSERT INTO knowledge VALUES (?,?)", (ident, encoded(data)))
    return ident


def transition(db, ident, status, day, fixed_version=None):
    if status not in STATES:
        raise ValueError("invalid knowledge status")
    row = db.execute("SELECT data FROM knowledge WHERE id=?", (ident,)).fetchone()
    if row is None:
        raise ValueError("unknown knowledge record")
    data = json.loads(row["data"])
    if status == data["status"] and fixed_version is None:
        return data
    if status not in TRANSITIONS[data["status"]]:
        raise ValueError("invalid knowledge transition")
    if fixed_version is not None and (status != "resolved" or not VERSION.fullmatch(fixed_version)):
        raise ValueError("fixed version requires a resolved record")
    data.update(status=status, fixed_version=fixed_version,
                verification="owner_verified" if status in ("confirmed", "resolved") else (
                    "dismissed" if status == "dismissed" else "unverified"))
    db.execute("UPDATE knowledge SET data=? WHERE id=?", (encoded(data), ident))
    db.execute("""INSERT INTO knowledge_actions(id,day,status,verification,fixed_version)
                  VALUES (?,?,?,?,?)""", (ident, day, status, data["verification"], fixed_version))
    return data


def _listing(db, day=None):
    # On-demand listing includes owner fields. Daily reports filter by vetted
    # lifecycle metadata, retaining operational details only in private files.
    where = "WHERE day<=?" if day else ""
    values = (day,) if day else ()
    history = {r["id"]: r for r in db.execute(
        "SELECT id,min(day) first,max(day) last,sum(frequency) recurrence "
        "FROM knowledge_observations " + where + " GROUP BY id", values)}
    actions = {}
    for row in db.execute("SELECT id,day,status,verification,fixed_version FROM knowledge_actions " + where + " ORDER BY seq", values):
        actions[row["id"]] = dict(row)
    for row in db.execute("SELECT id,data FROM knowledge ORDER BY id"):
        ident, data = row["id"], json.loads(row["data"])
        obs, action = history.get(ident), actions.get(ident)
        if day and (data.get("created", day) > day or (not obs and not action and "created" not in data)):
            continue
        if day and not action and not data.get("legacy_triage"):
            data = data | {"status": "owner_review", "fixed_version": None,
                           "verification": "observed" if obs else "unverified"}
        if day and action:
            data = data | {key: action[key] for key in ("status", "verification", "fixed_version")}
        yield dict(id=ident, first_seen=obs["first"] if obs else data.get("created"),
                   last_seen=obs["last"] if obs else data.get("created"), recurrence=obs["recurrence"] if obs else 0,
                   last_action=action, **data)


def list_records(db, *, minimized=False, day=None):
    records = list(_listing(db, day))
    if not minimized:
        return records
    fields = ("id", "kind", "first_seen", "last_seen", "recurrence", "affected_versions",
              "confidence", "verification", "status", "fixed_version", "measured_impact")
    # Public export requires an owner-verified lifecycle state. Freeform
    # evidence references, categories, recommendations and prose stay local.
    return [{k: r[k] for k in fields} for r in records
            if r["status"] in ("confirmed", "resolved") and r["verification"] == "owner_verified"]


def daily_knowledge(db, day):
    result = {name: [] for name in ("new", "recurring", "confirmed", "resolved", "proposed")}
    for r in _listing(db, day):
        ident = r["id"]
        evidence = dict(id=ident, kind=r["kind"], status=r["status"], recurrence=r["recurrence"],
                        fixed_version=r["fixed_version"])
        if r["first_seen"] == day:
            result["new"].append(evidence)
        elif r["last_seen"] == day:
            result["recurring"].append(evidence)
        if r["status"] == "confirmed":
            result["confirmed"].append(evidence)
        if r["status"] == "resolved" and r["last_action"] and r["last_action"]["day"] == day:
            result["resolved"].append(evidence)
        if r["status"] in ("owner_review", "investigating"):
            result["proposed"].append(evidence)
    result["proposed"].sort(key=lambda r: (-r["recurrence"], r["id"]))
    return result
