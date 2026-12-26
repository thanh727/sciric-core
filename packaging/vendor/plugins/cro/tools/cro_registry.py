"""Versioned local resource and performance evidence. No discovery requests."""

from collections import Counter, defaultdict
import json
from pathlib import Path
from statistics import median

from cro_context import nonnegative
from cro_observe_store import parse_time
from cro_routing import ADAPTERS, EFFORTS, _identifier, _identifiers, settings_contract

INTERFACES = ADAPTERS + ("existing_session","native_imagegen")
STATUSES = ("verified","discovered_unverified","configured_unavailable","deprecated","unsupported","unknown")
PROVENANCE = ("production","controlled","synthetic","historical","hypothesis")
METRICS = ("input_tokens","cached_input_tokens","uncached_input_tokens","output_tokens","reasoning_tokens",
           "tool_operations","retrieved_bytes","duration_ms","escalations","fallbacks","reworks","critical_defects")
LIMIT = 1024 * 1024


def _object(record, keys, label):
    if not isinstance(record,dict) or set(record)!=set(keys):
        raise ValueError(f"invalid {label} fields")


def resource_registry(record, as_of):
    _object(record,("schema","version","entries"),"resource registry")
    now = parse_time(as_of)
    if type(record["schema"]) is not int or record["schema"]!=2 or not now or not _identifier(record["version"]):
        raise ValueError("resource registry requires schema 2 and explicit observation timestamp")
    if not isinstance(record["entries"],list) or len(record["entries"])>256:
        raise ValueError("invalid resource list")
    rows = {}
    required = ("id","interface","runtime","runtime_version","status","observed_at","max_age_seconds","source",
      "authorized","environment","sensitivities","capabilities","input_modalities","output_modalities","tools",
      "model","efforts","context_window","independent_agent","cost","confidence")
    for entry in record["entries"]:
        _object(entry,required,"resource")
        ident=entry["id"]
        if not _identifier(ident) or ident in rows or entry["interface"] not in INTERFACES or entry["status"] not in STATUSES:
            raise ValueError("invalid or duplicate resource identification")
        if not _identifier(entry["environment"]) or any(entry[k] is not None and not _identifier(entry[k])
                    for k in ("runtime","runtime_version","model")):
            raise ValueError("invalid runtime, environment or model")
        if any(entry[k] is not None and not _identifiers(entry[k]) for k in
            ("sensitivities","capabilities","input_modalities","output_modalities","tools","efforts")):
            raise ValueError("invalid resource capability dimension")
        if entry["efforts"] is not None and not set(entry["efforts"]) <= set(EFFORTS):
            raise ValueError("unsupported reasoning metadata")
        if any(entry[k] is not None and type(entry[k]) is not bool for k in ("authorized","independent_agent")):
            raise ValueError("invalid resource authorization")
        if entry["source"] not in ("official","installed_schema","verified_local","explicit_owner","unknown"):
            raise ValueError("invalid resource evidence source")
        if entry["confidence"] not in ("high","limited","unknown") or (
            entry["context_window"] is not None and not nonnegative(entry["context_window"])):
            raise ValueError("invalid confidence or context window")
        if entry["cost"] is not None:
            _object(entry["cost"],("currency","unit","minor_units","source"),"cost provenance")
            cost=entry["cost"]
            if (not all(_identifier(cost[k]) for k in ("currency","unit","source")) or
               nonnegative(cost["minor_units"]) is None):
                raise ValueError("invalid cost metadata")
        seen=parse_time(entry["observed_at"])
        ttl=entry["max_age_seconds"]
        if type(ttl) is not int or not 1<=ttl<=31*86400 or (entry["observed_at"] is not None and seen is None):
            raise ValueError("invalid resource freshness")
        age=(now-seen).total_seconds() if seen else None
        status=entry["status"]
        if status=="verified":
            if age is None or age < 0 or entry["source"] not in ("verified_local","explicit_owner") or not (
                entry["runtime"] and entry["runtime_version"]
            ):
                status="discovered_unverified"
            elif age>ttl:
                status="stale"
        rows[ident]=entry | {"availability":status,"age_seconds":age}
    return {"schema":2,"version":record["version"],"resources":rows,
            "availability":dict(Counter(r["availability"] for r in rows.values())),"account_discovery_performed":False}


