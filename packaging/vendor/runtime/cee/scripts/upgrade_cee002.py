"""Candidate-bound CEE 0.1.1 to 0.1.2 upgrade using the existing local schedule."""

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from cee import service, upgrade
from cee.registry import Registry
from cee.store import encode, utc
from scripts.deploy_macos import CLI, DESKTOP, LABEL, _config, _post_install, characterize_cro, domain, launch, normalized
from scripts.verify_runtime import inspect, run

BASELINE="419af27ce86e501305e491e597e1a5ece0769a5c"
GATES={"baseline_preserved","regressions","eligible_fast_paths","actual_skill_usage","novelty_recurrence",
       "owner_revision","scope_version","immediate_guidance","unresolved_corrections","history_continuity",
       "protected_packages","cro_interop","global_policies","privacy_authorization","matched_benchmark",
       "isolated_upgrade_rollback","exact_release"}
OLD_START=b"<!-- CEE-LAST managed block v1 -->"
NEW_START=b"<!-- CEE-LAST managed block v2 -->"
END=b"<!-- End CEE-LAST managed block -->"
TRACKED=("receipts","cursors","evidence","receipts_v2","lessons","lesson_sources","lesson_history",
         "capabilities","capability_history","producers","enrollments","learning_cursor","upgrades")


def replace_policy(original,new,*,previous_marker=OLD_START,candidate_marker=NEW_START):
    if original.count(previous_marker)!=1 or original.count(END)!=1 or candidate_marker in original:
        raise ValueError("expected one previous CEE-LAST block")
    if not new.startswith(candidate_marker) or new.count(END)!=1 or not new.rstrip().endswith(END):
        raise ValueError("expected one candidate CEE-LAST block")
    left,tail=original.split(previous_marker,1)
    state,right=tail.split(END,1)
    if b"## CEE-LAST" not in state or b"<!-- End CRO Observe managed instructions -->" not in left:
        raise ValueError("existing global instruction boundary is not recognized")
    return left+new.rstrip(b"\r\n")+right


def gate(candidate,archive,provided,record,*,version="0.1.2",baseline=BASELINE,gates=GATES,
         preflight_schema="cee.002.preflight.v1"):
    manifest,identity=upgrade.verify(upgrade.tree(candidate))
    release=json.loads((candidate/"RELEASE.json").read_text())
    proof=json.loads(record.read_text())
    if (identity!=provided or manifest["version"]!=version or manifest["package"]!="cee"
        or proof.get("schema")!=preflight_schema or proof.get("manifest")!=identity
        or proof.get("commit")!=release["commit"] or proof.get("external_model_calls")!=0
        or proof.get("baseline")!=baseline or set(proof.get("passed",()))!=gates
        or not archive.is_file() or archive.stat().st_size>20*1024*1024
        or proof.get("sha256")!=hashlib.sha256(archive.read_bytes()).hexdigest()):
        raise ValueError("exact CEE preflight evidence is incomplete")
    from zipfile import ZipFile
    with ZipFile(archive) as zipped:
        files=upgrade.tree(candidate)
        names=zipped.namelist()
        if len(names)!=len(set(names)) or set(names)!=set(files) or any(zipped.read(name)!=value for name,value in files.items()):
            raise ValueError("candidate files are different from the verified ZIP")
    return release,identity


def backup_registry(state,path):
    path.touch(mode=0o600,exist_ok=False)
    with state.connection() as live, closing(sqlite3.connect(path)) as backup:
        live.backup(backup)
        if backup.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
            raise ValueError("registry backup failed integrity check")


def verify_registry(state,backup,*,tracked=TRACKED):
    continuity={}
    with state.connection() as db:
        db.execute("ATTACH DATABASE ? AS prior",(backup.as_uri()+"?mode=ro&immutable=1",))
        if db.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
            raise ValueError("active CEE registry integrity failed")
        prior_tables={row[0] for row in db.execute("SELECT name FROM prior.sqlite_master WHERE type='table'")}
        for table in tracked:
            if table not in prior_tables:
                continue
            columns={"enrollments":"id,kind,path,scope,options","receipts_v2":"identity,payload_digest,seq",
                     "learning_cursor":"name"}.get(table,"*")
            if db.execute(f"SELECT 1 FROM (SELECT {columns} FROM prior.{table} EXCEPT SELECT {columns} FROM main.{table}) LIMIT 1").fetchone():
                raise ValueError("CEE evidence continuity check failed: "+table)
            continuity[table]=db.execute(f"SELECT count(*) FROM prior.{table}").fetchone()[0]
        if db.execute("""SELECT 1 FROM prior.learning_cursor b JOIN main.learning_cursor a ON a.name=b.name
                        WHERE a.seq<b.seq LIMIT 1""").fetchone():
            raise ValueError("CEE learning cursor moved backwards")
    return continuity


