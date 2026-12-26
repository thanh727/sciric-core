#!/usr/bin/env python3
"""APS: production and academic review of presentations from existing results."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import importlib.metadata
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn
from lxml import etree
import figure
import academic_review
import evidence_integrity
import raster_review
import director
import decoration
import projection
import presenter
import audience
import presentation_features

HERE=Path(__file__).resolve().parent
DEFAULT=HERE.parent/'profiles/default.json'
ID=re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
VERSION=re.compile(r'^v[0-9]{4,}$')
W=40/3; H=7.5
EMU=914400


def read_json(p): return json.loads(Path(p).read_text(encoding='utf-8'))
def canonical(o): return json.dumps(o,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
def digest(b): return hashlib.sha256(b).hexdigest()
def sha(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()
def dump(p,o):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(o,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
def emit(o,out=None):
    if out: dump(out,o)
    print(json.dumps(o,ensure_ascii=False,indent=2))
def in_workspace(work,p,exists=True):
    p=Path(p); p=(work/p).resolve() if not p.is_absolute() else p.resolve()
    if not p.is_relative_to(work): raise ValueError('Path outside authorized workspace: '+str(p))
    if exists and not p.is_file(): raise ValueError('Missing file: '+str(p))
    return p

def profile(path):
    p=read_json(path)
    base=read_json(DEFAULT)
    if p.get('approval')=='candidate_unapproved': raise ValueError('This extracted profile is an unapproved reference. Use the built-in profile or a '
                                               'validated job-local design for delegated production.')
    required=['font','title_pt','body_pt','label_pt','tick_pt','caption_pt','reference_pt','background','foreground','primary','secondary','grid','group_colors','min_dpi']
    if not all(k in p for k in required): raise ValueError('Incomplete design profile')
    if not isinstance(p['font'],str) or not p['font'].strip(): raise ValueError('Missing font')
    for k in ('title_pt','body_pt','label_pt','tick_pt','caption_pt','reference_pt'):
        if isinstance(p[k],bool) or not isinstance(p[k],(int,float)) or not 8<=p[k]<=60: raise ValueError('Invalid font size: '+k)
    if p['title_pt']<p['body_pt']: raise ValueError('Title must not be smaller than body')
    if not isinstance(p['group_colors'],dict): raise ValueError('group_colors must be an object')
    for c in [p[k] for k in ('background','foreground','primary','secondary','grid')]+list(p['group_colors'].values()):
        if not isinstance(c,str) or not re.fullmatch(r'#[0-9A-Fa-f]{6}',c): raise ValueError('Invalid hex color')
    if not isinstance(p['min_dpi'],(int,float)) or not 150<=p['min_dpi']<=600: raise ValueError('min_dpi must be 150-600')
    figure.validate_palettes(p)
    from matplotlib.font_manager import FontProperties,findfont
    findfont(FontProperties(family=p['font']),fallback_to_default=False)
    return {**base,**p}


def asset_path(work,id,version):
    if not ID.fullmatch(id) or not VERSION.fullmatch(version): raise ValueError('Invalid asset identity/version')
    p=(work/'.aps/assets'/id/version).resolve()
    if not p.is_relative_to(work): raise ValueError('Registry path outside workspace')
    return p


def verify_asset(work,id,version):
    d=asset_path(work,id,version);errors=[]
    try:
        m=read_json(d/'manifest.json')
        if (d/'manifest.sha256').read_text().strip()!=sha(d/'manifest.json'): errors.append('manifest hash mismatch')
        if m['asset_id']!=id or m['version']!=version: errors.append('identity mismatch')
        required = {'output', 'spec', 'profile'}
        if m['engine'] != 'imported-png':
            required.add('renderer')
        if not required <= set(m['files']): errors.append('required manifest files missing')
        if m['engine'] == 'imported-png' and m['files']['output']['sha256'] != m['source']['sha256']:
            errors.append('imported PNG differs from declared source')
        for k,rec in m['files'].items():
            f=(d/rec['path']).resolve()
            if not f.is_relative_to(d) or not f.is_file() or sha(f)!=rec['sha256']: errors.append(k+' missing or hash mismatch')
        sources=m.get('sources') or [m['source']]
        for rec in sources:
            data=in_workspace(work,rec['path'])
            if sha(data)!=rec['sha256']: errors.append('source data changed: '+rec['path'])
        if digest(canonical(read_json(d/'spec.json')))!=m['spec_sha256']: errors.append('spec mismatch')
        if digest(canonical(read_json(d/'profile.json')))!=m['design_sha256']: errors.append('design mismatch')
        result=digest(canonical({rec['name']:rec['sha256'] for rec in sources})) if 'sources' in m else m['source']['sha256']
        if result!=m['result_sha256']: errors.append('result/source mismatch')
        if m.get('styling'):
            style=read_json(d/'spec.json').get('semantic_style')
            recorded=read_json(d/'execution.json')['evidence'].get('styling')
            if recorded!=m['styling'] or m['styling']['semantic']!=style:
                errors.append('scientific style differs from recorded production')
        with Image.open(d/'figure.png') as im:
            if im.format!='PNG':errors.append('wrong image format')
            im.verify()
    except Exception as e: m=None;errors.append(str(e))
    return {'status':'integrity_ok' if not errors else 'integrity_failed','asset_id':id,'version':version,'errors':errors,'manifest':m}


def visual_evidence(args, work, hashes):
    path = getattr(args, 'evidence', None)
    return evidence_integrity.execution_spec(read_json(in_workspace(work, path)), hashes) if path else None


def capture_render_receipt(folder, files, engine, evidence):
    if evidence is None:
        return
    receipt = folder / 'execution.json'
    dump(receipt, evidence_integrity.execution_record(engine, files, evidence))
    files['execution'] = {'path': receipt.name, 'sha256': sha(receipt)}


def asset_styling(work, ident, spec, design, data, result_sha, evidence, *, scripted=False, renderer_sha=None):
    # Never accept prepared renderer values from the input spec.
    if 'semantic_style' in spec:
        raise ValueError('Supply scientific role mappings, not pre-resolved styles.')
    resolved = figure.resolve_semantic_style(data, spec, design, scripted=scripted)
    prior = spec.get('restyle_from')
    decision = None
    if prior is not None:
        if not isinstance(prior, str):
            raise ValueError('Name the verified prior version of this asset.')
        verified = verify_asset(work, ident, prior)
        previous = verified['manifest']
        if verified['status'] != 'integrity_ok' or previous['engine'] == 'imported-png':
            raise ValueError('Regenerate from verified structured inputs; preserve accepted original pictures.')
        if previous['result_sha256'] != result_sha:
            raise ValueError('A restyle must use the exact previously verified result data.')
        prior_spec = read_json(asset_path(work, ident, prior) / 'spec.json')
        styling = {'width', 'height', 'dpi', 'semantics', 'semantic_style', 'restyle_from'}
        scientific = lambda settings: {k: v for k, v in settings.items() if k not in styling}
        if scientific(prior_spec) != scientific(spec):
            raise ValueError('A restyle must preserve the prior scientific plotting and mapping parameters.')
        if prior_spec.get('semantics') and prior_spec['semantics'] != spec.get('semantics'):
            raise ValueError('A restyle must preserve the prior scientific category classification.')
        if scripted and renderer_sha != previous['files']['renderer']['sha256']:
            raise ValueError('A scripted restyle must use the same reviewed R/Python renderer.')
        decision = {'treatment':'regenerated_from_verified_data','prior_version':prior,
                    'previous_result_sha256':result_sha}
    if resolved or decision:
        if evidence is None:
            raise ValueError('Provide verified scientific source locators and a successful renderer receipt for restyling.')
        if resolved:
            spec['semantic_style'] = resolved
        decision = {**(decision or {'treatment':'generated_from_verified_data'}), 'semantic':resolved}
        # This is part of the runner receipt as well as the immutable manifest.
        evidence['styling'] = decision
    return decision


def asset(args):
    work=Path(args.workspace).resolve();data=in_workspace(work,args.data);p=profile(args.profile);s=read_json(args.spec)
    figure.validate_spec(data,s); s={**s,'dpi':int(s.get('dpi',200))}
    if args.engine == 'r' and s['kind'] == 'interval':
        raise ValueError('The interval visualization uses the Python renderer')
    if s['dpi']<p['min_dpi']: raise ValueError('DPI below profile minimum')
    if not ID.fullmatch(args.id): raise ValueError('Invalid asset ID')
    base=(work/'.aps/assets'/args.id).resolve()
    if not base.is_relative_to(work): raise ValueError('Registry outside workspace')
    base.mkdir(parents=True,exist_ok=True); lock=base/'.lock'
    try: lock.mkdir()
    except FileExistsError: raise ValueError('Asset is locked; inspect previous run before clearing stale lock')
    temp=None
    try:
        n=max([int(x.name[1:]) for x in base.iterdir() if VERSION.fullmatch(x.name)]+[0])+1
        v=f'v{n:04d}'; temp=Path(tempfile.mkdtemp(prefix='.build-',dir=base));before=sha(data)
        evidence=visual_evidence(args,work,{'data':before})
        styling=asset_styling(work,args.id,s,p,data,before,evidence)
        dump(temp/'spec.json',s);dump(temp/'profile.json',p)
        renderer='figure.py' if args.engine=='python' else 'figure.R'
        shutil.copyfile(HERE/renderer,temp/renderer)
        if args.engine=='python':
            subprocess.run([sys.executable,str(temp/renderer),'--data',str(data),'--spec',str(temp/'spec.json'),'--profile',str(temp/'profile.json'),'--out',str(temp/'figure.png')],check=True)
            runtime={'python':sys.version.split()[0],'matplotlib':importlib.metadata.version('matplotlib')}
        else:
            r=shutil.which('Rscript')
            if not r: raise ValueError('Rscript not installed; install R or use --engine python')
            cols=s.get('columns',[]);x=s.get('x','');y=s.get('y','')
            _,rows=figure.read_rows(data)
            colors=figure.row_colors(rows,s,[p['group_colors'].get(row[x],p['primary']) for row in rows]) if s['kind']=='bar' else []
            if s['kind']=='table' and s.get('semantic_style'):
                colors=[s['semantic_style']['column'],*figure.row_colors(rows,s,[])]
            cmd=[r,'--vanilla',str(temp/renderer),str(data),str(temp/'figure.png'),s['kind'],str(s['width']),str(s['height']),str(s['dpi']),p['font'],str(p['label_pt']),str(p['tick_pt']),p['background'],p['foreground'],p['primary'],p['grid'],x,y,s.get('x_label',x),s.get('y_label',y),str(len(cols)),*cols,*colors]
            subprocess.run(cmd,check=True)
            runtime={'R':subprocess.check_output([r,'--version'],stderr=subprocess.STDOUT,text=True).strip()}
        if sha(data)!=before: raise ValueError('Input changed during rendering')
        with Image.open(temp/'figure.png') as im:
            expected=(round(s['width']*s['dpi']),round(s['height']*s['dpi']))
            if any(abs(a-b)>2 for a,b in zip(im.size,expected)): raise ValueError('Unexpected output dimensions')
            pixels=list(im.size)
        files={k:{'path':name,'sha256':sha(temp/name)} for k,name in [('output','figure.png'),('renderer',renderer),('spec','spec.json'),('profile','profile.json')]}
        capture_render_receipt(temp,files,args.engine,evidence)
        m={'schema_version':1,'asset_id':args.id,'version':v,'generated_at':datetime.now(timezone.utc).isoformat(),'engine':args.engine,'source':{'path':data.relative_to(work).as_posix(),'sha256':before},'result_sha256':before,'result_hash_policy':'exact prepared CSV bytes, not semantic equivalence','spec_sha256':digest(canonical(s)),'design_sha256':digest(canonical(p)),'runtime':runtime,'size_inches':[s['width'],s['height']],'size_pixels':pixels,'files':files,'scope':'presentation-only formatting of existing results','scientific_review':'not established by hashes'}
        if styling: m['styling']=styling
        dump(temp/'manifest.json',m);(temp/'manifest.sha256').write_text(sha(temp/'manifest.json')+'\n');temp.rename(base/v);temp=None
        emit({'asset_id':args.id,'version':v,'path':str(base/v),'sha256':files['output']['sha256']})
    finally:
        if temp: shutil.rmtree(temp,ignore_errors=True)
        lock.rmdir()


def script_asset(args):
    """Execute an explicitly authorized, reviewed visualization script, not code from a manifest."""
    if not args.approved_script: raise ValueError('Review script and explicitly authorize with --approved-script')
    work=Path(args.workspace).resolve();source=in_workspace(work,args.script);p=profile(args.profile);s=read_json(args.spec)
    if source.suffix.lower() not in ('.py','.r'): raise ValueError('Use a reviewed standalone Python or R script')
    if not ID.fullmatch(args.id):raise ValueError('Invalid asset ID')
    if not all(isinstance(s.get(k),(int,float)) and 1<=s[k]<=13.334 for k in ('width','height')):raise ValueError('Specify physical width and height in inches')
    dpi=int(s.get('dpi',200));s={**s,'dpi':dpi}
    if not p['min_dpi']<=dpi<=600:raise ValueError('Invalid DPI')
    declared=read_json(args.inputs)
    if not isinstance(declared,dict) or not declared or not all(ID.fullmatch(k) and isinstance(v,str) for k,v in declared.items()):raise ValueError('Inputs must map names to explicit workspace files')
    paths={k:in_workspace(work,v) for k,v in declared.items()};records=[{'name':k,'path':v.relative_to(work).as_posix(),'sha256':sha(v)} for k,v in sorted(paths.items())]
    hashes={row['name']:row['sha256'] for row in records}
    evidence=visual_evidence(args,work,hashes)
    result_sha=digest(canonical(hashes))
    script_hash=sha(source)
    category_input=(s.get('semantics') or {}).get('input') if isinstance(s.get('semantics'),dict) else None
    if s.get('semantics') and (category_input not in paths or paths[category_input].suffix.lower()!='.csv'):
        raise ValueError('Name the declared CSV input containing the scientific category column.')
    styling=asset_styling(work,args.id,s,p,paths.get(category_input),result_sha,evidence,
                         scripted=True,renderer_sha=script_hash)
    base=(work/'.aps/assets'/args.id).resolve()
    if not base.is_relative_to(work):raise ValueError('Registry outside workspace')
    base.mkdir(parents=True,exist_ok=True);lock=base/'.lock'
    try:lock.mkdir()
    except FileExistsError:raise ValueError('Asset locked; inspect previous run')
    temp=None
    try:
        n=max([int(x.name[1:]) for x in base.iterdir() if VERSION.fullmatch(x.name)]+[0])+1;v=f'v{n:04d}'
        temp=Path(tempfile.mkdtemp(prefix='.build-',dir=base));renderer='renderer'+source.suffix.lower();src_hash=sha(source);shutil.copyfile(source,temp/renderer)
        dump(temp/'spec.json',s);dump(temp/'profile.json',p);dump(temp/'inputs.json',declared)
        resolved=temp/'resolved-inputs.json';dump(resolved,{k:str(v) for k,v in paths.items()})
        if source.suffix.lower()=='.py':
            prefix=[sys.executable];engine='external-python';runtime={'python':sys.version.split()[0],'packages':{d.metadata['Name']:d.version for d in importlib.metadata.distributions() if d.metadata.get('Name')}}
        else:
            r=shutil.which('Rscript')
            if not r:raise ValueError('Rscript unavailable')
            prefix=[r,'--vanilla'];engine='external-r';runtime={'R':subprocess.check_output([r,'--version'],stderr=subprocess.STDOUT,text=True).strip()}
        # Explicitly trusted user-reviewed code; cwd is isolated, not an OS security sandbox.
        cmd=prefix+[str(temp/renderer),'--inputs',str(resolved),'--spec',str(temp/'spec.json'),'--profile',str(temp/'profile.json'),'--out',str(temp/'figure.png')]
        subprocess.run(cmd,cwd=temp,check=True,stdout=sys.stderr,timeout=300)
        if sha(source)!=src_hash or sha(temp/renderer)!=src_hash:raise ValueError('Script changed during execution')
        if src_hash!=script_hash or read_json(temp/'spec.json')!=s or read_json(temp/'profile.json')!=p or read_json(temp/'inputs.json')!=declared:raise ValueError('Renderer modified its configuration')
        for rec in records:
            if sha(paths[rec['name']])!=rec['sha256']:raise ValueError('Input changed during execution')
        resolved.unlink()
        with Image.open(temp/'figure.png') as im:
            if im.format!='PNG' or any(abs(a-b)>2 for a,b in zip(im.size,(round(s['width']*dpi),round(s['height']*dpi)))):raise ValueError('Renderer must output PNG at exact physical dimensions')
            pixels=list(im.size);im.verify()
        files={k:{'path':name,'sha256':sha(temp/name)} for k,name in [('output','figure.png'),('renderer',renderer),('spec','spec.json'),('profile','profile.json'),('input_mapping','inputs.json')]}
        capture_render_receipt(temp,files,engine,evidence)
        m={'schema_version':1,'asset_id':args.id,'version':v,'generated_at':datetime.now(timezone.utc).isoformat(),'engine':engine,'sources':records,'source_script':source.relative_to(work).as_posix(),'result_sha256':digest(canonical({x['name']:x['sha256'] for x in records})),'result_hash_policy':'canonical map of declared input byte hashes; not semantic equivalence','spec_sha256':digest(canonical(s)),'design_sha256':digest(canonical(p)),'runtime':runtime,'size_inches':[s['width'],s['height']],'size_pixels':pixels,'files':files,'scope':'user-authorized external presentation script','scientific_review':'manual source and rendered review required; declared dependencies only'}
        if styling: m['styling']=styling
        dump(temp/'manifest.json',m);(temp/'manifest.sha256').write_text(sha(temp/'manifest.json')+'\n');temp.rename(base/v);temp=None
        emit({'asset_id':args.id,'version':v,'path':str(base/v),'sha256':files['output']['sha256'],'review':'External script: verify data fidelity and declared dependencies'})
    finally:
        if temp:shutil.rmtree(temp,ignore_errors=True)
        lock.rmdir()


def import_image(args):
    """Register an approved local PNG without rendering or modifying the file."""
    work = Path(args.workspace).resolve()
    source = in_workspace(work, args.image)
    p = profile(args.profile)
    width = args.width
    if not math.isfinite(width) or not 0 < width <= W:
        raise ValueError('Provide a positive display width in inches that fits the slide')
    citation = args.source_label.strip()
    if not citation:
        raise ValueError('Give the location of the original figure or table')
    source_bytes = source.read_bytes()
    with Image.open(BytesIO(source_bytes)) as image:
        if image.format != 'PNG':
            raise ValueError('Import requires a PNG')
        pixels = list(image.size)
        image.verify()
    height = width * pixels[1] / pixels[0]
    if height > H or pixels[0] / width < p['min_dpi']:
        raise ValueError('Imported image exceeds slide height or is below minimum effective DPI')
    spec = {'kind': 'imported-png', 'width': width, 'height': height, 'citation': citation}
    base = asset_path(work, args.id, 'v0001').parent
    base.mkdir(parents=True, exist_ok=True)
    lock = base / '.lock'
    try:
        lock.mkdir()
    except FileExistsError:
        raise ValueError('Asset is locked; inspect previous run before clearing stale lock')
    try:
        next_version = 1 + max((int(x.name[1:]) for x in base.iterdir() if VERSION.fullmatch(x.name)), default=0)
        version = f'v{next_version:04d}'
        with tempfile.TemporaryDirectory(prefix='.import-', dir=base) as temp:
            stage = Path(temp) / version
            stage.mkdir()
            (stage / 'figure.png').write_bytes(source_bytes)
            dump(stage / 'spec.json', spec)
            dump(stage / 'profile.json', p)
            files = {key: {'path': name, 'sha256': sha(stage / name)} for key, name in
                     [('output', 'figure.png'), ('spec', 'spec.json'), ('profile', 'profile.json')]}
            fingerprint = files['output']['sha256']
            if sha(source) != fingerprint:
                raise ValueError('Input changed during import')
            manifest = {
                'schema_version': 1, 'asset_id': args.id, 'version': version,
                'generated_at': datetime.now(timezone.utc).isoformat(), 'engine': 'imported-png',
                'source': {'path': source.relative_to(work).as_posix(), 'sha256': fingerprint, 'citation': citation},
                'result_sha256': fingerprint, 'result_hash_policy': 'exact supplied PNG bytes',
                'spec_sha256': digest(canonical(spec)), 'design_sha256': digest(canonical(p)),
                'runtime': {}, 'size_inches': [width, height], 'size_pixels': pixels, 'files': files,
                'scope': 'verbatim import of a supplied image',
                'scientific_review': 'image integrity only; original data and algorithm are not established',
            }
            dump(stage / 'manifest.json', manifest)
            (stage / 'manifest.sha256').write_text(sha(stage / 'manifest.json') + '\n')
            stage.rename(base / version)
        emit({'asset_id': args.id, 'version': version, 'path': str(base / version), 'sha256': fingerprint})
    finally:
        lock.rmdir()


def get_color(run):
    try:
        return '#'+str(run.font.color.rgb) if run.font.color.rgb else None
    except (AttributeError,TypeError,ValueError): return None


def run_details(run):
    properties = run._r.find(qn('a:rPr'))
    return {
        'text': run.text, 'font': run.font.name,
        'size_pt': run.font.size.pt if run.font.size is not None else None,
        'color': get_color(run), 'bold': run.font.bold,
        'language': properties.get('lang') if properties is not None else None,
    }


def inspect_deck(path, *, native_graphics=False):
    prs=Presentation(path);out={'deck_sha256':sha(path),'size_inches':[prs.slide_width/EMU,prs.slide_height/EMU],'slides':[],'limitations':['Explicit run formatting only; inherited theme values and grouped/complex visual elements may not be resolved.']}
    for i,slide in enumerate(prs.slides,1):
        items=[]
        for sh in slide.shapes:
            q={'id':sh.shape_id,'name':sh.name,'type':str(sh.shape_type),'box_inches':[sh.left/EMU,sh.top/EMU,sh.width/EMU,sh.height/EMU]}
            if sh.has_text_frame:
                q['text'] = sh.text
                q['runs'] = [run_details(run) for paragraph in sh.text_frame.paragraphs
                             for run in paragraph.runs if run.text.strip()]
                q['role']='title' if sh.name=='APS:text:title' or (sh.is_placeholder and sh.placeholder_format.type in (1,3)) else 'body'
                if sh.name.startswith('APS:text:'):q['role']=sh.name.rsplit(':',1)[1]
                q['native_title'] = bool(sh.is_placeholder and sh.placeholder_format.type in (1, 3))
            if native_graphics and (sh.has_table or sh.has_chart):
                q['role'] = 'chart_label' if sh.has_chart else 'table_cell'
                try:
                    q['runs'] = decoration.graphical_text(sh)
                except (AttributeError, KeyError, ValueError):
                    q['runs'] = []
                if not q['runs']:
                    q['runs'] = [{'font': None, 'size_pt': None}]
            if sh.shape_type==MSO_SHAPE_TYPE.PICTURE:
                props = sh._element.find('.//{http://schemas.openxmlformats.org/presentationml/2006/main}cNvPr')
                q['alt'] = props.get('descr', '') if props is not None else ''
                try:q['image']={'sha256':digest(sh.image.blob),'size_pixels':list(sh.image.size),'content_type':sh.image.content_type,'crop':[sh.crop_left,sh.crop_top,sh.crop_right,sh.crop_bottom]}
                except Exception as e:q['image_error']=str(e)
            items.append(q)
        frame = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        notes = frame.text if frame is not None else ''
        try:
            fill = slide.background.fill
            color = '#' + str(fill.fore_color.rgb) if fill.fore_color.rgb else None
        except (AttributeError, TypeError, ValueError):
            color = None
        out['slides'].append({'number': i, 'slide_id': slide.slide_id, 'shapes': items, 'background_color': color,
                              'has_notes': bool(notes.strip()), 'notes_text': notes})
    return out


def extract_profile(args):
    info=inspect_deck(args.deck);p=read_json(DEFAULT);fonts=Counter();sizes={};colors={}
    for sl in info['slides']:
        for sh in sl['shapes']:
            for r in sh.get('runs',[]):
                role=sh.get('role','body')
                if r['font']:fonts[r['font']]+=len(r['text'])
                if r['size_pt']:sizes.setdefault(role,Counter())[r['size_pt']]+=len(r['text'])
                if r['color']:colors.setdefault(role,Counter())[r['color']]+=len(r['text'])
    if fonts:p['font']=fonts.most_common(1)[0][0]
    for role,c in sizes.items():
        if role+'_pt' in p:p[role+'_pt']=c.most_common(1)[0][0]
    if 'title' in colors:p['primary']=colors['title'].most_common(1)[0][0]
    if 'body' in colors:p['foreground']=colors['body'].most_common(1)[0][0]
    p['name']='Candidate from '+Path(args.deck).name;p['approval']='candidate_unapproved';p['source_deck_sha256']=info['deck_sha256'];p['observations']={'fonts':dict(fonts),'sizes':{k:dict(v) for k,v in sizes.items()},'colors':{k:dict(v) for k,v in colors.items()},'limitations':info['limitations']+['No preference, inherited font, figure style or semantic color inference is certified. Inspect rendered decks and approve/edit profile before use.']}
    emit(p,args.out)


def select_picture(deck,slide,shape):
    prs=Presentation(deck)
    if slide<1 or slide>len(prs.slides):raise ValueError('Slide index out of range')
    sl=prs.slides[slide-1];matches=[s for s in sl.shapes if s.shape_id==shape]
    if len(matches)!=1 or matches[0].shape_type!=MSO_SHAPE_TYPE.PICTURE:raise ValueError('Select a top-level picture shape')
    return prs,sl,matches[0]


def trace(args):
    work=Path(args.workspace).resolve();_,_,pic=select_picture(args.deck,args.slide,args.shape);h=digest(pic.image.blob);matches=[]
    registry=work/'.aps/assets'
    for path in sorted(registry.glob('*/*/manifest.json')):
        try:
            m=read_json(path)
            if m['files']['output']['sha256']==h:
                matches.append(verify_asset(work,path.parent.parent.name,path.parent.name))
        except Exception:continue
    if matches:
        status='registered_integrity_ok' if any(x['status']=='integrity_ok' for x in matches) else 'registered_integrity_failed'
        return emit({'status':status,'embedded_sha256':h,'matches':matches,'note':'Integrity is not scientific validation.'})
    candidates=[];checked=0;scan_limit=False
    for root,dirs,files in os.walk(work,followlinks=False):
        dirs[:]=sorted(d for d in dirs if not d.startswith('.') and d not in ('node_modules','__pycache__'))
        for f in sorted(files):
            if Path(f).suffix.lower() not in ('.png','.jpg','.jpeg','.svg','.tif','.tiff','.bmp'):continue
            checked+=1
            if checked>10000:scan_limit=True;break
            p=Path(root)/f
            if not p.resolve().is_relative_to(work):continue
            if p.stat().st_size==len(pic.image.blob) and sha(p)==h:candidates.append(p.relative_to(work).as_posix())
        if scan_limit:break
    emit({'status':'legacy_image_match_no_source' if candidates else 'untraceable','embedded_sha256':h,'image_candidates':candidates,'scan_truncated':scan_limit,'note':'Exact image bytes alone cannot identify original data or algorithm. Host may search source files; no source is certified.'})


def positive_box(b,canvas=(W,H)):
    vals=[b[k] for k in ('x','y','w','h')]
    if not all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) for x in vals):raise ValueError('Invalid block dimensions')
    x,y,w,h=vals
    if min(x,y)<0 or w<=0 or h<=0 or x+w>canvas[0]+.002 or y+h>canvas[1]+.002:raise ValueError('Block out of bounds')
    return vals

def overlap(a,b):
    x,y,w,h=a;X,Y,Ww,Hh=b
    return min(x+w,X+Ww)-max(x,X)>.02 and min(y+h,Y+Hh)-max(y,Y)>.02

def text_fits(b,p):
    from matplotlib.font_manager import FontProperties,findfont
    from PIL import ImageFont
    pt=p['title_pt' if b['role']=='statistic' else b['role']+'_pt'];res=144
    f=ImageFont.truetype(findfont(FontProperties(family=p['font'],weight='bold' if b.get('bold',b['role'] in ('title','statistic')) else 'normal'),fallback_to_default=False),round(pt*res/72))
    width=b['w']*res*.97;lines=0
    for para in b['text'].splitlines() or ['']:
        row='';lines+=1
        for word in para.split():
            if f.getlength(word)>width:raise ValueError('Single word too wide for block')
            test=(row+' '+word).strip()
            if f.getlength(test)>width:lines+=1;row=word
            else:row=test
    if lines*pt/72*1.22>b['h']+.01:raise ValueError('Text may overflow; increase box or shorten: '+b['text'][:60])


def bound_brief(work,plan):
    import briefing
    plan=read_json(in_workspace(work,plan))
    field=plan['briefing']
    if plan['status']!='ready_for_draft' or sha(in_workspace(work,field['path']))!=field['sha256']:
        raise ValueError('The approved communication plan or briefing changed.')
    adaptive=briefing.verified(work,field['path'])
    if adaptive.get('requirements')!=plan.get('requirements'):
        raise ValueError('The Director plan must carry the requirements from the approved briefing.')
    depth=plan.get('scientific_depth')
    if depth:
        from scientific_depth import verify_record
        if sha(in_workspace(work,depth['path']))!=depth['sha256']:
            raise ValueError('The Scientific Depth Plan changed after the Director approved it.')
        verify_record(work,depth['path'],field['path'])
        for entry in plan['evidence_ledger']:
            source=entry.get('source')
            if source and sha(in_workspace(work,source['path']))!=source['sha256']:
                raise ValueError(f'Scientific evidence changed for claim {entry["id"]}.')
    return adaptive,plan


def required_deck_observations(deck):
    return [{'title':presenter.title(slide), 'slide_id':slide.slide_id}
            for slide in Presentation(deck).slides]


def institution_input(work,args,adaptive=None):
    import institution
    pinned=adaptive.get('institution') if adaptive else None
    supplied=getattr(args,'institution_profile',None)
    if pinned and supplied and sha(in_workspace(work,supplied))!=pinned['sha256']:
        raise ValueError('Use the institutional profile approved in the adaptive brief.')
    if adaptive and not pinned and supplied:
        raise ValueError('Confirm the change of branding policy before applying an institutional profile.')
    path=supplied or (pinned and pinned['path'])
    if not path:
        return None
    event=adaptive['values']['event'] if adaptive else getattr(args,'event',None)
    record=institution.applicable(work,read_json(in_workspace(work,path)),event)
    if record['unresolved']:
        raise ValueError('Resolve institutional restrictions before composing slides.')
    return record


def build(args):
    work=Path(args.workspace).resolve();p=profile(args.profile);spec=read_json(args.spec);slides=spec.get('slides',[])
    if not isinstance(slides,list) or not slides:raise ValueError('No slides')
    adaptive,plan=bound_brief(work,args.director_plan) if getattr(args,'director_plan',None) else (None,None)
    institutional=institution_input(work,args,adaptive)
    language=spec.get('language',adaptive['values']['slide_language'] if adaptive else 'en-US')
    if adaptive and (not isinstance(language,str) or language.casefold()!=adaptive['values']['slide_language'].casefold()):
        raise ValueError('The slide language must match the adaptive briefing.')
    if plan:
        ids=[row.get('plan_slide') for row in slides]
        expected=[row['id'] for row in plan['slides']]
        if spec.get('delivery_mode')=='progressive_slides':
            from itertools import groupby
            ids=[key for key,_ in groupby(ids)]
        if ids!=expected:
            raise ValueError('Build the slides, in order, from the approved communication plan.')
    intent=plan.get('requirements') if plan else None
    if intent:
        from requirements import counts, required_value
        progressive=spec.get('delivery_mode')=='progressive_slides'
        if required_value(intent,'animation')=='none' and progressive:
            raise ValueError('The original request prohibits progressive animation states.')
        figures={(b['id'],b['version']) for slide in slides for b in slide.get('blocks',[])
                 if b['type']=='asset'}
        problems=counts(intent,figures=len(figures),
                        **({'delivery_states':len(slides)} if progressive else {}))
        if problems:
            raise ValueError(' '.join(problems))
    if institutional:
        import institution
        p=institution.effective(p,institutional)
        selected=institution.constrain(spec,institutional)
    if not isinstance(language, str) or not re.fullmatch(r'[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*', language):
        raise ValueError('Invalid deck language tag')
    canvas=institutional['canvas'] if institutional else (W,H)
    def slide_box(block):
        return positive_box(block,canvas)
    visual_identity=[]
    for slide_number,s in enumerate(slides,1):
        boxes=[]
        treatments=[]
        if not s.get('blocks'):raise ValueError('Empty slide')
        for b in s['blocks']:
            box=slide_box(b)
            if any(overlap(box,q) for q in boxes):raise ValueError('Overlapping blocks; revise layout')
            boxes.append(box)
            if b['type']=='text':
                b.pop('content_color',None)
                if b.get('role') not in ('title','statistic','body','caption','reference') or not isinstance(b.get('text'),str):raise ValueError('Invalid text block')
                italics = b.get('italics', [])
                if not isinstance(italics, list) or any(not isinstance(x, str) or not x or x not in b['text'] for x in italics):
                    raise ValueError('Italic phrases must exist in their text block')
                if 'semantic' in b:
                    if b['role']=='title':
                        raise ValueError('Keep the title in the design palette; use scientific color for the labeled result.')
                    b['content_color']=figure.semantic_color(p,b['semantic']['palette'],b['semantic']['role'])
                    treatments.append({'kind':'native_text','text':b['text'],'color':b['content_color'],**b['semantic']})
                text_fits(b,p)
            elif b['type']=='asset':
                if 'alt' in b and (not isinstance(b['alt'], str) or not b['alt'].strip()):
                    raise ValueError('Use descriptive alt text')
                r=verify_asset(work,b['id'],b['version'])
                if r['status']!='integrity_ok':raise ValueError('Asset verification failed: '+str(r['errors']))
                m=r['manifest'];w,h=m['size_inches']
                if abs(b['w']/w-1)>.02 or abs(b['h']/h-1)>.02 or abs((b['w']/b['h'])/(w/h)-1)>.01:raise ValueError('Asset dimensions do not match generated size')
                keep=b.get('preserve')
                if keep is not None and (not isinstance(keep,str) or not keep.strip()):
                    raise ValueError('Record why the accepted scientific asset is preserved.')
                if not keep and m['design_sha256']!=digest(canonical(p)):
                    raise ValueError('Asset design profile differs; regenerate or document preservation.')
                treatments.append({'kind':'asset','id':b['id'],'version':b['version'],
                    'treatment':'preserved' if keep or m['engine']=='imported-png' else
                        (m.get('styling') or {}).get('treatment','generated_from_verified_data'),
                    **({'reason':keep} if keep else {}), 'styling':m.get('styling')})
                b['path']=str(asset_path(work,b['id'],b['version'])/'figure.png');b['sha256']=m['files']['output']['sha256']
            else:raise ValueError('Only text and registered assets supported')
        s['annotations'] = presentation_features.prepare_annotations(s, slide_box, overlap, text_fits, p)
        s['blocks'] = academic_review.ordered_blocks(s)
        treatments.extend({'kind':'annotation','id':note['id'],'color':'#'+note['color'],**note['semantic']}
                          for note in s['annotations'] if 'semantic' in note)
        if treatments:
            visual_identity.append({'slide':slide_number,'content':treatments})
    out=Path(args.out).resolve();out.parent.mkdir(parents=True,exist_ok=True)
    if out.exists():raise ValueError('Output exists; use a new file')
    if not shutil.which('node'):raise ValueError('Node.js is required')
    with tempfile.TemporaryDirectory() as td:
        f=Path(td)/'prepared.json'
        prepared={'profile':p,'slides':slides,'language':language}
        if institutional:
            prepared['canvas']=institutional['canvas']
        dump(f,prepared)
        tmp=Path(td)/'authored.pptx'
        subprocess.run(['node',str(HERE/'build.js'),str(f),str(tmp)],check=True)
        if intent:
            from requirements import deck_checks
            problems=deck_checks(intent,plan['slides'],required_deck_observations(tmp),progressive=progressive)
            if problems:
                raise ValueError(' '.join(problems))
        if institutional:
            branded=institution.compose(work,tmp,institutional,selected,out)
        else:
            # Copy into the output filesystem before publishing the new artifact.
            with tempfile.NamedTemporaryFile(dir=out.parent,suffix='.pptx') as candidate:
                shutil.copyfile(tmp,candidate.name)
                out.hardlink_to(candidate.name)
            branded=None
    emit({'status':'created','deck':str(out),'sha256':sha(out),'slides':len(slides),'visual_review':'required',
          'visual_identity':{'design_palette':{k:p[k] for k in ('background','foreground','primary','secondary','grid')},
                             'scientific_content':visual_identity},
          **({'institution':branded} if branded else {})})


def validate(args):
    info=inspect_deck(args.deck);p=profile(args.profile);issues=[];W0,H0=info['size_inches']
    for sl in info['slides']:
        boxes=[]
        for sh in sl['shapes']:
            x,y,w,h=sh['box_inches'];tag=f"slide {sl['number']} shape {sh['id']}"
            if x<-.01 or y<-.01 or x+w>W0+.01 or y+h>H0+.01:issues.append({'severity':'error','issue':'out of bounds','shape':tag})
            if sh.get('text') or 'image' in sh:
                for bx,other in boxes:
                    if overlap((x,y,w,h),bx):issues.append({'severity':'review','issue':'possible overlap','shape':tag,'other':other})
                boxes.append(((x,y,w,h),tag))
            for r in sh.get('runs',[]):
                if r['font']!=p['font']:issues.append({'severity':'review','issue':'font missing or differs','shape':tag,'font':r['font']})
                role=sh.get('role','body');expected=p.get('title_pt' if role=='statistic' else role+'_pt')
                if expected and (r['size_pt'] is None or abs(expected-r['size_pt'])>.2):issues.append({'severity':'review','issue':'role size missing or differs','shape':tag,'size':r['size_pt']})
            if 'image' in sh and w>0 and h>0:
                px,py=sh['image']['size_pixels'];dpi=min(px/w,py/h)
                if dpi<p['min_dpi']:issues.append({'severity':'review','issue':'low effective DPI','shape':tag,'dpi':round(dpi,1)})
    r={'status':'technical_errors' if any(i['severity']=='error' for i in issues) else 'review_required' if issues else 'technical_checks_pass','issues':issues,'slide_count':len(info['slides']),'deck_sha256':info['deck_sha256'],'visual_and_scientific_QA':'not certified; inspect rendered slides and evidence'}
    emit(r,args.out)
    if r['status']=='technical_errors':raise SystemExit(1)


def replace(args):
    work=Path(args.workspace).resolve();src=Path(args.deck).resolve();out=Path(args.out).resolve()
    if src==out or out.exists():raise ValueError('Must use a new output file')
    adaptive,plan=bound_brief(work,args.director_plan) if getattr(args,'director_plan',None) else (None,None)
    institutional=institution_input(work,args,adaptive)
    if institutional:
        import institution
        institution.audit(work,src,institutional)
        if args.slide<=institutional.get('seed_slides',0):
            raise ValueError('Use native PowerPoint with explicit approval to edit an original institutional slide.')
    _,sl,pic=select_picture(src,args.slide,args.shape)
    if any(shape.name.startswith(f'APS:annotation:{args.asset}:') for shape in sl.shapes):
        raise ValueError('Revalidate the overlay region against the replacement figure and rebuild this slide.')
    if any(abs(x)>1e-6 for x in (pic.crop_left,pic.crop_top,pic.crop_right,pic.crop_bottom)):raise ValueError('Cropped image updates unsupported')
    if pic.image.content_type not in ('image/png','image/jpeg'):raise ValueError('Only simple PNG/JPEG pictures supported')
    r=verify_asset(work,args.asset,args.version)
    if r['status']!='integrity_ok':raise ValueError('Replacement verification failed: '+str(r['errors']))
    m=r['manifest'];w,h=m['size_inches'];sw,sh=pic.width/EMU,pic.height/EMU
    if abs(sw/w-1)>.02 or abs(sh/h-1)>.02 or abs((sw/sh)/(w/h)-1)>.01:raise ValueError('New asset size/aspect differs from displayed picture')
    old_hash=digest(pic.image.blob);originals=[]
    for path in (work/'.aps/assets'/args.asset).glob('*/manifest.json'):
        try:
            old=read_json(path)
            if old['files']['output']['sha256']==old_hash:
                chk=verify_asset(work,args.asset,path.parent.name)
                if chk['status']=='integrity_ok':originals.append(old)
        except Exception:continue
    if not originals:raise ValueError('Original picture is not a verified version of this asset; preserve and trace first')
    if m['engine'] == 'imported-png':
        raise ValueError('Verbatim imports are immutable. Rebuild with a separately reviewed asset and alt text.')
    styling=m.get('styling') or {}
    prior=styling.get('prior_version') if styling.get('treatment')=='regenerated_from_verified_data' else None
    def same_science(old):
        return (old['result_sha256']==m['result_sha256'] and old['engine']==m['engine']
                and old['files']['renderer']['sha256']==m['files']['renderer']['sha256']
                and (old['spec_sha256']==m['spec_sha256'] or
                     (old['version']==prior and styling.get('previous_result_sha256')==old['result_sha256'])))
    if not any(same_science(old) for old in originals):
        raise ValueError('Use the same verified visualization or a registered restyle of the displayed version.')
    data=(asset_path(work,args.asset,args.version)/'figure.png').read_bytes()
    pns='http://schemas.openxmlformats.org/presentationml/2006/main';ans='http://schemas.openxmlformats.org/drawingml/2006/main';rns='http://schemas.openxmlformats.org/officeDocument/2006/relationships';rel_ns='http://schemas.openxmlformats.org/package/2006/relationships';ctns='http://schemas.openxmlformats.org/package/2006/content-types'
    name=str(sl.part.partname).lstrip('/'); rels=str(Path(name).parent/'_rels'/(Path(name).name+'.rels')).replace('\\','/');image='ppt/media/aps-'+digest(data)+'.png'
    parser=etree.XMLParser(resolve_entities=False,no_network=True)
    def parse(b):return etree.fromstring(b,parser)
    def xml(root):return etree.tostring(root,encoding='UTF-8',xml_declaration=True,standalone=True)
    out.parent.mkdir(parents=True,exist_ok=True)
    tmp=out.with_name('.'+out.name+'.building')
    try:
        with zipfile.ZipFile(src) as zin:
            root=parse(zin.read(name));rel=parse(zin.read(rels));content=parse(zin.read('[Content_Types].xml'))
            nodes=root.xpath('.//p:pic[p:nvPicPr/p:cNvPr[@id=$id]]',namespaces={'p':pns},id=str(args.shape))
            if len(nodes)!=1:raise ValueError('Picture XML not uniquely located')
            node=nodes[0];blip=node.find('.//{'+ans+'}blip')
            if blip is None or len(blip) or blip.get('{'+rns+'}link'):raise ValueError('Complex picture relationships unsupported')
            ids={el.get('Id') for el in rel};rid='rIdAPS1';n=1
            while rid in ids:n+=1;rid=f'rIdAPS{n}'
            etree.SubElement(rel,'{'+rel_ns+'}Relationship',Id=rid,Type=rns+'/image',Target='../media/'+Path(image).name)
            blip.set('{'+rns+'}embed',rid)
            nv=node.find('./{'+pns+'}nvPicPr/{'+pns+'}cNvPr');nv.set('name',f'APS:asset:{args.asset}:{args.version}');old_alt = nv.get('descr', '')
            if not old_alt or old_alt.startswith('Scientific asset '):
                nv.set('descr', f'Scientific asset {args.asset} {args.version}; SHA-256 {digest(data)}')
            changes={name:xml(root),rels:xml(rel)}
            if not any(c.get('Extension','').lower()=='png' for c in content):
                etree.SubElement(content,'{'+ctns+'}Default',Extension='png',ContentType='image/png');changes['[Content_Types].xml']=xml(content)
            with zipfile.ZipFile(tmp,'w',compression=zipfile.ZIP_DEFLATED) as zout:
                for entry in zin.infolist():zout.writestr(entry,changes.get(entry.filename,zin.read(entry.filename)))
                if image not in zin.namelist():zout.writestr(image,data)
                elif zin.read(image)!=data:raise ValueError('Media collision')
        _,_,new=select_picture(tmp,args.slide,args.shape)
        if digest(new.image.blob)!=digest(data):raise ValueError('Replacement verification failed')
        if institutional:
            institution.audit(work,tmp,institutional)
        os.replace(tmp,out)
    finally:tmp.unlink(missing_ok=True)
    emit({'status':'updated','deck':str(out),'deck_sha256':sha(out),'old_image_sha256':old_hash,'new_image_sha256':digest(data),'changed_parts':list(changes),'visual_review':'required'})


def render(args):
    lo=shutil.which('libreoffice') or shutil.which('soffice');ppm=shutil.which('pdftoppm')
    if not lo or not ppm:raise ValueError('Install LibreOffice and Poppler (pdftoppm) for rendering')
    bbox = shutil.which('pdftotext') if args.evidence else None
    if args.evidence and not bbox:
        raise ValueError('Install Poppler (pdftotext) to record rendered evidence')
    src=Path(args.deck).resolve();out=Path(args.out).resolve()
    deck_sha = sha(src)
    if out.exists() and any(out.iterdir()):raise ValueError('Render directory must be empty')
    out.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        pdf_export = 'pdf'
        if getattr(args, 'include_hidden', False):
            pdf_export += ':impress_pdf_Export:' + json.dumps({'ExportHiddenSlides': {'type': 'boolean', 'value': 'true'}})
        subprocess.run([lo, '-env:UserInstallation=' + (d/'lo').as_uri(), '--headless', '--convert-to', pdf_export,
                        '--outdir', str(d), str(src)], check=True, timeout=180, capture_output=True)
        pdf=d/(src.stem+'.pdf')
        if not pdf.is_file():raise ValueError('PDF conversion failed')
        subprocess.run([ppm,'-r','120','-png',str(pdf),str(out/'slide')],check=True,timeout=180)
        if bbox:
            shutil.copyfile(pdf, out / 'preview.pdf')
            subprocess.run([bbox, '-bbox-layout', str(pdf), str(out / 'text-bounds.xhtml')], check=True, timeout=180)
    files = sorted(out.glob('slide-*.png'), key=lambda path: int(path.stem.split('-')[-1]))
    if len(files)!=len(Presentation(src).slides):raise ValueError('Rendered slide count mismatch')
    if sha(src) != deck_sha:
        raise ValueError('Deck changed during rendering')
    if bbox:
        dump(out / 'render-manifest.json', {
            'deck_sha256': deck_sha, 'pdf_sha256': sha(out / 'preview.pdf'),
            'text_bounds_sha256': sha(out / 'text-bounds.xhtml'),
            'slides': [{'path': f.name, 'sha256': sha(f)} for f in files],
        })
    emit({'status':'rendered','slides':len(files),'directory':str(out),'visual_review':'required'})


def integrity_result(args):
    work = Path(args.workspace).resolve()
    contract = read_json(in_workspace(work, args.integrity))
    render_path = in_workspace(work, Path(args.render_dir) / 'render-manifest.json') if args.render_dir else None
    script = in_workspace(work, args.presenter_manifest) if args.presenter_manifest else None
    if script:
        presenter.check_delivery(script.parent)
        if script.name != 'presenter.json':
            raise ValueError('Use the verified APS Presenter manifest.')
    return evidence_integrity.check(work, in_workspace(work, args.deck), contract, verify_asset, asset_path,
                                    render_manifest=render_path, presenter_manifest=script)


def integrity_cli(args):
    result = integrity_result(args)
    emit(result, args.out)
    if result['status'] == 'failed' or (args.strict and result['status'] != 'passed'):
        raise SystemExit(1)


def review(args):
    work = Path(args.workspace).resolve()
    info = inspect_deck(args.deck)
    spec = read_json(args.spec)
    p = profile(args.profile)
    adaptive,plan=bound_brief(work,args.director_plan) if getattr(args,'director_plan',None) else (None,None)
    institutional=institution_input(work,args,adaptive)
    if institutional:
        import institution
        institution.audit(work,args.deck,institutional)
        p=institution.effective(p,institutional)
    pages = academic_review.render_pages(args.render_dir, info['deck_sha256'], len(info['slides']), read_json, sha) if args.render_dir else None
    if institutional:
        info={**info,'slides':[{**s,'shapes':[sh for sh in s['shapes'] if not sh['name'].startswith('APS:brand:')]}
                               for s in info['slides'][institutional.get('seed_slides',0):]]}
    findings, sections = academic_review.review_deck(info, spec, p, pages)
    integrity = integrity_result(args) if getattr(args,'integrity',None) else None
    if (integrity is not None or spec.get('integrity_required')) and (not integrity or integrity['status'] != 'passed'):
        findings.append({'severity': 'error', 'code': 'art_direction_integrity',
                         'detail': 'Both scientific and creative review must pass for this exact deck.'})
    if pages is None:
        findings.append({'severity': 'error' if args.strict else 'review', 'code': 'missing_render',
                         'detail': 'Render the exact deck with --evidence to check native text in the final PDF.'})
    for slide in ([] if integrity else info['slides']):
        expected_slide=spec.get('slides', [])[slide['number']-1] if slide['number']<=len(spec.get('slides',[])) else {}
        preserved={(b['id'],b['version']) for b in expected_slide.get('blocks',[]) if b.get('type')=='asset'
                   and isinstance(b.get('preserve'),str) and b['preserve'].strip()}
        for shape in slide['shapes']:
            if 'image' not in shape:
                continue
            parts = shape['name'].split(':')
            if institutional and shape['name'].startswith('APS:brand:'):
                if any(shape['image']['sha256']==asset['sha256'] for asset in institutional['assets']):
                    continue
            if len(parts) == 6 and parts[:2] == ['APS', 'annotation'] and parts[-1] == 'inset':
                asset_id, version = parts[2:4]
                result = verify_asset(work, asset_id, version)
                if (result['status'] == 'integrity_ok' and
                        result['manifest']['files']['output']['sha256'] == shape['image']['sha256']):
                    continue
            if len(parts) == 4 and parts[:2] == ['APS', 'asset']:
                result = verify_asset(work, parts[2], parts[3])
                if (result['status'] == 'integrity_ok' and
                        result['manifest']['files']['output']['sha256'] == shape['image']['sha256'] and
                        (tuple(parts[2:]) in preserved or result['manifest']['design_sha256'] == digest(canonical(p)))):

                    continue
            findings.append({'severity': 'error', 'code': 'asset_integrity', 'slide': slide['number'],
                             'detail': shape['name']})
    requirements_result=None
    receipt_path=getattr(args,'request_review',None)
    if receipt_path and not (plan and plan.get('requirements')):
        raise ValueError('An independent requirement review needs the original-request Director plan.')
    if plan and plan.get('requirements'):
        from requirements import deck_checks, independent_review, required_value
        intent=plan['requirements']
        physical=required_deck_observations(args.deck)
        if institutional:
            physical=physical[institutional.get('seed_slides',0):]
        progressive=spec.get('delivery_mode')=='progressive_slides'
        problems=deck_checks(intent,plan['slides'],physical,progressive=progressive)
        if required_value(intent,'animation')=='none' and (progressive or
                any(slide._element.xpath('./p:timing') for slide in Presentation(args.deck).slides)):
            problems.append('The original request prohibits slide animation.')
        receipt=read_json(in_workspace(work,receipt_path)) if receipt_path else None
        requirements_result=independent_review(work,intent,info['deck_sha256'],
            sha(Path(args.render_dir)/'render-manifest.json') if pages is not None else None,
            physical,receipt)
        if problems:
            requirements_result['status']='requirements_failed'
            requirements_result['problems'].extend(problems)
        if requirements_result['status']!='requirements_verified':
            findings.extend({'severity':'error','code':'request_compliance','detail':item}
                            for item in requirements_result['problems'])
    status = 'academic_checks_failed' if any(i['severity'] == 'error' for i in findings) else 'academic_checks_pass'
    handoff = None
    if getattr(args,'owner_handoff_journal',None):
        if status != 'academic_checks_pass' or pages is None:
            raise ValueError('Owner handoff requires the passing academic review of the actual render.')
        from edrp import require_gate
        require_gate(work,args.owner_handoff_journal,'review',info['deck_sha256'])
        handoff = 'OWNER_REVIEW_PENDING'
    emit({'status': status, 'deck_sha256': info['deck_sha256'], 'sections': sections,
          **({'handoff_status':handoff,'release_authorized':False} if handoff else {}),
          'render_verified': pages is not None, 'findings': findings,
          **({'requirements':requirements_result} if requirements_result else {}),
          **({'integrity':integrity} if integrity else {}),
          'manual_review_required': ['Scientific interpretation and source fidelity', 'Image-internal labels and legibility',
                                     'Native PowerPoint reading order, accessibility and projection']}, args.out)
    if args.strict and status == 'academic_checks_failed':
        raise SystemExit(1)


def decorate_deck(args):
    source = Path(args.deck).resolve()
    output = Path(args.out).resolve() if args.out else source.with_name(source.stem + '-decorated.pptx')
    preferred = profile(args.profile) if args.profile else None
    venue = read_json(args.venue) if args.venue else {'mode': 'seminar'}
    previews = Path(args.preview_dir).resolve() if args.preview_dir else output.with_name(output.stem + '-previews')
    report_path = Path(args.report).resolve() if args.report else output.with_suffix('.decorate.json')
    if report_path in (source, output) or (report_path.suffix.lower() != '.json') or report_path.exists():
        raise ValueError('Use a new JSON report path.')
    if not args.skip_render and previews.exists() and any(previews.iterdir()):
        raise ValueError('Use a new or empty preview folder.')
    protected=None
    if getattr(args,'institution_profile',None):
        if not args.workspace:
            raise ValueError('Set the workspace for the confirmed institution.')
        import institution
        workspace=Path(args.workspace).resolve()
        protected=institution_input(workspace,args)
        institution.audit(workspace,source,protected)
        preferred=institution.effective(preferred or read_json(DEFAULT),protected)
    result = decoration.decorate(source, output, read_json(DEFAULT), preferred, institution=protected)
    if protected:
        result['institution']=institution.audit(workspace,output,protected)
    before = inspect_deck(source, native_graphics=True)
    after = inspect_deck(output, native_graphics=True)
    result['projection'] = {
        'original': projection.assess(before, venue), 'revised': projection.assess(after, venue),
    }
    result['render_check'] = 'not_run' if args.skip_render else 'pending'
    result['visual_review'] = 'required'
    try:
        if not args.skip_render:
            from types import SimpleNamespace
            render(SimpleNamespace(deck=source, out=previews / 'original', evidence=True, include_hidden=True))
            render(SimpleNamespace(deck=output, out=previews / 'revised', evidence=True, include_hidden=True))
            before_bounds = previews / 'original' / 'text-bounds.xhtml'
            after_bounds = previews / 'revised' / 'text-bounds.xhtml'
            result['rendered_content'] = decoration.compare_pages(before_bounds, after_bounds)
            result['render_check'] = 'review_needed' if any(
                row['status'] != 'same_rendered_characters' for row in result['rendered_content']
            ) else 'same_rendered_characters'
            result['previews'] = str(previews)
            if args.ocr_lang:
                for key, file in [('original', source), ('revised', output)]:
                    height = round(result['projection'][key]['effective_slide_height_px'])
                    raster = raster_review.raster_audit(file, args.ocr_lang, height, 18)
                    info = before if key == 'original' else after
                    result['projection'][key] = projection.assess(info, venue, raster)
    except Exception as error:
        result['render_check'] = 'incomplete'
        result['review_error'] = str(error)
        director.write_new(report_path, result)
        raise
    director.write_new(report_path, result)
    emit({key: result[key] for key in ('status', 'slide_count', 'render_check', 'visual_review')}
         | {'deck': str(output), 'report': str(report_path)})


def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='cmd',required=True)
    def cmd(name,func,required=(),optional=(),ints=()):
        q=sub.add_parser(name);q.set_defaults(func=func)
        for k in required:q.add_argument('--'+k,required=True,type=int if k in ints else str)
        for k,v in optional:q.add_argument('--'+k,default=v)
        return q
    q=cmd('asset',asset,('workspace','id','data','spec','profile'),(('evidence',None),));q.add_argument('--engine',choices=('python','r'),default='python')
    q=cmd('script-asset',script_asset,('workspace','id','script','inputs','spec','profile'),(('evidence',None),));q.add_argument('--approved-script',action='store_true')
    q=cmd('import-image',import_image,('workspace','id','image','profile','source-label'));q.add_argument('--width',type=float,required=True)
    cmd('verify',lambda a: verify_cli(a),('workspace','asset','version'))
    cmd('inspect',lambda a:emit(inspect_deck(a.deck),a.out),('deck',),(('out',None),))
    cmd('profile',extract_profile,('deck','out'))
    cmd('trace',trace,('workspace','deck','slide','shape'),ints=('slide','shape'))
    cmd('build',build,('workspace','spec','profile','out'),(('director-plan',None),('institution-profile',None),('event',None)))
    def refine(a):
        import refinement
        report = Path(a.report).resolve() if a.report else None
        if report and (report.exists() or report == Path(a.out).resolve() or not report.parent.is_dir()):
            raise ValueError('Use a separate new path for the refinement report.')
        spec=read_json(a.spec)
        if a.director_plan:
            if not a.workspace:
                raise ValueError('Set the workspace for the approved communication plan.')
            _,plan=bound_brief(Path(a.workspace).resolve(),a.director_plan)
            from requirements import deck_checks
            intent=plan.get('requirements')
            if not intent:
                raise ValueError('Native request-bound refinement needs an original request in the Director plan.')
            out=Path(a.out).resolve()
            if out.exists() or out.suffix.lower()!='.pptx':
                raise ValueError('Specify a new PPTX output for this refinement.')
            out.parent.mkdir(parents=True,exist_ok=True)
            with tempfile.TemporaryDirectory(dir=out.parent) as folder:
                candidate=Path(folder)/out.name
                result=refinement.refine(a.deck,spec,candidate)
                problems=deck_checks(intent,plan['slides'],required_deck_observations(candidate))
                if problems:
                    raise ValueError(' '.join(problems))
                out.hardlink_to(candidate)
        else:
            result=refinement.refine(a.deck,spec,a.out)
        if report:
            director.write_new(report, result)
        emit(result)
    cmd('refine',refine,('deck','spec','out'),(('report',None),('workspace',None),('director-plan',None)))
    cmd('validate',validate,('deck','profile'),(('out',None),))
    q=cmd('decorate',decorate_deck,('deck',),(('out',None),('profile',None),('venue',None),('report',None),
         ('preview-dir',None),('ocr-lang',None),('workspace',None),('institution-profile',None),('event',None)))
    q.add_argument('--skip-render',action='store_true',help='Write a technically verified draft for separate visual review.')
    cmd('replace',replace,('workspace','deck','slide','shape','asset','version','out'),
        (('director-plan',None),('institution-profile',None),('event',None)),ints=('slide','shape'))
    q=cmd('render',render,('deck','out'));q.add_argument('--evidence',action='store_true')
    def preview_revision(a):
        from projection import revision_preview
        emit(revision_preview(Path(a.before),Path(a.after),Path(a.before_render),Path(a.after_render),Path(a.out)))
    cmd('preview-revision',preview_revision,('before','after','before-render','after-render','out'))
    cmd('doctor',lambda a:emit(director.runtime_readiness(a.font),a.out),(),(('font','Arial'),('out',None)))
    q=cmd('review',review,('workspace','deck','spec','profile'),(('render-dir',None),('out',None),('director-plan',None),('institution-profile',None),('event',None),('request-review',None),('integrity',None),('presenter-manifest',None)));q.add_argument('--strict',action='store_true')
    q.add_argument('--owner-handoff-journal',help='Workspace-relative independent EDRP journal for the exact PowerPoint')
    q=cmd('evidence-integrity',integrity_cli,('workspace','deck','integrity'),
          (('render-dir',None),('presenter-manifest',None),('out',None)));q.add_argument('--strict',action='store_true')
    q=cmd('raster-audit', lambda a: emit(raster_review.raster_audit(a.deck, a.lang, a.display_height, a.min_ink), a.out),
          ('deck',), (('out', None), ('lang', 'eng')))
    q.add_argument('--display-height', type=int, default=1080)
    q.add_argument('--min-ink', type=float, default=18)
    def brief(a):
        import briefing
        state=briefing.resolve(Path(a.workspace).resolve(),read_json(a.context))
        director.write_new(a.out,state)
        emit({'status':state['status'],'questions':state['questions'],'unresolved':state['unresolved']})
    cmd('brief',brief,('workspace','context','out'))

    def goal_start(a):
        import pursuit
        workspace = Path(a.workspace).resolve()
        emit(pursuit.start(workspace, a.goal, read_json(in_workspace(workspace,a.spec))))

    def goal_status(a):
        import pursuit
        emit(pursuit.status(Path(a.workspace).resolve(), a.goal))

    def goal_advance(a):
        import pursuit
        workspace = Path(a.workspace).resolve()
        emit(pursuit.advance(workspace, a.goal, read_json(in_workspace(workspace,a.event))))

    cmd('goal-start',goal_start,('workspace','goal','spec'))
    cmd('goal-status',goal_status,('workspace','goal'))
    cmd('goal-advance',goal_advance,('workspace','goal','event'))
    def template_inspect(a):
        import institution
        emit(institution.inspect(Path(a.template)),a.out)
    cmd('template-inspect',template_inspect,('template',),(('out',None),))
    def institution_profile(a):
        import institution
        director.write_new(a.out,institution.profile(Path(a.workspace).resolve(),read_json(a.rules)))
    cmd('institution-profile',institution_profile,('workspace','rules','out'))
    def institution_style(a):
        import institution
        institution_record=institution_input(Path(a.workspace).resolve(),a)
        director.write_new(a.out,institution.effective(profile(a.profile),institution_record))
    cmd('institution-style',institution_style,('workspace','institution-profile','event','profile','out'))
    def institution_verify(a):
        import institution
        work=Path(a.workspace).resolve()
        emit(institution.audit(work,a.deck,institution_input(work,a)),a.out)
    cmd('institution-verify',institution_verify,('workspace','institution-profile','event','deck'),(('out',None),))
    def depth_plan(a):
        from scientific_depth import create
        work=Path(a.workspace).resolve()
        director.write_new(in_workspace(work,a.out,exists=False),
                           create(work,read_json(in_workspace(work,a.spec))))

    def depth_timing(a):
        from scientific_depth import measured
        work=Path(a.workspace).resolve()
        _,plan=bound_brief(work,a.director_plan)
        rehearsal_path=in_workspace(work,a.rehearsal)
        from rehearsal import read_rehearsal
        rehearsal,timing=read_rehearsal(rehearsal_path.parent)
        if rehearsal_path.name!='Rehearsal.json' or rehearsal['plan_sha256']!=sha(in_workspace(work,a.director_plan)):
            raise ValueError('Use the timing measured on the exact current Director rehearsal.')
        report=measured(plan['duration'],timing['main_duration_seconds'])
        director.write_new(in_workspace(work,a.out,exists=False),report)

    cmd('depth-plan',depth_plan,('workspace','spec','out'))
    cmd('depth-timing',depth_timing,('workspace','director-plan','rehearsal','out'))
    cmd('direct', lambda a: director.write_new(a.out, director.plan(
        read_json(a.context), Path(a.workspace).resolve(), Path(a.plugin_cache).expanduser())),
        ('workspace','context','out'), (('plugin-cache', '~/.codex/plugins/cache'),))
    cmd('compute', lambda a: emit(director.compute(Path(a.workspace).resolve(), a.input, read_json(a.spec), a.out)),
        ('workspace','input','spec','out'))
    cmd('projection-audit', lambda a: emit(projection.assess(inspect_deck(a.deck), read_json(a.brief),
        read_json(a.raster) if a.raster else None), a.out), ('deck','brief'), (('raster',None),('out',None)))
    cmd('delivery-spec', lambda a: director.write_new(a.out, presentation_features.progressive_spec(read_json(a.spec))),
        ('spec','out'))
    def export_presenter(a):
        spec=read_json(a.script)
        if a.director_plan:
            if not a.workspace:
                raise ValueError('Set the workspace for the approved communication plan.')
            work=Path(a.workspace).resolve()
            adaptive,plan=bound_brief(work,a.director_plan)
            values=adaptive['values']
            brief=spec['brief']
            if (brief.get('language',values['spoken_language']).casefold()!=values['spoken_language'].casefold()
                    or brief.get('duration_minutes',values['duration_minutes'])!=values['duration_minutes']):
                raise ValueError('The spoken language or duration conflicts with the adaptive briefing.')
            if len(spec['slides'])!=len(plan['slides']) or any(
                    script.get('section','main')!=slide.get('section','main')
                    for script,slide in zip(spec['slides'],plan['slides'],strict=True)):
                raise ValueError('The Presenter Script must preserve the planned main and reserve sections.')
            for field in ('speaking_rate','figure_pause_seconds'):
                brief.setdefault(field,adaptive['strategy'][field])
            brief.update(language=values['spoken_language'],duration_minutes=values['duration_minutes'],
                         audience=values['audience'],expertise=values['expertise'],
                         context_plan_sha256=sha(in_workspace(work,a.director_plan)))
            if plan.get('scientific_depth'):
                from scientific_depth import check_script
                check_script(plan,{slide['id']:script['segments'] for slide,script in
                                   zip(plan['slides'],spec['slides'],strict=True)})
                brief['scientific_depth_sha256']=plan['scientific_depth']['sha256']
                brief['timing']=plan['duration']
            if plan.get('requirements'):
                from requirements import deck_checks, required_value
                intent=plan['requirements']
                observed=required_deck_observations(a.deck)
                seed=adaptive.get('institution')
                if seed:
                    profile_data=read_json(in_workspace(work,seed['path']))
                    observed=observed[profile_data.get('seed_slides',0):]
                problems=deck_checks(intent,plan['slides'],observed)
                if problems:
                    raise ValueError(' '.join(problems))
                animation=required_value(intent,'animation')
                if animation=='none' and a.progressive:
                    raise ValueError('The original request prohibits progressive animation states.')
                brief.update(request_sha256=intent['sha256'],animation_requirement=animation,
                             request_preferences=[r for r in intent['constraints'] if r['strength']=='preferred'])
        evidence = None
        if a.evidence:
            if not a.workspace:
                raise ValueError('Set the authorized workspace for numeric source evidence.')
            work = Path(a.workspace).resolve()
            evidence = (work, read_json(in_workspace(work, a.evidence)))
        emit(presenter.export(a.deck,spec,a.out,a.progressive,a.allow_over_budget,evidence=evidence))
    q=cmd('presenter',export_presenter,('deck','script','out'),
          (('progressive',None),('workspace',None),('director-plan',None),('evidence',None)))
    q.add_argument('--allow-over-budget', action='store_true', help='Export a rehearsal draft flagged as over budget.')
    cmd('verify-presenter', lambda a: emit(presenter.check_delivery(a.delivery)), ('delivery',))
    def check_evidence(a):
        import result_evidence
        work = Path(a.workspace).resolve()
        delivery = in_workspace(work, a.delivery, exists=False)
        presenter.check_delivery(delivery)
        result = result_evidence.check(work, delivery / 'presentation.pptx',
            read_json(delivery / 'presenter.json'), read_json(in_workspace(work, a.evidence)))
        if a.out:
            director.write_new(a.out, result)
        emit(result)
    cmd('check-evidence',check_evidence,('workspace','delivery','evidence'),(('out',None),))
    def visual_plan(a):
        from narration import read, prepare_video
        from visual_delivery import compile_plan
        delivery=Path(a.delivery)
        presenter.check_delivery(delivery)
        report=presenter.read_validated_manifest(read(delivery/'presenter.json'))
        deck=delivery/'presentation.pptx'
        render=Path(a.render_dir).resolve()
        pictures=prepare_video({},render,deck,render)[1]
        director.write_new(a.out,compile_plan(deck,report,pictures,read(Path(a.intents)) if a.intents else None,
                                              design_profile=profile(a.profile) if a.profile else None))
    cmd('visual-plan',visual_plan,('delivery','render-dir','out'),(('intents',None),('profile',None)))
    def visual_author(a):
        from narration import read
        from visual_delivery import author_native, write_cue_sheet
        delivery=Path(a.delivery)
        presenter.check_delivery(delivery)
        report=presenter.read_validated_manifest(read(delivery/'presenter.json'))
        plan=read(Path(a.plan))
        result=author_native(delivery/'presentation.pptx',report,plan,a.out)
        if a.cues:
            write_cue_sheet(a.cues,plan,read(Path(a.timing)) if a.timing else None)
        if a.receipt:
            director.write_new(a.receipt,result)
        emit(result)
    cmd('visual-author',visual_author,('delivery','plan','out'),(('receipt',None),('cues',None),('timing',None)))
    def speech_models(a):
        import speech_backend
        from speech_engine import DEFAULT_CACHE
        cache = Path(a.cache) if a.cache else DEFAULT_CACHE
        records = {}
        for key, model in speech_backend.models().items():
            try:
                folder, _, _ = speech_backend.locate(cache, key)
                if key=='vieneu':
                    from speech_vieneu import g2p_python
                    ready=g2p_python(cache) is not None
                else:
                    ready=speech_backend.runtime_ready(cache, model)
                state = {'status': 'verified' if ready else 'runtime_missing', 'path': str(folder)}
            except (OSError, ValueError) as error:
                state = {'status': 'unavailable', 'reason': str(error)}
            records[key] = {**state, 'revision':model['revision'], 'voices':model['voices'],
                            'languages':model['languages'], 'license':model['license'],
                            'requirements': model['requirements'], 'engine':model['engines'],
                            'first_use':speech_backend.download_terms(key)}
        emit(records)
    cmd('speech-models',speech_models,(),(('cache',None),))
    def speech_setup(a):
        import speech_backend
        from speech_engine import DEFAULT_CACHE
        cache = Path(a.cache) if a.cache else DEFAULT_CACHE
        path = speech_backend.provision(cache,a.backend,approved=a.approve_download,source=a.source)
        emit({'status':'verified','backend':a.backend,'path':str(path)})
    q=cmd('speech-model-setup',speech_setup,('backend',),(('cache',None),('source',None)))
    q.add_argument('--approve-download',action='store_true')
    def speech_plan(a):
        import speech_engine
        report = presenter.read_validated_manifest(read_json(a.presenter))
        spec = Path(a.spec).resolve()
        config = read_json(spec)
        if config.get('presenter_sha256') != sha(a.presenter):
            raise ValueError('Synthesis plan requires the approved Presenter Script fingerprint.')
        from narration import resolve_voice
        voice=resolve_voice(config,report['brief'])
        units = speech_engine.prepared(report,voice,spec.parent,config.get('include_appendix',False))
        payload={'presenter_payload_sha256':report['script_payload_sha256'],'units':units}
        if voice.get('backend')=='vieneu':
            from speech_pace import planned
            payload['delivery_pace']={u['id']:planned(voice,u) for group in units.values() for u in group}
        director.write_new(a.out,payload)
    cmd('speech-plan',speech_plan,('presenter','spec','out'))
    def prepare_voice(a):
        import voice_clips
        emit(voice_clips.test2speak(a.delivery, a.test2speak, a.voice, a.out,
             track_language=a.track_language, speed=a.speed, allow_network=a.allow_network,
             pronunciation=read_json(a.pronunciation) if a.pronunciation else None,
             include_appendix=a.include_appendix))
    q=cmd('prepare-voice',prepare_voice,('delivery','test2speak','voice','track-language','out'),
          (('pronunciation',None),))
    q.add_argument('--speed',type=float,default=.98)
    q.add_argument('--allow-network', action='store_true')
    q.add_argument('--include-appendix', action='store_true')
    def narrate(a):
        import narration
        emit(narration.export(a.delivery, a.spec, a.out, a.render_dir, audio_only=a.audio_only,
                              approve_speech_download=a.approve_speech_download,
                              approve_review_download=a.approve_review_download))
    q=cmd('narrate', narrate, ('delivery','spec','out'), (('render-dir',None),))
    q.add_argument('--audio-only', action='store_true')
    q.add_argument('--approve-speech-download',action='store_true')
    q.add_argument('--approve-review-download',action='store_true')
    def verify_narration(a):
        import narration
        emit(narration.verify(a.delivery))
    cmd('verify-narration', verify_narration, ('delivery',))

    def rehearse(a):
        import rehearsal
        emit(rehearsal.run(Path(a.workspace).resolve(),a.director_plan,a.delivery,a.spec,a.render_dir,a.out,
                           approve_review_download=a.approve_review_download,
                           approve_speech_download=a.approve_speech_download))
    q=cmd('rehearse', rehearse, ('workspace','director-plan','delivery','spec','render-dir','out'))
    q.add_argument('--approve-review-download',action='store_true')
    q.add_argument('--approve-speech-download',action='store_true')
    def speech_review_setup(a):
        import speech_asr
        cache=Path(a.cache) if a.cache else speech_asr.DEFAULT_CACHE
        if a.approve_download:
            emit(speech_asr.provision(cache,approved=True))
        else:
            emit(speech_asr.details(cache))
    q=cmd('speech-review-setup',speech_review_setup,(),(('cache',None),))
    q.add_argument('--approve-download',action='store_true')
    def review_audio(a):
        import os
        import speech_asr
        from speech_review import LocalASR, Review
        import narrated_media
        if a.language not in ('vi','en'):
            raise ValueError('Use vi or en to review the supplied audio.')
        if Path(a.out).exists():
            raise ValueError('Write the audio assessment to a new file.')
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            decoder=LocalASR(os.environ.get('APS_SPEECH_REVIEW_CACHE',speech_asr.DEFAULT_CACHE),root)
            observer=Review(decoder)
            try:
                pcm,_=narrated_media.pcm(Path(a.audio).resolve(),root)
                try:
                    observer.unit({'id':a.unit,'language':a.language,'text':Path(a.expected).read_text(encoding='utf-8')},
                                  pcm,context={'start_seconds':0,'end_seconds':len(pcm)/96000})
                except ValueError:
                    if not observer.records:
                        raise
                payload=observer.receipt()
                payload['audio_sha256']=sha(a.audio)
                director.write_new(a.out,payload)
                emit({'outcome':payload['outcome'],'mode':payload['mode']})
            finally:
                decoder.close()
    cmd('review-speech',review_audio,('audio','expected','language','out'),(('unit','standalone.1'),))
    def reuse_render(a):
        import rehearsal
        emit(rehearsal.reuse_render(a.previous_deck,a.deck,a.render_dir,a.out))
    cmd('reuse-rehearsal-render', reuse_render, ('previous-deck','deck','render-dir','out'))
    q=cmd('audience-packet', lambda a: emit(audience.packet(Path(a.workspace).resolve(),a.render_dir,a.script,a.out,a.presenter,
          playback=a.rehearsal,capabilities=a.capabilities,transcript=a.transcript,targets=a.target_slides or (),
          director_plan=a.director_plan)),
        ('workspace','render-dir','script','out'), (('presenter',None),('rehearsal',None),('capabilities',None),('transcript',None),('director-plan',None)))
    q.add_argument('--target-slides',type=int,nargs='+')
    cmd('revision-record', lambda a: director.write_new(a.out, audience.revision(Path(a.workspace).resolve(), read_json(a.record))),
        ('workspace','record','out'))
    args=parser.parse_args()
    try:args.func(args)
    except Exception as e:print('APS error: '+str(e),file=sys.stderr);raise SystemExit(1)

def verify_cli(a):
    r=verify_asset(Path(a.workspace).resolve(),a.asset,a.version);emit(r)
    if r['status']!='integrity_ok':raise SystemExit(1)

if __name__=='__main__':main()
