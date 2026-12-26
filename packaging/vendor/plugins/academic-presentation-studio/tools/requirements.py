"""Bind natural-language intent and independently audit the delivered presentation."""
from itertools import groupby
import re
import unicodedata

from director import read_json, safe_file, sha

SCIENTIFIC_ROLES = {
    'introduction', 'objectives', 'methods', 'results', 'discussion',
    'results_discussion', 'conclusion', 'acknowledgments', 'topic',
}
QUANTITIES = {'physical_slides', 'scientific_sections', 'topics', 'delivery_states', 'figures'}
BRIEF_FIELDS = {'slide_language', 'spoken_language', 'duration_minutes', 'audience', 'branding'}
DESIGN_FIELDS = {'style', 'template', 'density', 'figure_preference', 'required_content',
                 'prohibited_content', 'animation', 'retain_from_original'}
FIELDS = QUANTITIES | BRIEF_FIELDS | DESIGN_FIELDS
STRENGTHS = {'required', 'preferred', 'delegated'}
BEFORE = {
    'at most': 'maximum', 'no more than': 'maximum', 'up to': 'maximum', 'maximum': 'maximum',
    'tối đa': 'maximum', 'không quá': 'maximum', 'không vượt quá': 'maximum',
    'fewer than': 'below', 'under': 'below', 'dưới': 'below',
    'at least': 'minimum', 'ít nhất': 'minimum',
    'exactly': 'exact', 'đúng': 'exact', 'chính xác': 'exact',
}
UNITS = {
    'physical_slides': r'(?:physical\s+)?(?:slides?|trang chiếu|trang trình chiếu)',
    'scientific_sections': r'(?:(?:scientific )?(?:sections?|parts?)|phần(?: khoa học)?|nội dung(?: chính)?)',
    'topics': r'(?:topics?|chủ đề)',
    'delivery_states': r'(?:delivery states?|trạng thái trình chiếu)',
    'figures': r'(?:(?:scientific )?figures?|hình(?: khoa học)?|biểu đồ)',
}
COUNTS = {word: i for i, words in enumerate([
    (), ('one', 'một'), ('two', 'hai'), ('three', 'ba'), ('four', 'bốn'),
    ('five', 'năm'), ('six', 'sáu'), ('seven', 'bảy'), ('eight', 'tám'),
    ('nine', 'chín'), ('ten', 'mười'), ('eleven', 'mười một'), ('twelve', 'mười hai'),
    ('thirteen', 'mười ba'), ('fourteen', 'mười bốn'), ('fifteen', 'mười lăm'),
    ('sixteen', 'mười sáu'), ('seventeen', 'mười bảy'), ('eighteen', 'mười tám'),
    ('nineteen', 'mười chín'), ('twenty', 'hai mươi'),
]) for word in words}
BOUND = '|'.join(sorted(BEFORE, key=len, reverse=True))
NUMBER = r'\d+|' + '|'.join(sorted(COUNTS, key=len, reverse=True))


def normalized(text):
    return ' '.join(unicodedata.normalize('NFC', text).casefold().split())


def anchored(record, raw):
    quote = record.get('quote')
    if not isinstance(quote, str) or not quote.strip() or quote not in raw:
        raise ValueError('Quote the original request verbatim for every recognized requirement.')
    return quote


def number_value(word):
    return int(word) if word.isdecimal() else COUNTS[word]


def explicit_bounds(raw):
    """Confirm conservative, literal bounds independently of the language-model interpretation."""
    sentences = re.split(r'(?<=[.!?])\s+|\n+', raw)
    prior = re.compile(r'^\s*(?:the\s+)?(?:(?:old|previous|existing|current) (?:version|deck|presentation)'
                       r'\s+(?:had|has|contains?)|(?:bản|bài) (?:cũ|trước|hiện tại)\s+(?:có|gồm))\b')
    raw = ' '.join(normalized(text) for text in sentences if not prior.match(normalized(text)))
    result = {}
    for field, unit in UNITS.items():
        pattern = rf'\b({BOUND})\s+({NUMBER})\s+{unit}\b'
        for qualifier, number in re.findall(pattern, raw):
            relation = BEFORE[qualifier]
            value = number_value(number)
            if relation == 'below':
                relation, value = 'maximum', value - 1
            result.setdefault(field, []).append((relation, value))
    return result


