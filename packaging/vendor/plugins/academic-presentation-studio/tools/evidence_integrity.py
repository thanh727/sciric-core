"""Bind scientific assets and numerical text to the actual delivery package."""
import hashlib
import json
from pathlib import Path
import re
from string import Formatter
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from director import required_text, safe_file, sha
from result_evidence import check as check_results, csv_cells, normalized


ASSET_KINDS = {'scientific_data', 'original_evidence', 'scientific_illustration', 'presentation_design'}
RENDER_ENGINES = {'python', 'r', 'external-python', 'external-r'}
METADATA = {'citation', 'assay_name', 'administrative', 'slide_number'}
DIGIT = re.compile(r'\d')
PAGE = re.compile(r'slide-(\d+)\.png')
ASSET_NAME = re.compile(r'^APS:(?:asset|annotation):([^:]+):([^:]+)(?:$|:)')
ILLUSTRATION_ORIGINS = {'authored_diagram','generated_illustration','adapted_diagram'}


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def execution_spec(raw, source_hashes):
    """Validate the human-verified locator and mapping before running a renderer."""
    required_text(raw, 'visual_mapping')
    entries = raw.get('sources')
    if not isinstance(entries, dict) or set(entries) != set(source_hashes):
        raise ValueError('Record a verified source locator for each renderer input.')
    for name, item in entries.items():
        required_text(item, 'locator', 'verification')
        if item.get('sha256') != source_hashes[name]:
            raise ValueError(f'Structured input {name} differs from the reviewed source snapshot.')
    return raw


def execution_record(engine, files, spec):
    return {'status': 'executed_successfully', 'engine': engine, 'evidence': spec,
            'file_hashes': {key: rec['sha256'] for key, rec in files.items()}}


def rendered_asset(manifest, directory):
    if manifest['engine'] not in RENDER_ENGINES or 'execution' not in manifest['files']:
        raise ValueError('Scientific data require a recorded successful R/Python generation.')
    receipt = read_json(directory / manifest['files']['execution']['path'])
    sources = manifest.get('sources') or [dict(manifest['source'], name='data')]
    prepared = {row['name']: row['sha256'] for row in sources}
    if receipt != execution_record(manifest['engine'],
                                   {k: v for k, v in manifest['files'].items() if k != 'execution'},
                                   execution_spec(receipt.get('evidence', {}), prepared)):
        raise ValueError('Scientific render receipt does not identify the executed input and output files.')
    return receipt


def checked_source(root, item, cache):
    required_text(item, 'path', 'sha256', 'locator')
    path = safe_file(root, item['path'])
    data, digest = cache.setdefault(path, (None, None))
    if data is None:
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        cache[path] = data, digest
    if item['sha256'] != digest:
        raise ValueError(f'Source fingerprint changed: {item["path"]}')
    return path, data


def render_bound_text(root, binding, cache=None):
    """Populate an editable label from one approved structured source row."""
    cache = {} if cache is None else cache
    source = binding['source']
    path, data = checked_source(root, source, cache)
    if path.suffix.lower() != '.csv':
        raise ValueError('Use an approved UTF-8 CSV for native data-bound text.')
    row = csv_cells(data, source)
    required_text(binding, 'template')
    fields = set()
    for literal, field, fmt, conversion in Formatter().parse(binding['template']):
        if DIGIT.search(literal):
            raise ValueError('Numerical labels must come from structured fields.')
        if field is not None:
            if field not in row or fmt or conversion or not row[field].strip():
                raise ValueError(f'Invalid source field {field!r} in numerical annotation.')
            fields.add(field)
    if not fields or not any(DIGIT.search(row[name]) for name in fields):
        raise ValueError('A numerical annotation needs at least one numerical source field.')
    return binding['template'].format_map(row)


def slide_shapes(slide):
    def walk(shapes):
        for shape in shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from walk(shape.shapes)
            else:
                yield shape
    return {shape.shape_id: shape for shape in walk(slide.shapes)}


def targeted(entries, slides):
    selected = {}
    for row in entries:
        key = row['slide_id'], row['shape_id']
        if key in selected or key[0] not in slides or key[1] not in slides[key[0]]:
            raise ValueError(f'Duplicate or missing slide object: {key}')
        selected[key] = row
    return selected


