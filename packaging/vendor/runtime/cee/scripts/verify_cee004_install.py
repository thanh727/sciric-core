"""Verify exact CEE-004 upgrade and rollback against disposable homes only."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cee import service, upgrade
from cee.registry import Registry
from cee.store import encode
from scripts import upgrade_cee002 as deployment
from scripts import verify_cee003
from scripts.upgrade_cee003 import ALL_HISTORY
from scripts.verify_runtime import inspect

BASELINE = "886b0c84cd0018b5c21f1ea084c6307b7dfca8ba"
VERSION = "0.1.4"
OLD = b"<!-- CEE-LAST managed block v3 -->"
NEW = b"<!-- CEE-LAST managed block v4 -->"
GATES = {"isolated_exact_archive"}
SCHEMA = "cee.004.isolated-verification"
TRACKED = ALL_HISTORY + ("plugin_projects","plugin_grants","plugin_checkpoints","plugin_owner_decisions",
                         "guidance_deliveries","guidance_applications")
OPTIONS = {"version":VERSION,"previous_marker":OLD,"candidate_marker":NEW,"tracked":TRACKED}
CRO = b"## CRO-FIRST Resource Policy\nUse cro:resource-director for eligible work.\n<!-- End CRO Observe managed instructions -->\n\n"


def exercise(prior, candidate, archive, inject, *, options=OPTIONS, baseline=BASELINE,
             prior_version='0.1.3', schema=SCHEMA, gates=GATES):
    with TemporaryDirectory(prefix="cee004-install-") as folder:
        root=Path(folder).resolve()
        policy=CRO+(prior/"policy/cee-last.md").read_bytes()
        codex,base,working,plist=verify_cee003.prepared(root,prior,policy)
        record={"version":prior_version,"commit":baseline,"manifest":upgrade.verify(upgrade.tree(working))[1]}
        (base/"deployment.json").write_text(encode(record))
        state=Registry(base)
        with state.connection() as db:
            db.execute("INSERT INTO plugin_projects VALUES ('retained-scope','retained-project')")
            db.execute("INSERT INTO guidance_deliveries VALUES ('existing','scope','controlled','project','session',?, ?,5,'{}')",
                       (service.now(), service.now()))
        prior_clients=[inspect(binary,codex,root,prior_version) for binary in (deployment.CLI,deployment.DESKTOP)]
        candidate_commit=json.loads((candidate/"RELEASE.json").read_bytes())["commit"]
        manifest=upgrade.verify(upgrade.tree(candidate))[1]
        proof=root/"isolated-preflight.json"
        proof.write_text(encode({"schema":schema,"manifest":manifest,"commit":candidate_commit,"baseline":baseline,
                                 "external_model_calls":0,"sha256":sha256(archive.read_bytes()).hexdigest(),
                                 "passed":sorted(gates)}))
        registered=True
        installed_clients=[]

        def scheduler(action,*args,check=True):
            nonlocal registered
            if action=="bootout":
                registered=False
            elif action=="bootstrap":
                registered=True
            status=1 if action=="print" and not registered else 0
            return subprocess.CompletedProcess(args,status,"","")

        def health(home,registry,release,version,*_args):
            if inject:
                raise RuntimeError("isolated CEE health failure")
            installed_clients.extend(inspect(binary,home,root,version) for binary in (deployment.CLI,deployment.DESKTOP))
            return {"runtime_discovery":installed_clients}

        with patch.object(Path,"home",return_value=root), patch.object(deployment,"launch",side_effect=scheduler), \
             patch.object(deployment,"characterize_cro",return_value=[b"unchanged CRO fixture"]), \
             patch.object(deployment,"_post_install",side_effect=health):
            if inject:
                try:
                    deployment.install(candidate,archive,manifest,proof,**options, prior_version=prior_version,
                                       baseline=baseline,gates=gates,preflight_schema=schema)
                except RuntimeError as error:
                    if str(error)!="isolated CEE health failure":
                        raise
                else:
                    raise AssertionError("injected failure did not fire")
            else:
                result=deployment.install(candidate,archive,manifest,proof,**options, prior_version=prior_version,
                                          baseline=baseline,gates=gates,preflight_schema=schema)
                assert result["version"]==options['version']
                assert result["continuity"]["guidance_deliveries"]==1
                assert deployment.manual_rollback(manifest,**options)["version"]==prior_version
        assert registered and (codex/"AGENTS.md").read_bytes()==policy
        assert json.loads((base/"deployment.json").read_bytes())["commit"]==baseline
        restored=[inspect(binary,codex,root,prior_version) for binary in (deployment.CLI,deployment.DESKTOP)]
        with state.connection() as db:
            assert db.execute("PRAGMA quick_check").fetchone()==("ok",)
            assert db.execute("SELECT state FROM lessons WHERE id='fixture-lesson'").fetchone()==("candidate",)
            assert db.execute("SELECT COUNT(*) FROM guidance_deliveries").fetchone()==(1,)
        return {"prior":prior_clients,"installed":installed_clients,"restored":restored,"failure_injected":inject,
                "registry_and_knowledge_preserved":True,"scheduler_simulated_without_live_launchd":True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("prior","candidate","archive"):
        parser.add_argument(name,type=Path)
    args=parser.parse_args()
    paths=[args.prior.resolve(strict=True),args.candidate.resolve(strict=True),args.archive.resolve(strict=True)]
    print(json.dumps({"isolated":[exercise(*paths,inject) for inject in (False,True)],
                      "external_model_calls":0},indent=2))


if __name__=="__main__":
    main()
