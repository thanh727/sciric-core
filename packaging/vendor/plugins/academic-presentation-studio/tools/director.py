"""Local records and bounded calculations for the APS Presentation Director."""
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from pathlib import Path
import re
from urllib.parse import urlparse

from academic_review import normalized

SKILLS = (
    'academic-storytelling', 'presentation-personalization', 'academic-slide-design',
    'scientific-asset-production', 'powerpoint-production',
)
KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
ROLES = {'domain-expert', 'cross-disciplinary', 'general-academic', 'delivery-specialist'}


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def read(path):
    return Path(path).read_text(encoding='utf-8')


def read_json(path):
    return json.loads(read(path))


def safe_file(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f'Expected an existing file in the authorized workspace: {relative}')
    return path


def write_new(path, data):
    with Path(path).open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def required_text(record, *keys):
    for key in keys:
        value = record.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'Expected nonempty {key}')


def index(records, name):
    if not isinstance(records, list):
        raise ValueError(f'{name} must be an array')
    result = {}
    for record in records:
        required_text(record, 'id')
        key = record['id']
        if not KEY.fullmatch(key) or key in result:
            raise ValueError(f'Invalid or duplicate {name} ID: {key}')
        result[key] = record
    return result


def capabilities(cache):
    """Discover installed guidance. No provider call or transfer occurs here."""
    results = {}
    for service, plugin_prefix, skill in [
        ('SEB', 'seb', 'seb'),
        ('BSS', 'bioinformatics-software-studio', 'scientific-workflow-composition'),
    ]:
        candidates = []
        for marketplace in cache.glob('*'):
            for plugin in marketplace.glob(f'{plugin_prefix}*'):
                for path in plugin.glob(f'*/skills/{skill}/SKILL.md'):
                    if path.is_file():
                        candidates.append(path)
        if candidates:
            def order(path):
                return tuple(int(n) for n in re.findall(r'\d+', path.parents[2].name)), str(path)
            found = max(candidates, key=order)
            results[service] = {'status': 'discovered', 'skill': skill, 'source': str(found),
                                'invocation': 'Read the installed skill and apply its authorization and scope.'}
        else:
            results[service] = {'status': 'unavailable', 'skill': skill}
    return results


def runtime_readiness(font):
    """Inspect the current runtime without downloading tools or opening providers."""
    import importlib.metadata
    import shutil
    import subprocess
    import sys

    def binaries(*names):
        return {name:path for name in names if (path:=shutil.which(name))}

    def probe(program, arguments):
        try:
            result=subprocess.run([program,*arguments],capture_output=True,text=True,timeout=8,check=True)
            return (result.stdout or result.stderr).splitlines()[0]
        except (OSError,IndexError,subprocess.SubprocessError):
            return None

    def group(action, found, needed, ready):
        return {'action':action,'status':'ready' if ready else 'unavailable','detected':found,'requires':needed}

    packages={}
    for package in ('python-pptx','pillow','matplotlib','lxml'):
        try:
            packages[package]=importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            pass
    node=shutil.which('node')
    pptxgenjs=probe(node,['-e','console.log(require.resolve("pptxgenjs", {paths:[process.argv[1]]}))',
                          str(Path(__file__).resolve().parent)]) if node else None
    font_path=None
    if 'matplotlib' in packages:
        try:
            from matplotlib.font_manager import FontProperties, findfont
            font_path=findfont(FontProperties(family=font),fallback_to_default=False)
        except (ImportError,OSError,ValueError):
            pass
    r=shutil.which('Rscript')
    r_graphics=probe(r,['--vanilla','-e','cat(if(capabilities("cairo") && nzchar(suppressWarnings(grDevices::grSoftVersion()[["cairo"]]))) "cairo" else if(capabilities("aqua")) "quartz" else "no_png_device")']) if r else None
    renderer=binaries('libreoffice','soffice','pdftoppm','pdftotext')
    media=binaries('ffmpeg','ffprobe')
    return {'python':sys.executable,'packages':packages,'font':{'requested':font,'path':font_path},
            'core':{
                 'author':group('Create editable PowerPoint',{'node':node,'pptxgenjs':pptxgenjs},['python-pptx','pillow','lxml','Node.js','PptxGenJS'],
                                pptxgenjs and {'python-pptx','pillow','lxml'}<=packages.keys()),
                 'python_assets':group('Render quantitative assets',{'font':font_path},['matplotlib','pillow','requested font'],
                                       'pillow' in packages and bool(font_path)),
                 'review':group('Render and review exact slides',renderer,['LibreOffice','pdftoppm','pdftotext'],
                                (('libreoffice' in renderer or 'soffice' in renderer) and {'pdftoppm','pdftotext'}<=renderer.keys()))},
            'optional':{
                 'r':group('Render assets in R',{'Rscript':r,'graphics':r_graphics},['Rscript','Cairo or Quartz'],r_graphics in ('cairo','quartz')),
                 'media':group('Render narrated or explanatory clips',media,['ffmpeg','ffprobe'],len(media)==2),
                 'manim':group('Produce approved external animation clips',binaries('manim'),['manim'],bool(shutil.which('manim'))),
                 'host_illustration':{'status':'host_check_required','action':'Check the active host tool and data-transfer authorization.'},
                 'speech':{'status':'profile_check_required','action':'Use speech-models to inspect status without provisioning.'},
                 'SEB':{'status':'authorization_required','action':'Use the optional scientific review workflow only when authorized.'}}}


