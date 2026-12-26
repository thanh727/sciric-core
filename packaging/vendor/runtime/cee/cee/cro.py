"""Passive, enrolled consumption of CRO's minimized SQLite observations."""

from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import hmac
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from .intake import check_payload, private_file
from .store import digest, encode, identifier, scope_key
from .trust import append

ZONE=ZoneInfo("Asia/Saigon")
KINDS=("turn","session_start","skill_read","skill_listed","compaction","cro")
AUTHORITY="cro-index-adapter"
HEX=set("0123456789abcdef")


def _opaque(value):
    return isinstance(value,str) and 16<=len(value)<=64 and all(c in HEX for c in value)


def _source(path):
    handle,info=private_file(path)
    handle.close()
    return info


def _key(database):
    stream,_=private_file(database.parent/"key")
    with stream:
        key=stream.read(33)
    if len(key)!=32:
        raise ValueError("unsupported CRO source key")
    return key


def project_key(key, workspace):
    return hmac.new(key,("project\0"+str(workspace)).encode("utf-8","surrogatepass"),hashlib.sha256).hexdigest()[:32]


def enroll_cro(registry, name, database, workspace, scope, *, excluded_paths=()):
    """Enroll one exact workspace against a known, local, owner-operated CRO store."""
    if not identifier(name) or not isinstance(scope,dict):
        raise ValueError("invalid CRO enrollment")
    serialized=scope_key(scope)
    workspace=Path(workspace).resolve(strict=True)
    if not workspace.is_dir() or workspace==Path.home() or workspace==Path("/") or any(
        part in (".git",".codex",".ssh",".aws",".gnupg") for part in workspace.parts
    ) or any(workspace.is_relative_to(Path(path).resolve()) for path in excluded_paths):
        raise ValueError("workspace is excluded or outside a specific enrollment")
    database=Path(database).absolute()
    info=_source(database)
    secret=_key(database)
    options={"project":project_key(secret,workspace),"file":[info.st_dev,info.st_ino],
             "key_fingerprint":hashlib.sha256(secret).hexdigest(),"adapter":"cro.observe.v1"}
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("""SELECT 1 FROM enrollments WHERE kind='cro' AND path=?
                         AND json_extract(options,'$.project')=?""",(str(database),options["project"])).fetchone():
            raise ValueError("workspace is already enrolled for this producer")
        db.execute("INSERT INTO enrollments VALUES (?,?,?,?,?,?)",
                   (name,"cro",str(database),serialized,encode(options),"{}"))
    return {"status":"enrolled","source":name,"adapter":options["adapter"]}


def _lift(row):
    data=json.loads(row["data"])
    if not isinstance(data,dict):
        return None
    if row["kind"]=="turn":
        status=data.get("status")
        allowed={"running":"started","completed":"completed","failed":"failed","interrupted":"interrupted"}
        if not isinstance(status,str) or status not in allowed or not _opaque(row["turn"]) or not _opaque(row["session"]):
            return None
        return "lifecycle", {"session":row["session"],"task":row["turn"],"runtime_status":allowed[status],
                             "task_result":"unknown","quality_acceptance":"unknown","skill_usage":"unknown","skill_reference":None}
    if row["kind"] in ("session_start","skill_read","skill_listed"):
        if not _opaque(row["session"]):
            return None
        skill={"skill_read":"loaded","skill_listed":"listed"}.get(row["kind"],"unknown")
        return "lifecycle", {"session":row["session"],"task":"session","runtime_status":
            "started" if row["kind"]=="session_start" else "unknown","task_result":"unknown",
            "quality_acceptance":"unknown","skill_usage":skill,"skill_reference":
            "cro-resource-director" if skill!="unknown" else None}
    category="context" if row["kind"]=="compaction" else "routing" if data.get("command")=="route-advice" else "retrieval"
    facts={}
    for label,field in (("retrieved_bytes","output_bytes"),("source_bytes","source_bytes")):
        if type(data.get(field)) is int and 0<=data[field]<=2**53:
            facts[label]=data[field]
    if type(data.get("duration_ms")) in (int,float) and 0<=data["duration_ms"]<=2**53:
        facts["elapsed_ms"]=round(data["duration_ms"])
    execution_status="unknown"
    if row["kind"]=="cro" and type(data.get("exit")) is int:
        execution_status="completed" if data["exit"]==0 else "failed"
    return "resource",dict(category=category,reference=row["identity"],effective_model=None,task_result="unknown",
                           quality_acceptance="unknown",metrics=facts,protocol="cro.observe.v1",
                           execution_status=execution_status,model_basis="unknown")


