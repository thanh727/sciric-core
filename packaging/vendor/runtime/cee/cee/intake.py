"""Typed signed intake and a bounded append-only producer spool."""

from pathlib import Path
import hashlib
import hmac
import json
import os
import stat

from .store import BASIS, KINDS, SHA, digest, encode, identifier, scope_key
from .trust import _read_key, append, authenticate

VIEWS={"retrieval","context","routing","effective_model","execution","quality","resources","rework","regression"}
TERMINAL={"completed","failed","interrupted","resumed","closed","started","unknown"}
KEYS={"schema","producer","scope","path","credential","max_batch"}
LIMIT=8192


def fixed(payload, keys):
    if not isinstance(payload,dict) or set(payload)!=set(keys):
        raise ValueError("unexpected evidence fields")


def check_payload(kind, p):
    if kind in ("plugin_observe","plugin_review","plugin_owner"):
        from .plugin_events import validate
        validate(p,kind)
    elif kind in ("patch_candidate","patch_review"):
        from .patches import validate
        validate(kind,p)
    elif kind in ("selective_event","owner_event"):
        from .selective import validate
        validate(p,kind)
    elif kind=="improvement_plan":
        from .improvement import validate
        validate(p)
    elif kind=="review_event":
        from .review import validate
        validate(p)
    elif kind in ("artifact_observation","artifact_review","artifact_feedback"):
        from .revision import validate
        validate(p,{"artifact_observation":"observer","artifact_review":"reviewer","artifact_feedback":"owner"}[kind])
    elif kind=="candidate":
        fixed(p,("topic","category","finding","guidance","applicability","authority"))
        if not all(identifier(p[k]) for k in ("topic","finding","guidance","authority")) or p["category"] not in KINDS:
            raise ValueError("invalid material lesson")
        a=p["applicability"]
        fixed(a,("task_family","environment","requires"))
        if not identifier(a["task_family"]) or not identifier(a["environment"]) or not isinstance(a["requires"],list) or (
            len(a["requires"])>16 or not all(identifier(i) for i in a["requires"]) or len(set(a["requires"]))!=len(a["requires"])):
            raise ValueError("invalid lesson applicability")
    elif kind in ("validate","reject_validation","approve_policy","reject_policy","recurrence"):
        fixed(p,("lesson","revision","reference"))
        if not all(identifier(p[k]) for k in ("lesson","reference")) or type(p["revision"]) is not int or p["revision"]<1:
            raise ValueError("invalid lesson decision")
    elif kind=="lifecycle":
        fixed(p,("session","task","runtime_status","task_result","quality_acceptance","skill_usage","skill_reference"))
        if not all(identifier(p[k]) for k in ("session","task")) or p["runtime_status"] not in TERMINAL:
            raise ValueError("invalid lifecycle")
        if p["task_result"] not in ("success","failure","unknown") or p["quality_acceptance"]!="unknown":
            raise ValueError("observer cannot grant independent quality acceptance")
        if p["skill_usage"] not in ("unknown","observed_record","loaded","listed","used") or (
            p["skill_usage"]=="used" and not identifier(p["skill_reference"])):
            raise ValueError("verified usage reference required")
        if p["skill_reference"] is not None and not identifier(p["skill_reference"]):
            raise ValueError("invalid skill evidence reference")
    elif kind=="resource":
        required={"category","reference","effective_model","task_result","quality_acceptance","metrics","protocol"}
        if not isinstance(p,dict) or not required<=p.keys() or p.keys()-required-{"execution_status","model_basis"}:
            raise ValueError("unexpected resource evidence fields")
        if p["category"] not in VIEWS or not identifier(p["reference"]) or p["protocol"] not in (
            "cee.cro.exchange.v1","cro.evolution.v1","cro.observe.v1","cro.cee.outbox.v1"):
            raise ValueError("invalid resource evidence")
        if (p.get("execution_status","unknown") not in ("failed","completed","unknown")
            or p.get("model_basis","unknown") not in ("unknown","reported","attested_effective")
            or (p["effective_model"] is not None and (not identifier(p["effective_model"])
                or p.get("model_basis") not in ("reported","attested_effective")))):
            raise ValueError("invalid execution or effective model evidence")
        if p["task_result"] not in ("success","failure","unknown") or p["quality_acceptance"] not in ("unknown","reported"):
            raise ValueError("invalid source outcome claims")
        fields={"input_tokens","cached_input_tokens","output_tokens","retrieved_bytes","source_bytes","elapsed_ms","count"}
        m=p["metrics"]
        if not isinstance(m,dict) or m.keys()-fields or any(v is not None and (
                type(v) is not int or not 0<=v<=2**53) for v in m.values()):
            raise ValueError("invalid resource counters")
    elif kind in ("approve_upgrade","approve_rollback"):
        fixed(p,("package","version","manifest","target","approval_reference"))
        if not all(identifier(p[k]) for k in ("package","version","target","approval_reference")) or (
            not isinstance(p["manifest"],str) or not SHA.fullmatch(p["manifest"])):
            raise ValueError("invalid deployment approval")
    elif kind=="accept_package":
        fixed(p,("package","version","manifest","target","reference","gates"))
        if (not all(identifier(p[k]) for k in ("package","version","target","reference"))
            or not isinstance(p["manifest"],str) or not SHA.fullmatch(p["manifest"])
            or not isinstance(p["gates"],list) or not 1<=len(p["gates"])<=48
            or not all(identifier(gate) for gate in p["gates"]) or len(set(p["gates"]))!=len(p["gates"])):
            raise ValueError("invalid package regression acceptance")
    elif kind=="exchange_ack":
        fixed(p,("delivery","acknowledgement"))
        if not identifier(p["delivery"]) or p["acknowledgement"] not in ("accepted","deferred","duplicate","rejected"):
            raise ValueError("invalid exchange acknowledgement")
    elif kind in ("advance_capability","accept_regression"):
        from .capability import capability_payload
        capability_payload(p)
    else:
        raise ValueError("unrecognized evidence action")


