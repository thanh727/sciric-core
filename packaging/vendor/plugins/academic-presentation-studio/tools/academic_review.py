"""Preflight an academic slide deck against its declared claims and rendered output."""
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re
import unicodedata

from lxml import etree


TITLE_MIN = 24
BODY_MIN = 18
REFERENCE_ROLES = {'reference', 'caption'}


def normalized(text):
    return ' '.join(unicodedata.normalize('NFKC', text).casefold().split())


def compact(text):
    # PDF text can break ligatures, words or spacing across visual lines.
    return ''.join(c for c in normalized(text) if not c.isspace() and c != '\u00ad')


def contrast(fg, bg):
    def luminance(hex_color):
        values = [int(hex_color[i:i+2], 16) / 255 for i in (1, 3, 5)]
        linear = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in values]
        return sum(v * w for v, w in zip(linear, (.2126, .7152, .0722)))
    light, dark = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (light + .05) / (dark + .05)


def ordered_blocks(slide):
    """Use the title first and preserve author order unless explicitly supplied."""
    blocks = slide['blocks']
    title = next((i for i, block in enumerate(blocks)
                  if block.get('type') == 'text' and block.get('role') == 'title'), None)
    order = slide.get('reading_order')
    if order is None:
        if title is None:
            return blocks
        return [blocks[title], *blocks[:title], *blocks[title + 1:]]
    if (not isinstance(order, list) or len(order) != len(blocks)
            or any(type(index) is not int for index in order)
            or sorted(order) != list(range(1, len(blocks) + 1))):
        raise ValueError('reading_order must list each one-based block number exactly once')
    if title is not None and order[0] != title + 1:
        raise ValueError('reading_order must start with the slide title block')
    return [blocks[index - 1] for index in order]


def render_pages(directory, deck_sha, count, read_json, sha):
    directory = Path(directory).resolve()
    info = read_json(directory / 'render-manifest.json')
    if info['deck_sha256'] != deck_sha:
        raise ValueError('Render was made from a different deck')
    records = info['slides']
    if len(records) != count:
        raise ValueError('Rendered slide count differs from deck')
    for index, record in enumerate(records, 1):
        name = record['path']
        if not re.fullmatch(r'slide-\d+\.png', name) or int(name[6:-4]) != index:
            raise ValueError('Unexpected render image name or order')
        if sha(directory / name) != record['sha256']:
            raise ValueError(f'Rendered slide {index} fingerprint mismatch')
    if sha(directory / 'preview.pdf') != info['pdf_sha256']:
        raise ValueError('Preview PDF fingerprint mismatch')
    bbox = directory / 'text-bounds.xhtml'
    if sha(bbox) != info['text_bounds_sha256']:
        raise ValueError('Rendered text evidence fingerprint mismatch')
    root = etree.parse(str(bbox), etree.XMLParser(resolve_entities=False, no_network=True))
    pages = root.findall('.//{*}page')
    if len(pages) != count:
        raise ValueError('Rendered text page count differs from deck')
    return pages


def check_evidence(item, visible, issue):
    if not isinstance(item, dict) or not isinstance(item.get('label'), str) or not item['label'].strip():
        issue('error', 'invalid_evidence', 'Give the key result a plain-language label.')
        return
    display = item.get('display')
    if not isinstance(display, str) or not display.strip() or compact(display) not in visible:
        issue('error', 'evidence_not_visible', item['label'])
        return
    ratio_keys = {'numerator', 'denominator', 'percent'}
    if not (ratio_keys & item.keys()):
        return
    numerator = item.get('numerator')
    denominator = item.get('denominator')
    percent = item.get('percent')
    if (type(numerator) is not int or type(denominator) is not int or
            not 0 <= numerator <= denominator or denominator == 0 or
            not isinstance(percent, str) or not re.fullmatch(r'\d{1,3}(?:[.,]\d{1,3})?', percent)):
        issue('error', 'invalid_ratio', item['label'])
        return
    displayed_percent = Decimal(percent.replace(',', '.'))
    expected = (Decimal(numerator) * 100 / denominator).quantize(displayed_percent, rounding=ROUND_HALF_UP)
    if expected != displayed_percent:
        issue('error', 'ratio_mismatch', f'{item["label"]}: {numerator}/{denominator} rounds to {expected}%.')
    fraction = re.escape(f'{numerator}/{denominator}')
    percentage = re.escape(percent) + '%'
    if (not re.search(r'(?<![\d/])' + fraction + r'(?![\d/])', visible)
            or not re.search(r'(?<![\d.,])' + percentage, visible)):
        issue('error', 'ratio_components_not_visible', item['label'])