def metric(row):
    key, relation, value = row['field'], row.get('relation'), row['value']
    return key, relation, value


def grouping(raw):
    """Recognize the literal order in the documented Vietnamese and English enumerations."""
    raw = normalized(raw)
    if re.search(r'(?:section order is flexible|feel free to reorder the sections|'
                 r'có thể đổi thứ tự các phần|thứ tự các phần linh hoạt)', raw):
        return []
    sequence = re.search(r'(?:đặt vấn đề|introduction)[,;]\s*(?:phương pháp(?: nghiên cứu)?|(?:research )?methods)[,;]\s*'
                         r'(kết quả|results)(?P<join> và | and |[,;]\s*)(bàn luận|thảo luận|discussion)'
                         r'[,;]\s*(?:kết luận|conclusions?)(?P<end>[,;]\s*'
                         r'(?:(?:sau đó kết thúc bằng|then finish with|followed by)\s+)?'
                         r'(?:(?:an?|the)\s+)?(?:lời cảm ơn|acknowledg[e]?ments?))?', raw)
    if not sequence:
        return []
    effects = (['results_discussion'] if sequence['join'].strip() in ('và', 'and')
               else ['results', 'discussion'])
    return ['introduction', 'methods', *effects, 'conclusion',
            *(['acknowledgments'] if sequence['end'] else [])]


def interpret(raw, model):
    """Validate the host's interpretation. Every explicit choice is traceable to the request."""
    if not raw.strip():
        raise ValueError('The original presentation request is empty.')
    sections = model.get('sections', [])
    constraints = model.get('constraints', [])
    outline = model.get('outline', [])
    if not all(isinstance(rows, list) for rows in (sections, constraints, outline)):
        raise ValueError('Use ordered arrays for sections, constraints and any physical slide outline.')
    ids = set()
    for section in sections:
        anchored(section, raw)
        if (not re.fullmatch(r'[a-z][a-z0-9_-]*', section.get('id', '')) or section['id'] in ids
                or section.get('role') not in SCIENTIFIC_ROLES or section.get('strength') not in STRENGTHS
                or any(not section.get(k, '').strip() for k in ('title', 'purpose'))):
            raise ValueError('Give each requested section a unique ID, scientific role, title and purpose.')
        ids.add(section['id'])
    required_roles = [s['role'] for s in sections if s['strength'] == 'required']
    literal_roles = grouping(raw)
    if literal_roles and ([role for role in required_roles if role in literal_roles] != literal_roles
                          or ('results_discussion' in literal_roles and
                              set(required_roles).intersection({'results','discussion'}))):
        raise ValueError('Recognized scientific grouping or ordering conflicts with the original request.')
    keys = set()
    for row in constraints:
        quote = anchored(row, raw)
        field, value = row['field'], row['value']
        if field not in FIELDS or row.get('strength') not in STRENGTHS:
            raise ValueError('Use a supported requirement and distinguish required, preferred and delegated.')
        if field in QUANTITIES:
            relation = row.get('relation')
            phrase = normalized(quote)
            if (relation not in ('exact', 'maximum', 'minimum') or type(value) is not int or value < 0
                    or not re.search(rf'\b({NUMBER})\b', phrase)
                    or not re.search(rf'\b{UNITS[field]}\b', phrase)):
                raise ValueError('A quantity needs a type, a literal number and an exact, maximum or minimum relation.')
        elif field == 'animation' and value not in ('none', 'allow', 'subtle', 'required', 'preserve'):
            raise ValueError('Choose a supported animation requirement.')
        elif field == 'duration_minutes':
            if type(value) not in (int, float) or not 0 < value <= 480:
                raise ValueError('Use a positive presentation duration in minutes.')
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(f'Provide a meaningful value for {field}.')
        key = field, normalized(quote)
        if key in keys:
            raise ValueError('Record each request clause once per requirement type.')
        keys.add(key)
    declared = {metric(r) for r in constraints if r['strength'] == 'required' and r['field'] in QUANTITIES}
    for field, bounds in explicit_bounds(raw).items():
        if any((field, relation, value) not in declared for relation, value in bounds):
            raise ValueError(f'Recognize the explicit {field} bound in the original instruction.')
    for number, row in enumerate(outline, 1):
        anchored(row, raw)
        if type(row.get('slide')) is not int or row['slide'] != number or not row.get('title', '').strip():
            raise ValueError('Record a complete, consecutive physical slide outline in the supplied order.')
    return {'sections': sections, 'constraints': constraints, 'outline': outline}