def illustration_check(root, entry, slide, cache):
    """Bind a conceptual image to visible disclosure and checked scientific relationships."""
    if entry.get('origin') not in ILLUSTRATION_ORIGINS:
        raise ValueError('Declare whether the schematic is authored, generated or adapted.')
    required_text(entry,'visible_label','producer','boundary','review_observation')
    visible=' '.join(shape.text for shape in slide.shapes if shape.has_text_frame)
    if normalized(entry['visible_label']) not in normalized(visible):
        raise ValueError('A conceptual or hypothetical illustration needs visible disclosure on the slide.')
    if not isinstance(entry.get('relationships'),list) or not entry['relationships']:
        raise ValueError('Identify each material scientific relationship and its evidence.')
    for relation in entry['relationships']:
        required_text(relation,'depiction')
        if relation.get('status') not in ('established','hypothetical'):
            raise ValueError('Distinguish established relationships from explicitly hypothetical relationships.')
        if relation['status']=='hypothetical':
            required_text(relation,'visible_qualifier')
            if normalized(relation['visible_qualifier']) not in normalized(visible):
                raise ValueError('Label the hypothetical relationship on the slide.')
        checked_source(root,relation['source'],cache)


def content_checks(root, contract, slides, script, cache):
    protected = contract.get('protected_content')
    if not protected:
        raise ValueError('Record the required scientific conclusions and limitations before redesign.')
    for item in protected:
        checked_source(root, item['source'], cache)
        required_text(item, 'topic', 'slide_phrase', 'script_phrase')
        location = item['slide_id']
        visible = ' '.join(sh.text for sh in slides[location].values() if sh.has_text_frame)
        if (normalized(item['slide_phrase']) not in normalized(visible) or
                normalized(item['script_phrase']) not in normalized(script[location])):
            raise ValueError(f'Required scientific content changed or disappeared: {item["topic"]}')


def verify_presenter_base(root, deck, base_path, expected):
    """Native animation overlays may supplement an otherwise identical slide sequence."""
    path = safe_file(root, base_path)
    if sha(path) != expected:
        raise ValueError('The declared animation base differs from the verified Presenter deck.')
    base = Presentation(path)
    if [s.slide_id for s in deck.slides] != [s.slide_id for s in base.slides]:
        raise ValueError('The animation base and final deck differ in order or slide identity.')
    for original, final in zip(base.slides, deck.slides):
        before, after = slide_shapes(original), slide_shapes(final)
        for key, shape in before.items():
            match = after.get(key)
            if match is None or shape.shape_type != match.shape_type:
                raise ValueError('An evidence object was removed or changed after Presenter export.')
            if (shape.left, shape.top, shape.width, shape.height) != (match.left, match.top, match.width, match.height):
                raise ValueError('An evidence object moved after Presenter export.')
            if shape.has_text_frame and shape.text != match.text:
                raise ValueError('Native content changed after Presenter export.')
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE and shape.image.blob != match.image.blob:
                raise ValueError('A picture changed after Presenter export.')
        for key in after.keys() - before.keys():
            shape = after[key]
            if not (shape.name.startswith('APS delivery ') and shape.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE
                    and not shape.text.strip()):
                raise ValueError('The animated deck contains an unverified added object.')
    return path


def replay_native_delivery(root, deck_path, base, script, entry, cache):
    """Reproduce the approved click states with APS's existing native author."""
    from visual_delivery import author_native

    _, payload = checked_source(root, entry, cache)
    plan = json.loads(payload)
    with TemporaryDirectory(prefix='aps-visual-check-') as folder:
        reconstructed = Path(folder) / 'presentation.pptx'
        author_native(base, script, plan, reconstructed)
        with ZipFile(reconstructed) as expected, ZipFile(deck_path) as actual:
            if (set(expected.namelist()) != set(actual.namelist()) or
                    any(expected.read(name) != actual.read(name) for name in expected.namelist())):
                raise ValueError('Native delivery differs from the approved progressive states, click order or evidence objects.')
    return plan


def checked_render_pages(path, manifest, count, *, numbered):
    folder = Path(path).parent.resolve()
    pages = manifest['slides']
    seen = set()
    for index, page in enumerate(pages, 1):
        file = safe_file(folder, page['path'])
        if file in seen:
            raise ValueError('Render review repeats a slide page.')
        seen.add(file)
        if numbered:
            match = PAGE.fullmatch(file.name)
            if match is None or int(match[1]) != index:
                raise ValueError('Review each rendered slide in its actual presentation order.')
        if sha(file) != page['sha256']:
            raise ValueError('A reviewed slide render changed.')
    if count != len(seen) or sha(safe_file(folder, 'preview.pdf')) != manifest['pdf_sha256']:
        raise ValueError('The reviewed full-deck PDF or slide coverage changed.')
    return pages


def review_layers(creative, pages):
    """Record slide-level and sequence judgments on the existing creative receipt."""
    if creative.get('modality') not in {'same_context_render', 'independent_render', 'owner_render'}:
        return False
    sequence = creative.get('sequence', {})
    required_text(sequence, 'rhythm', 'continuity')
    entries = creative.get('slides', [])
    if [item.get('slide') for item in entries] != list(range(1, len(pages) + 1)):
        return False
    for entry, page in zip(entries, pages):
        if (entry.get('render_sha256') != page['sha256'] or
                not entry.get('observation', '').strip() or entry.get('open_issues') != []):
            return False
    return True


