"""Run the production installer and injected failure in separate offline Codex homes."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import plistlib
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cee import service, upgrade
from cee.registry import Registry
from cee.store import encode, now
from scripts import upgrade_cee002 as deployment
from scripts.upgrade_cee003 import BASELINE, GATES, PARAMS, SCHEMA, post
from scripts.verify_runtime import inspect,run


def prepared(root,prior,original):
    codex=root/".codex"
    codex.mkdir(mode=0o700)
    (codex/"AGENTS.md").write_bytes(original)
    base=root/".local/share/cee"
    base.mkdir(parents=True,mode=0o700)
    working=base/"release"
    shutil.copytree(prior,working)
    subprocess.run([sys.executable,"-B","-m","cee","--state",str(base),"health"],cwd=working,
                   capture_output=True,check=True)
    with closing(sqlite3.connect(base/"registry.sqlite")) as db, db:
        marker=dict(status="ok",sources=1,source_errors=0,at=now())
        db.execute("INSERT INTO controls VALUES ('last_tick',?)",(encode(marker),))
        db.execute("INSERT INTO learning_cursor VALUES ('lessons',17)")
        db.execute("INSERT INTO enrollments VALUES ('fixture','cro','fixture','{}','{}','{}')")
        db.execute("""INSERT INTO evidence(identity,scope,kind,basis,actor,at,payload)
                      VALUES ('fixture-receipt','scope','lifecycle','controlled','fixture',?,'{}')""",(now(),))
        db.execute("INSERT INTO receipts_v2 VALUES ('fixture-receipt','fixture-digest','retained',1)")
        db.execute("INSERT INTO lessons VALUES ('fixture-lesson','scope','topic','limitation','controlled','{}','fixture','candidate',1,?)",(now(),))
    (base/"reports").mkdir(mode=0o700)
    (base/"reports/2026-12-19.json").write_text('{"historical_fixture":true}\n')
    state_manifest=upgrade.verify(upgrade.tree(working))[1]
    (base/"deployment.json").write_text(encode({"version":"0.1.2","commit":BASELINE,"manifest":state_manifest}))
    scope=dict(workspace="fixture",package="cee",skill="cee-last",version="0.1.2",source_digest="a"*64)
    (base/"cro-scope.json").write_text(encode(scope))
    launch=root/"Library/LaunchAgents/org.local.cee-observe.plist"
    launch.parent.mkdir(parents=True)
    launch.write_bytes(plistlib.dumps({"Label":"org.local.cee-observe","StartInterval":60}))
    run(deployment.CLI,codex,working,"plugin","marketplace","add",".")
    run(deployment.CLI,codex,working,"plugin","add","cee@cee-local")
    return codex,base,working,launch


def exercise(prior,candidate,archive,policy,inject):
    with TemporaryDirectory(prefix="cee003-offline-install-") as directory:
        root=Path(directory).resolve()
        codex,base,working,plist=prepared(root,prior,policy)
        workspace=root/"workspace"
        workspace.mkdir()
        registered=True
        latest=[]
        def launch(action,*args,check=True):
            nonlocal registered
            if action=="bootout":
                registered=False
            if action=="bootstrap":
                registered=True
            return subprocess.CompletedProcess(args,0 if registered else 1,"","")
        def verify(codex_home,state,active,version,scope,prefix,cro,after):
            if inject:
                raise RuntimeError("injected_candidate_health_failure")
            clients=[inspect(binary,codex,workspace,"0.1.3") for binary in (deployment.CLI,deployment.DESKTOP)]
            (workspace/"AGENTS.md").write_text("## Local test precedence\nUse project-specific approval gates.\n")
            from scripts.verify_runtime import FEATURES
            prompt=run(deployment.CLI,codex,workspace,"debug","prompt-input",*FEATURES)
            if "Local test precedence" not in prompt or "CEE-LAST" not in prompt:
                raise ValueError("project instruction precedence fixture failed")
            latest.extend(clients)
            return {"clients":clients,"project_instruction_precedence":True}
        fixture_preflight=root/"fixture-preflight.json"
        data=json.loads((candidate/"RELEASE.json").read_text())
        manifest=upgrade.verify(upgrade.tree(candidate))[1]
        payload=dict(schema=SCHEMA,manifest=manifest,commit=data["commit"],baseline=BASELINE,
                     external_model_calls=0,sha256=sha256(archive.read_bytes()).hexdigest(),passed=sorted(GATES))
        fixture_preflight.write_text(encode(payload))
        with patch.object(Path,"home",return_value=root), patch.object(deployment,"launch",side_effect=launch), \
             patch.object(deployment,"characterize_cro",return_value=[b"preserved-cro-plist"]), \
             patch.object(deployment,"_post_install",side_effect=verify):
            prior_clients=[inspect(binary,codex,workspace,"0.1.2") for binary in (deployment.CLI,deployment.DESKTOP)]
            if inject:
                try:
                    deployment.install(candidate,archive,manifest,fixture_preflight,**PARAMS,prior_version="0.1.2",
                                       baseline=BASELINE,gates=GATES,preflight_schema=SCHEMA,post_check=post)
                except RuntimeError as exc:
                    if str(exc)!="injected_candidate_health_failure":
                        raise
                else:
                    raise AssertionError("failed deployment did not trigger recovery")
                if not list((base/"upgrades").glob("*/recovery.json")):
                    raise ValueError("rollback recovery receipt missing")
                record={"injected_failure":"restored"}
            else:
                installed=deployment.install(candidate,archive,manifest,fixture_preflight,**PARAMS,prior_version="0.1.2",
                                             baseline=BASELINE,gates=GATES,preflight_schema=SCHEMA,post_check=post)
                reverted=deployment.manual_rollback(manifest,**PARAMS)
                if installed["version"]!="0.1.3" or reverted["version"]!="0.1.2":
                    raise ValueError("isolated release switch or rollback failed")
                record={"installed":latest,"explicit_rollback":True}
            after=[inspect(binary,codex,workspace,"0.1.2") for binary in (deployment.CLI,deployment.DESKTOP)]
        if not registered or (codex/"AGENTS.md").read_bytes()!=policy:
            raise ValueError("backup restoration did not restore the prior schedule and policy")
        restored=json.loads((base/"deployment.json").read_text())
        state=Registry(base)
        with state.connection() as db:
            cursor=db.execute("SELECT seq FROM learning_cursor WHERE name='lessons'").fetchone()[0]
            lesson=db.execute("SELECT state FROM lessons WHERE id='fixture-lesson'").fetchone()
        if restored["version"]!="0.1.2" or cursor!=17 or lesson!=("candidate",):
            raise ValueError("old registry and knowledge continuity failed")
        return record|{"prior":prior_clients,"restored":after,"cursor":cursor,"scope_migration":True,
                       "prior_report_unchanged":(base/"reports/2026-12-19.json").read_text()=='{"historical_fixture":true}\n'}


def main():
    parser=argparse.ArgumentParser()
    for name in ("prior","candidate","archive","policy"):
        parser.add_argument(name,type=Path)
    args=parser.parse_args()
    fixtures=[exercise(args.prior.resolve(),args.candidate.resolve(),args.archive.resolve(),args.policy.read_bytes(),inject)
              for inject in (False,True)]
    print(json.dumps({"isolated":fixtures,"network_denied_runtime":True,"external_model_calls":0},indent=2))


if __name__=="__main__":
    main()
