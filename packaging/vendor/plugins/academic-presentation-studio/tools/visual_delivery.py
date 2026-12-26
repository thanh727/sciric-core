"""A single slide- and speech-bound plan for scientific visual delivery."""
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from zipfile import ZipFile

from lxml import etree
from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageStat
from pptx import Presentation

from director import sha
import presenter
from speech_language import semantic_units

ACTIONS={'pointer','highlight','reveal','scientific_reveal'}
REVEALS={'reveal','scientific_reveal'}
DISCLOSURE_ROLES={'supplementary_annotation','key_finding','comparative_finding','key_message'}
SCHEMA=1
FOCUS_POLICY='minimum_effective_focus'
MAX_HOLD=4.


def contains(parent, child, epsilon=.002):
    a,b,c,d=parent
    x,y,w,h=child
    return a-epsilon<=x and b-epsilon<=y and x+w<=a+c+epsilon and y+h<=b+d+epsilon


def overlap(a,b):
    return (min(a[0]+a[2],b[0]+b[2])-max(a[0],b[0])>.005
            and min(a[1]+a[3],b[1]+b[3])-max(a[1],b[1])>.005)


def geometry(value):
    if (not isinstance(value,list) or len(value)!=4 or
            any(type(v) not in (int,float) or not math.isfinite(v) for v in value)):
        raise ValueError('Visual targets require finite normalized geometry.')
    if min(value[2:])<=.002 or not contains([0,0,1,1],value,0):
        raise ValueError('The target must have positive geometry inside the slide.')
    return value


def inventory(deck, pictures):
    prs=Presentation(deck)
    records={}
    for i,slide in enumerate(prs.slides,1):
        objects=[]
        for sh in slide.shapes:
            x,y,w,h=[float(n) for n in (sh.left,sh.top,sh.width,sh.height)]
            rect=[x/prs.slide_width,y/prs.slide_height,w/prs.slide_width,h/prs.slide_height]
            kind=('chart' if sh.has_chart else 'table' if sh.has_table else
                  'picture' if int(sh.shape_type)==13 else 'text' if sh.has_text_frame else 'shape')
            table=None
            if sh.has_table:
                cols=[float(c.width)/prs.slide_width for c in sh.table.columns]
                rows=[float(r.height)/prs.slide_height for r in sh.table.rows]
                table=[[{'row':ri+1,'column':ci+1,'text':sh.table.cell(ri,ci).text,
                         'rect':[rect[0]+sum(cols[:ci]),rect[1]+sum(rows[:ri]),cw,rh],
                         'merged':bool(sh.table.cell(ri,ci).is_merge_origin or sh.table.cell(ri,ci).is_spanned)}
                        for ci,cw in enumerate(cols)] for ri,rh in enumerate(rows)]
            if (min(rect[2:])>.002 and contains([0,0,1,1],rect,.000001)
                    and not float(getattr(sh,'rotation',0) or 0)%360):
                shape_alt=sh._element.xpath('.//p:cNvPr')
                objects.append({'id':sh.shape_id,'name':sh.name,'kind':kind,'rect':rect,
                                'text':sh.text if sh.has_text_frame else '',
                                'alt':shape_alt[0].get('descr','') if shape_alt else '',
                                'cells':table,
                                'essential_title':bool(sh.is_placeholder and sh.placeholder_format.type in (1,3))})
        records[i]={'objects':objects,'render_sha256':sha(pictures[i]),
                    'has_native_timing':bool(slide._element.xpath('./p:timing'))}
    return records


def speech_map(report, sse=None):
    units={}
    for row in report['slides']:
        for j,seg in enumerate(row['segments'],1):
            key=f'{row["slide"]}.{j}'
            if sse is not None:
                parts=[u['text'] for u in sse.get(key,())]
            else:
                parts=[seg['speech'][a:b] for a,b in semantic_units(seg['speech'])]
            for n,txt in enumerate(parts,1):
                units[f'{key}.{n}']={'text':txt,'slide':row['slide'],'purpose':seg['purpose']}
    return units


def auto_intents(records,units):
    """Conservative defaults for a uniquely identified native figure."""
    results=[]
    for slide,row in records.items():
        eligible=[u for u,a in units.items() if a['slide']==slide and a['purpose']=='figure']
        figures=[a for a in row['objects'] if a['kind']=='chart']
        if len(figures)!=1 or not eligible or row['has_native_timing']:
            continue
        chosen=figures[0]
        results.append({'slide':slide,'unit':eligible[0],'object_id':chosen['id'],'action':'highlight',
                        'purpose':'Locate the native figure as the spoken interpretation begins',
                        'source':'unique native chart with a figure explanation'})
    return results


