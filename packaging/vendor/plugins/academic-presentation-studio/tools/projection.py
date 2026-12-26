"""Transparent on-screen estimates for native and raster scientific labels."""
import math

from academic_review import contrast
from matplotlib.font_manager import FontProperties, findfont
from PIL import ImageFont


def revision_preview(before, after, before_render, after_render, out):
    """Show changed pages and distinguish visible, sequence and delivery-only edits."""
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from PIL import Image, ImageChops, ImageOps, ImageDraw
    from pptx import Presentation
    from director import read_json, sha, write_new
    from evidence_integrity import checked_render_pages
    from presenter import notes_text

    if out.exists():
        raise ValueError('Choose a new preview directory.')
    def load(deck, folder):
        slides=Presentation(deck).slides
        report=folder/'render-manifest.json'
        manifest=read_json(report)
        if manifest['deck_sha256']!=sha(deck):
            raise ValueError('Preview renders belong to a different deck.')
        pages=checked_render_pages(report,manifest,len(slides),numbered=True)
        return {slide.slide_id:(n,slide,folder/page['path'],page['sha256'])
                for n,(slide,page) in enumerate(zip(slides,pages,strict=True),1)}

    original,revised=load(before,before_render),load(after,after_render)
    changes=[]
    for slide_id in dict.fromkeys((*revised,*original)):
        old,new=original.get(slide_id),revised.get(slide_id)
        flags=[]
        if not old or not new:
            flags.append('added' if new else 'removed')
        else:
            if old[0]!=new[0]:
                flags.append('position')
            if old[3]!=new[3]:
                with Image.open(old[2]) as a,Image.open(new[2]) as b:
                    if a.size!=b.size or ImageChops.difference(a.convert('RGB'),b.convert('RGB')).getbbox():
                        flags.append('render')
            if notes_text(old[1])!=notes_text(new[1]):
                flags.append('notes')
            if old[1].part.blob!=new[1].part.blob and 'render' not in flags:
                flags.append('slide_objects_or_timing')
        if flags:
            changes.append({'slide_id':slide_id,'before_slide':old[0] if old else None,
                            'after_slide':new[0] if new else None,'changes':flags})

    out.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='.aps-preview-',dir=out.parent) as folder:
        stage=Path(folder)/'preview'
        stage.mkdir()
        sheets=[]
        font=ImageFont.load_default(size=17)
        for start in range(0,len(changes),6):
            rows=changes[start:start+6]
            sheet=Image.new('RGB',(1280,390*len(rows)),'#EBEEF2')
            draw=ImageDraw.Draw(sheet)
            for j,row in enumerate(rows):
                for col,(label,items) in enumerate((('Before',original),('After',revised))):
                    state=items.get(row['slide_id'])
                    left,top=col*640+12,j*390+12
                    if state:
                        with Image.open(state[2]) as picture:
                            tile=ImageOps.contain(picture.convert('RGB'),(616,347))
                            sheet.paste(tile,(left,top+25))
                    number=state[0] if state else 'absent'
                    draw.text((left,top),f'{label} · {number} · '+', '.join(row['changes']),fill='#192B3A',font=font)
            name=f'changes-{start//6+1}.png'
            sheet.save(stage/name)
            sheets.append(name)
        result={'status':'preview_ready','scope':'Stable slide IDs within one revision lineage. Visual comparison does not certify science.',
                'before_sha256':sha(before),'after_sha256':sha(after),'changes':changes,'sheets':sheets}
        write_new(stage/'revision-preview.json',result)
        stage.rename(out)
    return result


