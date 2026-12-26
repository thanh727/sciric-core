"""Bind rehearsal speech, timing and notes to the delivered PowerPoint files."""
from collections import Counter
from copy import copy, deepcopy
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import re
import tempfile
from zipfile import ZipFile

from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from academic_review import normalized
from decoration import parse, q, nodes, signature, xml_bytes
from director import required_text, sha, write_new

BEGIN = '[APS Presenter Script]'
END = '[/APS Presenter Script]'
PURPOSES = {'opening', 'context', 'explanation', 'figure', 'key_message', 'transition', 'closing'}
CUES = {'pause', 'highlight', 'animation', 'gesture', 'note'}
STRINGS = {
    'en': {'title': 'Presenter Script', 'audience': 'Audience', 'style': 'Speaking style', 'rate': 'Speaking rate',
           'duration': 'Estimated duration / budget', 'slide': 'Slide', 'state': 'Delivery state', 'timing': 'Timing plan',
           'spoken': 'Speech', 'hold': 'Delivery pauses', 'clock': 'Running time', 'advance': 'Click to advance',
           'pause': 'Pause', 'highlight': 'Highlight', 'animation': 'Click for animation', 'gesture': 'Gesture',
           'note': 'Delivery note', 'technical': 'Rehearsal notes', 'limits': 'Timing is an estimate. Rehearse with a timer.'},
    'vi': {'title': 'Kịch bản thuyết trình', 'audience': 'Người nghe', 'style': 'Phong cách nói', 'rate': 'Tốc độ nói',
           'duration': 'Thời lượng ước tính / thời lượng được phân bổ', 'slide': 'Slide', 'state': 'Bước trình chiếu', 'timing': 'Kế hoạch thời lượng',
           'spoken': 'Lời thoại', 'hold': 'Khoảng dừng', 'clock': 'Thời điểm kết thúc', 'advance': 'Bấm để chuyển tiếp',
           'pause': 'Dừng', 'highlight': 'Chỉ điểm cần chú ý', 'animation': 'Bấm để phát hiệu ứng',
           'gesture': 'Cử chỉ', 'note': 'Lưu ý khi nói', 'technical': 'Lưu ý luyện tập',
           'limits': 'Thời lượng là ước tính. Nên bấm giờ khi tập.'},
}


def language_tag(value):
    if not re.fullmatch(r'[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*', value):
        raise ValueError('Declare a BCP 47 presentation language, for example vi-VN.')


def num(record, key, low, high, default=None):
    value = record.get(key, default)
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{key} must be between {low} and {high}.')
    return value


def speech_units(text):
    # Count whitespace-delimited words for common alphabetic scripts and characters for CJK.
    # Overrides allow pronunciation of numbers, formulas, and specialized terminology.
    han = r'[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]'
    cjk = len(re.findall(han, text))
    return cjk + len(re.findall(r"\b[^\W_]+(?:[’'-][^\W_]+)*\b", re.sub(han, ' ', text), flags=re.UNICODE))


def title(slide):
    shape = slide.shapes.title
    if shape is None:
        shape = next((s for s in slide.shapes if s.name == 'APS:text:title' and s.has_text_frame), None)
    if shape is None:
        candidates = [s for s in slide.shapes if s.has_text_frame and s.text.strip()]
        shape = min(candidates, key=lambda s: (s.top, s.left), default=None)
    return shape.text.strip() if shape is not None else ''


def notes_text(slide):
    frame = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
    return frame.text if frame is not None else ''


def slide_content(slide):
    data = Counter()
    for shape in slide.shapes:
        if shape.has_text_frame and shape.text.strip():
            data[('text', normalized(shape.text))] += 1
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            data[('image', sha256(shape.image.blob).hexdigest(), shape.name,
                  (shape.left, shape.top, shape.width, shape.height),
                  (shape.crop_left, shape.crop_top, shape.crop_right, shape.crop_bottom))] += 1
        elif shape.name.startswith('APS:annotation:'):
            data[('annotation', shape.name)] += 1
    return data