def review_deck(info, spec, profile, pages):
    findings = []
    titles = set()
    sections = Counter()
    previous_section = None
    expected_slides = spec.get('slides', [])
    if not isinstance(expected_slides, list) or len(expected_slides) != len(info['slides']):
        findings.append({'severity': 'error', 'code': 'slide_count', 'detail': 'Deck and slide specification differ.'})
        return findings, {}
    language = spec.get('language')
    if not language:
        findings.append({'severity': 'error', 'code': 'missing_language', 'detail': 'Declare the presentation language.'})
    background = profile['background']

    for slide, expected in zip(info['slides'], expected_slides):
        number = slide['number']

        def issue(severity, code, detail):
            findings.append({'slide': number, 'severity': severity, 'code': code, 'detail': detail})

        try:
            blocks = ordered_blocks(expected)
        except (ValueError, KeyError) as error:
            issue('error', 'invalid_reading_order', str(error))
            continue
        annotations = [s for s in slide['shapes'] if s['name'].startswith('APS:annotation:')]
        expected_notes = expected.get('annotations', [])
        expected_names = [
            f'APS:annotation:{a["asset"]}:{a["version"]}:{a["id"]}:{a["kind"]}' for a in expected_notes
        ]
        if expected_names != [a['name'] for a in annotations]:
            issue('error', 'annotation_mismatch', 'Native annotations differ from the approved annotation specification.')
        for source, shape in zip(expected_notes, annotations):
            if source['kind'] == 'callout' and normalized(source['label']) != normalized(shape.get('text', '')):
                issue('error', 'annotation_text_mismatch', source['id'])
            if source['kind'] == 'inset' and shape.get('alt') != source['label']:
                issue('error', 'annotation_alt_mismatch', source['id'])
        shapes = [s for s in slide['shapes'] if not s['name'].startswith('APS:annotation:')]
        native = [s for s in shapes if s.get('text', '').strip()]
        headings = [s for s in native if s.get('role') == 'title']
        images = [s for s in shapes if 'image' in s]
        block_texts = [normalized(b['text']) for b in blocks if b.get('type') == 'text']
        if block_texts != [normalized(s['text']) for s in native]:
            issue('error', 'text_spec_mismatch', 'Native slide text differs from the reviewed specification.')
        from figure import semantic_color
        for block, shape in zip((b for b in blocks if b['type']=='text'),native):
            choice=block.get('semantic')
            if choice:
                color=semantic_color(profile,choice['palette'],choice['role'])
                if not shape.get('runs') or any((run.get('color') or '').upper()!=color for run in shape['runs']):
                    issue('error','semantic_native_color','The rendered semantic label differs from the approved scientific role.')
        for source,shape in zip(expected_notes,annotations):
            choice=source.get('semantic')
            if choice and source['kind']=='callout':
                color=semantic_color(profile,choice['palette'],choice['role'])
                if not shape.get('runs') or any((run.get('color') or '').upper()!=color for run in shape['runs']):
                    issue('error','semantic_callout_color',source['id'])
        expected_assets = [b for b in blocks if b.get('type') == 'asset']
        asset_names = [f"APS:asset:{b['id']}:{b['version']}" for b in expected_assets]
        if asset_names != [s['name'] for s in images]:
            issue('error', 'asset_spec_mismatch', 'Embedded image names differ from the reviewed specification.')
        for image, block in zip(images, expected_assets):
            if not block.get('alt', '').strip() or image.get('alt') != block.get('alt'):
                issue('error', 'missing_or_changed_alt', f'{image["name"]} needs descriptive alt text from the specification.')
        if len(headings) != 1:
            issue('error', 'title_count', 'Use a single title and style other emphasis as body text.')
        expected_order = [
            ('text', normalized(b['text'])) if b['type'] == 'text'
            else ('asset', f"APS:asset:{b['id']}:{b['version']}")
            for b in blocks
        ]
        actual_order = [
            ('text', normalized(s['text'])) if s.get('text', '').strip()
            else ('asset', s['name']) for s in shapes if s.get('text', '').strip() or 'image' in s
        ]
        if expected_order != actual_order:
            issue('error', 'reading_order_mismatch', 'Native shape order differs from the specified reading order.')
        if len(headings) == 1 and not headings[0].get('native_title'):
            issue('error', 'native_title_missing', 'Use a genuine PowerPoint title placeholder.')
        for heading in headings:
            title = normalized(heading['text'])
            if title in titles:
                issue('error', 'duplicate_title', heading['text'])
            titles.add(title)

        review = expected.get('review', {})
        if not isinstance(review, dict):
            issue('error', 'invalid_review', 'Slide review metadata must be an object.')
            continue
        section = review.get('section')
        if section not in ('main', 'appendix'):
            issue('error', 'missing_section', 'Declare main or appendix.')
        else:
            sections[section] += 1
            if section == 'main' and previous_section == 'appendix':
                issue('error', 'section_order', 'Main slides must precede the appendix.')
            previous_section = section
        kind = review.get('kind')
        if kind not in ('opening', 'objectives', 'methods', 'result', 'context', 'conclusion'):
            issue('error', 'missing_purpose', 'Declare the purpose of the slide.')
        if kind == 'result' and (not headings or len(normalized(headings[0]['text']).split()) < 4):
            issue('review', 'claim_title', 'Check whether the title communicates what the evidence shows.')
        citations = review.get('sources', [])
        valid_citations = isinstance(citations, list) and citations and all(
            isinstance(c, dict) and all(isinstance(c.get(k), str) and c[k].strip() for k in ('source', 'locator'))
            for c in citations)
        if not valid_citations:
            issue('error', 'missing_source', 'Supply a source and a specific locator.')
        elif not slide.get('has_notes'):
            issue('error', 'notes_missing', 'Include the detailed source in the PowerPoint notes.')
        else:
            for citation in citations:
                if any(compact(citation[k]) not in compact(slide['notes_text']) for k in ('source', 'locator')):
                    issue('error', 'source_missing_from_notes', f'{citation["source"]} · {citation["locator"]}')
        visible = ' '.join(compact(s['text']) for s in native)
        evidence = review.get('evidence', [])
        if not isinstance(evidence, list) or (kind == 'result' and not evidence):
            issue('error', 'missing_evidence', 'Declare the principal result and the native text that presents it.')
        else:
            for item in evidence:
                check_evidence(item, visible, issue)
        limits = review.get('limits', [])
        if not isinstance(limits, list):
            issue('error', 'invalid_limit', 'Limitations must be a list of visible phrases.')
        else:
            for limit in limits:
                if not isinstance(limit, str) or not limit.strip() or compact(limit) not in visible:
                    issue('error', 'limit_not_visible', str(limit))

        content_words = sum(len(s['text'].split()) for s in native if s.get('role') not in REFERENCE_ROLES)
        if section == 'main' and content_words > 65:
            issue('review', 'native_text_density', f'{content_words} words in native headline and body text.')
        for shape in native:
            role = shape.get('role')
            for run in shape.get('runs', []):
                size = run.get('size_pt') or 0
                if language and run.get('language') != language:
                    issue('error', 'proofing_language', f'{shape["name"]} has proofing language {run.get("language")!r}.')
                color = run.get('color')
                if color and contrast(color, background) < (3 if size >= 18 or (size >= 14 and run.get('bold')) else 4.5):
                    issue('error', 'native_text_contrast', f'{shape["name"]} has insufficient contrast against the profile background.')
                if section == 'main' and ((role == 'title' and size < TITLE_MIN) or (role == 'body' and size < BODY_MIN)):
                    issue('review', 'small_native_text', f'{shape["name"]}: {size:g} pt.')
        if pages is not None:
            page = pages[number - 1]
            words = page.findall('.//{*}word')
            bounds = tuple(float(page.get(k)) for k in ('width', 'height'))
            page_lines = [line.findall('.//{*}word') for line in page.findall('.//{*}line')]
            bounding_order = sorted(words, key=lambda word: (round(float(word.get('yMin')), 1), float(word.get('xMin'))))
            # The PDF extraction may order columns or visual lines differently from XML.
            # Match a complete text box locally in its own bounds and also allow a page-wide match.
            all_rendered = compact(' '.join(''.join(word.itertext()) for word in bounding_order))
            for shape in [*native, *(a for a in annotations if a.get('text', '').strip())]:
                x, y, width, height = [v * 72 for v in shape['box_inches']]
                def inside(word):
                    wx = (float(word.get('xMin')) + float(word.get('xMax'))) / 2
                    wy = (float(word.get('yMin')) + float(word.get('yMax'))) / 2
                    return x - 2 <= wx <= x + width + 2 and y - 2 <= wy <= y + height + 2
                local = compact(' '.join(''.join(word.itertext()) for line in page_lines for word in line if inside(word)))
                if compact(shape['text']) not in local and compact(shape['text']) not in all_rendered:
                    issue('error', 'rendered_text_missing', f'{shape["name"]}: {shape["text"][:100]}')
            if any(float(w.get('xMin')) < -1 or float(w.get('yMin')) < -1 or
                   float(w.get('xMax')) > bounds[0] + 1 or float(w.get('yMax')) > bounds[1] + 1 for w in words):
                issue('error', 'offpage_rendered_text', 'At least one PDF word extends beyond the slide edge.')

    return findings, dict(sections)