def reference_error(record):
    fields = ('title', 'url', 'locator', 'verification', 'supports')
    try:
        required_text(record, *fields)
    except ValueError as error:
        return str(error)
    url = urlparse(record['url'])
    if url.scheme != 'https' or not url.hostname or url.username:
        return 'Use the HTTPS publication record.'
    if record['verification'] != 'publication_and_support_checked':
        return 'Check both the published record and the specific supporting passage.'
    doi = record.get('doi')
    pmid = record.get('pmid')
    if doi and (not isinstance(doi, str) or not re.fullmatch(r'10\.\d{4,9}/\S+', doi)):
        return 'Invalid DOI format.'
    if pmid and (not isinstance(pmid, str) or not re.fullmatch(r'[1-9]\d*', pmid)):
        return 'Invalid PMID format.'
    return None


def rehearsal_policy(workflow=None):
    workflow = {} if workflow is None else workflow
    mode = workflow.get('mode', 'create')
    if mode not in ('create','refine','update','decorate'):
        raise ValueError('Unknown Presentation Director workflow mode.')
    default = 'complete' if mode == 'create' else 'minor'
    scope = workflow.get('scope', default)
    enabled = workflow.get('rehearsal', True)
    if scope not in ('complete','substantive','minor') or type(enabled) is not bool:
        raise ValueError('Set a valid workflow scope and a Boolean rehearsal preference.')
    use = enabled and ((mode == 'create' and scope == 'complete') or
                       (mode in ('refine','update') and scope in ('complete','substantive')))
    reason = 'eligible' if use else 'user_disabled' if not enabled else 'outside_rehearsal_scope'
    return {'mode':mode,'scope':scope,'status':'planned' if use else 'skipped',
            'reason':reason,'purpose':'internal_rehearsal','voice_scope':'local_only'}