def receive(registry, record, signature, credential):
    secret=_read_key(credential)
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        authenticate(db,record,signature,secret)
        check_payload(record["kind"],record["payload"])
        from .selective import opted_out
        if record["kind"] in ("selective_event","owner_event","review_event","artifact_observation","artifact_review","artifact_feedback","improvement_plan") and opted_out(db,record["scope"]):
            return {"status":"workspace_opted_out"}
        from .plugin_events import ROLES, authorize
        if record["kind"] in ROLES:
            if opted_out(db,record["scope"]):
                return {"status":"workspace_opted_out"}
            authorize(db,record)
        return append(db,record)


def private_file(path):
    if Path(path).resolve(strict=True)!=Path(path).absolute():
        raise ValueError("source must be an exact local file path")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    stream=os.fdopen(fd,"rb")
    info=os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_nlink!=1:
        stream.close()
        raise ValueError("source must be an owner-only regular file")
    return stream,info


def enroll_spool(registry, name, path, actor, scope, *, scheduled_key=None):
    if not identifier(name) or not identifier(actor):
        raise ValueError("invalid source identity")
    stream, info=private_file(Path(path).absolute())
    stream.close()
    if scheduled_key is not None:
        scheduled_key=str(Path(scheduled_key).absolute())
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        producer=db.execute("SELECT role,scope,active,key_hash FROM producers WHERE id=?",(actor,)).fetchone()
        if producer is None or producer[:3]!=("observer",scope_key(scope),1):
            raise ValueError("spool requires a matching active producer enrollment")
        if scheduled_key and not hmac.compare_digest(hashlib.sha256(_read_key(scheduled_key)).hexdigest(),producer[3]):
            raise ValueError("scheduled credential does not match the observer")
        options={"actor":actor,"device":info.st_dev,"inode":info.st_ino,"scheduled_key":scheduled_key}
        db.execute("INSERT INTO enrollments VALUES (?,?,?,?,?,?)",
                   (name,"spool",str(Path(path).absolute()),scope_key(scope),encode(options),"{}"))
    return {"status":"enrolled","source":name}


def drain_signed(registry, name, credential, limit=128):
    if type(limit) is not int or not 1<=limit<=512:
        raise ValueError("invalid bounded spool batch")
    secret=_read_key(credential)
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT path,options,checkpoint,scope FROM enrollments WHERE id=? AND kind='spool'",(name,)).fetchone()
        if row is None:
            raise ValueError("producer spool is not enrolled")
        options=json.loads(row[1])
        if isinstance(options,list):
            actor,device,inode=options
        else:
            actor,device,inode=(options[name] for name in ("actor","device","inode"))
        checkpoint=json.loads(row[2])
        from .selective import opted_out
        disabled=opted_out(db,json.loads(row[3]))
        offset=checkpoint.get("position",0)
        stream,info=private_file(row[0])
        with stream:
            if (info.st_dev,info.st_ino)!=(device,inode) or offset>info.st_size:
                raise ValueError("source changed or was truncated")
            stream.seek(offset)
            count,new=0,0
            for _ in range(limit):
                raw=stream.readline(LIMIT+1)
                if len(raw)>LIMIT:
                    raise ValueError("oversized producer delivery")
                if not raw.endswith(b"\n"):
                    break
                line=json.loads(raw)
                fixed(line,("envelope","signature"))
                record=line["envelope"]
                if not isinstance(record,dict) or record.get("actor")!=actor:
                    raise ValueError("spool actor does not match enrollment")
                authenticate(db,record,line["signature"],secret)
                check_payload(record["kind"],record["payload"])
                if not disabled:
                    from .plugin_events import ROLES,authorize
                    if record["kind"] in ROLES:
                        authorize(db,record)
                    new+=append(db,record)["status"]=="recorded"
                count+=1
                offset=stream.tell()
        if count:
            db.execute("UPDATE enrollments SET checkpoint=? WHERE id=?",(encode({"position":offset}),name))
    return {"read":count,"recorded":new,"position":offset}