def delivery_map(static, progressive):
    if progressive is None:
        return [[i] for i in range(len(static.slides))]
    mapping, index = [], 0
    for slide in static.slides:
        if index >= len(progressive.slides):
            raise ValueError('The delivery deck is missing a static slide.')
        note = notes_text(progressive.slides[index])
        match = re.match(r'Delivery step 1/(\d+) \(advance on click\)', note)
        count = int(match[1]) if match else 1
        if not count or index + count > len(progressive.slides):
            raise ValueError('Invalid delivery sequence.')
        final_content = slide_content(slide)
        last = Counter()
        for offset in range(count):
            page = progressive.slides[index + offset]
            if count > 1 and not notes_text(page).startswith(f'Delivery step {offset+1}/{count} (advance on click)'):
                raise ValueError('Delivery notes and slide order do not agree.')
            current = slide_content(page)
            if normalized(title(page)) != normalized(title(slide)) or not last <= current <= final_content:
                raise ValueError('Delivery states do not match the static slide content.')
            last = current
        if last != final_content:
            raise ValueError('Final delivery state does not contain the complete static slide.')
        mapping.append(list(range(index, index + count)))
        index += count
    if index != len(progressive.slides):
        raise ValueError('The delivery deck has extra slides.')
    return mapping


def native_clicks(slide):
    tree = parse(slide.part.blob)
    return nodes(tree, './p:timing//p:cTn[@nodeType="clickEffect"]')


def cues_for(segment, slide, total_clicks, used_clicks):
    cues = segment.get('cues', [])
    if not isinstance(cues, list):
        raise ValueError('Slide cues must be a list.')
    highlights = {s.name for s in slide.shapes}
    highlights |= {s.name.split(':')[4] for s in slide.shapes if s.name.startswith('APS:annotation:') and len(s.name.split(':')) == 6}
    cleaned = []
    for cue in cues:
        kind = cue.get('kind')
        if kind not in CUES:
            raise ValueError(f'Unsupported delivery cue: {kind}')
        seconds = num(cue, 'seconds', 0, 90, 0)
        target = cue.get('target')
        if kind == 'highlight' and target not in highlights:
            raise ValueError(f'Highlight cue refers to an object absent from the delivery state: {target}')
        if kind == 'animation':
            if type(target) is not int or target != len(used_clicks) + 1 or target > total_clicks:
                raise ValueError('Animation cues must follow the native on-click sequence.')
            used_clicks.append(target)
        if kind in ('gesture', 'note'):
            required_text(cue, 'target')
        cleaned.append({'kind': kind, 'target': target, 'seconds': seconds})
    return cleaned


