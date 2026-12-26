"""Resolve a presentation brief and turn it into decisions usable by APS."""

import math
import re

from director import read_json, required_text, safe_file, sha

POLICIES = ('free','logo_required','flexible_template','mandatory_template')
FIELDS = ('purpose','audience','prior_knowledge','event','outcome','duration_minutes','slide_language',
          'spoken_language','venue','branding','preferences','message','source_scope','expertise','objective_type')
SOURCE_TYPES = {'request','event_guidance','research','existing_deck','template','approved_profile'}
LANGUAGE = re.compile(r'[a-zA-Z]{2,8}(?:-[A-Za-z0-9]{1,8})*')
DEPTH = ('introductory','foundational','advanced')
MATERIAL_FIELDS = {'purpose','audience','event','duration_minutes','slide_language','spoken_language',
                   'branding','outcome','message','source_scope','objective_type'}
SOURCE_PRIORITY = {'request':0,'event_guidance':1,'approved_profile':2,'existing_deck':3,'template':3,'research':3}
OBJECTIVES = ('teach','exchange_science','evaluate_contribution','defend_evidence','inform_decision','engage_public')
TEMPLATE_QUESTION = 'Does this presentation require an institutional, conference or funder template or logo?'
STRATEGY_FIELDS = ('evidence','background','structure','methods','uncertainty','figures','terminology',
                   'visual_density','script','delivery','review_criteria')


def valid(field,value):
    if field=='duration_minutes':
        return type(value) in (int,float) and math.isfinite(value) and 0<value<=480
    if field.endswith('_language'):
        return isinstance(value,str) and LANGUAGE.fullmatch(value) is not None
    if field=='branding':
        return value in POLICIES
    if field=='expertise':
        return value in DEPTH
    if field=='objective_type':
        return value in OBJECTIVES
    if field=='venue' and isinstance(value,dict):
        return bool(value) and all(isinstance(k,str) for k in value)
    if field=='preferences' and value=='delegate':
        return True
    return isinstance(value,str) and bool(value.strip())


def communication(values,event_criteria):
    expert=values['expertise']
    if expert=='advanced':
        choices={
            'evidence':'Prioritize pivotal estimates, their uncertainty, decisive methods and boundary conditions.',
            'background':'Use only the background needed to establish the technical question.',
            'structure':'Lead with the scientific question and contribution; organize around the evidence.',
            'methods':'Explain design, validation and assumptions that could change interpretation.',
            'uncertainty':'Show reported uncertainty, denominators and limits of inference with key estimates.',
            'figures':'Use annotated comparative estimates with uncertainty and relevant comparators.',
            'terminology':'Retain field terms and define ambiguous or cross-disciplinary terms.',
            'visual_density':'Allow structured evidence detail while retaining room for readable labels.',
            'script':'Contrast interpretation with prior knowledge; keep procedural detail in reserve when useful.',
            'delivery':'Use staged highlights for complex evidence and an observation pause before interpretation.',
            'review_criteria':['Distinguish the scientific contribution from methodological assumptions.',
                               'Recover the quantitative comparisons and limits of inference.'],
        }
        rate,pause=145,3.0
    elif expert=='foundational':
        choices={
            'evidence':'Select a worked example and one comparison that serve the learning outcome.',
            'background':'Recall relevant concepts and establish definitions before showing the evidence.',
            'structure':'Start with a learning objective, demonstrate a worked example and check understanding.',
            'methods':'Explain the link between measurement, comparison and inference.',
            'uncertainty':'Explain reported uncertainty in accessible terms and retain caveats with the result.',
            'figures':'Separate the reading of axes, estimates and uncertainty into digestible steps.',
            'terminology':'Introduce scientific terms with a plain-language definition before reusing them.',
            'visual_density':'Prefer one primary visual and short cues that direct attention.',
            'script':'Explain how to extract an answer from the figure; include a brief comprehension check.',
            'delivery':'Leave time to find the axis and compare values before revealing the conclusion.',
            'review_criteria':['Use the definitions to read the worked example without specialist knowledge.',
                               'Answer the stated learning question and explain the limit of the comparison.'],
        }
        rate,pause=132,4.5
    else:
        choices={
            'evidence':'Show the most meaningful comparison and the bounds on what it means.',
            'background':'Explain why the question matters using familiar concepts and an observable example.',
            'structure':'Lead with why the audience should care, then show the observation and what remains uncertain.',
            'methods':'Explain what was compared and what information the comparison can support.',
            'uncertainty':'State the material caveat in plain language alongside the result.',
            'figures':'Use a direct visual comparison and clear labels; keep technical detail in reserve.',
            'terminology':'Use familiar words and explain any unavoidable technical term.',
            'visual_density':'Remove secondary visual elements that compete with the main comparison.',
            'script':'Guide viewers to one salient value or pattern at a time and connect it to the question.',
            'delivery':'Give the audience time to orient to the visual and pause after the main result.',
            'review_criteria':['Explain the main finding and why it matters in ordinary language.',
                               'Recognize the limitation without concluding more than the evidence supports.'],
        }
        rate,pause=118,5.0
    objective=values.get('objective_type')
    if objective=='evaluate_contribution':
        choices['structure']+=' Distinguish the presenter’s role, contribution and proposed next work.'
        choices['review_criteria'].append('Separate the presenter’s individual contribution from the collaboration.')
    elif objective=='defend_evidence':
        choices['methods']+=' Link the key design choices to alternative explanations and supporting checks.'
        choices['review_criteria'].append('Identify which validation and limitations would matter during examination.')
    elif objective=='inform_decision':
        choices['structure']+=' Connect evidence, trade-offs and uncertainties to the actual decision.'
        choices['review_criteria'].append('Identify which evidence is relevant to the decision and which gaps remain.')
    choices['outcome']=values['outcome']
    choices['prior_knowledge']=values['prior_knowledge']
    choices['review_criteria'] += event_criteria
    choices['speaking_rate']=rate
    choices['figure_pause_seconds']=pause
    return choices


