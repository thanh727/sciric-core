"""Validate duration, scientific content decisions and result-driven discussion."""
import math

from academic_review import normalized
from director import index, read, read_json, reference_error, required_text, safe_file, sha


DURATION_KINDS = {'exact', 'maximum', 'preferred', 'flexible'}
SECTION_ROLES = {'message', 'result', 'methods', 'uncertainty', 'discussion', 'engagement'}
RELATIONSHIPS = {'same_dataset', 'consistent', 'different', 'method_context',
                 'biological_context', 'unresolved'}
CONCLUSIONS = {'supported_interpretation', 'hypothesis', 'unresolved'}


def timing(workspace, record, intent, observed_minutes):
    if not record:
        return {'kind': 'flexible', 'scope': 'talk', 'minutes': observed_minutes,
                'talk_minutes': observed_minutes, 'basis': 'briefing_estimate'}
    kind, scope, minutes = record.get('kind'), record.get('scope'), record.get('minutes')
    if (kind not in DURATION_KINDS or scope not in {'talk', 'session'}
            or type(minutes) not in (int, float) or not 0 < minutes <= 480):
        raise ValueError('Declare the duration type, minutes and whether it includes questions.')
    questions = record.get('questions_minutes', 0)
    if (type(questions) not in (int, float) or not 0 <= questions < minutes
            or (scope == 'talk' and questions)
            or (scope == 'session' and ('questions_minutes' not in record
                                       or not str(record.get('question_basis', '')).strip()))):
        raise ValueError('For a session budget record the Q&A allowance and its source or assumption.')
    tolerance = record.get('tolerance_seconds', 0)
    if type(tolerance) not in (int, float) or not 0 <= tolerance <= 300:
        raise ValueError('Use a valid agreed duration tolerance in seconds.')
    talk_minutes = minutes - questions
    if observed_minutes is not None and not any(
            math.isclose(observed_minutes, amount) for amount in (minutes, talk_minutes)):
        raise ValueError('Duration semantics conflict with the reported minutes in the briefing.')
    required_text(record, 'basis')
    if not record.get('path') and intent:
        raise ValueError('Anchor the duration to the original instruction or event guidance.')
    result = {'kind': kind, 'scope': scope, 'minutes': minutes, 'talk_minutes': talk_minutes,
              'questions_minutes': questions, 'tolerance_seconds': tolerance, 'basis': record['basis']}
    if scope == 'session':
        result['question_basis'] = record['question_basis']
    if record.get('path'):
        required_text(record, 'locator')
        source = safe_file(workspace, record['path'])
        if record['locator'] not in read(source):
            raise ValueError('The duration passage is missing from its declared source.')
        result['source'] = {'path': record['path'], 'sha256': sha(source), 'locator': record['locator']}
    return result


def confirm_timing(workspace, timing_record):
    source = timing_record.get('source')
    if source and sha(safe_file(workspace, source['path'])) != source['sha256']:
        raise ValueError('Duration guidance changed after briefing.')