def compile_script(deck_path, spec, progressive_path=None):
    observed_hash = sha(deck_path)
    if spec['deck_sha256'] != observed_hash:
        raise ValueError('The script was prepared for a different slide deck.')
    if bool(progressive_path) != bool(spec.get('progressive_sha256')):
        raise ValueError('Supply both the progressive deck and its script fingerprint.')
    if progressive_path and sha(progressive_path) != spec['progressive_sha256']:
        raise ValueError('The progressive deck does not match the script fingerprint.')
    static = Presentation(deck_path)
    delivery = Presentation(progressive_path) if progressive_path else None
    mapping = delivery_map(static, delivery)
    brief = spec['brief']
    required_text(brief, 'language', 'audience', 'expertise', 'speaking_style')
    language_tag(brief['language'])
    if brief.get('mode', 'create') not in ('create', 'refine', 'decorate'):
        raise ValueError('Use create, refine or explicitly requested decorate.')
    budget = num(brief, 'duration_minutes', .1, 480) * 60
    rate = num(brief, 'speaking_rate', 20, 600, 135)
    transition = num(brief, 'transition_seconds', 0, 30, 2)
    figure_pause = num(brief, 'figure_pause_seconds', 0, 60, 3)
    padding = num(brief, 'tolerance_seconds', 0, 300, 0)
    rows = spec['slides']
    if len(rows) != len(static.slides) or not rows:
        raise ValueError('Provide one ordered script record for every slide.')
    elapsed = 0
    compiled, warnings = [], []
    purposes = []
    no_speech_tail = False
    for number, (row, slide, states) in enumerate(zip(rows, static.slides, mapping), 1):
        visual_title = title(slide)
        if type(row.get('slide')) is not int or row['slide'] != number or normalized(row.get('title', '')) != normalized(visual_title):
            raise ValueError(f'Script slide {number} does not match the title or order in the deck.')
        appendix = row.get('section', 'main') == 'appendix'
        if row.get('section', 'main') not in ('main', 'appendix'):
            raise ValueError('Use main or appendix for the script section.')
        if no_speech_tail and not appendix:
            raise ValueError('Appendix script must follow all main sections.')
        no_speech_tail = appendix
        spoken = row.get('segments', [])
        if not isinstance(spoken, list) or not spoken:
            raise ValueError('Each slide needs one or more spoken segments.')
        state_number = 0
        segments = []
        used_clicks = []
        for segment in spoken:
            required_text(segment, 'speech', 'purpose')
            purpose = segment['purpose']
            if purpose not in PURPOSES or BEGIN in segment['speech'] or END in segment['speech']:
                raise ValueError('Use a valid speech purpose and unmarked speech.')
            state = segment.get('state', 1)
            if type(state) is not int or state not in (state_number, state_number + 1) or not 1 <= state <= len(states):
                raise ValueError('Spoken segments must cover every delivery state in order.')
            active = delivery.slides[states[state-1]] if delivery else slide
            clicks = native_clicks(active)
            if clicks and len(states) > 1:
                raise ValueError('Separate progressive delivery states from native animation on the same logical slide.')
            cues = cues_for(segment, active, len(clicks), used_clicks)
            if state > state_number and state > 1:
                cues.insert(0, {'kind': 'advance', 'target': states[state - 1] + 1, 'seconds': transition, 'scope': 'progressive_state'})
            elif not segments and number > 1:
                cues.insert(0, {'kind': 'advance', 'target': states[0] + 1, 'seconds': transition, 'scope': 'slide'})
            state_number = state
            if purpose == 'figure' and figure_pause:
                cues.insert(int(bool(cues and cues[0]['kind'] == 'advance')), {
                    'kind': 'pause', 'target': None, 'seconds': figure_pause,
                })
            speech = segment['speech'].strip()
            locator = segment.get('source_locator')
            if locator and normalized(locator) not in normalized(notes_text(slide)):
                raise ValueError(f'Slide {number} is missing the script source locator in its notes.')
            if segment.get('asserts_result') and not locator:
                raise ValueError(f'Slide {number} needs a notes source locator for the spoken result.')
            for shape in active.shapes:
                if shape.has_text_frame and len(normalized(shape.text).split()) >= 9 and normalized(shape.text) in normalized(speech):
                    warnings.append({'slide': number, 'issue': 'Check for verbatim repetition of slide text.'})
                    break
            units = num(segment, 'speech_units', 1, 20000, speech_units(speech))
            speaking = units / rate * 60
            pause = sum(cue['seconds'] for cue in cues)
            segments.append({'state': state, 'purpose': purpose, 'speech': speech, 'cues': cues,
                             'speech_units': units, 'speech_seconds': round(speaking, 2),
                             'hold_seconds': round(pause, 2), 'source_locator': locator,
                             **({'discussion_claims': segment['discussion_claims']}
                                if segment.get('discussion_claims') else {})})
            if not appendix:
                purposes.append(purpose)
        if state_number != len(states) or len(used_clicks) != len(native_clicks(delivery.slides[states[-1]] if delivery else slide)):
            raise ValueError(f'Slide {number} needs cues for every delivery state and native on-click effect.')
        speech_seconds = sum(s['speech_seconds'] for s in segments)
        hold_seconds = sum(s['hold_seconds'] for s in segments)
        start = elapsed if not appendix else None
        if not appendix:
            elapsed += speech_seconds + hold_seconds
        compiled.append({'slide': number, 'title': visual_title, 'section': row.get('section', 'main'),
                         'segments': segments, 'delivery_slide_numbers': [i+1 for i in states],
                         'speech_seconds': round(speech_seconds, 2), 'hold_seconds': round(hold_seconds, 2),
                         'start_seconds': round(start, 2) if start is not None else None,
                         'end_seconds': round(elapsed, 2) if not appendix else None})
    if not purposes or purposes[0] != 'opening' or purposes[-1] != 'closing':
        raise ValueError('The main talk needs an opening at the start and a closing at the end.')
    state_holds = sum(cue['seconds'] for row in compiled if row['section'] == 'main'
                      for segment in row['segments'] for cue in segment['cues'] if cue.get('scope') == 'progressive_state')
    return {'source_deck_sha256': observed_hash, 'source_progressive_sha256': spec.get('progressive_sha256'),
            'brief': {**brief, 'speaking_rate': rate, 'transition_seconds': transition,
                      'figure_pause_seconds': figure_pause, 'tolerance_seconds': padding},
            'slides': compiled, 'estimated_seconds': round(elapsed, 2),
            'static_estimated_seconds': round(elapsed-state_holds, 2), 'budget_seconds': round(budget, 2),
            'timing_status': 'within_budget' if elapsed <= budget + padding else 'over_budget',
            'warnings': warnings}