def plan(context, workspace, cache):
    adaptive=None
    if context.get('briefing'):
        import briefing
        adaptive=briefing.verified(workspace,context['briefing'])
        values=adaptive['values']
        if adaptive['mode']=='decorate':
            raise ValueError('Use DECORATE directly for visual-only work.')
        if adaptive['mode']!=rehearsal_policy(context.get('workflow'))['mode']:
            raise ValueError('The Director task mode must match the adaptive briefing.')
        brief={**values,'design_preference':values['preferences'],'central_message':values['message']}
    else:
        brief=context['brief']
    required_text(brief, 'purpose', 'audience', 'design_preference', 'central_message')
    duration = brief.get('duration_minutes')
    if type(duration) not in (int, float) or not math.isfinite(duration) or not 0 < duration <= 480:
        raise ValueError('Set a presentation duration between 0 and 480 minutes.')
    references = index(context.get('references', []), 'reference')
    claims = index(context.get('claims', []), 'claim')
    slides = index(context.get('slides', []), 'slide')
    if not claims or not slides:
        raise ValueError('Provide at least one claim and one slide.')
    depth=None
    if context.get('scientific_depth'):
        if not adaptive:
            raise ValueError('Bind the adaptive briefing before applying the Scientific Depth Plan.')
        import scientific_depth
        depth_path=context['scientific_depth']
        depth=scientific_depth.verify_record(workspace,depth_path,context['briefing'])
        scientific_depth.check_allocation(depth,claims,slides)
    intent=adaptive.get('requirements') if adaptive else None
    if intent:
        from requirements import plan_checks
        plan_checks(intent,list(slides.values()))
    if adaptive:
        selected=briefing.apply_evidence(context,claims,slides)
    else:
        selected={}
    tools = capabilities(cache)
    ledger, tasks = [], [{'kind': 'skill', 'target': skill} for skill in SKILLS]
    for key, claim in claims.items():
        required_text(claim, 'text', 'kind')
        kind = claim['kind']
        if kind not in ('literature', 'existing_result', 'computation', 'expert', 'new_method', 'discussion'):
            raise ValueError(f'Unsupported claim kind: {kind}')
        if kind=='discussion' and not depth:
            raise ValueError('Bind a Scientific Depth Plan for literature-grounded discussion.')
        entry = {'id': key, 'claim': claim['text'], 'kind': kind, 'status': 'supported'}
        if intent:
            entry['requested_sections']=list(dict.fromkeys(s['section_id'] for s in slides.values()
                if s.get('section_id') and key in s.get('claims',[])))
        required_action = None
        if selected:
            entry['presentation_selection']=selected[key]
        if selected and selected[key]['placement']=='omit':
            entry.update(status='omitted')
        elif kind == 'literature':
            record = references.get(claim.get('reference'))
            error = reference_error(record) if record else 'Find a specific scholarly reference.'
            if not error and normalized(record['supports']) != normalized(claim['text']):
                error = 'Document how the supporting passage addresses this exact claim.'
            if error:
                entry.update(status='needs_evidence', reason=error)
                required_action = {'kind': 'literature', 'target': 'host scholarly search'}
            else:
                entry['publication'] = record
        elif kind in ('existing_result', 'computation'):
            evidence = claim.get('source')
            locator = claim.get('locator')
            if evidence and isinstance(locator, str) and locator.strip():
                file = safe_file(workspace, evidence)
                if kind == 'computation':
                    data = read_json(file)
                    provenance = data.get('provenance', {})
                    source = safe_file(workspace, provenance['input'])
                    encoded = json.dumps(data.get('results'), sort_keys=True, ensure_ascii=False,
                                         separators=(',', ':')).encode()
                    if (provenance.get('results_sha256') != hashlib.sha256(encoded).hexdigest()
                            or data.get('claim_id') != key or sha(source) != provenance['input_sha256']
                            or data.get('scope') != 'bounded_presentation_computation'
                            or provenance.get('renderer_sha256') != sha(Path(__file__))):
                        raise ValueError(f'Computation source integrity mismatch for {key}')
                entry['source'] = {'path': evidence, 'locator': locator, 'sha256': sha(file)}
            else:
                entry['status'] = 'needs_evidence'
                required_action = {'kind': kind, 'target': 'APS compute' if kind == 'computation' else 'host workspace inspection'}
        elif kind == 'discussion':
            entry['status']='discussion_pending'
        elif kind == 'new_method':
            entry['status'] = 'needs_authorized_analysis'
            required_action = {'kind': 'specialized_method', 'target': 'BSS' if tools['BSS']['status'] == 'discovered'
                               else 'authorized scientific workflow', 'status': 'awaiting_authorized_analysis'}
        else:
            evidence = claim.get('source')
            if evidence and claim.get('locator'):
                file = safe_file(workspace, evidence)
                source_sha = sha(file)
                attestation = claim.get('expert_verification', {})
                entry['source'] = {'path': evidence, 'locator': claim['locator'], 'sha256': source_sha}
                if attestation.get('source_sha256') == source_sha and all(
                    isinstance(attestation.get(key), str) and attestation[key].strip()
                    for key in ('authorization', 'verification_note')
                ):
                    entry['verification'] = attestation
                else:
                    entry['status'] = 'needs_expert_verification'
            else:
                entry['status'] = 'needs_expert'
            if entry['status'] != 'supported':
                required_action = {'kind': 'expert', 'target': 'SEB' if tools['SEB']['status'] == 'discovered'
                                   else 'Owner or authorized domain expert', 'status': 'awaiting_authorized_review'}
        if required_action:
            tasks.append({'claim': key, **required_action})
        ledger.append(entry)
    if depth:
        results={entry['id']: {'id':entry['id'], **entry['source']}
                 for entry in ledger if entry['kind'] in ('existing_result','computation')
                 and entry['status']=='supported'}
        questions={row['id']:row for row in depth['literature_questions']}
        for entry in ledger:
            if entry['status']=='discussion_pending':
                entry['discussion']=scientific_depth.discussion(
                    claims[entry['id']],references,results,questions,slides)
                entry['status']='supported'
    for slide in slides.values():
        required_text(slide, 'title', 'purpose')
        used = slide.get('claims', [])
        if not isinstance(used, list) or any(key not in claims for key in used):
            raise ValueError(f'Unknown claim in slide {slide["id"]}')
        if slide['purpose'] in ('result', 'background', 'discussion') and not used:
            raise ValueError(f'Slide {slide["id"]} needs a claim in its evidence ledger.')
        if 'visual_intent' in slide:
            visual = slide['visual_intent']
            if not isinstance(visual, dict):
                raise ValueError('Visual intent must describe a specific audience task and evidence relationship.')
            required_text(visual, 'audience_task', 'relationship', 'scientific_boundary', 'selected_treatment')
            for field in ('content_color_logic', 'animation_discipline', 'composition_rationale'):
                if field in visual:
                    required_text(visual, field)
            if not used:
                raise ValueError(f'Visual intent for slide {slide["id"]} needs a bound evidence claim.')
            alternatives = visual.get('alternatives', [])
            if not isinstance(alternatives, list) or len(alternatives) > 2:
                raise ValueError('Compare up to two materially different treatments for a high-value slide.')
            for alternative in alternatives:
                if not isinstance(alternative, dict):
                    raise ValueError('A design alternative needs a treatment and trade-off.')
                required_text(alternative, 'treatment', 'tradeoff')
                if alternative['treatment'].strip().casefold() == visual['selected_treatment'].strip().casefold():
                    raise ValueError('An alternative must communicate the evidence differently.')

    roles = context.get('audience_roles', ['general-academic'])
    if not roles or len(roles) != len(set(roles)) or not set(roles) <= ROLES:
        raise ValueError('Select one or more distinct audience roles.')
    return {'brief': brief, 'evidence_ledger': ledger, 'slides': list(slides.values()),
            'task_routing': tasks, 'optional_capabilities': tools, 'audience_roles': roles,
            'rehearsal': rehearsal_policy(context.get('workflow')),
            **({'briefing':{'path':context['briefing'],'sha256':sha(safe_file(workspace,context['briefing']))},
                'communication':adaptive['strategy'],'institution':adaptive['institution']} if adaptive else {}),
            **({'requirements':intent} if intent else {}),
            **({'scientific_depth':{'path':depth_path,'sha256':sha(safe_file(workspace,depth_path))},
                'duration':depth['duration']} if depth else {}),
            'status': 'ready_for_draft' if all(r['status'] in ('supported','omitted') for r in ledger) else 'evidence_pending'}


