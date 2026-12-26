#!/usr/bin/env python3
"""Read-only scientific workflow composition contract checker (not scientific verification)."""
from __future__ import annotations
import argparse
import json
from pathlib import Path

ROUTES = {'REUSE_REFERENCE', 'ADAPT_REFERENCE', 'COMPOSE_EXISTING', 'RESEARCH_MISSING'}
CAP_STATUSES = {'VALIDATED_REUSABLE', 'INTEGRATED_LIMITED_SCOPE', 'NOT_READY'}
PIPE_STATUSES = {'VALIDATED_REFERENCE', 'LIMITED_SCOPE', 'NOT_READY'}
ASSESSMENTS = {'MATCH', 'MISMATCH', 'UNKNOWN'}


def word(value):
    return isinstance(value, str) and bool(value.strip())


def words(value):
    return isinstance(value, list) and all(word(x) for x in value)


def positive_number(value):
    return type(value) in (float, int) and value > 0


def ports(items, name, errors):
    out = {}
    if not isinstance(items, list):
        errors.append(name+' must be a list')
        return out
    for n, obj in enumerate(items):
        if not isinstance(obj, dict) or not word(obj.get('port')) or not word(obj.get('type')):
            errors.append(f'{name}[{n}] missing port/type')
            continue
        p = obj['port']
        if p in out:
            errors.append(name+' duplicate port '+p)
        out[p] = obj['type']
    return out


def matches(pipe, request):
    a = pipe.get('applicability', {})
    if not isinstance(a, dict):
        return False
    for col, field in [('assays','assay'), ('organisms','organism'), ('study_designs','study_design')]:
        if not words(a.get(col)) or request.get(field) not in a[col]:
            return False
    if not words(a.get('input_types')) or not words(request.get('input_types')):
        return False
    if not set(request['input_types']).issubset(a['input_types']):
        return False
    n = a.get('min_biological_replicates')
    if type(n) is not int or n < 1 or type(request.get('biological_replicates')) is not int:
        return False
    if request['biological_replicates'] < n:
        return False
    if not words(pipe.get('supported_outputs')) or not words(request.get('required_outputs')):
        return False
    return set(request['required_outputs']).issubset(pipe['supported_outputs'])