def check(root, deck_path, contract, verify_asset, registry_path, *, render_manifest=None, presenter_manifest=None):
    """Check coverage and both final gates. Scientific review is bound, not inferred from hashes."""
    root = Path(root).resolve()
    deck_hash = sha(deck_path)
    deck = Presentation(deck_path)
    slides = {s.slide_id: slide_shapes(s) for s in deck.slides}
    native = {s.slide_id: s for s in deck.slides}
    declared = targeted(contract.get('assets', []), slides)
    conceptual_hashes={row.get('source',{}).get('sha256') for row in declared.values()
                      if row.get('kind')=='scientific_illustration' or row.get('origin') in ILLUSTRATION_ORIGINS}
    labels = targeted(contract.get('bindings', []), slides)
    metadata = targeted(contract.get('metadata', []), slides)
    if set(labels) & set(metadata):
        raise ValueError('A data label cannot also be classified as metadata.')
    results, errors, cache = [], [], {}
    multilevel = contract.get('review_protocol') == 'content_slide_sequence'
    plan_entry = contract.get('visual_plan')
    native_plan = None
    observed_assets, observed_bindings, observed_metadata = set(), set(), set()
    for sid, shapes in slides.items():
        for oid, shape in shapes.items():
            key = sid, oid
            try:
                if shape.has_chart or shape.has_table or shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    entry = declared.get(key)
                    if entry is None or entry.get('kind') not in ASSET_KINDS:
                        raise ValueError('Classify and trace every picture, native chart and table.')
                    kind = entry['kind']
                    observed_assets.add(key)
                    if shape.has_chart or shape.has_table:
                        if shape.has_chart or kind not in {'presentation_design', 'scientific_illustration'} or any(
                                DIGIT.search(cell.text) for cell in shape.table.iter_cells()):
                            raise ValueError('Use a registered R/Python-rendered quantitative graphic or table.')
                        required_text(entry, 'purpose')
                        continue
                    embedded = hashlib.sha256(shape.image.blob).hexdigest()
                    if embedded in conceptual_hashes and kind in {'original_evidence','scientific_data'}:
                        raise ValueError('An illustration cannot be used as experimental or quantitative evidence.')
                    if kind == 'scientific_data':
                        asset_id, version = entry['asset'], entry['version']
                        verified = verify_asset(root, asset_id, version)
                        manifest = verified.get('manifest')
                        if (verified['status'] != 'integrity_ok' or
                                manifest['files']['output']['sha256'] != embedded):
                            raise ValueError('The embedded quantitative asset does not match a valid registry entry.')
                        directory = registry_path(root, asset_id, version)
                        proof = rendered_asset(manifest, directory)
                        if any((shape.crop_left, shape.crop_right, shape.crop_top, shape.crop_bottom)):
                            raise ValueError('A cropped quantitative picture needs a separately generated view.')
                        results.append(dict(entry, embedded_sha256=embedded, production=proof,
                                            manifest=str((directory / 'manifest.json').relative_to(root)),
                                            manifest_sha256=sha(directory / 'manifest.json')))
                    else:
                        name = ASSET_NAME.match(shape.name)
                        if name:
                            registered = verify_asset(root, *name.groups())
                            if (registered['status'] != 'integrity_ok' or
                                    registered['manifest']['engine'] in RENDER_ENGINES):
                                raise ValueError('A registered quantitative picture cannot use an illustration or original-evidence exemption.')
                        required_text(entry, 'purpose', 'rights')
                        _, payload = checked_source(root, entry['source'], cache)
                        if hashlib.sha256(payload).hexdigest() != embedded:
                            raise ValueError('Illustration or original evidence bytes differ from the declared file.')
                        if kind == 'original_evidence' and any(
                                (shape.crop_left, shape.crop_right, shape.crop_top, shape.crop_bottom)):
                            raise ValueError('Preserve the original scientific image in full.')
                        if kind == 'original_evidence' and not entry.get('original_verified'):
                            raise ValueError('Record verification that the displayed evidence is original.')
                        if kind == 'scientific_illustration' and (contract.get('illustration_review_required') or entry.get('origin')):
                            illustration_check(root,entry,native[sid],cache)
                        results.append(dict(entry, embedded_sha256=embedded))
                if shape.has_text_frame and DIGIT.search(shape.text):
                    if key in labels:
                        entry = labels[key]
                        observed_bindings.add(key)
                        rendered = render_bound_text(root, entry, cache)
                        if normalized(rendered) != normalized(shape.text):
                            raise ValueError('Numerical text differs from the source-bound group, value, unit or denominator.')
                        if entry.get('animation'):
                            if not any(target.get('spid') == str(oid)
                                       for target in native[sid]._element.xpath('./p:timing//p:spTgt')):
                                raise ValueError('A progressive data label is not bound to its native animation target.')
                        results.append({'slide_id': sid, 'shape_id': oid, 'kind': 'bound_text',
                                        'source': entry['source'], 'text': rendered,
                                        'animation': bool(entry.get('animation'))})
                    elif key in metadata:
                        entry = metadata[key]
                        observed_metadata.add(key)
                        if entry.get('kind') not in METADATA or normalized(entry.get('text', '')) != normalized(shape.text):
                            raise ValueError('Numeric metadata changed or uses an unsupported classification.')
                    else:
                        raise ValueError('Bind numerical text to a verified source or classify factual metadata explicitly.')
            except (ValueError, AttributeError, KeyError, TypeError) as error:
                errors.append({'slide_id': sid, 'shape_id': oid, 'detail': str(error)})
    if observed_assets != set(declared) or observed_bindings != set(labels) or observed_metadata != set(metadata):
        errors.append({'detail': 'Some classifications do not identify the expected object or numerical text.'})
    manifest = read_json(render_manifest) if render_manifest else None
    script = read_json(presenter_manifest) if presenter_manifest else None
    if multilevel and any(s._element.xpath('./p:timing') for s in deck.slides) and not plan_entry:
        errors.append({'detail': 'Bind the approved native visual plan when reviewing progressive evidence.'})
    if plan_entry and not script:
        errors.append({'detail': 'A native visual plan needs the verified Presenter manifest.'})
    if script:
        script_deck = deck_path
        if script.get('final_deck_sha256') != deck_hash:
            try:
                script_deck = verify_presenter_base(root, deck, contract.get('presenter_base', ''),
                                                    script.get('final_deck_sha256'))
            except (ValueError, KeyError) as error:
                errors.append({'detail': str(error)})
                script_deck = None
        if script_deck and plan_entry:
            try:
                native_plan = replay_native_delivery(root, deck_path, script_deck, script, plan_entry, cache)
                reveals = {(deck.slides[e['slide'] - 1].slide_id, e['target_id'])
                           for e in native_plan['events'] if e['action'] in {'reveal', 'scientific_reveal'}}
                if any((key in reveals) != bool(binding.get('animation')) for key, binding in labels.items()):
                    raise ValueError('A progressive numerical label must agree with its approved reveal action.')
            except (ValueError, KeyError, TypeError, IndexError) as error:
                errors.append({'detail': str(error)})
        if script_deck and contract.get('claims'):
            try:
                results.extend(check_results(root, script_deck, script, contract)['claims'])
            except (ValueError, KeyError) as error:
                errors.append({'detail': str(error)})
        if len(script.get('slides', [])) != len(slides):
            errors.append({'detail': 'The Presenter Script does not cover the final slide sequence.'})
        try:
            content_checks(root, contract, slides, {
                sid: ' '.join(segment['speech'] for segment in slide['segments'])
                for sid, slide in zip(slides, script['slides'])
            }, cache)
        except (ValueError, KeyError, TypeError) as error:
            errors.append({'detail': str(error)})
    scientific, creative = 'pending', 'pending'
    checks = contract.get('review', {})
    if manifest:
        if manifest.get('deck_sha256') != deck_hash or len(manifest.get('slides', [])) != len(slides):
            raise ValueError('Review the exact full rendered deck.')
        pages = checked_render_pages(render_manifest, manifest, len(slides), numbered=multilevel)
        exact = checks.get('deck_sha256') == deck_hash and checks.get('render_sha256') == sha(render_manifest)
        if exact and script and checks.get('presenter_sha256') == sha(presenter_manifest):
            def accepted(key):
                item = checks.get(key, {})
                return (item.get('outcome') == 'pass' and item.get('observations', '').strip()
                        and not item.get('open_issues'))
            if accepted('scientific') and not errors:
                scientific = 'pass'
            if accepted('creative') and checks['creative'].get('inspected_slides') == list(range(1, len(slides) + 1)):
                try:
                    if not multilevel or review_layers(checks['creative'], pages):
                        creative = 'pass'
                except (TypeError, ValueError, AttributeError):
                    creative = 'pending'
    if sha(deck_path) != deck_hash or any(sha(path) != digest for path, (_, digest) in cache.items()):
        raise ValueError('A source or the deck changed during evidence validation.')
    status = ('failed' if errors else 'passed' if (scientific, creative) == ('pass', 'pass') else 'review_pending')
    return {'status': status, 'deck_sha256': deck_hash, 'scientific': scientific, 'creative': creative,
            'findings': errors, 'verified': results,
            'review_protocol': 'content_slide_sequence' if multilevel else 'legacy',
            'native_states_verified': native_plan is not None and not errors,
            'scope': 'Declared assets and native labels checked against local evidence; rendered scientific and creative decisions are recorded human/host observations.'}