def capture(workspace, request_path, model):
    source = safe_file(workspace, request_path)
    intent = interpret(source.read_text(encoding='utf-8'), model)
    return {'path': request_path, 'sha256': sha(source), **intent}


def verify_source(workspace, record):
    source = safe_file(workspace, record['path'])
    if sha(source) != record['sha256']:
        raise ValueError('The original presentation request changed after the briefing.')
    raw = source.read_text(encoding='utf-8')
    interpret(raw, record)
    return raw


def required_value(intent, field):
    values = {r['value'] for r in intent['constraints']
              if r['field'] == field and r['strength'] == 'required'}
    if len(values) > 1:
        raise ValueError(f'Resolve conflicting explicit values for {field}.')
    return next(iter(values), None)


def counts(intent, **values):
    violations = []
    for row in intent['constraints']:
        field = row['field']
        if field not in values or row['strength'] != 'required':
            continue
        actual, expected = values[field], row['value']
        fits = {'exact': actual == expected, 'maximum': actual <= expected, 'minimum': actual >= expected}
        if not fits[row['relation']]:
            violations.append(f'{field}: observed {actual}; requested {row["relation"]} {expected}.')
    return violations


def ordered_sections(intent, slides):
    sections = {s['id']: s for s in intent['sections']}
    order = []
    for i, slide in enumerate(slides):
        section = slide.get('section_id')
        if section is None:
            opener = i == 0 and slide.get('purpose') in ('opening', 'title')
            if sections and not opener and slide.get('section', 'main') == 'main':
                raise ValueError(f'Assign {slide["id"]} to a requested section.')
            continue
        if section not in sections or slide.get('section', 'main') != 'main':
            raise ValueError(f'Unrecognized main section on {slide["id"]}.')
        order.append(section)
    grouped = [value for value, _ in groupby(order)]
    present = set(grouped)
    expected = [key for key, section in sections.items() if section['strength'] == 'required']
    if [key for key in grouped if key in expected] != expected:
        raise ValueError('Keep the requested section grouping and order in the main presentation.')
    return present


def plan_checks(intent, slides):
    present = ordered_sections(intent, slides)
    count = sum(s['id'] in present and s['role'] != 'acknowledgments' for s in intent['sections'])
    topics = {topic for slide in slides for topic in slide.get('topic_ids', [])}
    problems = counts(intent, physical_slides=len(slides), scientific_sections=count, topics=len(topics))
    outline = intent['outline']
    if outline and [normalized(s['title']) for s in slides] != [normalized(x['title']) for x in outline]:
        problems.append('The physical slides must follow the complete requested outline.')
    if problems:
        raise ValueError(' '.join(problems))


