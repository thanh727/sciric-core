"""Validated feature specifications for editable overlays and click-advanced slides."""
from copy import deepcopy
import math

from director import KEY, required_text


def prepare_annotations(slide, positive_box, overlap, text_fits, profile):
    annotations = slide.get('annotations', [])
    if not isinstance(annotations, list):
        raise ValueError('Annotations must be an array.')
    names = set()
    base = slide['blocks']
    occupancy = [positive_box(b) for b in base]
    prepared = []
    for note in annotations:
        required_text(note, 'id', 'kind', 'asset', 'version', 'label')
        if not KEY.fullmatch(note['id']) or note['id'] in names:
            raise ValueError('Provide unique annotation IDs.')
        names.add(note['id'])
        targets = [b for b in base if b.get('type') == 'asset' and b['id'] == note['asset'] and b['version'] == note['version']]
        if len(targets) != 1:
            raise ValueError('An annotation must reference one verified asset ID and version on this slide.')
        target = targets[0]
        region = note.get('region', [])
        if (not isinstance(region, list) or len(region) != 4 or
                any(type(n) not in (int, float) or not math.isfinite(n) for n in region)):
            raise ValueError('Use normalized [x, y, width, height] annotation coordinates.')
        x, y, w, h = region
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > 1 or y + h > 1:
            raise ValueError('Annotation region must fit inside the referenced image.')
        anchor = dict(x=target['x'] + x * target['w'], y=target['y'] + y * target['h'],
                      w=w * target['w'], h=h * target['h'])
        kind = note['kind']
        if kind not in ('outline', 'ellipse', 'arrow', 'callout', 'inset'):
            raise ValueError('Use outline, ellipse, arrow, callout or inset.')
        item = {**note, 'anchor': anchor, 'path': target['path'], 'sha256': target['sha256'],
                'color': profile['secondary'].lstrip('#')}
        if 'semantic' in note:
            from figure import semantic_color
            if kind == 'inset':
                raise ValueError('Regenerate a scientific inset through its evidence workflow to change its colors.')
            item['color'] = semantic_color(profile,note['semantic']['palette'],note['semantic']['role']).lstrip('#')
        if kind in ('callout', 'inset'):
            box = note.get('box', {})
            position = positive_box(box)
            if any(overlap(position, other) for other in occupancy):
                raise ValueError('Place callouts and insets in free space so they cannot obscure slide content.')
            occupancy.append(position)
            if kind == 'callout':
                text_fits({**box, 'text': note['label'], 'role': 'caption'}, profile)
            elif (abs((box['w'] / box['h']) / (anchor['w'] / anchor['h']) - 1) > .02
                  or box['w'] <= anchor['w']):
                raise ValueError('Use a larger inset box with the same proportions as the selected region.')
        prepared.append(item)
    return prepared


def progressive_spec(spec):
    """Generate a separate click-advanced deck specification. The full static slide is last."""
    result = deepcopy(spec)
    result['slides'] = []
    had_stages = False
    for slide in spec['slides']:
        steps = slide.get('delivery_steps')
        if not steps:
            result['slides'].append(deepcopy(slide))
            continue
        had_stages = True
        title = next((i for i, b in enumerate(slide['blocks'], 1) if b.get('role') == 'title'), None)
        full = set(range(1, len(slide['blocks']) + 1))
        previous = set()
        previous_annotations = set()
        all_annotations = {a['id'] for a in slide.get('annotations', [])}
        if len(steps) < 2:
            raise ValueError('Use at least two progressive delivery states.')
        for number, step in enumerate(steps, 1):
            required_text(step, 'narration')
            raw = step['show']
            current = set(raw)
            note_ids = set(step.get('annotations', []))
            if (len(raw) != len(current) or any(type(n) is not int for n in raw) or title not in current
                    or not previous <= current <= full or not previous_annotations <= note_ids <= all_annotations
                    or (current == previous and note_ids == previous_annotations)):
                raise ValueError('Delivery states must progressively reveal valid blocks or annotations and retain the title.')
            previous, previous_annotations = current, note_ids
            page = deepcopy(slide)
            page.pop('delivery_steps', None)
            original_indices = sorted(current)
            page['blocks'] = [page['blocks'][n - 1] for n in original_indices]
            annotations = [a for a in page.get('annotations', []) if a['id'] in note_ids]
            if any(not any(b.get('id') == a['asset'] and b.get('version') == a['version'] for b in page['blocks'])
                   for a in annotations):
                raise ValueError('Reveal an annotation only when its referenced asset is visible.')
            page['annotations'] = annotations
            if 'reading_order' in slide:
                page['reading_order'] = [original_indices.index(n) + 1 for n in slide['reading_order'] if n in current]
            suffix = f'Delivery step {number}/{len(steps)} (advance on click)'
            page['notes'] = f'{suffix}\n\n{step["narration"]}\n\n{slide.get("notes", "")}'
            if number != len(steps):
                page.pop('review', None)
            result['slides'].append(page)
        if previous != full or previous_annotations != all_annotations:
            raise ValueError('The last delivery state must match the full static slide.')
    if not had_stages:
        raise ValueError('The slide specification has no progressive delivery steps.')
    result['delivery_mode'] = 'progressive_slides'
    return result