def register(binary,home,release):
    # Explicitly replace only this plugin; keep CEE's marketplace path stable.
    run(binary,home,release,"plugin","remove","cee@cee-local")
    run(binary,home,release,"plugin","add","cee@cee-local")


def inspect_clients(home,version):
    result=[]
    with TemporaryDirectory(prefix="cee002-live-probe-") as temp:
        for binary in (CLI,DESKTOP):
            result.append(inspect(binary,home,Path(temp).resolve(),version))
    return result


def stop():
    target=f"{domain()}/{LABEL}"
    launch("bootout",target,check=False)
    if launch("print",target,check=False).returncode==0:
        raise RuntimeError("CEE schedule did not stop cleanly")


def restore(state,home,backup,plist,new_policy,*,version="0.1.2",tracked=TRACKED):
    current=state.directory/"release"
    saved=backup/"prior-release"
    old_marker=json.loads((backup/"deployment.json").read_text())
    stop()
    if saved.is_dir():
        if current.exists():
            current.rename(backup/"failed-release")
        saved.rename(current)
    if upgrade.verify(upgrade.tree(current))[1]!=old_marker["manifest"]:
        raise ValueError("rollback release does not match prior deployment")
    agent=(backup/"launch-agent.plist").read_bytes()
    config=(backup/"config.toml").read_bytes()
    original=(backup/"AGENTS.md").read_bytes()
    active_policy=(home/"AGENTS.md").read_bytes()
    if active_policy not in (new_policy,original):
        raise ValueError("concurrent global policy edit requires scoped manual recovery")
    if active_policy!=original:
        service.atomic(home/"AGENTS.md",original)
    service.atomic(home/"config.toml",config)
    candidate_cache=home/"plugins/cache/cee-local/cee"/version
    if candidate_cache.exists():
        destination=backup/"prior-candidate-cache"
        if destination.exists():
            raise ValueError("unexpected duplicate rollback cache")
        candidate_cache.rename(destination)
    cache=home/"plugins/cache/cee-local/cee"/old_marker["version"]
    if not cache.exists():
        cache.parent.mkdir(parents=True,exist_ok=True)
        shutil.copytree(backup/"prior-cache",cache)
    service.atomic(plist,agent)
    service.atomic(state.directory/"deployment.json",encode(old_marker).encode())
    launch("bootstrap",domain(),plist)
    clients=inspect_clients(home,old_marker["version"])
    continuity=verify_registry(state,backup/"registry.sqlite",tracked=tracked)
    if not (home/"AGENTS.md").read_bytes()==original or not clients or not characterize_cro():
        raise ValueError("rollback verification failed")
    return {"status":"rolled_back","version":old_marker["version"],"continuity":continuity}