def validate_graph(graph, capabilities, request, errors, route):
    if not isinstance(graph, dict):
        errors.append('graph must be an object for '+route)
        return
    nodes = graph.get('nodes')
    edges = graph.get('edges')
    external = graph.get('external_inputs')
    if not isinstance(nodes, list) or not nodes:
        errors.append('graph.nodes must be nonempty')
        return
    if not isinstance(edges, list) or not isinstance(external, list):
        errors.append('graph.edges and graph.external_inputs must be arrays')
        return
    id_map = {}
    cap_ids = set()
    for i, node in enumerate(nodes):
        if not isinstance(node, dict) or not word(node.get('id')) or not word(node.get('capability_id')):
            errors.append(f'graph.nodes[{i}] invalid'); continue
        nid, cid = node['id'], node['capability_id']
        if nid in id_map:
            errors.append('duplicate graph node '+nid)
        id_map[nid] = node
        cap_ids.add(cid)
        if cid not in capabilities:
            errors.append('unknown capability '+cid)
            continue
        c = capabilities[cid]
        if c.get('status') != 'VALIDATED_REUSABLE':
            errors.append('not validated reusable capability '+cid)
        if request.get('assay') not in (c.get('assays') if words(c.get('assays')) else []):
            errors.append('capability assay mismatch '+cid)
        if request.get('organism') not in (c.get('organisms') if words(c.get('organisms')) else []):
            errors.append('capability organism mismatch '+cid)
    output_types=set()
    for cid in cap_ids:
        if cid in capabilities:
            output_types.update(ports(capabilities[cid].get('outputs'), 'registry.'+cid+'.outputs', errors).values())
    required = request.get('required_outputs')
    if not words(required):required=[]
    if not set(required).issubset(output_types):
        errors.append('graph does not produce all required outputs')
    if route == 'COMPOSE_EXISTING' and (len(cap_ids) < 2 or not edges):
        errors.append('COMPOSE_EXISTING requires at least two distinct capabilities and an edge')
    supplied = {}
    dependencies = {nid:set() for nid in id_map}
    def inlet(nid, port, datatype, label):
        if nid not in id_map:errors.append(label+' unknown node '+str(nid));return
        cid=id_map[nid].get('capability_id')
        if cid not in capabilities:return
        ins=ports(capabilities[cid].get('inputs'), 'registry.'+cid+'.inputs', errors)
        if port not in ins:
            errors.append(label+' missing input port '+str(port));return
        if datatype != ins[port]:
            errors.append(label+' incompatible input type '+str(port));return
        slot=(nid,port)
        if slot in supplied:
            errors.append('multiple providers for input '+nid+'.'+port)
        supplied[slot] = True
    for i, edge in enumerate(edges):
        label=f'graph.edges[{i}]'
        if not isinstance(edge,dict):errors.append(label+' invalid');continue
        fr,to=edge.get('from_node'),edge.get('to_node')
        fp,tp=edge.get('from_port'),edge.get('to_port')
        if fr not in id_map or to not in id_map:
            errors.append(label+' unknown node');continue
        if fr == to:errors.append(label+' self-loop')
        cid=id_map[fr].get('capability_id')
        if cid not in capabilities:continue
        outs=ports(capabilities[cid].get('outputs'),'registry.'+cid+'.outputs',errors)
        if fp not in outs:errors.append(label+' unknown output port '+str(fp));continue
        inlet(to,tp,outs[fp],label)
        dependencies[to].add(fr)
    for i, ext in enumerate(external):
        label=f'graph.external_inputs[{i}]'
        if not isinstance(ext,dict):errors.append(label+' invalid');continue
        typ=ext.get('type')
        supported = request.get('input_types')
        if not words(supported):supported=[]
        if typ not in supported:
            errors.append(label+' not declared in request.input_types')
        inlet(ext.get('node'),ext.get('port'),typ,label)
    for nid,node in id_map.items():
        cid=node.get('capability_id')
        if cid not in capabilities:continue
        expected=ports(capabilities[cid].get('inputs'),'registry.'+cid+'.inputs',errors)
        for port in expected:
            if (nid,port) not in supplied:
                errors.append('unbound required input '+nid+'.'+port)
    visiting,visited=set(),set()
    def visit(nid):
        if nid in visiting:return True
        if nid in visited:return False
        visiting.add(nid)
        for src in dependencies.get(nid,()):
            if visit(src):return True
        visiting.remove(nid);visited.add(nid)
        return False
    if any(visit(nid) for nid in dependencies):
        errors.append('graph contains a cycle')