def write_cue_sheet(path, plan, timing=None):
    """Export cues without changing the approved scientific narration."""
    measured={e['id']:e for e in (timing or {}).get('visual_events',[])}
    lines=['# Presenter Delivery Cues', '',
           'Follow the approved Presenter Script. In PowerPoint, click at each quoted phrase,',
           'then clear a temporary cue before advancing if no later cue clears it.',
           '', f"Deck SHA-256 `{plan['deck_sha256']}`",
           '', f"Presenter Script SHA-256 `{plan['script_sha256']}`", '']
    prior=None
    for event in plan['events']:
        if prior!=event['slide']:
            prior=event['slide']
            lines.extend([f'## Slide {prior}',''])
        real=measured.get(event['id'])
        seconds=f" · video {real['start_frame']/timing['fps']:.2f} s" if real else ''
        lines.extend([f"- **{event['action'].capitalize()}** {event['purpose']}{seconds}",
                      f"  Cue at “{event['speech_excerpt']}”"])
    if plan['static_slides']:
        lines.extend(['', 'Static slides · '+', '.join(map(str,plan['static_slides']))])
    with Path(path).open('x',encoding='utf-8') as stream:
        stream.write('\n'.join(lines)+'\n')


def resolve_target(intent,row,picture):
    objects=row['objects']
    selector=intent.get('object_name')
    by_id=[a for a in objects if a['id']==intent.get('object_id')]
    by_name=[a for a in objects if a['name']==selector] if selector else []
    if selector and len(by_name)!=1:
        raise ValueError('An object name must identify exactly one rendered object.')
    selected=(by_name or by_id)
    if len(selected)!=1:
        raise ValueError('The slide object could not be identified an unambiguous way.')
    obj=selected[0]
    target=obj['rect']
    changed=bool(by_name and by_id!=by_name and intent.get('object_id') is not None)
    cell=intent.get('cell')
    evidence='native object bounds'
    if cell:
        if obj['kind']!='table' or not isinstance(cell,list) or len(cell)!=2 or any(type(n)!=int or n<1 for n in cell):
            raise ValueError('Use a valid one-based native table cell.')
        try:
            chosen=obj['cells'][cell[0]-1][cell[1]-1]
        except IndexError as error:
            raise ValueError('The table cell is outside the native table.') from error
        if chosen['merged']:
            raise ValueError('This table cell is merged. Select an unmerged cell or the table edge.')
        target=chosen['rect']
        evidence='native table cell mapped to slide'
    if 'observed_region' in intent:
        target=geometry(intent['observed_region'])
        if not contains(obj['rect'],target) or intent.get('render_sha256')!=row['render_sha256']:
            raise ValueError('A subregion needs a matching render fingerprint and must lie within its object.')
        if not intent.get('region_label','').strip():
            raise ValueError('Describe the observed scientific subregion.')
        evidence='region identified on the fingerprinted render'
    elif intent['action']=='pointer' and not cell:
        raise ValueError('A pointer needs a localized subregion or a confirmed cell.')
    with Image.open(picture) as im:
        image=im.convert('RGB')
        x,y,w,h=target
        patch=image.crop((int(x*image.width),int(y*image.height),int((x+w)*image.width),int((y+h)*image.height)))
        if not patch.width or not patch.height or max(ImageStat.Stat(patch).stddev)<2:
            raise ValueError('The selected target contains no distinguishable rendered content.')
    return obj,geometry(target),evidence,changed



def ink_bounds(image, rect, background):
    with Image.open(image) as source:
        x,y,w,h=rect
        l,t,r,b=(round(x*source.width),round(y*source.height),
                 round((x+w)*source.width),round((y+h)*source.height))
        cropped=source.convert('RGB').crop((l,t,r,b))
        difference=ImageChops.difference(cropped,Image.new('RGB',cropped.size,tuple(background)))
        ink=ImageOps.grayscale(difference).point(lambda x: 255 if x>20 else 0).getbbox()
        if ink is None:
            raise ValueError('The independent annotation has no distinguishable text ink.')
        left,top,right,bottom=ink
        pixels=(max(0,l+left-8),max(0,t+top-7),min(source.width,l+right+8),min(source.height,t+bottom+7))
        a,c,e,f=pixels
        return [a/source.width,c/source.height,(e-a)/source.width,(f-c)/source.height]



def safe_outline(image, ink, background, *, ellipse):
    """Check the actual projected stroke against intact foreground content."""
    with Image.open(image) as source:
        picture=source.convert('RGB')
        foreground=ImageOps.grayscale(ImageChops.difference(
            picture,Image.new('RGB',picture.size,tuple(background)))).point(lambda v:255 if v>27 else 0)
        x,y,w,h=ink
        grow=.24
        expanded=[x-w*grow,y-h*grow,w*(1+2*grow),h*(1+2*grow)]
        candidates=[('ellipse',expanded),('outline',ink)] if ellipse else [('outline',ink)]
        for kind,rect in candidates:
            if not contains([0,0,1,1],rect,0):
                continue
            a,b,c,d=rect
            l,t,r,q=(round(a*source.width),round(b*source.height),
                     round((a+c)*source.width),round((b+d)*source.height))
            stroke=Image.new('L',picture.size)
            canvas=ImageDraw.Draw(stroke)
            trace=canvas.ellipse if kind=='ellipse' else canvas.rectangle
            trace((l-2,t-2,r+2,q+2),outline=255,width=8)
            if ImageChops.multiply(stroke,foreground).histogram()[255]<=8:
                return kind,rect
    raise ValueError('The temporary border would touch existing scientific text.')