def create(workspace, spec):
    """Freeze content choices before they are assigned to physical slides."""
    import briefing
    required_text(spec, 'briefing', 'rationale')
    source = safe_file(workspace, spec['briefing'])
    brief = briefing.verified(workspace, spec['briefing'])
    if brief['mode'] == 'decorate':
        raise ValueError('Scientific depth planning applies to scientific production.')
    contents = index(spec.get('sections', []), 'scientific section')
    questions = index(spec.get('literature_questions', []), 'literature question')
    if not contents:
        raise ValueError('Record at least one scientific section before planning slides.')
    active_claims = set()
    all_claims = set()
    for item in contents.values():
        required_text(item, 'role', 'purpose', 'decision', 'reason')
        if item['role'] not in SECTION_ROLES or item['decision'] not in {'main', 'reserve', 'omit'}:
            raise ValueError('Give each section its scientific role and planned placement.')
        claims = item.get('claims', [])
        if (not isinstance(claims, list) or any(not isinstance(cid, str) or not cid for cid in claims)
                or len(set(claims)) != len(claims) or set(claims) & all_claims):
            raise ValueError('Assign each claim to one scientific section.')
        all_claims.update(claims)
        if item['decision'] == 'main':
            active_claims.update(claims)
    if not active_claims:
        raise ValueError('Identify at least one main claim supported by the evidence.')
    for item in questions.values():
        required_text(item, 'question', 'result_id', 'status', 'reason')
        if item['result_id'] not in all_claims or item['status'] not in {'supported', 'unresolved', 'deferred'}:
            raise ValueError('Tie each bounded literature question to a result and record its outcome.')
    if questions:
        required_text(spec, 'search_scope', 'stop_reason')
    old_deck = spec.get('source_deck')
    if old_deck:
        required_text(spec, 'revision_rationale')
        source_deck = safe_file(workspace, old_deck)
    else:
        source_deck = None
    return {
        'version': 1, 'briefing': {'path': spec['briefing'], 'sha256': sha(source)},
        'duration': brief.get('timing') or timing(workspace, None, None, brief['values']['duration_minutes']),
        'rationale': spec['rationale'],
        'sections': list(contents.values()), 'literature_questions': list(questions.values()),
        'search_scope': spec.get('search_scope'), 'stop_reason': spec.get('stop_reason'),
        'discussion_limit': spec.get('discussion_limit'),
        **({'source_deck': {'path': old_deck, 'sha256': sha(source_deck)},
            'revision_rationale': spec['revision_rationale']} if source_deck else {}),
    }


def verify_record(workspace, path, brief_path):
    record = read_json(safe_file(workspace, path))
    bound = record.get('briefing', {})
    if (record.get('version') != 1 or bound.get('path') != brief_path
            or sha(safe_file(workspace, brief_path)) != bound.get('sha256')):
        raise ValueError('Use the Scientific Depth Plan prepared for this exact briefing.')
    old_deck = record.get('source_deck')
    if old_deck and sha(safe_file(workspace, old_deck['path'])) != old_deck['sha256']:
        raise ValueError('The shorter source deck changed after planning the duration revision.')
    return record


def check_allocation(record, claims, slides):
    sections = {row['id']: row for row in record['sections']}
    all_planned = {cid for row in sections.values() for cid in row.get('claims', [])}
    placed = {cid for slide in slides.values() if slide.get('section', 'main') == 'main'
              for cid in slide.get('claims', [])}
    expected = {cid for row in sections.values() if row['decision'] == 'main' for cid in row.get('claims', [])}
    omitted = {cid for row in sections.values() if row['decision'] == 'omit' for cid in row.get('claims', [])}
    all_placed = {cid for slide in slides.values() for cid in slide.get('claims', [])}
    if not placed <= all_planned or not expected <= placed or omitted & all_placed:
        raise ValueError('Slide allocation does not match the Scientific Depth Plan.')
    if any(cid not in claims for cid in all_placed | expected):
        raise ValueError('Give each planned and used claim a Director evidence record.')