def deck_checks(intent, planned, actual, *, progressive=False):
    # Actual titles are extracted from editable PowerPoint objects.
    expected = [normalized(s['title']) for s in planned]
    observed = [normalized(s['title']) for s in actual]
    if progressive:
        observed = [value for value, _ in groupby(observed)]
    problems = [] if observed == expected else ['Delivered PowerPoint titles or order differ from the reviewed slide plan.']
    quantity = {'delivery_states': len(actual)} if progressive else {'physical_slides': len(actual)}
    problems.extend(counts(intent, **quantity))
    if intent['outline'] and observed != [normalized(s['title']) for s in intent['outline']]:
        problems.append('Delivered slides differ from the original slide-by-slide outline.')
    return problems


def independent_review(workspace, intent, deck_sha256, render_sha256, actual, review):
    raw = verify_source(workspace, intent)
    if review is None:
        return {'status': 'needs_independent_review', 'problems': ['Review the original request against this render.']}
    if (review.get('request_sha256'), review.get('deck_sha256'), review.get('render_sha256')) != (
            intent['sha256'], deck_sha256, render_sha256) or render_sha256 is None:
        raise ValueError('Bind the independent review to the original request, final deck and exact render.')
    observed = interpret(raw, review['interpretation'])
    spoken = required_value(observed,'spoken_language')
    script_ref = review.get('presenter')
    if spoken and not script_ref:
        raise ValueError('Attach the final Presenter Script manifest to verify the requested narration language.')
    if script_ref:
        from presenter import check_delivery, read_validated_manifest
        manifest=safe_file(workspace,script_ref['path'])
        if sha(manifest)!=script_ref['sha256'] or manifest.name!='presenter.json':
            raise ValueError('The independent review references a stale Presenter Script.')
        check_delivery(manifest.parent)
        script=read_validated_manifest(read_json(manifest))
        if script['final_deck_sha256']!=deck_sha256:
            raise ValueError('Review the Presenter Script for this exact PowerPoint.')
        if spoken and script['brief']['language'].casefold()!=spoken.casefold():
            raise ValueError('The actual Presenter Script uses a different narration language.')
    def required_sections(record):
        return [(s['role'], normalized(s['quote']) if s['role']=='topic' else '')
                for s in record['sections'] if s['strength']=='required']

    wanted, reread = map(required_sections, (intent, observed))
    def signature(record):
        return {(row['field'], row.get('relation'), normalized(row['quote']),
                 row['value'] if row['field'] in QUANTITIES | BRIEF_FIELDS | {'animation'} else None)
                for row in record['constraints'] if row['strength'] == 'required'}
    problems = []
    if (wanted != reread or signature(intent) != signature(observed)
            or [r['title'] for r in intent['outline']] != [r['title'] for r in observed['outline']]):
        problems.append('The independent reading differs from the Director specification. Reconcile the original request before delivery.')
    findings = review.get('findings', [])
    verdicts = {}
    for finding in findings:
        quote = anchored(finding, raw)
        slides = finding.get('slides', [])
        if (not finding.get('evidence', '').strip() or finding.get('status') not in ('pass', 'fail', 'unverified')
                or not isinstance(slides, list) or any(type(i) is not int or not 1 <= i <= len(actual) for i in slides)):
            raise ValueError('Record a verdict and evidence for each assessed request clause.')
        if quote in verdicts:
            raise ValueError('Record one compliance verdict per original request clause.')
        verdicts[quote] = finding['status']
        if finding['status'] != 'pass':
            problems.append(f'{finding["status"]}: {quote}')
    mandatory = {r['quote'] for key in ('sections', 'constraints', 'outline') for r in observed[key]
                 if r.get('strength', 'required') == 'required'}
    if not mandatory <= verdicts.keys():
        problems.append('The independent review lacks evidence for one or more required request clauses.')
    return {'status': 'requirements_failed' if problems else 'requirements_verified',
            'problems': problems, 'findings': findings, 'request_sha256': intent['sha256']}