def cue_color(request, background, fallback, design_profile=None):
    from academic_review import contrast
    from figure import semantic_color
    reference = '#' + bytes(background).hex()
    choice = request.get('semantic')
    if choice:
        if not isinstance(choice,dict):
            raise ValueError('Name a scientific palette and role for the emphasis.')
        if request.get('accent'):
            raise ValueError('Use the scientific role rather than a separate arbitrary accent.')
        return semantic_color({**(design_profile or {}),'background':reference},choice['palette'],choice['role'])
    color = request.get('accent',(design_profile or {}).get('primary',fallback))
    if not isinstance(color,str) or not re.fullmatch(r'#[0-9A-Fa-f]{6}',color):
        raise ValueError('Use a valid accent color.')
    if contrast(color,reference)<4.5:
        if not request.get('accent'):
            dark = contrast('#FFFFFF', reference)>contrast('#000000', reference)
            color = '#FFD19C' if dark else '#793D22'
        if contrast(color,reference)<4.5:
            raise ValueError('The emphasis accent fails contrast against the actual slide.')
    return color.upper()


def intersects(a,b):
    return (max(a[0],b[0]) < min(a[0]+a[2],b[0]+b[2]) and
            max(a[1],b[1]) < min(a[1]+a[3],b[1]+b[3]))


def nearby_content(objects, target_id):
    return [other['rect'] for other in objects if other['id']!=target_id
            and (other['text'].strip() or other['kind'] in {'chart','table','picture','shape'})]


def localized_emphasis(request,obj,target,picture,objects,design_profile=None):
    """Check the actual stroke and protect geometry of unrelated slide content."""
    backdrop=uniform_background(picture,target)
    if backdrop is None:
        raise ValueError('No clean margin for a localized emphasis; choose a clearer target or keep the slide static.')
    others=nearby_content(objects,obj['id'])
    color=cue_color(request,backdrop,'#963C1A',design_profile)
    if request['action']=='pointer':
        rect=pointer_rect(target)
        if not contains([0,0,1,1],rect,0) or any(intersects(rect,other) for other in others):
            raise ValueError('The pointer footprint would cover unrelated content.')
        background=uniform_background(picture,rect)
        if background is None:
            raise ValueError('The rendered pointer footprint is not clear.')
        with Image.open(picture) as source:
            x,y,w,h=rect
            box=round(x*source.width),round(y*source.height),round((x+w)*source.width),round((y+h)*source.height)
            patch=source.convert('RGB').crop(box)
            if max(ImageStat.Stat(patch).stddev)>5:
                raise ValueError('The pointer footprint would cover rendered content.')
        return {'shape':'dot','color':cue_color(request,background,'#963C1A',design_profile),'emphasis_rect':rect,
                'raster_clearance':'pointer footprint clear'}
    is_text = obj['kind']=='text' and obj['text'].strip()
    ink=ink_bounds(picture,target,backdrop) if is_text else target
    if not is_text and target[2]*target[3]>.24:
        raise ValueError('Select a meaningful figure region rather than framing most of the slide.')
    style,rect=safe_outline(picture,ink,backdrop,ellipse=request.get('style')=='ellipse')
    x,y,w,h=rect
    pad=.004
    bands=([x-pad,y-pad,w+2*pad,2*pad],[x-pad,y+h-pad,w+2*pad,2*pad],
           [x-pad,y,2*pad,h],[x+w-pad,y,2*pad,h])
    if any(intersects(edge,other) for edge in bands for other in others):
        raise ValueError('The emphasis frame would touch an unrelated slide object.')
    return {'shape':style,'color':color,'emphasis_rect':rect,
            'raster_clearance':'projected stroke clear'}


def verify_cue_anchor(request, obj, unit):
    if request.get('speech_anchor'):
        # The exact anchor has already been checked against this measured unit.
        return
    if (request.get('source')=='unique native chart with a figure explanation'
            and obj['kind']=='chart' and unit['purpose']=='figure'):
        return
    tokens=lambda text: set(re.findall(r'[^\W\d_]{4,}',text.casefold()))
    if (tokens(obj['text']+' '+obj['alt']+' '+obj['name']) & tokens(unit['text'])
            - {'figure','chart','table','slide','text','hình','bảng'}):
        return
    raise ValueError('Bind the cue to an exact Presenter Script phrase that refers to this evidence.')


