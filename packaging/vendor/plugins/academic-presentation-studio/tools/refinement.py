"""Apply explicit, narrow edits to a copy of an existing PowerPoint package."""
from copy import copy
from pathlib import Path
import re
import tempfile
from zipfile import ZipFile

from pptx import Presentation

from decoration import nodes, parse, q, signature, xml_bytes
from director import sha
from presenter import existing_script, notes_body

MAIN = 'ppt/presentation.xml'


def paragraph_at(body, number):
    paragraphs = body.findall(q('a:p'))
    if type(number) is not int or not 1 <= number <= len(paragraphs):
        raise ValueError(f'Invalid paragraph index: {number}')
    return paragraphs[number - 1]


def shape_matches(root, shape_id):
    if type(shape_id) is not int:
        raise ValueError('Use the numeric shape ID returned by APS inspect.')
    return nodes(root, f'./p:cSld/p:spTree/p:sp[p:nvSpPr/p:cNvPr[@id="{shape_id}"]]')


def patch_paragraph(paragraph, before, after):
    if not isinstance(before, str) or not before.strip() or not isinstance(after, str) or before == after:
        raise ValueError('Provide distinct before and after text for each replacement.')
    if any(re.search(r'[\r\n\t\x00-\x1f]', value) for value in (before, after)):
        raise ValueError('A text replacement must stay within one native paragraph.')
    runs = nodes(paragraph, './a:r[a:t]')
    full = ''.join(paragraph.itertext())
    matches = [run for run in runs if before in run.findtext(q('a:t'), '')]
    if len(matches) != 1 or len(list(re.finditer(f'(?={re.escape(before)})', full))) != 1:
        raise ValueError('Expected one exact text match inside a single native text run.')
    run = matches[0]
    if nodes(run, './a:rPr/a:hlinkClick | ./a:rPr/a:hlinkMouseOver'):
        raise ValueError('Text in a hyperlinked run requires native PowerPoint editing.')
    text = run.find(q('a:t'))
    old = text.text
    text.text = old.replace(before, after, 1)
    return text, old


def reorder(root, order):
    slide_list = root.find(q('p:sldIdLst'))
    original = {int(entry.get('id')): entry for entry in slide_list}
    if not isinstance(order, list) or any(type(value) is not int for value in order) or (
            len(order) != len(original) or set(order) != set(original)):
        raise ValueError('Slide order must be a full permutation of existing slide IDs.')
    if order == list(original):
        return
    # A PowerPoint section stores its own ordered slide ID list. Keep section
    # membership and section order while maintaining its list of stable IDs.
    sections = root.findall('.//{http://schemas.microsoft.com/office/powerpoint/2010/main}section')
    original_sections, proposed_sections = [], []
    for section in sections:
        members = section.find('{*}sldIdLst')
        if members is None:
            raise ValueError('Unsupported section structure in PowerPoint.')
        lookup = {int(entry.get('id')): entry for entry in members}
        selected = [slide_id for slide_id in order if slide_id in lookup]
        original_sections.extend(lookup)
        proposed_sections.extend(selected)
        members[:] = [lookup[slide_id] for slide_id in selected]
    if sections and (original_sections != list(original) or proposed_sections != order):
        raise ValueError('Reordering slides across PowerPoint sections requires native editing.')
    slide_list[:] = [original[slide_id] for slide_id in order]


