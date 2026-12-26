#!/usr/bin/env python3
"""Check structure/honesty of five simulated novice evaluations, not human or scientific validity."""
from __future__ import annotations
import csv
import json
import sys
from pathlib import Path

FIELDS=['id','reviewer','pipeline','task','severity','category','observation_type','title','steps_to_reproduce','expected','actual','evidence','proposed_fix','acceptance_criteria','status']
IDS={f'U{i:02d}' for i in range(1,6)}
REQUIRED=['00_PROTOCOL_AND_BASELINE.md','01_OWNER_SUMMARY_VI.md','02_CONSOLIDATED_FINDINGS_VI.md','03_CODEX_REMEDIATION_BACKLOG_EN.md','04_INTEGRITY_POSTFLIGHT.md','panel_manifest.json','findings.csv']

def validate(path:Path):
    path=path.resolve(); errors=[]; warnings=[]
    for rel in REQUIRED+[f'reviews/{i}.md' for i in sorted(IDS)]:
        f=path/rel
        if not f.is_file() or not f.stat().st_size: errors.append('Missing or empty: '+rel)
    m={}
    if (path/'panel_manifest.json').is_file():
        try:m=json.loads((path/'panel_manifest.json').read_text(encoding='utf-8'))
        except (ValueError,OSError) as exc:errors.append('Invalid manifest: '+str(exc))
    assignments={}
    if m:
        if m.get('panel_type')!='AI_SIMULATED_UNDERGRAD_NONCODERS' or m.get('actual_human_participants')!=0:errors.append('Must label simulated reviewers and zero humans')
        if m.get('local_ai') not in ('OFF','NOT_APPLICABLE'):errors.append('Local AI must be OFF or NOT_APPLICABLE')
        if m.get('library_isolation') not in ('VERIFIED_COPY','READ_ONLY_ONLY','NOT_ESTABLISHED'):errors.append('Unknown library isolation')
        if m.get('library_isolation')!='VERIFIED_COPY':warnings.append('State-changing tests require a verified disposable library copy')
        students=m.get('students')
        if not isinstance(students,list) or len(students)!=5:errors.append('Exactly five students required')
        else:
            assignments={x.get('id'):x.get('pipeline') for x in students if isinstance(x,dict)}
            if set(assignments)!=IDS:errors.append('IDs must be U01 through U05, unique')
            if len(set(assignments.values()))!=5 or any(not v for v in assignments.values()):errors.append('Each reviewer needs a distinct pipeline')
            for x in students:
                if x.get('session_status') not in ('COMPLETED','PARTIAL','FAIL','BLOCKED','NOT_TESTED'):errors.append(f"Invalid status for {x.get('id')}")
                if x.get('review')!=f"reviews/{x.get('id')}.md":errors.append(f"Incorrect review path for {x.get('id')}")
                if not x.get('domain') or not x.get('task'):errors.append(f"Domain or task missing for {x.get('id')}")
    csvp=path/'findings.csv'
    if csvp.is_file():
        try:
            with csvp.open(newline='',encoding='utf-8') as fp:
                r=csv.DictReader(fp)
                if r.fieldnames!=FIELDS:errors.append('Incorrect finding CSV headers')
                seen=set()
                for n,row in enumerate(r,start=2):
                    if None in row:errors.append(f'Malformed row {n}');continue
                    if not row.get('id') or row['id'] in seen:errors.append(f'Blank/duplicate issue ID row {n}')
                    seen.add(row.get('id'))
                    if row.get('reviewer') not in IDS:errors.append(f'Unknown reviewer row {n}')
                    elif assignments and row.get('pipeline')!=assignments.get(row['reviewer']):errors.append(f'Wrong pipeline row {n}')
                    if row.get('severity') not in ('P0','P1','P2','P3') or row.get('observation_type') not in ('OBSERVED','INFERRED','NOT_TESTED'):errors.append(f'Invalid labels row {n}')
                    if row.get('observation_type')=='OBSERVED':
                        rel=row.get('evidence',''); proof=(path/rel).resolve()
                        if not rel or not proof.is_relative_to(path) or not proof.is_file():errors.append(f'Observed issue without evidence row {n}')
        except (OSError,csv.Error) as exc:errors.append('Cannot parse findings.csv: '+str(exc))
    return errors,warnings

if __name__=='__main__':
    if len(sys.argv)!=2:raise SystemExit('Usage: validate_panel.py <report-dir>')
    err,warn=validate(Path(sys.argv[1]))
    for x in warn:print('WARN:',x)
    for x in err:print('ERROR:',x)
    print('PANEL_STRUCTURE_PASS' if not err else 'PANEL_STRUCTURE_FAIL')
    raise SystemExit(1 if err else 0)
