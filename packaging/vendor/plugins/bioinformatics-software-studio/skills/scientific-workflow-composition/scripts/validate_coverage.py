#!/usr/bin/env python3
"""Read-only coverage ledger validator: scoped measurement, not proof of a real execution."""
from __future__ import annotations
import argparse
import json
from pathlib import Path

P_STATES={'SUPPORTED','LIMITED_SCOPE','MISSING'}
C_STATES={'VALIDATED_REUSABLE','INTEGRATED_LIMITED_SCOPE','MISSING'}
G_STATES={'REAL_DATA_VALIDATED','STRUCTURAL_ONLY','NOT_TESTED'}

def word(x):return isinstance(x,str) and bool(x.strip())
def evidence(x):return isinstance(x,list) and bool(x) and all(word(v) for v in x)

def validate(data):
    errors=[]
    result={'status':'INVALID','note':'Declarations only: IDs/receipts are not verified against real outputs.'}
    if not isinstance(data,dict):return ['Coverage root must be an object'],result
    if data.get('schema_version')!=1 or type(data.get('schema_version')) is not int:
        errors.append('schema_version must be 1')
    scope=data.get('scope')
    if not isinstance(scope,dict):scope={};errors.append('scope must be object')
    for key in ('domain','selection_criteria','inventory_snapshot'):
        if not word(scope.get(key)):errors.append('scope.'+key+' required')
    ids={};scores={}
    for key,statuses,ok_state in [('reference_pipelines',P_STATES,'SUPPORTED'),('capabilities',C_STATES,'VALIDATED_REUSABLE')]:
        items=data.get(key)
        if not isinstance(items,list):items=[];errors.append(key+' must be array')
        found=set(); good=0
        for i,item in enumerate(items):
            label=f'{key}[{i}]'
            if not isinstance(item,dict):errors.append(label+' must be object');continue
            item_id=item.get('id')
            if not word(item_id) or item_id in found:errors.append(label+' id missing or duplicate');continue
            found.add(item_id)
            if item.get('status') not in statuses:errors.append(label+' status invalid')
            if item.get('status')==ok_state:
                if key=='reference_pipelines':
                    if not word(item.get('applicability_profile')):errors.append(label+' applicability_profile missing')
                    if not evidence(item.get('manual_execution_receipts')):errors.append(label+' manual execution evidence missing')
                    if not evidence(item.get('science_review_receipts')):errors.append(label+' scientific review evidence missing')
                else:
                    if not evidence(item.get('independent_invocation_receipts')):errors.append(label+' independent invocation evidence missing')
                    if not evidence(item.get('cross_pipeline_reuse_receipts')):errors.append(label+' cross-pipeline reuse evidence missing')
                good+=1
        ids[key]=found
        scores[key]={'validated':good,'denominator':len(found), 'fraction':(good/len(found) if found else None)}
    compositions=data.get('compositions')
    if not isinstance(compositions,list):compositions=[];errors.append('compositions must be array')
    found=set();good=0
    for i,item in enumerate(compositions):
        label=f'compositions[{i}]'
        if not isinstance(item,dict):errors.append(label+' must be object');continue
        cid=item.get('id')
        if not word(cid) or cid in found:errors.append(label+' id missing or duplicate');continue
        found.add(cid)
        status=item.get('status')
        if status not in G_STATES:errors.append(label+' status invalid')
        raw=item.get('capability_ids')
        if not isinstance(raw,list) or not all(word(x) for x in raw):raw=[];errors.append(label+' capability_ids invalid')
        for x in raw:
            if x not in ids.get('capabilities',set()):errors.append(label+' unknown capability '+x)
        if status=='REAL_DATA_VALIDATED':
            if len(set(raw))<2:errors.append(label+' needs at least two distinct capabilities')
            for k in ('manual_execution_receipts','science_review_receipts','source_diff_receipts'):
                if not evidence(item.get(k)):errors.append(label+' '+k+' required')
            good+=1
    scores['compositions']={'validated':good,'denominator':len(found), 'fraction':(good/len(found) if found else None)}
    result['coverage']=scores
    result['status']='INVALID' if errors else 'SCOPED_LEDGER_RECORDED'
    return errors,result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('manifest')
    a=p.parse_args()
    try: data=json.loads(Path(a.manifest).read_text(encoding='utf-8'))
    except (OSError,ValueError) as e:print('ERROR:',e);return 2
    errors,report=validate(data)
    print(json.dumps(report,indent=2))
    for e in errors:print('ERROR:',e)
    return 1 if errors else 0

if __name__=='__main__':raise SystemExit(main())