def discussion(claim, references, supported_results, questions, slides):
    """Connect the exact claim and a local result to critically appraised literature."""
    required_text(claim, 'interpretation', 'comparability', 'relationship', 'conclusion')
    if claim['conclusion'] not in CONCLUSIONS or claim['relationship'] not in RELATIONSHIPS:
        raise ValueError('State whether this is interpretation, hypothesis or unresolved and classify the comparison.')
    result_ids = claim.get('results', [])
    if (not isinstance(result_ids, list) or not result_ids or len(set(result_ids)) != len(result_ids)
            or not set(result_ids) <= supported_results.keys()):
        raise ValueError('Tie discussion to at least one verified current result.')
    publications = []
    records = claim.get('literature', [])
    if not isinstance(records, list):
        raise ValueError('List the appraisals of the publications used in this comparison.')
    if claim['conclusion'] == 'supported_interpretation' and not records:
        raise ValueError('A literature-grounded interpretation needs assessed publications.')
    if not records and claim['relationship'] != 'unresolved':
        raise ValueError('Keep an unsupported literature relationship unresolved.')
    for record in records:
        required_text(record, 'reference', 'access', 'objective', 'population', 'methods',
                      'finding', 'statistical_evidence', 'limitations')
        ref = references.get(record['reference'])
        error = reference_error(ref) if ref else 'Find a verified publication for the appraisal.'
        if (error or record['access'] not in {'full_text', 'abstract_only'}
                or record['finding'] != ref['supports']):
            raise ValueError(error or 'Use accessible evidence and match the specific supporting finding.')
        if record['access'] == 'abstract_only' and not record.get('abstract_scope'):
            raise ValueError('Record what the available abstract can and cannot support.')
        publications.append({'publication': ref, 'appraisal': record})
    if claim.get('question'):
        question = questions.get(claim['question'])
        if (question is None or question['result_id'] not in result_ids
                or (claim['conclusion'] == 'supported_interpretation' and question['status'] != 'supported')):
            raise ValueError('Connect the discussion to the assessed result-driven question.')
    elif claim['conclusion'] == 'supported_interpretation':
        raise ValueError('A literature-grounded discussion needs a question in the Scientific Depth Plan.')
    targets = claim.get('targets')
    if not isinstance(targets, list) or not targets:
        raise ValueError('Declare the planned slide and spoken segment for each discussion claim.')
    seen = set()
    for target in targets:
        slide_id, segment = target.get('slide'), target.get('segment')
        slide = slides.get(slide_id)
        if (not slide or claim['id'] not in slide.get('claims', []) or type(segment) is not int
                or segment < 1 or (slide_id, segment) in seen):
            raise ValueError('Discussion target does not match a planned slide and spoken segment.')
        seen.add((slide_id, segment))
    if {slide_id for slide_id, _ in seen} != {
            slide_id for slide_id, slide in slides.items() if claim['id'] in slide.get('claims', [])}:
        raise ValueError('Declare a spoken target for each slide using the discussion claim.')
    return {'sources': [supported_results[cid] for cid in result_ids],
            'publications': publications, 'comparability': claim['comparability'],
            'interpretation': claim['interpretation'], 'relationship': claim['relationship'],
            'conclusion': claim['conclusion'], 'question': claim.get('question'), 'targets': targets}


def check_script(plan, segments_by_slide):
    for entry in plan['evidence_ledger']:
        discussion = entry.get('discussion')
        if not discussion:
            continue
        for target in discussion['targets']:
            segments = segments_by_slide[target['slide']]
            if target['segment'] > len(segments):
                raise ValueError(f'Missing spoken segment for discussion claim {entry["id"]}.')
            segment = segments[target['segment'] - 1]
            if entry['id'] not in segment.get('discussion_claims', []):
                raise ValueError(f'Bind the exact spoken segment to discussion claim {entry["id"]}.')
            locator = normalized(segment.get('source_locator') or '')
            if any(normalized(record['publication']['locator']) not in locator
                   for record in discussion['publications']):
                raise ValueError('Record every assessed source locator in the script and speaker notes.')


def measured(timing_record, actual_seconds):
    if type(actual_seconds) not in (int, float) or not math.isfinite(actual_seconds) or actual_seconds <= 0:
        raise ValueError('Provide a positive measured main-talk duration.')
    nominal = timing_record['talk_minutes'] * 60
    tolerance = timing_record.get('tolerance_seconds', 0)
    delta = round(actual_seconds - nominal, 3)
    kind = timing_record['kind']
    if kind in {'maximum', 'exact'} and delta > (tolerance if kind == 'exact' else 0):
        decision = 'reduce_content'
    elif kind in {'exact', 'preferred'} and delta < -tolerance:
        decision = 'assess_meaningful_additions'
    elif kind == 'preferred' and delta > tolerance:
        decision = 'review_target'
    else:
        decision = 'within_allowance'
    return {'kind': kind, 'nominal_seconds': nominal, 'measured_seconds': actual_seconds,
            'difference_seconds': delta, 'decision': decision}