def annotation_parameters(request, obj, picture, speech, language, design_profile=None):
    from collections import Counter
    from decimal import Decimal
    from speech_review import canonical, numeric
    role=request.get('scientific_role')
    if role not in DISCLOSURE_ROLES or obj['name'].endswith((':title',':reference')):
        raise ValueError('Reserve staged disclosure for approved supplementary or key finding annotations.')
    if request.get('observed_region') or request.get('cell'):
        raise ValueError('Reveal the independent editable text object, not part of a graphic.')
    anchor=request.get('speech_anchor')
    if not anchor or anchor not in speech:
        raise ValueError('Disclose the annotation at an exact verified phrase in one speech unit.')
    text=obj['text']
    value=request.get('value')
    if role!='key_message':
        if not isinstance(value,str) or not re.search(r'\d',value) or value not in text:
            raise ValueError('Use the exact approved numeric value printed in the annotation.')
        def number_keys(phrase):
            return Counter((Decimal(token.rstrip('%/')).normalize(),token.endswith('%'))
                           for token in numeric(canonical(phrase,language)))
        if (not number_keys(value) or number_keys(value)-number_keys(anchor)
                or number_keys(text)-number_keys(anchor)):
            raise ValueError('Approved numeric values must be present in both the native object and the anchored speech unit.')
    focus=localized_emphasis(request,obj,obj['rect'],picture,request.get('_objects',[]),design_profile)
    return {**focus,
            'scientific_role':role,'approved_value':value,
            'evidence':{'source':'approved native text and exact Presenter Script phrase',
                        'annotation_sha256':sha256(text.encode('utf-8')).hexdigest(),
                        'speech_anchor':anchor},
            'initial_visibility':'hidden','final_visibility':'retained',
            'emphasis_lifetime':'ends at measured hold or transfers on the next live click',
            'native':'editable text and emphasis shape on the same click',
            'video':'pitch-independent reveal and emphasis on measured speech-unit onset'}

def compile_plan(deck, report, pictures, intents=None, sse=None, *, design_profile=None):
    if report.get('brief',{}).get('animation_requirement')=='none':
        if intents:
            raise ValueError('The original request prohibits animation.')
        intents=[]
    if report.get('final_progressive_sha256'):
        raise ValueError('Use the already approved progressive delivery workflow for this deck.')
    if presenter.sha(deck)!=report['final_deck_sha256']:
        raise ValueError('Delivery plan requires the approved deck.')
    records=inventory(deck,pictures)
    speech=speech_map(report,sse)
    events=[]
    review=[]
    source=auto_intents(records,speech) if intents is None else intents
    language='vi' if report.get('brief',{}).get('language','').lower().startswith('vi') else 'en'
    staged=set()
    used_units=set()
    emphasized=set()
    for i,request in enumerate(source,1):
        identifier=f'visual-{i:03d}'
        action=request.get('action')
        number=request.get('slide')
        unit=request.get('unit')
        disposition=[]
        try:
            if action not in ACTIONS or number not in records or not request.get('purpose','').strip():
                raise ValueError('The event lacks a slide, valid action or communication purpose.')
            if records[number]['has_native_timing']:
                raise ValueError('This slide has timing authored elsewhere. Preserve it and use a verified capture.')
            if unit not in speech or speech[unit]['slide']!=number or (
                    request.get('speech_anchor') and request['speech_anchor'] not in speech[unit]['text']):
                anchor=request.get('speech_anchor','').strip()
                matches=[k for k,u in speech.items() if u['slide']==number and anchor and anchor in u['text']]
                if len(matches)!=1:
                    raise ValueError('The speech anchor is missing or ambiguous on this slide.')
                unit=matches[0]
                disposition.append('retimed to the beginning of the uniquely matched speech unit')
            obj,target,basis,corrected=resolve_target(request,records[number],pictures[number])
            if corrected:
                disposition.append('reassigned to the verified named slide object')
            verify_cue_anchor(request,obj,speech[unit])
            if unit in used_units:
                raise ValueError('A cue already occupies this narration unit; keep only the primary evidence focus.')
            if action not in REVEALS and (number,obj['id'],tuple(target)) in emphasized:
                raise ValueError('This evidence focus was already shown on the slide.')
            requested_duration=request.get('duration',2.5)
            if type(requested_duration) not in (float,int) or not math.isfinite(requested_duration):
                raise ValueError('The visual duration must be finite.')
            duration=max(.6,min(MAX_HOLD,requested_duration))
            if duration!=requested_duration:
                disposition.append('bounded emphasis to a useful inspection interval')
            if request.get('style') not in (None,'outline','ellipse','dot'):
                disposition.append('replaced obstructive fill with transparent outline or small pointer')
            parameters={'shape':'ellipse' if request.get('style')=='ellipse' else
                        'outline' if action=='highlight' else 'dot'}
            if action in REVEALS:
                if (obj['kind']!='text' or not obj['text'].strip() or request.get('essential_context')
                        or obj['essential_title'] or obj['name'].endswith((':title',':reference'))):
                    raise ValueError('A reveal may only hide a verified independent text object. Keep interpreting context visible.')
                if (number,obj['id']) in staged:
                    raise ValueError('Reveal each approved annotation only once.')
                if any(intersects(target,rect) for rect in nearby_content(records[number]['objects'],obj['id'])):
                    raise ValueError('An independent reveal would cover another scientific object.')
                color=uniform_background(pictures[number],target)
                if color is None:
                    raise ValueError('The background of this independent reveal is not uniform.')
                if action=='scientific_reveal':
                    parameters=annotation_parameters({**request,'_objects':records[number]['objects']},
                                                     obj,pictures[number],speech[unit]['text'],language,design_profile)
                    if request.get('style')=='ellipse' and parameters['shape']!='ellipse':
                        disposition.append('replaced a touching ellipse with a clear outline around the annotation')
                    if not any(item['slide']==number and tuple(map(int,k.split('.')))<tuple(map(int,unit.split('.')))
                               for k,item in speech.items()):
                        raise ValueError('Keep an initial context state before the scientific reveal.')
                entrance=request.get('entrance')
                if entrance is not None:
                    if entrance not in ('appear','fade'):
                        raise ValueError('Choose native appear or fade for a scientific disclosure.')
                    parameters['entrance']=entrance
                if re.search(r'\d',obj['text']) and not any(
                        evidence['slide']==number and tuple(map(int,key.split('.')))<tuple(map(int,unit.split('.')))
                        for key,evidence in speech.items()):
                    raise ValueError('Keep a spoken initial context state before a progressive number.')
                staged.add((number,obj['id']))
            else:
                color=None
                parameters=localized_emphasis(request,obj,target,pictures[number],records[number]['objects'],design_profile)
                emphasized.add((number,obj['id'],tuple(target)))
            used_units.add(unit)
            events.append({'id':identifier,'slide':number,'unit':unit,'action':action,'target_id':obj['id'],
                           'target':target,'geometry_evidence':basis,'render_sha256':records[number]['render_sha256'],
                           'purpose':request['purpose'],'speech_excerpt':speech[unit]['text'],
                           **({'semantic':request['semantic']} if request.get('semantic') else {}),
                           'trigger':'measured speech-unit onset','duration':duration,'background':color,
                           'parameters':parameters,
                           'expected_state':'visible until slide end' if action in REVEALS else 'temporary emphasis inside speech unit',
                           'verification':['before','during','after']})
            review.append({'event':identifier,'outcome':'corrected' if disposition else 'ready','decisions':disposition})
        except (ValueError,TypeError,KeyError) as error:
            review.append({'event':identifier,'outcome':'omitted','reason':str(error)})
    events.sort(key=lambda e:(e['slide'],*[int(x) for x in e['unit'].split('.')]))
    return {'schema':SCHEMA,'focus_policy':FOCUS_POLICY,'deck_sha256':sha(deck),'script_sha256':report['script_payload_sha256'],
            'render_sha256':{str(k):r['render_sha256'] for k,r in records.items()},
            'events':events,'planning_review':review,
            'slide_states':{str(k):{'initially_hidden':[e['target_id'] for e in events
                                                         if e['slide']==k and e['action'] in REVEALS],
                                   'essential_visible':[o['id'] for o in r['objects']
                                    if not any(e['slide']==k and e['target_id']==o['id'] and e['action'] in REVEALS
                                               for e in events)],
                                   'final':'all approved scientific content visible; emphasis cleared'}
                           for k,r in records.items()},
            'static_slides':[k for k in records if not any(e['slide']==k for e in events)]}