def clock(seconds):
    if seconds is None:
        return '—'
    rounded = round(seconds)
    return f'{rounded//60}:{rounded%60:02d}'


def labels(report):
    language = report['brief']['language'].split('-', 1)[0].lower()
    return STRINGS.get(language, STRINGS['en'])


def cue_label(cue, messages):
    target = f' · {cue["target"]}' if cue['target'] is not None else ''
    seconds = f' ({cue["seconds"]:g} s)' if cue['seconds'] else ''
    return messages[cue['kind']] + target + seconds


def cue_view(segment, slide_number, progressive):
    cues = segment['cues']
    if progressive:
        return cues
    return [dict(cue, target=slide_number) if cue.get('scope') == 'slide' else cue
            for cue in cues if cue.get('scope') != 'progressive_state']


def note_lines(rows, report, state=None):
    messages = labels(report)
    lines = []
    for segment in rows['segments']:
        if state and segment['state'] != state:
            continue
        lines.extend(f'[{cue_label(cue, messages)}]' for cue in cue_view(segment, rows['slide'], state is not None))
        lines.extend(segment['speech'].splitlines())
        lines.append('')
    return lines


def markdown(report):
    names = labels(report)
    brief = report['brief']
    sid = 'slide'
    total = clock(report['estimated_seconds'])
    budget = clock(report['budget_seconds'])
    status = '✓' if report['timing_status'] == 'within_budget' else '⚠'
    values = [
        f'# {names["title"]}', '',
        f'**{names["audience"]}** {brief["audience"]} · {brief["expertise"]}', '',
        f'**{names["style"]}** {brief["speaking_style"]}', '',
        f'**{names["rate"]}** {brief["speaking_rate"]:g}/min · {brief["language"]}', '',
        f'**{names["duration"]}** {total} / {budget} {status}', '',
        names['limits'], '', f'## {names["timing"]}', '',
        f'| {names["slide"]} | {names["spoken"]} | {names["hold"]} | {names["clock"]} |',
        '|---:|---:|---:|---:|',
    ]
    for row in report['slides']:
        values.append(f'| {row[sid]} | {clock(row["speech_seconds"])} | {clock(row["hold_seconds"])} | {clock(row["end_seconds"])} |')
    for row in report['slides']:
        values.extend(['', f'## {names["slide"]} {row[sid]} · {row["title"]}', ''])
        last = None
        for segment in row['segments']:
            if len(row['delivery_slide_numbers']) > 1 and last != segment['state']:
                values.extend([f'### {names["state"]} {segment["state"]}', ''])
                last = segment['state']
            for cue in segment['cues']:
                values.extend([f'*[{cue_label(cue, names)}]*', ''])
            values.extend([segment['speech'], ''])
    values.extend([f'## {names["technical"]}', '', f'PowerPoint SHA-256  \n{report["final_deck_sha256"]}'])
    if report.get('final_progressive_sha256'):
        static = 'Bản tĩnh' if brief['language'].lower().startswith('vi') else 'Static deck'
        values.extend(['', f'{static} · {clock(report["static_estimated_seconds"])}', '',
                       f'Progressive PowerPoint SHA-256  \n{report["final_progressive_sha256"]}'])
    return '\n'.join(values) + '\n'


def notes_body(root):
    found = nodes(root, './p:cSld/p:spTree/p:sp[p:nvSpPr/p:nvPr/p:ph[@type="body"]]/p:txBody')
    if len(found) != 1:
        raise ValueError('The slide notes use an unsupported body placeholder structure.')
    return found[0]


def existing_script(body):
    paragraphs = [p for p in body if p.tag == q('a:p')]
    strings = [''.join(p.itertext()).strip() for p in paragraphs]
    if BEGIN not in strings and END not in strings:
        return []
    if strings.count(BEGIN) != 1 or strings.count(END) != 1 or strings.index(BEGIN) >= strings.index(END):
        raise ValueError('Notes contain conflicting presenter script markers.')
    return paragraphs[strings.index(BEGIN):strings.index(END)+1]


def add_notes_text(original, paragraphs, language):
    root = parse(original)
    body = notes_body(root)
    for node in existing_script(body):
        body.remove(node)
    original_notes = signature(root)
    for line in [BEGIN, *paragraphs, END]:
        p = etree.SubElement(body, q('a:p'))
        run = etree.SubElement(p, q('a:r'))
        etree.SubElement(run, q('a:rPr'), lang=language)
        etree.SubElement(run, q('a:t')).text = line
    new = xml_bytes(root)
    check = parse(new)
    target = notes_body(check)
    for node in existing_script(target):
        target.remove(node)
    if signature(check) != original_notes:
        raise ValueError('Existing PowerPoint speaker notes changed outside the script block.')
    return new