def poll(registry, name, at, limit=256):
    if at.tzinfo is None or type(limit) is not int or not 1<=limit<=512:
        raise ValueError("invalid bounded collection window")
    local=at.astimezone(ZONE)
    with registry.connection() as target:
        target.execute("BEGIN IMMEDIATE")
        source=target.execute("SELECT path,scope,options,checkpoint FROM enrollments WHERE id=? AND kind='cro'",(name,)).fetchone()
        if not source:
            raise ValueError("CRO observation source is not enrolled")
        database=Path(source[0])
        scope, options, mark=map(json.loads,source[1:])
        from .selective import opted_out
        if opted_out(target,scope):
            return dict(read=0,recorded=0,resumed=0,skipped=0,bounded_batch=limit,route="workspace_opted_out",pending=False)
        stat=_source(database)
        if ([stat.st_dev,stat.st_ino]!=options["file"] or
            hashlib.sha256(_key(database)).hexdigest()!=options.get("key_fingerprint")):
            raise ValueError("CRO database identity changed. Re-enroll the source after verifying restoration")
        cursor_date=(local.date()-timedelta(days=1)).isoformat()
        if mark.get("day")!=cursor_date or (not mark.get("pending") and mark.get("laps",0)>=6):
            # Reset to the bounded recent day only. Stable identities reconcile
            # late inserts and changed report ordering without reading rollouts.
            mark={"day":cursor_date,"at":cursor_date+"T00:00:00+07:00","id":"","laps":0}
        read=recorded=resumed=skipped=0
        uri=database.as_uri()+"?mode=ro"
        with closing(sqlite3.connect(uri,uri=True,timeout=4)) as db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if db.execute("PRAGMA user_version").fetchone()[0]!=1:
                raise ValueError("unsupported CRO observation store")
            sql="""SELECT identity,at,kind,session,turn,data FROM events WHERE day>=? AND project=?
                     AND (at,identity)>(?,?) AND at<? AND kind IN (?,?,?,?,?,?)
                     ORDER BY at,identity LIMIT ?"""
            for row in db.execute(sql,(cursor_date,options["project"],mark["at"],mark["id"],
                                       local.isoformat(),*KINDS,limit)):
                mark.update(at=row["at"],id=row["identity"])
                read+=1
                if not _opaque(row["identity"]):
                    skipped+=1
                    continue
                projected=_lift(row)
                if projected is None:
                    skipped+=1
                    continue
                kind,payload=projected
                enrollment_actor=AUTHORITY+"."+name
                record=dict(schema="cee.evidence.v2",actor=enrollment_actor,id=row["identity"],kind=kind,scope=scope,
                            basis="observed",at=row["at"],payload=payload)
                check_payload(kind,payload)
                identity=digest(["cro.observe.v1",options["project"],row["identity"]])
                result=append(target,record,identity=identity)
                recorded+=result["status"]=="recorded"
                if kind=="lifecycle" and identifier(payload["session"]) and payload["runtime_status"] in ("started","interrupted"):
                    key="interruption."+digest([scope,payload["session"]])
                    previous=target.execute("SELECT value FROM controls WHERE name=?",(key,)).fetchone()
                    if payload["runtime_status"]=="interrupted":
                        if not previous or json.loads(previous[0])["at"]<row["at"]:
                            target.execute("INSERT OR REPLACE INTO controls VALUES (?,?)",
                                           (key,encode({"at":row["at"],"active":True})))
                    elif previous:
                        interruption=json.loads(previous[0])
                        if interruption["active"] and interruption["at"]<row["at"]:
                            new=record|{"payload":payload|{"runtime_status":"resumed"}}
                            resumed+=append(target,new,identity=digest([identity,"resumed"]))["status"]=="recorded"
                            target.execute("UPDATE controls SET value=? WHERE name=?",
                                           (encode({"at":row["at"],"active":False}),key))
        mark["pending"]=read==limit
        mark["laps"]=mark.get("laps",0)+int(read<limit)
        target.execute("UPDATE enrollments SET checkpoint=? WHERE id=?",(encode(mark),name))
    return dict(read=read,recorded=recorded,resumed=resumed,skipped=skipped,bounded_batch=limit,
                route="enrolled_cro_index",pending=mark["pending"])