def resolve(workspace, request):
    mode=request.get('mode','create')
    if mode not in ('create','refine','update','decorate'):
        raise ValueError('Choose create, refine, update or decorate briefing mode.')
    records=request.get('observations',[])
    intent=None
    if 'original_request' in request and mode!='decorate':
        import requirements
        intent=requirements.capture(workspace,request['original_request'],request.get('intent',{}))
    if not isinstance(records,list):
        raise ValueError('Briefing observations must be an array.')
    evidence=[]
    values={}
    buckets={level:{} for level in ('explicit','inferred','default')}
    questions=[]
    conflicts=[]
    unresolved=[]
    institutional=[]
    selected={}
    required_fields=request.get('required_fields',[])
    if (not isinstance(required_fields,list) or any(field not in MATERIAL_FIELDS for field in required_fields)):
        raise ValueError('Declare only material briefing fields required by this assignment.')
    if intent:
        records=list(records)
        for field in sorted(requirements.BRIEF_FIELDS):
            for row in intent['constraints']:
                if row['field']==field and row['strength']!='delegated':
                    records.append({'field':field,'value':row['value'],'source':'request',
                                    'confidence':'explicit' if row['strength']=='required' else 'inferred',
                                    'path':intent['path'],'locator':row['quote']})
    for item in records:
        field,value=item['field'],item['value']
        kind,confidence=item['source'],item['confidence']
        if (field not in FIELDS or kind not in SOURCE_TYPES or confidence not in ('explicit','inferred')
                or not valid(field,value)):
            raise ValueError(f'Invalid briefing observation for {field}.')
        item={**item}
        if kind!='request' or item.get('path'):
            required_text(item,'path','locator')
            path=safe_file(workspace,item['path'])
            item['sha256']=sha(path)
        if field=='branding' and kind not in ('request','event_guidance','approved_profile'):
            # A logo seen in a slide or a supplied template is an observation, not a mandate.
            confidence='inferred'
            item['confidence']='inferred'
        if field=='branding' and confidence=='explicit' and kind in ('event_guidance','approved_profile'):
            institutional.append(value)
        bucket=buckets[confidence]
        key=(confidence,field)
        priority=SOURCE_PRIORITY[kind]
        previous=selected.get(key)
        if previous is not None and bucket[field]!=value and field in MATERIAL_FIELDS:
            conflicts.append({'field':field,'confidence':confidence,'values':[bucket[field],value],
                              'same_authority':previous[0]==priority,
                              'institutional':confidence=='explicit' and 'event_guidance' in (kind,previous[1])})
        if previous is None or priority<previous[0]:
            selected[key]=(priority,kind)
            bucket[field]=value
        evidence.append(item)

    values={**buckets['inferred'],**buckets['explicit']}
    for field,value in {'preferences':'delegate','venue':'Standard projection, dimensions unconfirmed',
                        'event':'No named event supplied'}.items():
        if field not in values:
            buckets['default'][field]=value
            values[field]=value
    profile_file=request.get('institution')
    if profile_file:
        verified_profile=read_json(safe_file(workspace,profile_file))
        if verified_profile.get('approval')=='confirmed':
            if 'event' in buckets['default']:
                values['event']=buckets['explicit']['event']=verified_profile['event']
                del buckets['default']['event']
            if 'branding' not in buckets['explicit']:
                values['branding']=buckets['explicit']['branding']=verified_profile['policy']
    if 'branding' not in buckets['explicit']:
        values.pop('branding',None)
        if 'branding' not in required_fields and not profile_file:
            values['branding']=buckets['default']['branding']='free' if mode=='create' else 'preserve_existing'
        elif 'branding' in required_fields:
            questions.append({'field':'branding','question':TEMPLATE_QUESTION,'options':list(POLICIES)})
    if institutional and any(x!=values.get('branding') for x in institutional):
        unresolved.append('Resolve the conflict between the verified institutional requirement and the requested branding policy.')
    if mode!='decorate':
        defaults={'prior_knowledge':'Use the audience description to set the starting depth.',
                  'expertise':'foundational','outcome':values.get('purpose'),
                  'message':values.get('purpose'),'spoken_language':values.get('slide_language'),
                  'duration_minutes':(request.get('timing') or {}).get('minutes',8)}
        for field,value in defaults.items():
            if field not in values and value and field not in required_fields:
                values[field]=buckets['default'][field]=value
        essentials=('purpose','audience','duration_minutes','slide_language','spoken_language',
                    'source_scope','outcome','message','prior_knowledge','expertise')
    else:
        essentials=()
    questions_present={question['field'] for question in questions}
    for field in dict.fromkeys((*essentials,*required_fields)):
        if field not in values and field not in questions_present:
            questions.append({'field':field,'question':f'Confirm {field.replace("_"," ")} for this presentation.'})
    for conflict in conflicts:
        field=conflict['field']
        if field=='branding' and field in buckets['default']:
            continue
        if conflict['confidence']=='explicit' and (conflict['same_authority'] or conflict['institutional']):
            unresolved.append(f'Conflicting confirmed values for {field}.')
        elif conflict['confidence']=='inferred' and field in required_fields and field not in buckets['explicit']:
            unresolved.append(f'Confirm the conflicting assumptions about {field}.')
    unresolved=list(dict.fromkeys(unresolved))
    institution=None
    if values.get('branding') in POLICIES[1:]:
        if request.get('institution'):
            from institution import applicable
            path=safe_file(workspace,request['institution'])
            approved=applicable(workspace,read_json(path),values['event'],values['branding'])
            institution={'path':request['institution'],'sha256':sha(path),'policy':approved['policy'],
                         'layout_capacity':approved.get('capacity',{})}
            if approved.get('unresolved'):
                unresolved.extend(approved['unresolved'])
        else:
            questions.append({'field':'institution','question':'Provide the authorized logo or template and its branding rules.'})
    elif request.get('institution'):
        raise ValueError('Confirm a compatible branding policy before applying an institutional profile.')
    ready=not questions and not unresolved
    timebox=None
    if mode!='decorate' and 'duration_minutes' in values:
        from scientific_depth import timing
        timebox=timing(workspace,request.get('timing'),intent,values['duration_minutes'])
        values['duration_minutes']=timebox['talk_minutes']
    context={'version':1,'mode':mode,'status':'ready' if ready else 'needs_input','values':values,
             'provenance':buckets,'observations':evidence,'questions':questions,'unresolved':unresolved,
             'conflicts':conflicts,'institution':institution,'required_fields':list(required_fields)}
    if intent:
        context['requirements']=intent
    if timebox:
        context['timing']=timebox
    if mode!='decorate' and ready:
        criteria=[]
        for item in request.get('event_criteria',[]):
            required_text(item,'path','locator','criterion')
            path=safe_file(workspace,item['path'])
            if not any(ob['source']=='event_guidance' and ob['confidence']=='explicit' and
                       ob.get('sha256')==sha(path) for ob in evidence):
                raise ValueError('Tie event-specific review criteria to verified local event guidance.')
            criteria.append(item['criterion'])
        strategy=communication(values,criteria)
        for key,value in request.get('strategy',{}).items():
            if key=='review_criteria':
                ok=isinstance(value,list) and bool(value) and all(isinstance(x,str) and x.strip() for x in value)
            elif key in ('speaking_rate','figure_pause_seconds'):
                low,high=(20,600) if key=='speaking_rate' else (0,60)
                ok=type(value) in (float,int) and low<=value<=high
            else:
                ok=key in STRATEGY_FIELDS and isinstance(value,str) and bool(value.strip())
            if not ok:
                raise ValueError('Provide a supported communication strategy override.')
            strategy[key]=value
        if intent and intent['sections']:
            strategy['structure']='Follow the interpreted user sections and their stated scientific purposes.'
        if intent and requirements.required_value(intent,'animation')=='none':
            strategy['delivery']='Use static slides and keep narrative pacing without animated cues.'
        context['strategy']=strategy
    return context