def uniform_background(image, rect):
    with Image.open(image) as im:
        im=im.convert('RGB')
        x,y,w,h=rect
        a,b,c,d=round(x*im.width),round(y*im.height),round((x+w)*im.width),round((y+h)*im.height)
        if min(a,b,im.width-c,im.height-d)<4:
            return None
        edge=im.crop((a-3,b-3,c+3,b))
        side=im.crop((a-3,b,a,d))
        stats=[ImageStat.Stat(z) for z in (edge,side)]
        if max(max(z.stddev) for z in stats)>5 or max(abs(a-b) for a,b in zip(stats[0].mean,stats[1].mean))>10:
            return None
        return [round(n) for n in stats[0].mean]


def check_plan(plan,deck,report,pictures):
    if (plan.get('schema')!=SCHEMA or plan.get('deck_sha256')!=sha(deck)
            or plan.get('script_sha256')!=report['script_payload_sha256']
            or plan.get('render_sha256')!={str(k):sha(v) for k,v in pictures.items()}):
        raise ValueError('The Visual Delivery Plan does not match the approved deck, script and slide renders.')
    return plan


def pointer_rect(rect):
    x,y,w,h=rect
    # Offset it toward the left edge of the evidence. Never paint over the target.
    px=x-.019 if x>.020 else min(.983,x+w+.006)
    return [px,min(.98,y+h*.4),.012,.012]


def video_events(plan):
    groups={}
    for event in plan['events']:
        groups.setdefault(event['unit'],[]).append(event)
    return groups


NS='http://schemas.openxmlformats.org/presentationml/2006/main'


def node(parent,tag,**attributes):
    return etree.SubElement(parent,'{'+NS+'}'+tag,attrib={k:str(v) for k,v in attributes.items()})


def hide_or_show(parent, nt, object_id, visible, *, delay=0):
    effect=node(parent,'set')
    behavior=node(effect,'cBhvr')
    active=node(behavior,'cTn',id=next(nt),dur=1,fill='hold')
    node(node(active,'stCondLst'),'cond',delay=delay)
    node(node(behavior,'tgtEl'),'spTgt',spid=object_id)
    node(node(behavior,'attrNameLst'),'attrName').text='style.visibility'
    node(node(effect,'to'),'strVal',val='visible' if visible else 'hidden')


