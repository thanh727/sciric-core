"""Exact candidate checks and local in-place upgrade for CEE 0.1.3."""

import argparse
import json
from pathlib import Path

from cee import service
from scripts.upgrade_cee002 import TRACKED, install, manual_rollback

BASELINE="2edf836fe6099fed77a0e52a5634afafa1cf44e6"
OLD=b"<!-- CEE-LAST managed block v2 -->"
NEW=b"<!-- CEE-LAST managed block v3 -->"
SCHEMA="cee.003.preflight.v1"
GATES={"baseline","full_archive_suite","plugin_attribution","authorized_feedback","sciric_com_pilot",
       "revision_novelty","bounded_guidance","global_policy","skill_governance","cro017","cro008",
       "production_reporting","matched_benchmark","schema_migration","isolated_upgrade",
       "failure_recovery","exact_package","privacy"}
ALL_HISTORY=TRACKED+("selective_decisions","selective_cursors","selective_material","selective_targets",
    "selective_constraints","selective_reviews","workspace_optouts","artifact_versions","artifact_events",
    "artifact_lessons","improvement_plans","cro008_receipts","exchange_outbox","exchange_peers",
    "artifact_pending")
PARAMS={"version":"0.1.3","previous_marker":OLD,"candidate_marker":NEW,"tracked":ALL_HISTORY}


def post(state,working,report):
    if report.get("production_learning",{}).get("schema")!="cee.production-report.v1":
        raise ValueError("production reporting schema unavailable after upgrade")
    if not (working/"adapters/sciric_com.py").is_file():
        raise ValueError("staged COM bridge missing from exact installed release")
    from cee.plugin_events import resolve
    import json
    scope=json.loads((state.directory/"cro-scope.json").read_text())
    unavailable=resolve(state,scope,"verification","verification","verification","fixture","offline",[])
    if unavailable["coverage"]!="plugin_project_not_enrolled" or unavailable["delivery"] is not None:
        raise ValueError("unenrolled foreground access was not refused")
    planned=service.expect_report(state,service.datetime.now(service.ZONE).date())
    return {"com_feedback_adapter":"staged","foreground_access_requires_enrollment":True,
            "next_daily_verification":planned}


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
    with service.lock(LocalState(),"cee-upgrade.lock"):
        if args.rollback:
            result=manual_rollback(args.manifest,**PARAMS)
        else:
            if not all((args.candidate,args.archive,args.preflight)):
                parser.error("the exact verified package and preflight record are required")
            result=install(args.candidate.resolve(strict=True),args.archive,args.manifest,args.preflight,
                           **PARAMS,prior_version="0.1.2",baseline=BASELINE,gates=GATES,
                           preflight_schema=SCHEMA,post_check=post)
    print(json.dumps(result,sort_keys=True))


if __name__=="__main__":
    main()
