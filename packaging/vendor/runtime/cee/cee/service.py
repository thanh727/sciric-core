"""Independent local polling, learner and reports. No model or app-server calls."""

from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from collections import Counter
import fcntl
import json
import os
import sqlite3
from time import perf_counter, process_time
from zoneinfo import ZoneInfo

from . import cro
from .intake import drain_signed
from .event_report import report as event_report
from .plugin_report import report as plugin_report
from .learning import process
from .store import encode, now, utc

ZONE=ZoneInfo("Asia/Saigon")
REPORT_SCHEMA="cee.daily.v1"


def atomic(path,data):
    with NamedTemporaryFile(dir=path.parent,prefix=".cee-",delete=False) as file:
        temp=Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.replace(temp,path)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def lock(registry,name):
    flags=os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK
    fd=os.open(registry.directory/name,flags,0o600)
    with os.fdopen(fd,"rb") as file:
        fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def _set(db,key,val):
    db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)",(key,encode(val)))


def get(db,key,default=None):
    row=db.execute("SELECT value FROM controls WHERE name=?",(key,)).fetchone()
    return json.loads(row[0]) if row else default


def control(registry, name, value):
    if (name=="paused" and type(value) is not bool) or (name=="retention_days" and (
        type(value) is not int or not 7<=value<=365)) or name not in ("paused","retention_days"):
        raise ValueError("invalid service control")
    with registry.connection() as db:
        _set(db,name,value)
    return {name:value}


def health(registry):
    with registry.connection() as db:
        return {"integrity":db.execute("PRAGMA quick_check").fetchone()[0],"paused":get(db,"paused",False),
                "last_tick":get(db,"last_tick"),"retention_days":get(db,"retention_days",30),
                "scheduled_report_verification":get(db,"expected_report"),
                "sources":db.execute("SELECT count(*) FROM enrollments").fetchone()[0],
                "learning_cursor":(db.execute("SELECT seq FROM learning_cursor WHERE name='lessons'").fetchone() or (0,))[0]}


def daily(db, day):
    from .topics import daily_counts
    left=datetime.combine(day,time.min,ZONE)
    start=utc(left.isoformat()); end=utc((left+timedelta(days=1)).isoformat())
    groups={}
    for kind,basis,count in db.execute("SELECT kind,basis,count(*) FROM evidence WHERE at>=? AND at<? GROUP BY kind,basis",(start,end)):
        groups.setdefault(basis,{})[kind]=count
    def history(table, field):
        result={}
        for basis,state,count in db.execute(
            f"""SELECT l.basis,h.{field},count(*) FROM {table} h JOIN lessons l ON l.id=h.id
                 WHERE h.at>=? AND h.at<? GROUP BY l.basis,h.{field}""",(start,end)
        ):
            result.setdefault(basis,{})[state]=count
        return result
    return dict(schema=REPORT_SCHEMA,day=day.isoformat(),timezone="Asia/Saigon",evidence=groups,
                lessons=history("lesson_history","event"),capabilities=history("capability_history","state"),
                selective_learning=event_report(db,start,end),
                production_learning=plugin_report(db,start,end),
                skill_evolution=daily_counts(db,start,end),
                verified_package_upgrades=db.execute("""SELECT count(*) FROM upgrades WHERE at>=? AND at<?
                                                           AND stage='activated'""",(start,end)).fetchone()[0],
                scope="retained_minimized_metadata",
                independent_review_coverage="only_explicit_attestations",universal_adoption=None)


def publish_report(registry, day):
    with registry.connection() as db:
        report=daily(db,day)
    folder=registry.directory/"reports"
    folder.mkdir(mode=0o700,exist_ok=True)
    if folder.is_symlink() or folder.stat().st_mode & 0o077:
        raise ValueError("report folder must be owner-only")
    atomic(folder/(day.isoformat()+".json"),(json.dumps(report,indent=2,sort_keys=True)+"\n").encode())
    return report