def install(candidate,archive,manifest,preflight,*,version="0.1.2",prior_version="0.1.1",baseline=BASELINE,
            gates=GATES,preflight_schema="cee.002.preflight.v1",previous_marker=OLD_START,candidate_marker=NEW_START,
            tracked=TRACKED,post_check=None):
    release,identity=gate(candidate,archive,manifest,preflight,version=version,baseline=baseline,gates=gates,
                          preflight_schema=preflight_schema)
    home=Path.home()/".codex"
    state=Registry(Path.home()/".local/share/cee")
    marker_path=state.directory/"deployment.json"
    previous=json.loads(marker_path.read_text())
    if previous.get("version")!=prior_version or previous.get("commit")!=baseline:
        raise ValueError("active release differs from the verified baseline")
    if (home/"AGENTS.override.md").exists():
        raise ValueError("global override needs policy review")
    previous_config=(home/"config.toml").read_bytes()
    cro_before=characterize_cro()
    old_policy=(home/"AGENTS.md").read_bytes()
    new_policy=replace_policy(old_policy,(candidate/"policy/cee-last.md").read_bytes(),previous_marker=previous_marker,candidate_marker=candidate_marker)
    plist=Path.home()/"Library/LaunchAgents"/(LABEL+".plist")
    previous_plist=plist.read_bytes()
    working=state.directory/"release"
    if upgrade.verify(upgrade.tree(working))[1]!=previous["manifest"]:
        raise ValueError("active release manifest differs from registry")
    state_before=service.health(state)
    if state_before["paused"] or state_before["integrity"]!="ok" or state_before["last_tick"]["status"]!="ok":
        raise ValueError("healthy unpaused CEE baseline required")
    history=state.directory/"upgrades"
    history.mkdir(mode=0o700,exist_ok=True)
    import uuid
    backup=history/("cee"+version.replace(".","")+"-"+uuid.uuid4().hex)
    backup.mkdir(mode=0o700)
    staged=backup/"candidate"
    shutil.copytree(candidate,staged)
    if upgrade.verify(upgrade.tree(staged))[1]!=identity:
        raise ValueError("staged CEE checksum mismatch")
    reports=state.directory/"reports"
    saved_reports={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in reports.glob("*.json")}
    for name,data in (("AGENTS.md",old_policy),("config.toml",previous_config),("deployment.json",encode(previous).encode()),
                      ("launch-agent.plist",previous_plist),("reports.json",encode(saved_reports).encode())):
        service.atomic(backup/name,data)
    cache=home/"plugins/cache/cee-local/cee"/previous["version"]
    shutil.copytree(cache,backup/"prior-cache")
    backup_registry(state,backup/"registry.sqlite")
    import tomllib
    service.atomic(backup/"pending-transaction.json",encode({"manifest":identity,"commit":release["commit"]}).encode())
    try:
        stop()
        working.rename(backup/"prior-release")
        staged.rename(working)
        if (home/"AGENTS.md").read_bytes()!=old_policy:
            raise ValueError("global policy changed during deployment")
        register(CLI,home,working)
        if not cache.exists():
            shutil.copytree(backup/"prior-cache",cache)
        if normalized(_config(home))!=normalized(tomllib.loads(previous_config.decode())):
            raise ValueError("configuration outside the CEE entry changed")
        service.atomic(home/"AGENTS.md",new_policy)
        after=utc(service.datetime.now(service.ZONE).isoformat())
        launch("bootstrap",domain(),plist)
        verified=_post_install(home,state,working,version,state.directory/"cro-scope.json",
                               old_policy.split(previous_marker,1)[0],cro_before,after)
        continuity=verify_registry(state,backup/"registry.sqlite",tracked=tracked)
        for name,previous_hash in saved_reports.items():
            if hashlib.sha256((reports/name).read_bytes()).hexdigest()!=previous_hash:
                raise ValueError("historical daily report changed")
        with state.connection() as db:
            payload=service.daily(db,service.datetime.now(service.ZONE).date())
        if payload["selective_learning"]["schema"]!="cee.event-report.v1":
            raise ValueError("selective reporting failed")
        if plist.read_bytes()!=previous_plist or not (home/"AGENTS.md").read_bytes()==new_policy:
            raise ValueError("CEE schedule or effective instructions changed unexpectedly")
        if post_check:
            verified|=post_check(state,working,payload)
        upgrade._journal(state,identity,"cee","activated")
        marker=release|{"manifest":identity,"package":"cee","target":"global","verified":verified,"continuity":continuity,
                        "rollback":str(backup),"schedule_preserved":True}
        service.atomic(marker_path,encode(marker).encode())
        (backup/"pending-transaction.json").unlink()
        return marker
    except Exception:
        result=restore(state,home,backup,plist,new_policy,version=version,tracked=tracked)
        upgrade._journal(state,identity,"cee","rolled_back")
        service.atomic(backup/"recovery.json",encode(result).encode())
        raise


def manual_rollback(manifest,*,version="0.1.2",previous_marker=OLD_START,candidate_marker=NEW_START,tracked=TRACKED):
    home=Path.home()/".codex"
    state=Registry(Path.home()/".local/share/cee")
    current=json.loads((state.directory/"deployment.json").read_text())
    if current["version"]!=version or not manifest or current["manifest"]!=manifest:
        raise ValueError("rollback requires the exact active CEE manifest")
    backup=Path(current["rollback"])
    if backup.parent!=state.directory/"upgrades" or backup.is_symlink():
        raise ValueError("rollback directory is outside the local CEE upgrade journal")
    old=(backup/"AGENTS.md").read_bytes()
    active_policy=replace_policy(old,(state.directory/"release/policy/cee-last.md").read_bytes(),previous_marker=previous_marker,candidate_marker=candidate_marker)
    plist=Path.home()/"Library/LaunchAgents"/(LABEL+".plist")
    result=restore(state,home,backup,plist,active_policy,version=version,tracked=tracked)
    upgrade._journal(state,manifest,"cee","rolled_back")
    service.atomic(backup/"recovery.json",encode(result).encode())
    return result


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--rollback",action="store_true")
    parser.add_argument("--candidate",type=Path)
    parser.add_argument("--archive",type=Path)
    parser.add_argument("--manifest",required=True)
    parser.add_argument("--preflight",type=Path)
    args=parser.parse_args()
    class LocalState:
        directory=Path.home()/".local/share/cee"
    with service.lock(LocalState(),"cee002-upgrade.lock"):
        if args.rollback:
            result=manual_rollback(args.manifest)
        else:
            if not all((args.candidate,args.archive,args.preflight)):
                parser.error("upgrade requires an exact candidate, ZIP and preflight record")
            result=install(args.candidate.resolve(strict=True),args.archive,args.manifest,args.preflight)
    print(json.dumps(result,sort_keys=True))


if __name__=="__main__":
    main()