def metadata_additions(base, staged):
    old, new = parse(base), parse(staged)
    frozen = {tuple(sorted(child.attrib.items())) for child in old}
    for entry in new:
        attributes = tuple(sorted(entry.attrib.items()))
        if attributes in frozen:
            continue
        entry_type = entry.get('Type', '')
        is_notes_relationship = entry_type.endswith(('/notesSlide', '/notesMaster'))
        part = entry.get('PartName', '')
        is_notes_part = part.startswith(('/ppt/notesSlides/', '/ppt/notesMasters/', '/ppt/theme/'))
        if is_notes_relationship or is_notes_part:
            if entry.get('Id') and any(current.get('Id') == entry.get('Id') for current in old):
                raise ValueError('Conflict in the presentation notes relationship IDs.')
            if part and any(current.get('PartName') == part for current in old):
                raise ValueError('Conflict in the presentation notes part declarations.')
            old.append(deepcopy(entry))
    return xml_bytes(old)


def notes_package(data, rows, report):
    source = Presentation(io.BytesIO(data))
    if len(rows) != len(source.slides):
        raise ValueError('The notes script must map to every slide.')
    with ZipFile(io.BytesIO(data)) as original:
        entries = original.namelist()
        if len(set(entries)) != len(entries) or any(part.startswith('_xmlsignatures/') for part in entries):
            raise ValueError('Use an unsigned PowerPoint copy without duplicate package entries.')
        changed, new_parts = {}, {}
        missing = not all(slide.has_notes_slide for slide in source.slides)
        if missing:
            # Use PowerPoint's standard parts via python-pptx, then transplant only the notes infrastructure.
            for slide in source.slides:
                _ = slide.notes_slide
            storage = io.BytesIO()
            source.save(storage)
            with ZipFile(storage) as staged:
                for name in set(staged.namelist()) - set(entries):
                    if re.fullmatch(r'ppt/(notesSlides/.*|notesMasters/.*|theme/theme\d+\.xml|slides/_rels/slide\d+\.xml\.rels)', name):
                        new_parts[name] = staged.read(name)
                metadata = ['[Content_Types].xml', 'ppt/_rels/presentation.xml.rels']
                metadata += [f'ppt/slides/_rels/{Path(str(slide.part.partname)).name}.rels' for slide in source.slides]
                for name in metadata:
                    if name in entries and name in staged.namelist():
                        original_data = original.read(name)
                        staged_data = staged.read(name)
                        if original_data != staged_data:
                            changed[name] = metadata_additions(original_data, staged_data)
                original_presentation = parse(original.read('ppt/presentation.xml'))
                replacement = parse(staged.read('ppt/presentation.xml')).find(q('p:notesMasterIdLst'))
                if original_presentation.find(q('p:notesMasterIdLst')) is None and replacement is not None:
                    before = {q('p:handoutMasterIdLst'), q('p:sldIdLst'), q('p:sldSz'), q('p:notesSz')}
                    position = next((i for i, child in enumerate(original_presentation) if child.tag in before), 0)
                    original_presentation.insert(position, deepcopy(replacement))
                    changed['ppt/presentation.xml'] = xml_bytes(original_presentation)
        for slide, paragraphs in zip(source.slides, rows, strict=True):
            name = str(slide.notes_slide.part.partname).lstrip('/')
            if name in entries:
                changed[name] = add_notes_text(original.read(name), paragraphs, report['brief']['language'])
            else:
                new_parts[name] = add_notes_text(new_parts[name], paragraphs, report['brief']['language'])
        out = io.BytesIO()
        with ZipFile(out, 'w') as archive:
            for info in original.infolist():
                name = info.filename
                archive.writestr(copy(info), changed[name] if name in changed else original.read(name))
            for name, content in sorted(new_parts.items()):
                archive.writestr(name, content)
        with ZipFile(out) as candidate:
            for name in original.namelist():
                if name not in changed and candidate.read(name) != original.read(name):
                    raise ValueError(f'Unexpected change to {name}.')
    result = out.getvalue()
    verify = Presentation(io.BytesIO(result))
    for slide, expected in zip(verify.slides, rows, strict=True):
        root = parse(slide.notes_slide.part.blob)
        found = existing_script(notes_body(root))
        if [''.join(p.itertext()) for p in found] != [BEGIN, *expected, END]:
            raise ValueError('Script notes synchronization check failed.')
    return result