def refine(deck, spec, out):
    deck, out = Path(deck), Path(out)
    if deck.suffix.lower() != '.pptx' or out.suffix.lower() != '.pptx' or out.exists():
        raise ValueError('Supply an existing PPTX and a new PPTX output path.')
    before_hash = sha(deck)
    if spec.get('deck_sha256') != before_hash:
        raise ValueError('The refinement plan was prepared for a different PPTX.')
    edits = spec.get('edits', [])
    if not isinstance(edits, list) or not edits and 'order' not in spec:
        raise ValueError('Specify text edits, slide order, or both.')
    source = Presentation(deck)
    slides = {slide.slide_id: slide for slide in source.slides}
    if not slides:
        raise ValueError('The source deck has no slides.')
    with ZipFile(deck) as original:
        names = original.namelist()
        if len(set(names)) != len(names) or any(
                name.lower().startswith('_xmlsignatures/') or name.lower().endswith('vbaproject.bin')
                for name in names):
            raise ValueError('Signed, macro-enabled, or duplicate-entry packages require native editing.')
        roots, text_changes, changes, targets = {}, {}, [], set()
        if 'order' in spec:
            presentation = roots[MAIN] = parse(original.read(MAIN))
            reorder(presentation, spec['order'])
        for edit in edits:
            if not isinstance(edit, dict):
                raise ValueError('Every refinement edit must be an object.')
            slide_id = edit.get('slide_id')
            if type(slide_id) is not int or slide_id not in slides:
                raise ValueError(f'Unknown stable slide ID: {slide_id}')
            slide = slides[slide_id]
            kind = edit.get('target')
            shape_id = edit.get('shape_id')
            if kind == 'text':
                part = slide.part
            elif kind == 'notes' and shape_id is None and slide.has_notes_slide:
                part = slide.notes_slide.part
            else:
                raise ValueError('Select native slide text or an existing notes body.')
            name = str(part.partname).lstrip('/')
            if name not in roots:
                roots[name] = parse(original.read(name))
            root = roots[name]
            if kind == 'text':
                shapes = shape_matches(root, shape_id)
                if len(shapes) != 1:
                    raise ValueError(f'Shape {shape_id} is not an editable top-level text box.')
                body = shapes[0].find(q('p:txBody'))
            else:
                body = notes_body(root)
            number = edit.get('paragraph', 1)
            key = (name, shape_id, number)
            if body is None or key in targets:
                raise ValueError('Edit each existing native text paragraph at most once.')
            targets.add(key)
            paragraph = paragraph_at(body, number)
            if kind == 'notes' and paragraph in existing_script(body):
                raise ValueError('Regenerate the existing APS Presenter Script through the presenter command.')
            try:
                node, old = patch_paragraph(paragraph, edit.get('before'), edit.get('after'))
            except ValueError as error:
                raise ValueError(f'Slide {slide_id}, {kind}, paragraph {number}: {error}') from error
            locator = root.getroottree().getelementpath(node)
            text_changes.setdefault(name, []).append((locator, old, node.text))
            changes.append(dict(edit, paragraph=number))
        updates = {name: xml_bytes(root) for name, root in roots.items()
                   if signature(root) != signature(parse(original.read(name)))}
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out.parent) as temp:
            candidate = Path(temp) / out.name
            with ZipFile(candidate, 'w') as archive:
                for info in original.infolist():
                    name = info.filename
                    archive.writestr(copy(info), updates[name] if name in updates else original.read(info))
            with ZipFile(candidate) as revised:
                if revised.namelist() != names or any(
                        revised.read(name) != (updates[name] if name in updates else original.read(name))
                        for name in names):
                    raise ValueError('Unexpected package difference in the revised deck.')
                for name in updates:
                    reverted = parse(revised.read(name))
                    if name == MAIN:
                        reorder(reverted, list(slides))
                    for locator, old, new in text_changes.get(name, []):
                        node = reverted.find(locator)
                        if node is None or (node.text or '') != new:
                            raise ValueError(f'Cannot verify the declared text replacement in {name}.')
                        node.text = old
                    if signature(reverted) != signature(parse(original.read(name))):
                        raise ValueError(f'Unexpected changes beyond the declared edits in {name}.')
            checked = Presentation(candidate)
            order = [slide.slide_id for slide in checked.slides]
            if order != spec.get('order', list(slides)) or sha(deck) != before_hash:
                raise ValueError('Slide order differs from the plan or the input PPTX changed.')
            out.hardlink_to(candidate)
    return {'status': 'refined' if updates else 'no_changes', 'original_sha256': before_hash,
            'revised_sha256': sha(out), 'original_order': list(slides), 'revised_order': order,
            'edits': changes, 'changed_parts': sorted(updates), 'unchanged_parts': len(names) - len(updates),
            'visual_review_required': True}
