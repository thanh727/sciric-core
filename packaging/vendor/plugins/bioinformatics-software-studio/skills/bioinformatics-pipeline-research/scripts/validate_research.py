#!/usr/bin/env python3
"""Read-only structural gate for a finite, evidence-anchored pipeline research dossier.

This program does NOT browse papers, verify licenses/science, build tools or delete data.
"""
from __future__ import annotations
import argparse
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

MODES = {'DISCOVERY_ONLY','DISCOVER_AND_BUILD'}
STATUSES = {'BUILD_READY','RESEARCH_GAP','DEFER'}
SOURCES = {'METHOD','BENCHMARK','INDEPENDENT_COMPARISON','DATASET','OFFICIAL_DOCS','REVIEW'}
VERIFY = {'DIRECT','ABSTRACT_ONLY','UNVERIFIED'}
SCORES = {'user_value':3, 'registry_reuse':2, 'evidence':3, 'validation_readiness':3,
          'delivery_feasibility':2,'storage_efficiency':1}
SLUG = re.compile(r'^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$')


def nonempty(value):
    return isinstance(value,str) and bool(value.strip())


def when(value):
    if not isinstance(value,str):return None
    try:return date.fromisoformat(value) if re.fullmatch(r'\d{4}-\d{2}-\d{2}',value) else None
    except ValueError:return None


def http_url(value):
    if not nonempty(value):return False
    p=urlparse(value)
    return p.scheme in {'https','http'} and bool(p.netloc) and not p.username and not p.password


def nonempty_list(value):
    return isinstance(value,list) and len(value)>0 and all(nonempty(x) for x in value)