def timeline(root, commands):
    import itertools
    nt=itertools.count(1)
    timing=node(root,'timing')
    terminal=root.find('{'+NS+'}extLst')
    if terminal is not None:
        root.insert(list(root).index(terminal),timing)
    top=node(node(node(timing,'tnLst'),'par'),'cTn',id=next(nt),dur='indefinite',restart='never',nodeType='tmRoot')
    seq=node(node(top,'childTnLst'),'seq',concurrent=1,nextAc='seek')
    chain=node(seq,'cTn',id=next(nt),dur='indefinite',nodeType='mainSeq')
    seq_list=node(chain,'childTnLst')
    builds=[]
    effect_groups=itertools.count()
    for gather in commands:
        click=node(node(seq_list,'par'),'cTn',id=next(nt),fill='hold')
        node(node(click,'stCondLst'),'cond',delay='indefinite')
        starts=node(node(node(click,'childTnLst'),'par'),'cTn',id=next(nt),fill='hold')
        node(node(starts,'stCondLst'),'cond',delay=0)
        effects=node(starts,'childTnLst')
        for index,(target,mode) in enumerate(gather):
            entering=mode!='disappear'
            group_id=next(effect_groups)
            click_type='clickEffect' if index==0 else 'withEffect'
            group=node(node(effects,'par'),'cTn',id=next(nt),presetID=1 if mode=='appear' else 10,
                       presetClass='entr' if entering else 'exit',
                       presetSubtype=0,fill='hold',grpId=group_id,nodeType=click_type)
            node(node(group,'stCondLst'),'cond',delay=0)
            collection=node(group,'childTnLst')
            if entering:
                hide_or_show(collection,nt,target,True)
            if mode!='appear':
                effect=node(collection,'animEffect',transition='in' if entering else 'out',filter='fade')
                behavior=node(effect,'cBhvr')
                duration=250
                node(behavior,'cTn',id=next(nt),dur=duration)
                node(node(behavior,'tgtEl'),'spTgt',spid=target)
                if not entering:
                    hide_or_show(collection,nt,target,False,delay=duration-1)
            builds.append((target,group_id))
    for prefix,event in (('prev','onPrev'),('next','onNext')):
        condition=node(node(seq,prefix+'CondLst'),'cond',evt=event,delay=0)
        node(node(condition,'tgtEl'),'sldTgt')
    build_list=node(timing,'bldLst')
    for target,group_id in builds:
        node(build_list,'bldP',spid=target,grpId=group_id)
    return timing