def export(deck, spec, out, progressive=None, allow_over_budget=False, *, evidence=None):
    out = Path(out).resolve()
    if out.exists():
        raise ValueError('Use a new presenter delivery folder.')
    report = compile_script(deck, spec, progressive)
    if report['timing_status'] == 'over_budget' and not allow_over_budget:
        raise ValueError(f'The script takes {clock(report["estimated_seconds"])} for a budget of '
                         f'{clock(report["budget_seconds"])}. Shorten the script or export an explicit rehearsal draft.')
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp) / 'delivery'
        stage.mkdir()
        static = Path(deck).read_bytes()
        if sha256(static).hexdigest() != report['source_deck_sha256']:
            raise ValueError('The original slide deck changed during script export.')
        file = stage / 'presentation.pptx'
        file.write_bytes(notes_package(static, [note_lines(r, report) for r in report['slides']], report))
        report['final_deck_sha256'] = sha(file)
        if progressive:
            data = Path(progressive).read_bytes()
            if sha256(data).hexdigest() != report['source_progressive_sha256']:
                raise ValueError('The delivery deck changed during script export.')
            pages = [note_lines(row, report, state) for row in report['slides']
                     for state in range(1, len(row['delivery_slide_numbers']) + 1)]
            filename = stage / 'progressive-presentation.pptx'
            filename.write_bytes(notes_package(data, pages, report))
            report['final_progressive_sha256'] = sha(filename)
        payload = dict(report)
        report['script_payload_sha256'] = sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                                            separators=(',', ':')).encode()).hexdigest()
        if evidence is not None:
            from result_evidence import check
            workspace, ledger = evidence
            write_new(stage / 'Evidence-Check.json', check(workspace, file, report, ledger))
        write_new(stage / 'presenter.json', report)
        (stage / 'Presenter-Script.md').write_text(markdown(report), encoding='utf-8')
        if out.exists():
            raise ValueError('Presenter output appeared during export.')
        stage.rename(out)
    return {'output': str(out), 'timing_status': report['timing_status'],
            'estimated_seconds': report['estimated_seconds'], 'budget_seconds': report['budget_seconds'],
            'slides': len(report['slides']), 'final_deck_sha256': report['final_deck_sha256']}


def read_validated_manifest(report):
    data = dict(report)
    signature_value = data.pop('script_payload_sha256')
    actual = sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    if signature_value != actual:
        raise ValueError('Presenter script manifest changed after export.')
    return report


def check_delivery(folder):
    folder = Path(folder)
    report = read_validated_manifest(json.loads((folder/'presenter.json').read_text(encoding='utf-8')))
    final = folder/'presentation.pptx'
    if sha(final) != report['final_deck_sha256']:
        raise ValueError('The final PowerPoint changed after presenter export.')
    if (folder/'Presenter-Script.md').read_text(encoding='utf-8') != markdown(report):
        raise ValueError('The readable script differs from its saved manifest.')
    for progressive in (False, True) if report.get('final_progressive_sha256') else (False,):
        file = folder/'progressive-presentation.pptx' if progressive else final
        if progressive and sha(file) != report['final_progressive_sha256']:
            raise ValueError('The final progressive PowerPoint changed after presenter export.')
        deck = Presentation(file)
        expected = ([note_lines(row, report, state) for row in report['slides']
                     for state in range(1, len(row['delivery_slide_numbers']) + 1)] if progressive
                    else [note_lines(row, report) for row in report['slides']])
        if len(deck.slides) != len(expected):
            raise ValueError('The final deck has a different number of slides.')
        for slide, lines in zip(deck.slides, expected, strict=True):
            saved = existing_script(notes_body(parse(slide.notes_slide.part.blob)))
            if [''.join(p.itertext()) for p in saved] != [BEGIN, *lines, END]:
                raise ValueError('PowerPoint notes differ from the saved presenter script.')
    if report.get('final_progressive_sha256'):
        mapping = delivery_map(Presentation(final), deck)
        if [[i + 1 for i in group] for group in mapping] != [
                row['delivery_slide_numbers'] for row in report['slides']]:
            raise ValueError('Progressive states differ from the approved Presenter sequence.')
    return {'status': 'presenter_delivery_verified', 'timing_status': report['timing_status'],
            'estimated_seconds': report['estimated_seconds'], 'budget_seconds': report['budget_seconds'],
            'slides': len(report['slides'])}