def compute(workspace, input_path, spec, output):
    required_text(spec, 'claim_id', 'method')
    if not KEY.fullmatch(spec['claim_id']):
        raise ValueError('Provide a valid claim ID.')
    method = spec['method']
    if method not in ('count', 'sum', 'mean') or set(spec) - {'claim_id', 'method', 'column', 'group_by'}:
        raise ValueError('Use count, sum or mean with explicitly selected columns.')
    source = safe_file(workspace, input_path)
    target = (workspace / output).resolve()
    if not target.is_relative_to(workspace) or target.suffix.lower() != '.json':
        raise ValueError('Write a new result JSON inside the authorized workspace.')
    group_by = spec.get('group_by')
    column = spec.get('column')
    totals = {}
    with source.open(encoding='utf-8-sig', newline='') as stream:
        before = hashlib.sha256(stream.buffer.read()).hexdigest()
        stream.seek(0)
        reader = csv.DictReader(stream)
        headers = reader.fieldnames or []
        if not headers or len(set(headers)) != len(headers):
            raise ValueError('CSV needs distinct column headers.')
        if (method != 'count' and column not in headers) or (group_by is not None and group_by not in headers):
            raise ValueError('The selected columns must exist.')
        for row in reader:
            if None in row or None in row.values():
                raise ValueError('Every CSV row must match the header.')
            label = row[group_by] if group_by else 'all'
            value = Decimal(0)
            if method != 'count':
                try:
                    value = Decimal(row[column])
                except InvalidOperation:
                    raise ValueError(f'Invalid numeric result in CSV row {reader.line_num}')
                if not value.is_finite():
                    raise ValueError('CSV contains nonfinite numeric values.')
            count, total = totals.get(label, (0, Decimal(0)))
            totals[label] = (count + 1, total + value)
    if not totals or sha(source) != before:
        raise ValueError('Input is empty or changed during computation.')
    rows = [{'group': group, 'rows': n, 'value': n if method == 'count' else
             str(total if method == 'sum' else total / n)} for group, (n, total) in totals.items()]
    encoded = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    data = {'scope': 'bounded_presentation_computation', 'claim_id': spec['claim_id'], 'results': rows,
            'provenance': {'input': source.relative_to(workspace).as_posix(), 'input_sha256': before,
                           'parameters': spec, 'results_sha256': hashlib.sha256(encoded).hexdigest(),
                           'renderer_sha256': sha(Path(__file__)), 'method': 'CSV with Decimal accumulation'}}
    write_new(target, data)
    return {'report': str(target), 'output_sha256': sha(target)}