def expect_report(registry,day):
    target=day.isoformat()
    with registry.connection() as db:
        _set(db,"expected_report",{"day":target,"cutoff":"00:05 Asia/Saigon","status":"pending"})
    return {"day":target,"status":"pending"}


def _verify_expected(registry,cutoff):
    from hashlib import sha256
    with registry.connection() as db:
        planned=get(db,"expected_report")
        if not planned or planned["status"]=="verified" or planned["day"]>cutoff.isoformat():
            return
        path=registry.directory/"reports"/(planned["day"]+".json")
        if not path.is_file():
            return
        data=path.read_bytes()
        value=json.loads(data)
        if (value.get("day")==planned["day"] and value.get("timezone")=="Asia/Saigon"
            and value.get("production_learning",{}).get("schema")=="cee.production-report.v1"):
            _set(db,"expected_report",planned|{"status":"verified","sha256":sha256(data).hexdigest(),"verified_at":now()})


def tick(registry, at=None):
    wall,cpu=perf_counter(),process_time()
    current=(at or datetime.now(ZONE)).astimezone(ZONE)
    try:
        with lock(registry,"collector.lock"):
            return _tick(registry,current,wall,cpu)
    except BlockingIOError:
        return {"status":"busy"}


def _tick(registry,current,wall,cpu):
    with registry.connection() as db:
        if get(db,"paused",False):
            return {"status":"paused"}
        sources=db.execute("""SELECT id,kind,json_extract(options,'$.scheduled_key') FROM enrollments
                           WHERE kind='cro' OR (kind='spool' AND json_extract(options,'$.scheduled_key') IS NOT NULL)
                           ORDER BY id""").fetchall()
        last=get(db,"last_report")
        retention=get(db,"retention_days",30)
    counts=Counter()
    failures=0
    for source,kind,key in sources:
        try:
            result=cro.poll(registry,source,current) if kind=="cro" else drain_signed(registry,source,key)
            counts.update({k:v for k,v in result.items() if type(v) is int})
        except (OSError,ValueError,sqlite3.Error,TypeError,KeyError):
            failures+=1
    learning=process(registry)
    from .orchestration import step
    evolution=step(registry)
    report_ms=0
    reports=0
    cutoff=current.date()-timedelta(days=1 if (current.hour,current.minute)>=(0,5) else 2)
    # Keep report publication independent of temporary intake or producer data gaps.
    first=max(cutoff-timedelta(days=6),date.fromisoformat(last)+timedelta(days=1)) if last else cutoff
    report_start=perf_counter()
    while first<=cutoff:
        publish_report(registry,first)
        with registry.connection() as db:
            _set(db,"last_report",first.isoformat())
        reports+=1
        first+=timedelta(days=1)
    _verify_expected(registry,cutoff)
    report_ms=round((perf_counter()-report_start)*1000,3)
    with registry.connection() as db:
        lower=utc((current-timedelta(days=retention)).isoformat())
        # Retain the append-only audit, deduplication and approvals.
        purged=db.execute("""DELETE FROM evidence WHERE at<? AND seq<=(SELECT seq FROM learning_cursor WHERE name='lessons')
                          AND kind IN ('lifecycle','resource','eligibility_coverage')""",(lower,)).rowcount
        db.execute("DELETE FROM selective_decisions WHERE lesson IS NULL AND outcome LIKE 'SKIP_%' AND at<?",(lower,))
        result={"status":"degraded" if failures else "ok","at":current.isoformat(),"sources":len(sources),
                "source_errors":failures,"recorded":counts["recorded"],"learning":learning,"reports":reports,
                "evolution_stage":evolution["stage"],"history_discovery":{"stage":"targeted_only"},
                "purged_operational_events":purged,"reporting_ms":report_ms,
                "wall_ms":round((perf_counter()-wall)*1000,3),"cpu_ms":round((process_time()-cpu)*1000,3)}
        from .runtime import VERSION
        result["collector_version"]=VERSION
        _set(db,"last_tick",result)
    return result