def validate(path: Path) -> tuple[list[str],dict]:
    errors=[]
    report={'status':'INVALID','ranked':[],'build_ready_ids':[], 'selected_for_build':[],
            'note':'Structural checks only: no scientific or online source verification performed.'}
    try:
        manifest=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError) as exc:
        return [f'Cannot read valid JSON research manifest: {exc}'],report
    if not isinstance(manifest,dict):return ['Root must be a JSON object'],report
    if type(manifest.get('schema_version')) is not int or manifest['schema_version']!=1:
        errors.append('schema_version must be 1')
    goal=manifest.get('goal')
    if not isinstance(goal,dict):goal={};errors.append('goal must be an object')
    for key in ('id','domain','audience'):
        if not nonempty(goal.get(key)):errors.append(f'goal.{key} missing')
    if goal.get('mode') not in MODES: errors.append('goal.mode invalid')
    strategy=goal.get('strategy_version')
    if strategy not in (None,'DUAL_TRACK_V1'):
        errors.append('goal.strategy_version must be DUAL_TRACK_V1 when provided')
    today=when(goal.get('as_of'))
    if today is None:errors.append('goal.as_of must be YYYY-MM-DD')
    if today is not None and today>date.today():errors.append('goal.as_of cannot be in the future')
    max_candidates=goal.get('max_candidates')
    if type(max_candidates) is not int or not 1<=max_candidates<=8:
        errors.append('goal.max_candidates must be 1..8')
    max_builds=goal.get('max_builds')
    if type(max_builds) is not int or max_builds<0 or max_builds>3:
        errors.append('goal.max_builds must be 0..3')
    selection=goal.get('selected_for_build',[])
    if not isinstance(selection,list) or not all(isinstance(x,str) for x in selection) or len(selection)!=len(set(selection)):
        errors.append('goal.selected_for_build must contain unique candidate IDs')
        selection=[]
    if goal.get('mode')=='DISCOVERY_ONLY' and (max_builds!=0 or selection):
        errors.append('DISCOVERY_ONLY forbids build selection')
    if goal.get('mode')=='DISCOVER_AND_BUILD' and not (type(max_builds) is int and 1<=max_builds<=3):
        errors.append('DISCOVER_AND_BUILD requires max_builds 1..3')
    if type(max_builds) is int and len(selection)>max_builds:
        errors.append('selection exceeds finite max_builds')
    registry=manifest.get('registry')
    if not isinstance(registry,dict):registry={};errors.append('registry must be an object')
    if type(registry.get('inspected')) is not bool:errors.append('registry.inspected must be boolean')
    if not nonempty(registry.get('snapshot')):errors.append('registry.snapshot missing')
    raw_sources=manifest.get('sources')
    if not isinstance(raw_sources,list):raw_sources=[];errors.append('sources must be an array')
    ids=set();sources={}
    for i,s in enumerate(raw_sources):
        label=f'sources[{i}]'
        if not isinstance(s,dict):errors.append(label+' must be an object');continue
        sid=s.get('id')
        if not isinstance(sid,str) or not sid or sid in ids: errors.append(label+' id missing/duplicate');continue
        ids.add(sid);sources[sid]=s
        if s.get('kind') not in SOURCES:errors.append(label+' kind invalid')
        if not nonempty(s.get('title')):errors.append(label+' title missing')
        if not http_url(s.get('url')):errors.append(label+' URL invalid')
        if s.get('verification') not in VERIFY:errors.append(label+' verification invalid')
        d=when(s.get('accessed_on'))
        if d is None:errors.append(label+' accessed_on invalid')
        if d and today and d>today:errors.append(label+' accessed_on after goal.as_of')
        if not nonempty(s.get('evidence_note')):errors.append(label+' evidence_note missing')
    candidates=manifest.get('candidates')
    if not isinstance(candidates,list):candidates=[];errors.append('candidates must be an array')
    if type(max_candidates) is int and len(candidates)>max_candidates:
        errors.append('candidate count exceeds goal.max_candidates')
    if not candidates:errors.append('No researched candidates recorded')
    candidate_ids=set();ranked=[];ready=set();dual_track=[]
    for i,c in enumerate(candidates):
        label=f'candidates[{i}]'
        if not isinstance(c,dict):errors.append(label+' must be an object');continue
        cid=c.get('id')
        if not nonempty(cid) or not SLUG.fullmatch(cid) or cid in candidate_ids:
            errors.append(label+' id must be unique kebab-case');continue
        candidate_ids.add(cid)
        for key in ('title','question','modality','score_rationale'):
            if not nonempty(c.get(key)):errors.append(f'{cid}.{key} missing')
        status=c.get('status')
        if strategy=='DUAL_TRACK_V1':
            e=c.get('expansion')
            if not isinstance(e,dict):
                errors.append(cid+'.expansion required for DUAL_TRACK_V1'); e={}
            pipeline=e.get('pipeline')
            cap=e.get('capability')
            if not isinstance(pipeline,dict): pipeline={};errors.append(cid+'.expansion.pipeline missing')
            if not isinstance(cap,dict): cap={};errors.append(cid+'.expansion.capability missing')
            if pipeline.get('coverage_status') not in ('SUPPORTED','LIMITED_SCOPE','MISSING'):
                errors.append(cid+'.expansion.pipeline.coverage_status invalid')
            if cap.get('coverage_status') not in ('COVERED','PARTIAL','MISSING'):
                errors.append(cid+'.expansion.capability.coverage_status invalid')
            for axis,data in [('pipeline',pipeline),('capability',cap)]:
                score=data.get('priority')
                if type(score) is not int or not 0<=score<=5:
                    errors.append(cid+'.expansion.'+axis+'.priority must be 0..5')
                if not nonempty(data.get('rationale')):
                    errors.append(cid+'.expansion.'+axis+'.rationale required')
            if not isinstance(cap.get('missing_capability_ids'),list) or not all(nonempty(x) for x in cap.get('missing_capability_ids',[])):
                errors.append(cid+'.expansion.capability.missing_capability_ids invalid')
            if e.get('delivery_route') not in ('REUSE_REFERENCE','ADAPT_REFERENCE','COMPOSE_EXISTING','INTEGRATE_CAPABILITIES','NEW_REFERENCE'):
                errors.append(cid+'.expansion.delivery_route invalid')
            if e.get('delivery_route') in ('REUSE_REFERENCE','COMPOSE_EXISTING') and cap.get('missing_capability_ids'):
                errors.append(cid+'.expansion cannot reuse/compose with missing capabilities')
            dual_track.append({'id':cid,'pipeline_priority':pipeline.get('priority'),
                               'capability_priority':cap.get('priority'),
                               'delivery_route':e.get('delivery_route')})
        if status not in STATUSES:errors.append(cid+'.status invalid')
        if c.get('method_maturity') not in ('ESTABLISHED','EMERGING','EXPERIMENTAL'):
            errors.append(cid+'.method_maturity invalid')
        for key in ('reuse_capabilities','missing_capabilities'):
            v=c.get(key)
            if not isinstance(v,list) or not all(nonempty(x) for x in v):
                errors.append(f'{cid}.{key} must be an array of strings')
        method_ids=c.get('method_source_ids',[])
        indep_ids=c.get('independent_evidence_ids',[])
        if not isinstance(method_ids,list):method_ids=[];errors.append(cid+'.method_source_ids invalid')
        if not isinstance(indep_ids,list):indep_ids=[];errors.append(cid+'.independent_evidence_ids invalid')
        for sid in method_ids+indep_ids:
            if sid not in sources:errors.append(f'{cid}: source not in source register: {sid}')
        alternatives=c.get('alternatives')
        if not isinstance(alternatives,list):alternatives=[];errors.append(cid+'.alternatives must be array')
        for j,a in enumerate(alternatives):
            if not isinstance(a,dict) or not nonempty(a.get('name')) or not isinstance(a.get('source_ids'),list):
                errors.append(f'{cid}.alternatives[{j}] missing name/source_ids');continue
            for sid in a['source_ids']:
                if sid not in sources:errors.append(f'{cid}.alternatives[{j}] missing source: {sid}')
        dataset=c.get('dataset')
        if not isinstance(dataset,dict):dataset={};errors.append(cid+'.dataset must be an object')
        for k in ('accession','landing_url','rights','sample_design','independent_checks'):
            if status=='BUILD_READY' and not nonempty(dataset.get(k)):
                errors.append(f'{cid}.dataset.{k} required for BUILD_READY')
        if status=='BUILD_READY' and not http_url(dataset.get('landing_url')):
            errors.append(cid+'.dataset.landing_url invalid')
        dsids=dataset.get('source_ids',[])
        if not isinstance(dsids,list):dsids=[];errors.append(cid+'.dataset.source_ids invalid')
        for sid in dsids:
            if sid not in sources:errors.append(f'{cid}.dataset.source_id missing: {sid}')
        science=c.get('science')
        if not isinstance(science,dict):science={};errors.append(cid+'.science must be an object')
        if status=='BUILD_READY':
            for k in ('assumptions','limitations','acceptance'):
                if not nonempty_list(science.get(k)): errors.append(f'{cid}.science.{k} required')
        resources=c.get('resources')
        if not isinstance(resources,dict):resources={};errors.append(cid+'.resources must be an object')
        if status=='BUILD_READY':
            est=resources.get('estimated_peak_scratch_gb');quota=resources.get('scratch_budget_gb');hours=resources.get('estimated_runtime_hours')
            if any(type(x) not in (int,float) or x<=0 for x in (est,quota,hours)):
                errors.append(cid+'.resources requires positive estimates/quota')
            elif est>quota:
                errors.append(cid+'.resources peak scratch exceeds budget')
        lifecycle=c.get('lifecycle')
        if not isinstance(lifecycle,dict):lifecycle={};errors.append(cid+'.lifecycle must be an object')
        if status=='BUILD_READY':
            if lifecycle.get('archive_policy')!='RESULTS_ONLY':errors.append(cid+'.lifecycle must use RESULTS_ONLY')
            if not nonempty_list(lifecycle.get('retained_artifacts')):
                errors.append(cid+'.lifecycle.retained_artifacts required')
            if not isinstance(lifecycle.get('disposable_candidates'),list):
                errors.append(cid+'.lifecycle.disposable_candidates must be an array')
        scores=c.get('scores')
        if not isinstance(scores,dict):scores={};errors.append(cid+'.scores must be an object')
        total=0
        for k,w in SCORES.items():
            v=scores.get(k)
            if type(v) is not int or not 0<=v<=5:
                errors.append(f'{cid}.scores.{k} must be integer 0..5')
            else:total+=v*w
        ranked.append({'id':cid,'score':total,'status':status})
        if status=='BUILD_READY':
            if not registry.get('inspected'):errors.append(cid+' ready without registry inspection')
            if c.get('method_maturity')!='ESTABLISHED':errors.append(cid+' ready without established method')
            def _has_direct(refs,kinds):
                return any(sources.get(r,{}).get('kind') in kinds and sources.get(r,{}).get('verification')=='DIRECT' for r in refs)
            if not _has_direct(method_ids,{'METHOD','REVIEW'}):errors.append(cid+' ready without directly inspected method source')
            if not _has_direct(indep_ids,{'BENCHMARK','INDEPENDENT_COMPARISON','REVIEW'}):errors.append(cid+' ready without directly inspected independent evidence')
            if not set(method_ids).isdisjoint(indep_ids):errors.append(cid+' method/independent source IDs overlap')
            if not _has_direct(dsids,{'DATASET'}):errors.append(cid+' ready without directly inspected dataset source')
            if not alternatives:errors.append(cid+' must compare at least one alternative')
            ready.add(cid)
    for cid in selection:
        if cid not in candidate_ids:errors.append('Selected candidate missing from dossier: '+cid)
        elif cid not in ready:errors.append('Selected candidate is not BUILD_READY: '+cid)
    ranked.sort(key=lambda x:(-x['score'],x['id']))
    report['ranked']=ranked
    if strategy=='DUAL_TRACK_V1':
        report['dual_axes']=dual_track
        report['ranked_pipeline_coverage']=sorted(dual_track,key=lambda r:(-(r['pipeline_priority'] if type(r['pipeline_priority']) is int else -1),r['id']))
        report['ranked_capability_coverage']=sorted(dual_track,key=lambda r:(-(r['capability_priority'] if type(r['capability_priority']) is int else -1),r['id']))
    report['build_ready_ids']=sorted(ready)
    report['selected_for_build']=selection
    report['status']='INVALID' if errors else ('BUILD_SELECTION_READY' if selection else 'RESEARCH_DOSSIER_RECORDED')
    return errors,report


def main() -> int:
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('manifest',help='Research dossier JSON file; read-only validation')
    a=p.parse_args()
    errs,report=validate(Path(a.manifest))
    print(json.dumps(report,indent=2,ensure_ascii=False))
    for e in errs:print('ERROR:',e)
    return 1 if errs else 0

if __name__=='__main__':raise SystemExit(main())
