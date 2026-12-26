"""Verify declared numerical claims across approved tables, deck text and spoken script."""
import csv
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from io import BytesIO, StringIO
import re
from string import Formatter
import unicodedata
from zipfile import ZipFile

from pptx import Presentation

from decoration import parse
from director import index, required_text, safe_file, sha
from speech_numbers import spoken

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


def normalized(value):
    return ' '.join(unicodedata.normalize('NFC', value).casefold().replace('−', '-').split())


def number(value):
    if not re.fullmatch(r'[+-]?\d{1,12}(?:[.,]\d{1,9})?', value):
        raise ValueError(f'Expected a plain numeric source cell, got {value!r}.')
    return Decimal(value.replace(',', '.'))


def position(value, upper, label):
    if type(value) is not int or not 1 <= value <= upper:
        raise ValueError(f'{label} is outside the selected artifact: {value}')
    return value - 1


def csv_cells(data, source):
    reader = csv.DictReader(StringIO(data.decode('utf-8-sig'), newline=''))
    header = reader.fieldnames
    if not header or len(header) != len(set(header)) or not all(header):
        raise ValueError('CSV evidence needs unique, nonempty column names.')
    key = source.get('key_column')
    required_text(source, 'key_value')
    if key not in header:
        raise ValueError('CSV evidence key column is missing.')
    matching = [row for row in reader if row[key] == source['key_value']]
    if len(matching) != 1 or None in matching[0] or None in matching[0].values():
        raise ValueError('CSV evidence key must identify one complete row.')
    return matching[0]


def docx_cells(data, source):
    with ZipFile(BytesIO(data)) as archive:
        document = parse(archive.read('word/document.xml'))
    tables = document.findall(f'{W}body/{W}tbl')
    table = tables[position(source.get('table'), len(tables), 'DOCX table')]
    rows = table.findall(f'{W}tr')
    row = rows[position(source.get('row'), len(rows), 'DOCX row')]
    if any(node.tag in {W + k for k in ('gridSpan', 'vMerge', 'gridBefore', 'gridAfter')}
           for node in row.iter()):
        raise ValueError('Use a plain DOCX table row without merged or omitted cells.')
    return {i: ' '.join(''.join(t.text or '' for t in p.iter(W + 't')) for p in cell.findall(f'{W}p'))
            for i, cell in enumerate(row.findall(f'{W}tc'), 1)}


def source_values(workspace, source, cache):
    required_text(source, 'path', 'sha256')
    path = safe_file(workspace, source['path'])
    if path not in cache:
        data = path.read_bytes()
        cache[path] = sha256(data).hexdigest(), data
    observed, data = cache[path]
    if observed != source['sha256']:
        raise ValueError(f'Evidence source fingerprint changed: {source["path"]}')
    reader = {'.csv': csv_cells, '.docx': docx_cells}.get(path.suffix.lower())
    if reader is None:
        raise ValueError('Choose a UTF-8 CSV or DOCX table as the numeric source.')
    row = reader(data, source)
    fields = source.get('columns')
    if not isinstance(fields, dict):
        raise ValueError('Map numerical fields and unit to source columns.')
    text_fields = {'unit', 'scope', 'qualifier'}
    keys = set(fields) - (text_fields - {'unit'})
    if keys not in ({'value', 'unit'}, {'numerator', 'denominator', 'unit'},
                    {'numerator', 'denominator', 'unit', 'percent'}):
        raise ValueError('Map either value and unit or numerator, denominator, unit and optional percent.')
    if len(set(fields.values())) != len(fields) or any(column not in row for column in fields.values()):
        raise ValueError('Every evidence field needs a distinct existing source column.')
    values = {field: row[column].strip() for field, column in fields.items()}
    required_text(values, *(text_fields & values.keys()))
    for field in keys - {'unit'}:
        values[field] = number(values[field])
    return values


def phrase_pattern(template, values, language=None):
    parts, fields = [], set()
    for literal, field, format_spec, conversion in Formatter().parse(normalized(template)):
        parts.append(re.escape(literal))
        if field is None:
            continue
        if field not in values or format_spec or conversion:
            raise ValueError(f'Unknown or formatted evidence field: {field}')
        fields.add(field)
        value = values[field]
        if isinstance(value, Decimal):
            digits = re.escape(format(value, 'f')).replace(r'\.', '[.,]')
            if language:
                words = re.escape(spoken(value, language))
                if language == 'vi':
                    words = words.replace('linh', '(?:linh|lẻ)').replace('nghìn', '(?:nghìn|ngàn)')
                else:
                    words = words.replace(r'\ ', '[ -]').replace('hundred[ -]', 'hundred[ -](?:and[ -])?')
                digits = f'(?:{digits}|{words})'
            parts.append(digits)
        else:
            parts.append(re.escape(normalized(value)))
    required = set(values) - {'percent'}
    if not required <= fields:
        raise ValueError('The evidence phrase must show every source value, denominator, unit and declared scope.')
    return r'(?<![\w.,/])' + ''.join(parts) + r'(?!\w|[.,/]\d)'