def verified(workspace, path):
    source=safe_file(workspace,path)
    record=read_json(source)
    if record.get('version')!=1 or record['status']!='ready':
        raise ValueError('Complete the adaptive briefing before evidence selection and slide production.')
    for item in record['observations']:
        if item.get('path') and sha(safe_file(workspace,item['path']))!=item['sha256']:
            raise ValueError('Briefing source changed after review.')
    if 'requirements' in record:
        from requirements import verify_source
        verify_source(workspace,record['requirements'])
    if record.get('timing'):
        from scientific_depth import confirm_timing
        confirm_timing(workspace,record['timing'])
    inst=record['institution']
    if inst:
        from institution import applicable
        path=safe_file(workspace,inst['path'])
        if sha(path)!=inst['sha256']:
            raise ValueError('Institutional profile changed after briefing.')
        applicable(workspace,read_json(path),record['values']['event'],inst['policy'])
    return record


def apply_evidence(context,claims,slides):
    decisions=context.get('evidence_selection',[])
    available={'essential','supporting','background','appendix','omit','limitation'}
    seen={}
    for decision in decisions:
        required_text(decision,'claim','placement','reason')
        key=decision['claim']
        if key not in claims or key in seen or decision['placement'] not in available:
            raise ValueError('Assign each evidence claim one valid disposition and rationale.')
        seen[key]=decision
    if seen.keys()!=claims.keys() or not any(item['placement']=='essential' for item in decisions):
        raise ValueError('Classify all available evidence and identify at least one essential claim.')
    needed=set()
    for slide in slides.values():
        section=slide.get('section','main')
        if section not in ('main','appendix'):
            raise ValueError('Use main or appendix for the communication plan.')
        for key in slide.get('claims',[]):
            disposition=seen.get(key,{}).get('placement')
            if disposition in (None,'omit') or (disposition=='appendix' and section!='appendix'):
                raise ValueError('A slide references omitted evidence or moves a reserve claim into the main talk.')
            if section=='main':
                needed.add(key)
    must_show={key for key,claim in claims.items() if claim.get('material_limitation')
               or seen[key]['placement'] in ('essential','limitation')}
    if not must_show<=needed:
        raise ValueError('Keep essential findings and material limitations in the main presentation.')
    if any(c.get('material_limitation') and seen[k]['placement']!='limitation' for k,c in claims.items()):
        raise ValueError('Identify material limitations explicitly in the evidence selection.')
    return seen