class LocalRegistryCache:
    """Cache the local file snapshot. Freshness is evaluated on each supplied timestamp."""

    def __init__(self):
        self.path = self.fingerprint = self.data = None

    def read(self, path, as_of):
        path=Path(path)
        if path.is_symlink() or not path.is_file():
            raise ValueError("resource snapshot must be a local regular file")
        info=path.stat()
        identity=(info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)
        if info.st_size>LIMIT:
            raise ValueError("resource snapshot is too large")
        if self.path!=path.resolve() or self.fingerprint!=identity:
            with path.open("rb") as file:
                raw=file.read(LIMIT+1)
            if len(raw)>LIMIT:
                raise ValueError("resource snapshot exceeds read limit")
            checked=json.loads(raw)
            result=resource_registry(checked,as_of)
            self.path,self.fingerprint,self.data=path.resolve(),identity,checked
            return result
        return resource_registry(self.data,as_of)


def performance_registry(record):
    _object(record,("schema","version","entries"),"performance registry")
    if type(record["schema"]) is not int or record["schema"]!=2 or not _identifier(record["version"]):
        raise ValueError("expected performance registry schema 2")
    if not isinstance(record["entries"],list) or len(record["entries"])>1024:
        raise ValueError("invalid performance evidence list")
    evidence={}
    for row in record["entries"]:
        keys=("id","package","resource","task","workload","rubric","runtime_version","capabilities","requested","effective",
              "provenance","evidence_reference","verified","independent_quality","owner_acceptance","completion","metrics")
        _object(row,keys,"performance evidence")
        if not all(_identifier(row[k]) for k in ("id","package","resource","task","workload","rubric","runtime_version",
                                                "evidence_reference")) or not _identifiers(row["capabilities"]):
            raise ValueError("invalid performance attribution")
        if (row["provenance"] not in PROVENANCE or type(row["verified"]) is not bool
                or row["independent_quality"] not in ("passed","failed","unknown")
                or row["owner_acceptance"] not in ("accepted","rejected","unknown")
                or row["completion"] not in ("completed","failed","partial","unknown")):
            raise ValueError("invalid evidence state")
        settings_contract(row["requested"])
        settings_contract(row["effective"])
        metrics=row["metrics"]
        if not isinstance(metrics,dict) or metrics.keys()-set(METRICS) or any(
                value is not None and nonnegative(value) is None for value in metrics.values()):
            raise ValueError("invalid performance metrics")
        if all(metrics.get(k) is not None for k in ("input_tokens","cached_input_tokens","uncached_input_tokens")) and (
                metrics["cached_input_tokens"]+metrics["uncached_input_tokens"]!=metrics["input_tokens"]):
            raise ValueError("contradictory input counters")
        if row["id"] in evidence and evidence[row["id"]]!=row:
            raise ValueError("conflicting performance evidence identifier")
        evidence[row["id"]]=row
    return list(evidence.values())


def accepted_production(row, *, non_model=False):
    quality = (row["provenance"]=="production" and row["verified"] and row["independent_quality"]=="passed"
               and row["owner_acceptance"]=="accepted" and row["completion"]=="completed"
               and row["metrics"].get("critical_defects")==0)
    if non_model and row["requested"] is None and row["effective"] is None:
        return quality
    actual=row["effective"]
    return (quality and actual is not None and actual["model"] is not None and actual["reasoning"] is not None
            and row["requested"]==actual)


def compare_performance(record):
    groups=defaultdict(list)
    for row in performance_registry(record):
        key=(row["provenance"],row["package"],row["task"],row["workload"],row["rubric"],row["runtime_version"],
             row["resource"],tuple(sorted(row["effective"].items())) if row["effective"] else ())
        groups[key].append(row)
    result=[]
    for key,rows in sorted(groups.items(),key=lambda pair:repr(pair[0])):
        accepted=[r for r in rows if accepted_production(r)]
        metrics={}
        for metric in METRICS:
            values=[r["metrics"][metric] for r in accepted if r["metrics"].get(metric) is not None]
            metrics[metric]={"median":median(values) if values else None,
                             "range":[min(values),max(values)] if values else None,"n":len(values)}
        result.append(dict(zip(("provenance","package","task","workload","rubric","runtime_version","resource"),key[:7]))
                     | {"effective":dict(key[7]) or None,"observed":len(rows),"quality_gated_production":len(accepted),
                        "estimate":metrics,"ranking":None})
    return {"schema":2,"registry_version":record["version"],"cohorts":result,"cost":None,"provider_quota":None}
