"""Flag small OCR glyphs in pictures at an explicitly specified display size."""
import csv
import hashlib
import io
import re
import shutil
import subprocess

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from director import sha


def measured_words(tsv):
    words = []
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t'):
        label = (row.get('text') or '').strip()
        if row.get('level') == '5' and sum(char.isalnum() for char in label) >= 2 and float(row['conf']) >= 65:
            words.append({
                'text': label, 'confidence': round(float(row['conf']), 1),
                'box_pixels': [int(row[k]) for k in ('left', 'top', 'width', 'height')],
            })
    return words


def assess_labels(words, scale, cutoff):
    measurements = [
        dict(word, displayed_ink_px=round(word['box_pixels'][3] * scale, 2))
        for word in words
    ]
    ordered = sorted(measurements, key=lambda word: word['displayed_ink_px'])
    small = [word for word in ordered if word['displayed_ink_px'] < cutoff]
    return {
        'word_count': len(ordered),
        'small_word_count': len(small),
        'smallest_ink_px': ordered[0]['displayed_ink_px'] if ordered else None,
        'p10_ink_px': ordered[(len(ordered) - 1) // 10]['displayed_ink_px'] if ordered else None,
        'small_examples': small[:15],
    }


def raster_audit(deck, languages, display_height, min_ink):
    if not 480 <= display_height <= 4320 or not 6 <= min_ink <= 64:
        raise ValueError('Set a display height of 480–4320 px and a minimum ink height of 6–64 px')
    if not re.fullmatch(r'[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*', languages):
        raise ValueError('Provide installed Tesseract languages such as eng or vie+eng')
    tesseract = shutil.which('tesseract')
    if not tesseract:
        raise ValueError('Tesseract is required for the optional local raster audit')
    available = subprocess.run([tesseract, '--list-langs'], check=True, capture_output=True, text=True, timeout=15)
    if not set(languages.split('+')) <= set(available.stdout.splitlines()):
        raise ValueError('Install the selected Tesseract language data')
    deck_sha = sha(deck)
    prs = Presentation(deck)
    slide_records = []
    cache = {}
    for number, slide in enumerate(prs.slides, 1):
        assets = []
        for shape in slide.shapes:
            if shape.shape_type != MSO_SHAPE_TYPE.PICTURE:
                continue
            image = shape.image
            fingerprint = hashlib.sha256(image.blob).hexdigest()
            report = {'asset': shape.name, 'shape_id': shape.shape_id, 'image_sha256': fingerprint,
                      'size_pixels': list(image.size)}
            if shape.rotation or any(abs(v) > .001 for v in
                                     (shape.crop_top, shape.crop_bottom, shape.crop_left, shape.crop_right)):
                assets.append({**report, 'status': 'manual_geometry'})
                continue
            if fingerprint not in cache:
                try:
                    result = subprocess.run([tesseract, 'stdin', 'stdout', '-l', languages, '--psm', '11', 'tsv'],
                                            input=image.blob, capture_output=True, check=True, timeout=40)
                    cache[fingerprint] = measured_words(result.stdout.decode('utf-8'))
                except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
                    cache[fingerprint] = None
            words = cache[fingerprint]
            if words is None:
                assets.append({**report, 'status': 'ocr_failed'})
                continue
            scale = (display_height * shape.height / prs.slide_height) / image.size[1]
            metrics = assess_labels(words, scale, min_ink)
            status = 'inspect_small_labels' if metrics['small_word_count'] else 'sampled_ok'
            if not words:
                status = 'no_confident_text'
            assets.append({**report, **metrics, 'status': status})
        slide_records.append({'slide': number, 'assets': assets})
    return {
        'deck_sha256': deck_sha, 'display_height_px': display_height, 'minimum_ink_px': min_ink, 'languages': languages,
        'slides': slide_records,
        'method': 'Local OCR samples visible glyph ink. It cannot certify font point size, scientific labels, '
                  'vertical text, contrast, or readability in the venue. Visually inspect every image.',
    }