def assess(info, brief, raster=None):
    defaults = {'conference': 22, 'seminar': 20, 'online': 18}
    mode = brief.get('mode', 'seminar')
    if mode not in defaults:
        raise ValueError('Use conference, seminar or online display assumptions.')
    venue = brief.get('venue', {})
    resolution = venue.get('resolution_px', [1920, 1080])
    if (not isinstance(resolution, list) or len(resolution) != 2 or
            any(type(n) is not int or not 320 <= n <= 8192 for n in resolution)):
        raise ValueError('Use a screen width and height in pixels.')
    width, height = info['size_inches']
    display_height = min(resolution[1], resolution[0] * height / width)
    screen_m = venue.get('screen_height_m')
    distance_m = venue.get('farthest_viewer_m')
    if any(v is not None and (type(v) not in (float, int) or not math.isfinite(v) or v <= 0) for v in (screen_m, distance_m)):
        raise ValueError('Use positive screen and viewing measurements.')
    if screen_m:
        screen_m *= display_height / resolution[1]
    if raster and (raster.get('deck_sha256') != info['deck_sha256']
                   or abs(raster.get('display_height_px', 0) - display_height) > 1):
        raise ValueError('Raster audit must match the deck and the effective displayed slide height.')

    def angular(pixel_height):
        if screen_m is None or distance_m is None:
            return None
        return round(math.degrees(2 * math.atan(pixel_height / display_height * screen_m / (2 * distance_m))) * 60, 2)

    metrics, slide_density = [], []
    font_cache = {}
    for slide in info['slides']:
        foreground_words = sum(len(shape.get('text', '').split()) for shape in slide['shapes']
                               if shape.get('role') in ('title', 'body', 'statistic'))
        slide_density.append({'slide': slide['number'], 'native_main_words': foreground_words,
                              'status': 'inspect' if foreground_words > 65 else 'within_review_target'})
        for shape in slide['shapes']:
            for run in shape.get('runs', []):
                font, points = run.get('font'), run.get('size_pt')
                if not font or not points:
                    metrics.append({'slide': slide['number'], 'role': shape.get('role'), 'status': 'font_unverified'})
                    continue
                key = font, points, bool(run.get('bold'))
                try:
                    if key not in font_cache:
                        family = FontProperties(family=font, weight='bold' if key[2] else 'normal')
                        font_cache[key] = ImageFont.truetype(findfont(family, fallback_to_default=False), round(points * 4))
                    box = font_cache[key].getbbox('Hx')
                except (ValueError, OSError):
                    metrics.append({'slide': slide['number'], 'role': shape.get('role'), 'status': 'font_unverified'})
                    continue
                px = round((box[3] - box[1]) / 4 * display_height / (72 * height), 2)
                role = shape.get('role')
                target = defaults[mode] if role in ('body', 'statistic') else 28 if role == 'title' else 14
                background = slide.get('background_color')
                ratio = contrast(run['color'], background) if (run.get('color') and background
                         and role not in ('chart_label', 'table_cell')) else None
                minimum = 3 if points >= 18 or (points >= 14 and key[2]) else 4.5
                metrics.append({'slide': slide['number'], 'role': role, 'points': points, 'target_points': target,
                                'estimated_ink_px': px, 'estimated_arcmin': angular(px),
                                'nominal_contrast_ratio': round(ratio, 2) if ratio is not None else None,
                                'status': 'inspect' if points < target or (ratio is not None and ratio < minimum)
                                else 'size_target_met'})
    raster_items = [
        {'slide': s['slide'], 'asset': a['asset'], 'small_word_count': a.get('small_word_count'),
         'p10_ink_px': a.get('p10_ink_px'), 'status': a['status'],
         'p10_estimated_arcmin': angular(a['p10_ink_px']) if a.get('p10_ink_px') is not None else None}
        for s in (raster or {}).get('slides', []) for a in s['assets']
    ]
    return {'mode': mode, 'effective_slide_height_px': display_height, 'resolution_assumed': 'resolution_px' not in venue,
            'effective_slide_height_m': screen_m, 'viewing_distance_m': distance_m, 'lighting': venue.get('lighting', 'unknown'),
            'native': metrics, 'raster': raster_items, 'density': slide_density,
            'limits': 'Native estimates use sample Hx ink. Use APS review for contrast and reading load; confirm actual room and image detail.'}