def validate(manifest):
    errors=[]
    report={'status':'INVALID','route':None,'scientific_validation':'NOT_PERFORMED',
            'zero_new_code_proof':'NOT_PERFORMED',
            'note':'Static declaration checks only; execute real tools and independently verify science.'}
    if not isinstance(manifest, dict):return ['Root must be a JSON object'],report
    if type(manifest.get('schema_version')) is not int or manifest['schema_version']!=1:
        errors.append('schema_version must be 1')
    req=manifest.get('request')
    if not isinstance(req,dict):req={};errors.append('request must be an object')
    for k in ('goal','assay','organism','study_design'):
        if not word(req.get(k)):errors.append('request.'+k+' missing')
    for k in ('input_types','required_outputs'):
        if not words(req.get(k)) or not req.get(k):errors.append('request.'+k+' must be a nonempty list')
    reps=req.get('biological_replicates')
    if type(reps) is not int or reps<1:errors.append('request.biological_replicates must be a positive integer')
    snap=manifest.get('registry_snapshot')
    if not isinstance(snap,dict):snap={};errors.append('registry_snapshot must be an object')
    if not word(snap.get('id')):errors.append('registry_snapshot.id missing')
    caps={};pipes={}
    for key, bucket, valid in [('capabilities',caps,CAP_STATUSES),('reference_pipelines',pipes,PIPE_STATUSES)]:
        items=snap.get(key)
        if not isinstance(items,list):errors.append('registry_snapshot.'+key+' must be array');continue
        for n,obj in enumerate(items):
            if not isinstance(obj,dict) or not word(obj.get('id')):
                errors.append(f'{key}[{n}] missing id');continue
            cid=obj['id']
            if cid in bucket:errors.append(key+' duplicate id '+cid)
            bucket[cid]=obj
            if obj.get('status') not in valid:errors.append(key+' invalid status for '+cid)
            if key=='capabilities':
                if not words(obj.get('assays')) or not words(obj.get('organisms')):
                    errors.append('capability applicability missing '+cid)
                ports(obj.get('inputs'),cid+'.inputs',errors)
                ports(obj.get('outputs'),cid+'.outputs',errors)
            else:
                a=obj.get('applicability')
                if not isinstance(a,dict):a={};errors.append('reference applicability missing '+cid)
                for k in ('assays','organisms','input_types','study_designs'):
                    if not words(a.get(k)) or not a.get(k):errors.append('reference '+cid+'.applicability.'+k+' required')
                if type(a.get('min_biological_replicates')) is not int or a['min_biological_replicates']<1:
                    errors.append('reference '+cid+' min biological replicates invalid')
                if not words(obj.get('supported_outputs')) or not obj.get('supported_outputs'):
                    errors.append('reference '+cid+' supported_outputs required')
                if obj.get('status')=='VALIDATED_REFERENCE' and (not words(obj.get('validation_evidence_ids')) or not obj.get('validation_evidence_ids')):
                    errors.append('validated reference '+cid+' has no evidence')
    decision=manifest.get('decision')
    if not isinstance(decision,dict):decision={};errors.append('decision must be object')
    route=decision.get('route');report['route']=route
    if route not in ROUTES:errors.append('decision.route invalid')
    if not word(decision.get('rationale')):errors.append('decision.rationale missing')
    considered=decision.get('considered_pipelines')
    if not isinstance(considered,list):considered=[];errors.append('decision.considered_pipelines must be array')
    seen=set()
    for n,obj in enumerate(considered):
        if not isinstance(obj,dict):errors.append(f'considered_pipelines[{n}] invalid');continue
        cid=obj.get('id');status=obj.get('assessment')
        if cid not in pipes:errors.append('considered unknown reference '+str(cid))
        if cid in seen:errors.append('duplicate considered reference '+str(cid))
        seen.add(cid)
        if status not in ASSESSMENTS:errors.append('considered assessment invalid '+str(cid))
        if not word(obj.get('reason')):errors.append('considered reason missing '+str(cid))
        if cid in pipes and status=='MATCH' and not matches(pipes[cid],req):
            errors.append('claimed MATCH outside declared applicability '+cid)
    selected=decision.get('selected_pipeline_id')
    matching=[pid for pid,p in pipes.items() if p.get('status')=='VALIDATED_REFERENCE' and matches(p,req)]
    exe=manifest.get('execution')
    if not isinstance(exe,dict):exe={};errors.append('execution must be object')
    if exe.get('engine')!='shared_harness':errors.append('execution.engine must be shared_harness')
    if type(exe.get('manual_accessible')) is not bool or not exe['manual_accessible']:
        errors.append('execution.manual_accessible must be true')
    if exe.get('new_adapter_written') is not False:errors.append('execution.new_adapter_written must be false for composition planning')
    resources=manifest.get('resources')
    if not isinstance(resources,dict):resources={};errors.append('resources must be object')
    peak,quota=resources.get('estimated_peak_scratch_gb'),resources.get('scratch_budget_gb')
    if not positive_number(peak) or not positive_number(quota):errors.append('resources require positive scratch estimates and budget')
    elif peak>quota:errors.append('peak scratch exceeds budget')
    if route in ('REUSE_REFERENCE','ADAPT_REFERENCE'):
        if selected not in pipes:errors.append('selected reference not found')
        else:
            p=pipes[selected]
            if p.get('status')!='VALIDATED_REFERENCE':errors.append('selected reference is not validated')
            if selected not in seen:errors.append('selected reference was not considered')
            if route=='REUSE_REFERENCE' and (not matches(p,req) or selected not in [x.get('id') for x in considered if isinstance(x,dict) and x.get('assessment')=='MATCH']):
                errors.append('selected reference not applicable or not marked MATCH')
            if route=='REUSE_REFERENCE':
                bounds=p.get('parameter_bounds',{})
                overrides=decision.get('parameter_overrides',{})
                if not isinstance(bounds,dict) or not isinstance(overrides,dict):errors.append('parameter_bounds/overrides invalid')
                else:
                    for k,val in overrides.items():
                        rule=bounds.get(k)
                        if not isinstance(rule,dict) or type(rule.get('max')) not in (int,float) or type(val) not in (float,int) or 'min' not in rule or type(rule['min']) not in (float,int) or not rule['min']<=val<=rule['max']:
                            errors.append('parameter override outside validated range: '+k)
        if route=='ADAPT_REFERENCE':
            if not word(decision.get('adaptation_reason')):errors.append('adaptation_reason required')
            if exe.get('proposed_validation_status')!='UNVALIDATED_COMPOSITION':errors.append('adaptation must reset validation status')
            validate_graph(manifest.get('graph'),caps,req,errors,route)
        elif manifest.get('graph') not in (None,{},[]):
            errors.append('REUSE_REFERENCE must use stored recipe graph, not provide new graph')
    elif route=='COMPOSE_EXISTING':
        if selected not in (None,''):errors.append('COMPOSE_EXISTING must not select a reference')
        if exe.get('proposed_validation_status')!='UNVALIDATED_COMPOSITION':errors.append('composition must reset validation status')
        if matching:
            if not word(decision.get('why_not_reuse')) or not words(decision.get('deviation_evidence_ids')) or not decision.get('deviation_evidence_ids'):
                errors.append('validated matching reference exists; justification and independent evidence required')
            if not set(matching).issubset(seen):
                errors.append('applicable validated references not considered')
        validate_graph(manifest.get('graph'),caps,req,errors,route)
    elif route=='RESEARCH_MISSING':
        if selected not in (None,''):errors.append('RESEARCH_MISSING must not select runnable pipeline')
        if not words(decision.get('missing_capabilities')) or not decision.get('missing_capabilities'):
            errors.append('RESEARCH_MISSING must list missing capabilities')
        if manifest.get('graph') not in (None,{},[]):errors.append('RESEARCH_MISSING must not include executable graph')
        if exe.get('proposed_validation_status')!='NOT_EXECUTABLE':errors.append('RESEARCH_MISSING must be NOT_EXECUTABLE')
    if route in ('ADAPT_REFERENCE','RESEARCH_MISSING') and matching and (not word(decision.get('why_not_reuse')) or not words(decision.get('deviation_evidence_ids')) or not decision.get('deviation_evidence_ids')):
        errors.append('matching validated reference bypassed without independent justification')
    if route=='REUSE_REFERENCE' and exe.get('proposed_validation_status')!='INHERITED_SCOPE':
        errors.append('reuse must declare INHERITED_SCOPE (not new universal validation)')
    report['status']='INVALID' if errors else ('RESEARCH_HANDOFF' if route=='RESEARCH_MISSING' else 'STRUCTURALLY_ACCEPTABLE')
    report['matched_validated_references']=matching
    return errors,report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest',help='Path to composition_plan.json (read-only)')
    args=parser.parse_args()
    try: manifest=json.loads(Path(args.manifest).read_text(encoding='utf-8'))
    except (OSError,ValueError) as exc:
        print('ERROR: Invalid composition manifest:',exc)
        return 2
    errs,report=validate(manifest)
    print(json.dumps(report,indent=2,ensure_ascii=False))
    for error in errs:print('ERROR:',error)
    return 1 if errs else 0

if __name__=='__main__':raise SystemExit(main())