def author_native(source, report, plan, output):
    """Write only planned slide XML entries. Preserve the package and original notes."""
    from copy import deepcopy
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.dml.color import RGBColor
    from pptx.util import Pt

    if plan.get('deck_sha256')!=sha(source) or plan.get('script_sha256')!=report['script_payload_sha256']:
        raise ValueError('The native delivery plan is bound to a different deck or script.')
    if Path(output).exists():
        raise ValueError('Choose a new animated presentation path.')
    deck=Presentation(source)
    changes={}
    slides=[]
    for slide_index,slide in enumerate(deck.slides,1):
        selected=[e for e in plan['events'] if e['slide']==slide_index]
        if not selected:
            continue
        if slide._element.xpath('./p:timing'):
            raise ValueError('Existing native timing must remain untouched.')
        part=slide.part.partname.lstrip('/')
        original=deepcopy(slide._element)
        from itertools import groupby
        commands=[]
        current=[]
        recolored=set()
        shapes={sh.shape_id:sh for sh in slide.shapes}
        for _,unit_events in groupby(selected,key=lambda e:e['unit']):
            command=[(target,'disappear') for target in current]
            current=[]
            for e in unit_events:
                params=e['parameters']
                if e['action'] in REVEALS:
                    command.append((e['target_id'],params.get('entrance','fade')))
                    if e['action']=='reveal':
                        continue
                    shape=shapes[e['target_id']]
                    if sha256(shape.text.encode('utf-8')).hexdigest()!=params['evidence']['annotation_sha256']:
                        raise ValueError('The approved annotation changed before native authoring.')
                    for paragraph in shape.text_frame.paragraphs:
                        for run in paragraph.runs:
                            run.font.color.rgb=RGBColor.from_string(params['color'][1:])
                    recolored.add(shape.shape_id)
                rect=params.get('emphasis_rect') or (pointer_rect(e['target']) if e['action']=='pointer' else e['target'])
                x,y,w,h=rect
                oval=e['action']=='pointer' or params['shape']=='ellipse'
                sh=slide.shapes.add_shape(MSO_SHAPE.OVAL if oval else MSO_SHAPE.RECTANGLE,
                                        round(x*deck.slide_width),round(y*deck.slide_height),
                                        round(w*deck.slide_width),round(h*deck.slide_height))
                sh.name='APS delivery '+e['id']
                sh.fill.background()
                if e['action']=='pointer':
                    sh.fill.solid()
                    sh.fill.fore_color.rgb=RGBColor.from_string(params.get('color','#B44F15')[1:])
                    sh.line.color.rgb=RGBColor.from_string('FFFFFF')
                else:
                    sh.line.color.rgb=RGBColor.from_string(params.get('color','#B44F15')[1:])
                sh.line.width=Pt(1.6 if plan.get('focus_policy')==FOCUS_POLICY else 2 if e['action']=='scientific_reveal' else 2.5)
                style=sh._element.find('{'+NS+'}style')
                if style is not None:
                    sh._element.remove(style)
                command.append((sh.shape_id,'fade'))
                current.append(sh.shape_id)
            commands.append(command)
        if current:
            commands.append([(target,'disappear') for target in current])
        timeline(slide._element,commands)
        targets={str(sh.shape_id) for sh in slide.shapes}
        actual={item.get('spid') for item in slide._element.xpath('./p:timing//p:spTgt')}
        if not actual or not actual<=targets or len(presenter.native_clicks(slide))!=len(commands):
            raise ValueError('Native effect targets or click sequence failed verification.')
        clean=deepcopy(slide._element)
        for transient in clean.xpath('./p:cSld/p:spTree/p:sp[p:nvSpPr/p:cNvPr[starts-with(@name, "APS delivery ")]]'):
            transient.getparent().remove(transient)
        clean.remove(clean.xpath('./p:timing')[0])
        for ident in recolored:
            path=f'./p:cSld/p:spTree/p:sp[p:nvSpPr/p:cNvPr[@id="{ident}"]]/p:txBody'
            original_text=original.xpath(path)[0]
            edited_text=clean.xpath(path)[0]
            from pptx.oxml.ns import qn
            if [n.text for n in original_text.iter(qn('a:t'))]!=[n.text for n in edited_text.iter(qn('a:t'))]:
                raise ValueError('An annotation value or scientific wording changed.')
            for before,after in zip(original_text.iter(qn('a:r')),edited_text.iter(qn('a:r')),strict=True):
                before_properties=before.find(qn('a:rPr'))
                after_properties=after.find(qn('a:rPr'))
                if before_properties is None:
                    if after_properties is not None:
                        if set(after_properties.attrib) or any(child.tag!=qn('a:solidFill') for child in after_properties):
                            raise ValueError('Undeclared annotation formatting change.')
                        after.remove(after_properties)
                else:
                    before_fill=before_properties.find(qn('a:solidFill'))
                    after_fill=after_properties.find(qn('a:solidFill'))
                    if after_fill is not None:
                        after_properties.remove(after_fill)
                    if before_fill is not None:
                        after_properties.insert(list(before_properties).index(before_fill),deepcopy(before_fill))
        if etree.tostring(clean,method='c14n')!=etree.tostring(original,method='c14n'):
            raise ValueError('An existing original slide object was changed.')
        changes[part]=etree.tostring(slide._element,xml_declaration=True,encoding='UTF-8',standalone=True)
        slides.append({'slide':slide_index,'manual_clicks':len(commands),'events':[e['id'] for e in selected],
                       'styled_annotation_ids':sorted(recolored)})
    with ZipFile(source) as src, ZipFile(output,'x') as dest:
        for entry in src.infolist():
            dest.writestr(entry,changes.get(entry.filename,src.read(entry.filename)))
    with ZipFile(source) as src,ZipFile(output) as dst:
        unequal={name for name in src.namelist() if sha256(src.read(name)).digest()!=sha256(dst.read(name)).digest()}
        if unequal!=set(changes) or dst.testzip():
            raise ValueError('Preserved package parts failed integrity verification.')
    return {'animated_sha256':sha(output),'checked_slides':slides,'modified_parts':sorted(changes),
            'validation':'native timing authored and package verified','playback':'requires application observation'}


def localized_execution(event, timing, intervals, before, during, after, source_size):
    """Check the actual focused and clear frames while leaving the surrounding content intact."""
    import narrated_media as media

    params=event['parameters']
    x,y,r,b=media.fit_box(params.get('emphasis_rect',event['target']),source_size)
    target=media.fit_box(event['target'],source_size)
    if event['action']=='reveal':
        expected=Image.new('RGB',during.crop(target).size,tuple(event['background']))
        hidden=media.visual_difference(before.crop(target),expected) if before else None
        disclosed=media.visual_difference(during.crop(target),expected)
        retained=media.visual_difference(during.crop(target),after.crop(target))
        return {'initial_vs_background':hidden,'disclosed_ink':disclosed,'retained_after_cue_delta':retained,
                'passed':(hidden is None or hidden<=2.5) and disclosed>.45 and retained<=3.5}
    if event['action']=='pointer':
        sample=(x,y,r,b)
    else:
        middle=(x+r)//2
        sample=(max(x,middle-20),y,min(r,middle+20),min(b,y+8))
    focus=media.visual_difference(during.crop(sample),after.crop(sample))
    difference=ImageOps.grayscale(ImageChops.difference(during,after))
    ImageDraw.Draw(difference).rectangle((x-8,y-8,r+8,b+8),fill=0)
    if event['action']=='scientific_reveal':
        ImageDraw.Draw(difference).rectangle(target,fill=0)
    spill=sum(difference.histogram()[40:])
    duration=(timing['end_frame']-timing['start_frame'])/media.FPS
    peak=max((len(row['overlays']) for row in intervals),default=0)
    return {'border_or_pointer_delta':round(focus,3),'outside_changed_pixels':spill,
            'measured_hold_seconds':round(duration,2),'peak_simultaneous_overlays':peak,
            'passed':focus>.50 and spill<=240 and duration<=MAX_HOLD and peak<=1}