def slide_text(slide, target):
    matches = [shape for shape in slide.shapes if shape.shape_id == target.get('shape_id')]
    if len(matches) != 1:
        raise ValueError('Select one existing top-level PowerPoint shape.')
    shape = matches[0]
    if shape.has_table:
        table = shape.table
        i = position(target.get('row'), len(table.rows), 'Slide table row')
        j = position(target.get('column'), len(table.columns), 'Slide table column')
        cell = table.cell(i, j)
        if cell.is_spanned:
            raise ValueError('Select the visible merge origin for a PowerPoint table cell.')
        frame = cell.text_frame
    elif shape.has_text_frame and 'row' not in target and 'column' not in target:
        frame = shape.text_frame
    else:
        raise ValueError('Use native slide text or a native table cell for a numerical claim.')
    paragraphs = frame.paragraphs
    return paragraphs[position(target.get('paragraph', 1), len(paragraphs), 'Slide paragraph')].text


def check(workspace, deck_path, script, ledger):
    deck_sha = sha(deck_path)
    if deck_sha != script.get('final_deck_sha256'):
        raise ValueError('The script is not bound to the final PowerPoint.')
    deck = Presentation(deck_path)
    selected = {slide.slide_id: (i, slide) for i, slide in enumerate(deck.slides)}
    language = script['brief']['language'].lower().split('-')[0]
    if language not in ('en', 'vi'):
        language = None
    claims = ledger.get('claims', [])
    if not claims:
        raise ValueError('Declare the key numerical claims to verify.')
    rows, cache = [], {}
    for claim_id, claim in index(claims, 'numerical claim').items():
        try:
            source = claim['source']
            values = source_values(workspace, source, cache)
            if 'numerator' in values:
                n, d = values['numerator'], values['denominator']
                if n != int(n) or d != int(d) or not 0 <= n <= d or not d:
                    raise ValueError('Source numerator and denominator must be counts between zero and the positive total.')
                precision = claim.get('percent_places', 1)
                if type(precision) is not int or not 0 <= precision <= 6:
                    raise ValueError('Use zero to six decimal places for percentages.')
                expected = (n * 100 / d).quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP)
                if 'percent' in values and values['percent'] != expected:
                    raise ValueError('The reported percentage differs from its source counts.')
                values['numerator'], values['denominator'], values['percent'] = Decimal(int(n)), Decimal(int(d)), expected
            targets = claim.get('targets')
            if not isinstance(targets, list) or not targets:
                raise ValueError('A claim must link to a slide and a spoken segment.')
            for target in targets:
                slide_id = target.get('slide_id')
                if type(slide_id) is not int or slide_id not in selected:
                    raise ValueError('The claim refers to an unknown stable slide ID.')
                i, slide = selected[slide_id]
                segments = script['slides'][i]['segments']
                j = position(target.get('segment'), len(segments), 'Presenter Script segment')
                for kind, text, loc in (('slide', slide_text(slide, target), None),
                                        ('speech', segments[j]['speech'], language)):
                    pattern = phrase_pattern(target[f'{kind}_phrase'], values, loc)
                    if len(re.findall(pattern, normalized(text))) != 1:
                        raise ValueError(f'slide {i+1}, {kind} (shape {target["shape_id"]}, segment {j+1})'
                                         ' does not contain exactly one source-matched phrase.')
            rows.append({'id': claim_id, 'source': source, 'values': {k: str(v) for k, v in values.items()},
                         'targets': targets})
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f'Evidence claim {claim_id}: {error}') from error
    if sha(deck_path) != deck_sha or any(sha(path) != digest for path, (digest, _) in cache.items()):
        raise ValueError('Deck or source evidence changed while verifying results.')
    return {'status': 'declared_results_verified', 'deck_sha256': deck_sha,
            'script_payload_sha256': script['script_payload_sha256'], 'claims': rows,
            'scope': 'Declared native text and spoken phrases. Interpretations and embedded image labels require review.'}