def execution_review(plan,timeline,stage):
    import narrated_media as media
    video=stage/'Narrated-Presentation.mp4'
    events={e['id']:e for e in timeline.visual_events}
    frame_sets=[]
    visual_issues=[]
    restrained=plan.get('focus_policy')==FOCUS_POLICY
    for e in plan['events']:
        event=events.get(e['id'])
        if event is None:
            frame_sets.append({'id':e['id'],'finding':'not executed on a measured speech unit'})
            continue
        a,b=event['start_frame'],event['end_frame']
        samples={}
        decoded={}
        for name,frame in [('before',a-1),('during',(a+b-1)//2),('after',b)]:
            if 0<=frame<timeline.frame:
                image=media.decode_frame(video,frame)
                decoded[name]=image
                samples[name]={'frame':frame,'sha256_decoded_rgb':sha256(image.tobytes()).hexdigest()}
        checked={}
        if e['action']=='scientific_reveal' and set(samples)!={'before','during','after'}:
            visual_issues.append({'id':e['id'],'finding':'A required disclosure state is missing.'})
        if e['action']=='scientific_reveal' and set(samples)=={'before','during','after'}:
            interval=next(row for row in timeline.events if row['start_frame']<=a<row['end_frame'])
            picture=next(source for frame,_,source,_ in timeline.visual_checks if frame==interval['end_frame']-1)
            with Image.open(picture) as fig:
                region=media.fit_box(e['target'],fig.size)
                ring=media.fit_box(e['parameters']['emphasis_rect'],fig.size)
            images=decoded
            before,during,after=(images[key].crop(region) for key in ('before','during','after'))
            clean=Image.new('RGB',before.size,tuple(e['background']))
            final_frame=max(row['end_frame']-1 for row in timeline.events if row['slide']==e['slide'])
            final=media.decode_frame(video,final_frame).crop(region)
            samples['final']={'frame':final_frame,'sha256_decoded_rgb_region':sha256(final.tobytes()).hexdigest()}
            mid=(ring[0]+ring[2])//2
            border=(max(ring[0],mid-16),ring[1],min(ring[2],mid+16),min(ring[3],ring[1]+8))
            strength=media.visual_difference(images['during'].crop(border),images['after'].crop(border))
            checked={'initial_region_vs_background':round(media.visual_difference(before,clean),3),
                     'retained_region_vs_initial':round(media.visual_difference(after,before),3),
                     'temporary_border_change':round(strength,3),
                     'retained_at_slide_end':round(media.visual_difference(final,before),3),
                     'hold_seconds':round((b-a)/media.FPS,2),
                     'checked':'blank initial annotation, visible colored value, cleared border, visible final value'}
            if (checked['initial_region_vs_background']>2.5 or checked['retained_region_vs_initial']<.45
                    or checked['retained_at_slide_end']<.45 or strength<.6):
                visual_issues.append({'id':e['id'],'finding':'The rendered annotation or emphasis did not meet disclosure checks.'})
        focus={}
        if restrained and {'during','after'}<=samples.keys():
            covered=[row for row in timeline.events if row['start_frame']<b and a<row['end_frame']]
            interval=covered[0]
            is_same_slide=lambda frame:any(row['slide']==e['slide'] and row['start_frame']<=frame<row['end_frame']
                                          for row in timeline.events)
            if is_same_slide(b):
                source=next(p for frame,_,p,_ in timeline.visual_checks if frame==interval['end_frame']-1)
                with Image.open(source) as rendition:
                    previous=decoded.get('before') if is_same_slide(a-1) else None
                    focus=localized_execution(e,event,covered,previous,decoded['during'],decoded['after'],rendition.size)
                if not focus['passed']:
                    visual_issues.append({'id':e['id'],'finding':'Rendered focus failed duration, clearance or disclosure review.'})
            else:
                visual_issues.append({'id':e['id'],'finding':'No same-slide clear frame followed the cue.'})
        elif restrained:
            visual_issues.append({'id':e['id'],'finding':'The rendered active or clear frame is missing.'})
        frame_sets.append({**event,'slide':e['slide'],'action':e['action'],
                           'samples':samples,'target':e['target'],**({'disclosure':checked} if checked else {}),
                           **({'focus_audit':focus} if focus else {})})
    return {'schema':1,'outcome':'RENDERED_EVENTS_VERIFIED' if len(events)==len(plan['events']) and not visual_issues else
             'VISUAL_DELIVERY_PARTIAL','sampled_events':frame_sets,'verified_video_sha256':sha(video),
            'verified_motion_frames':len(timeline.visual_frames),
            'planning_review':plan['planning_review'],'visual_issues':visual_issues,
            'perception':'Measured execution and rendered-state evidence. Audience comprehension requires separate review.'}
