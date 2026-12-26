"""Conservative in-place formatting of an existing PPTX package, written to a copy."""
from collections import Counter
from copy import copy
from functools import lru_cache
from pathlib import Path
import re
from statistics import median
import tempfile
from zipfile import ZipFile

from lxml import etree
from matplotlib.font_manager import FontProperties, findfont
from PIL import ImageFont
from pptx import Presentation

from academic_review import contrast, normalized
from director import sha

NS = {
    'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
    'p': 'http://schemas.openxmlformats.org/presentationml/2006/main',
    'c': 'http://schemas.openxmlformats.org/drawingml/2006/chart',
    'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
}
EMU = 914400
COLOR = re.compile(r'[A-Fa-f0-9]{6}')
CHART = re.compile(r'ppt/charts/chart[^/]*\.xml')
ROLE_SIZES = {'title': 'title_pt', 'statistic': 'title_pt', 'body': 'body_pt',
              'caption': 'caption_pt', 'reference': 'reference_pt', 'annotation': 'label_pt'}


def q(name):
    prefix, local = name.split(':')
    return f'{{{NS[prefix]}}}{local}'


def nodes(element, xpath):
    return etree.XPath(xpath, namespaces=NS)(element)


def parse(xml):
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    tree = etree.fromstring(xml, parser)
    if tree.getroottree().docinfo.doctype:
        raise ValueError('PPTX XML contains an unsupported document type.')
    return tree


def xml_bytes(root):
    return etree.tostring(root, encoding='UTF-8', xml_declaration=True, standalone=True)


def signature(root):
    return etree.tostring(root, method='c14n', with_comments=True)


def distances(a, b):
    return max(abs(int(a[i:i+2], 16) - int(b[i:i+2], 16)) for i in (0, 2, 4))


def white_surface(color):
    channels = [int(color[i:i+2], 16) for i in (0, 2, 4)]
    return min(channels) >= 232 and max(channels) - min(channels) <= 12


def plain_color(node):
    if node is not None and not len(node) and COLOR.fullmatch(node.get('val', '')):
        return node.get('val').upper()
    return None


def role_of(shape):
    ph = shape.find(f'{q("p:nvSpPr")}/{q("p:nvPr")}/{q("p:ph")}')
    name = shape.find(f'{q("p:nvSpPr")}/{q("p:cNvPr")}')
    name = name.get('name', '') if name is not None else ''
    placeholder = ph.get('type') if ph is not None else None
    if placeholder in ('title', 'ctrTitle'):
        return 'title'
    if placeholder in ('sldNum', 'dt', 'ftr', 'hdr'):
        return 'reference'
    if name.startswith('APS:text:'):
        return name.rsplit(':', 1)[-1]
    if name.startswith('APS:annotation:'):
        return 'annotation'
    return 'body'


def shape_box(shape):
    transforms = nodes(shape, './p:spPr/a:xfrm | ./p:xfrm')
    if len(transforms) != 1:
        return None
    transform = transforms[0]
    if transform.get('rot', '0') != '0' or transform.get('flipH') in ('1', 'true') or transform.get('flipV') in ('1', 'true'):
        return None
    off, ext = transform.find(q('a:off')), transform.find(q('a:ext'))
    if off is None or ext is None:
        return None
    return tuple(int(n) / EMU for n in (off.get('x'), off.get('y'), ext.get('cx'), ext.get('cy')))


@lru_cache(maxsize=256)
def font(family, size, bold=False, italic=False):
    style = 'italic' if italic else 'normal'
    path = findfont(FontProperties(family=family, weight='bold' if bold else 'normal', style=style),
                    fallback_to_default=False)
    return ImageFont.truetype(path, max(1, round(size * 3)))


def profile_from_slides(parts, fallback):
    fonts, backgrounds = Counter(), Counter()
    sizes = {role: Counter() for role in ROLE_SIZES}
    titles = Counter()
    lefts = Counter()
    for root in parts:
        bg = root.find(f'{q("p:cSld")}/{q("p:bg")}/{q("p:bgPr")}/{q("a:solidFill")}/{q("a:srgbClr")}')
        if color := plain_color(bg):
            backgrounds[color] += 1
        for shape in nodes(root, './p:cSld/p:spTree/p:sp[p:txBody]'):
            role = role_of(shape)
            box = shape_box(shape)
            if role == 'title' and box and box[0] >= 0:
                lefts[round(box[0], 2)] += 1
            for run in nodes(shape, './p:txBody/a:p/a:r[a:t] | ./p:txBody/a:p/a:fld[a:t]'):
                prop = run.find(q('a:rPr'))
                if prop is None:
                    continue
                length = max(1, len(run.findtext(q('a:t'), '')))
                latin = prop.find(q('a:latin'))
                if latin is not None and latin.get('typeface', '').strip() and not latin.get('typeface').startswith('+'):
                    fonts[latin.get('typeface')] += length
                size = prop.get('sz', '')
                if size.isdecimal() and 800 <= int(size) <= 6000:
                    sizes.get(role, sizes['body'])[int(size) / 100] += length
                if role == 'title' and (color := plain_color(prop.find(f'{q("a:solidFill")}/{q("a:srgbClr")}'))):
                    titles[color] += length
    selected = dict(fallback)
    for family, _ in fonts.most_common():
        try:
            font(family, 20)
        except (ValueError, OSError):
            continue
        selected['font'] = family
        break
    for role in ('title', 'body', 'caption', 'reference'):
        if sizes[role]:
            selected[ROLE_SIZES[role]] = sizes[role].most_common(1)[0][0]
    selected['title_pt'] = max(selected['title_pt'], selected['body_pt'])
    if backgrounds:
        color = backgrounds.most_common(1)[0][0]
        if white_surface(color):
            selected['background'] = '#' + color
    if titles:
        color = '#' + titles.most_common(1)[0][0]
        if contrast(color, selected['background']) >= 4.5:
            selected['primary'] = color
    selected['name'] = 'Deck-derived design'
    return selected, lefts.most_common(1)[0][0] if lefts else None


class PartEdits:
    """Record formatting changes and prove replay equivalence against the original XML."""

    def __init__(self, root):
        self.root = root
        self.operations = []

    def set(self, node, attribute, value):
        old = node.get(attribute)
        if old == value:
            return
        self.operations.append(('attribute', self.root.getroottree().getelementpath(node), attribute, old, value))
        node.set(attribute, value)

    def insert_style(self, parent, element, index):
        kind = (parent.tag, element.tag)
        if kind not in {(q('c:chartSpace'), q('c:txPr')), (q('a:rPr'), q('a:solidFill'))}:
            raise ValueError('Unsupported style node.')
        path = self.root.getroottree().getelementpath(parent)
        self.operations.append(('insert_style', path, index, kind, xml_bytes(element)))
        parent.insert(index, element)

    def check(self, original, revised):
        replay = parse(original)
        for kind, locator, key, old, new in self.operations:
            element = replay.find(locator) if locator != '.' else replay
            if kind == 'insert_style' and element is not None:
                style = parse(new)
                if (element.tag, style.tag) == old and element.find(style.tag) is None:
                    element.insert(key, style)
                    continue
            if kind != 'attribute' or element is None or element.get(key) != old:
                raise ValueError('Formatting changes could not be replayed against the original.')
            element.set(key, new)
        if signature(replay) != signature(parse(revised)):
            raise ValueError('Unexpected structural or content change in the decorated presentation.')


def text_props(body):
    return nodes(body, './a:p/a:r/a:rPr | ./a:p/a:fld/a:rPr | ./a:p/a:pPr/a:defRPr | ./a:p/a:endParaRPr | ./a:lstStyle/*/a:defRPr')


def arrange_fit(body, box, family, point_size, margins=None):
    if box is None or min(box[2:]) <= 0:
        return False
    geometry = body.find(q('a:bodyPr'))
    if geometry is None or geometry.get('vert', 'horz') != 'horz' or geometry.get('numCol', '1') != '1':
        return False
    if nodes(body, './a:p/a:pPr[a:lnSpc or a:spcBef or a:spcAft or a:buChar or a:buAutoNum or @lvl or @marL or @indent]'):
        return False
    if margins is None:
        margins = [int(geometry.get(key, default)) / EMU for key, default in (
            ('lIns', '91440'), ('rIns', '91440'), ('tIns', '45720'), ('bIns', '45720')
        )]
    left, right, top, bottom = margins
    width = (box[2] - left - right) * 216
    height = (box[3] - top - bottom) * 216
    if min(width, height) <= 0:
        return False
    bold = any(p.get('b') in ('1', 'true') for p in text_props(body))
    italic = any(p.get('i') in ('1', 'true') for p in text_props(body))
    face = font(family, point_size, bold, italic)
    lines = 0
    for paragraph in body.findall(q('a:p')):
        row = []
        for element in paragraph:
            if element.tag == q('a:br'):
                row.append('\n')
            if element.tag in (q('a:r'), q('a:fld')):
                row.append(element.findtext(q('a:t'), ''))
        for line in ''.join(row).split('\n'):
            current = ''
            lines += 1
            for word in line.split():
                if face.getlength(word) > width * .97:
                    return False
                candidate = f'{current} {word}'.strip()
                if face.getlength(candidate) > width * .97:
                    if geometry.get('wrap') == 'none':
                        return False
                    lines += 1
                    current = word
                else:
                    current = candidate
    return lines * point_size * 3 * 1.12 <= height + 2


def appearance(edits, props, design, role, surface=None, can_resize=False, can_refont=True):
    target = design[ROLE_SIZES.get(role, 'body_pt')]
    for prop in props:
        linked = bool(nodes(prop, './a:hlinkClick | ./a:hlinkMouseOver'))
        latin = prop.find(q('a:latin'))
        if (can_refont and latin is not None and latin.get('typeface', '').strip()
                and not latin.get('typeface').startswith('+') and not linked):
            edits.set(latin, 'typeface', design['font'])
        if can_resize and prop.get('sz', '').isdecimal() and not linked:
            edits.set(prop, 'sz', str(round(100 * target)))
        original = prop.find(f'{q("a:solidFill")}/{q("a:srgbClr")}')
        color = plain_color(original)
        if not surface or not color or linked:
            continue
        new = design['primary' if role == 'title' else 'foreground']
        default_ink = max(int(color[i:i+2], 16) for i in (0, 2, 4)) < 105
        similar = distances(color, new[1:]) <= 28
        is_neutral_ink = max(int(color[i:i+2], 16) for i in (0, 2, 4)) - min(int(color[i:i+2], 16) for i in (0, 2, 4)) <= 16
        if ((similar or (default_ink and is_neutral_ink))
                and contrast(new, '#' + surface) >= max(4.5, .95 * contrast('#' + color, '#' + surface))):
            edits.set(original, 'val', new[1:].upper())


def format_text(edits, body, box, design, role, background, margins=None):
    props = text_props(body)
    if not props:
        return False
    # Resizing mixed sizes would flatten meaningful emphasis, such as superscripts or citations.
    sizes = {int(p.get('sz')) / 100 for p in props if p.get('sz', '').isdecimal()}
    old = next(iter(sizes)) if len(sizes) == 1 else None
    target = design[ROLE_SIZES.get(role, 'body_pt')]
    uniform_runs = not nodes(body, './a:p/a:r[not(a:rPr/@sz)] | ./a:p/a:fld[not(a:rPr/@sz)]')
    can_refont = old is not None and uniform_runs and arrange_fit(body, box, design['font'], old, margins)
    can_resize = (can_refont and old is not None and .85 * old <= target <= 1.30 * old
                  and not any(p.get('baseline', '0') != '0' for p in props)
                  and arrange_fit(body, box, design['font'], target, margins))
    appearance(edits, props, design, role, background, can_resize, can_refont)
    return can_resize


def overlaps(a, b):
    return min(a[0]+a[2], b[0]+b[2])-max(a[0], b[0]) > .01 and min(a[1]+a[3], b[1]+b[3])-max(a[1], b[1]) > .01


def align_title(edits, shape, box, boxes, common_left, canvas):
    if box is None or box[1] > 1.2 or common_left is None or not .015 < abs(common_left-box[0]) <= .24:
        return
    new = (common_left, *box[1:])
    if common_left + box[2] > canvas[0] or any(other != box and overlaps(new, other) for other in boxes):
        return
    off = shape.find(f'{q("p:spPr")}/{q("a:xfrm")}/{q("a:off")}')
    edits.set(off, 'x', str(round(common_left * EMU)))


def box_fill(shape, bg):
    props = shape.find(q('p:spPr'))
    if props is None:
        return None
    fill = props.find(f'{q("a:solidFill")}/{q("a:srgbClr")}')
    if fill is not None:
        return plain_color(fill)
    if nodes(shape, './p:spPr/a:gradFill | ./p:spPr/a:blipFill | ./p:spPr/a:pattFill | ./p:style'):
        return None
    return bg


def format_table(edits, table, design):
    widths = [int(c.get('w')) / EMU for c in nodes(table, './a:tblGrid/a:gridCol')]
    properties = table.find(q('a:tblPr'))
    has_header = properties is not None and properties.get('firstRow') in ('1', 'true')
    for number, row in enumerate(table.findall(q('a:tr'))):
        for width, cell in zip(widths, row.findall(q('a:tc'))):
            if any(cell.get(key) not in (None, '0', 'false', '1') for key in ('gridSpan', 'rowSpan')) or any(
                cell.get(key) in ('1', 'true') for key in ('hMerge', 'vMerge')
            ):
                continue
            body = cell.find(q('a:txBody'))
            if body is None:
                continue
            color = cell.find(f'{q("a:tcPr")}/{q("a:solidFill")}/{q("a:srgbClr")}')
            surface = plain_color(color)
            target = design['background'][1:].upper()
            if surface and white_surface(surface) and white_surface(target):
                if number == 0 and has_header:
                    ink = design['primary'][1:].upper()
                    tint = ''.join(f'{round(.86 * int(target[i:i+2], 16) + .14 * int(ink[i:i+2], 16)):02X}'
                                   for i in (0, 2, 4))
                    if contrast('#'+ink, '#'+tint) < 4.5:
                        ink = '20272B'
                    for prop in nodes(body, './a:p/a:r/a:rPr'):
                        if nodes(prop, './a:hlinkClick | ./a:hlinkMouseOver'):
                            continue
                        fill = prop.find(q('a:solidFill'))
                        if fill is not None:
                            explicit = fill.find(q('a:srgbClr'))
                            old = plain_color(explicit)
                            if old and contrast('#'+old, '#'+tint) < 4.5:
                                edits.set(explicit, 'val', ink)
                            continue
                        if nodes(prop, './a:gradFill | ./a:noFill | ./a:pattFill | ./a:blipFill | ./a:grpFill'):
                            continue
                        fill = etree.Element(q('a:solidFill'))
                        etree.SubElement(fill, q('a:srgbClr'), val=ink)
                        position = 1 if len(prop) and prop[0].tag == q('a:ln') else 0
                        edits.insert_style(prop, fill, position)
                    edits.set(color, 'val', tint)
                    surface = tint
                elif distances(surface, target) <= 8:
                    edits.set(color, 'val', target)
                    surface = target
            properties = cell.find(q('a:tcPr'))
            if properties is None:
                continue
            margins = [int(properties.get(key, default)) / EMU for key, default in (
                ('marL', '91440'), ('marR', '91440'), ('marT', '45720'), ('marB', '45720')
            )]
            format_text(edits, body, (0, 0, width, int(row.get('h')) / EMU), design, 'caption', surface, margins)


def format_slide(edits, design, common_left, canvas, institutional=False):
    root = edits.root
    inventory = Counter()
    background = root.find(f'{q("p:cSld")}/{q("p:bg")}/{q("p:bgPr")}/{q("a:solidFill")}/{q("a:srgbClr")}')
    surface = plain_color(background)
    new = design['background'][1:].upper()
    if not institutional and surface and white_surface(surface) and white_surface(new):
        # Keep the backdrop behind inherited, graphical, and branded objects unless the change is very small.
        if distances(surface, new) <= 12:
            edits.set(background, 'val', new)
            surface = new
    elif root.find(f'{q("p:cSld")}/{q("p:bg")}') is not None:
        inventory['inherited_or_complex_backgrounds_retained'] += 1
    shapes = nodes(root, './p:cSld/p:spTree/*[p:nvSpPr or p:nvGraphicFramePr or p:nvPicPr or p:nvGrpSpPr or p:nvCxnSpPr]')
    boxes = [shape_box(shape) for shape in shapes]
    geometry_known = all(box is not None for box in boxes) and not nodes(root, './p:cSld/p:spTree/*[local-name()="AlternateContent"]')
    static = not nodes(root, './p:timing | ./p:cSld/p:spTree/p:cxnSp | ./p:cSld/p:spTree/p:grpSp')
    if root.find(q('p:timing')) is not None:
        inventory['animation_tree_retained'] += 1
    for shape, box in zip(shapes, boxes):
        own=nodes(shape,'./*/p:cNvPr')
        name=own[0].get('name','') if own else ''
        flags={ph.get('type') for ph in nodes(shape,'./*/p:nvPr/p:ph')}
        protected=flags & {'hdr','ftr','dt','sldNum'} or bool(re.search(r'brand|logo|header|footer|funder|acknowledg',name,re.I))
        if protected or (institutional and not name.startswith(('APS:text:body','APS:text:caption','APS:text:statistic'))):
            inventory['institutional_or_fixed_shapes_retained']+=1
            continue
        if shape.tag == q('p:sp'):
            body = shape.find(q('p:txBody'))
            if body is not None:
                role = role_of(shape)
                if not format_text(edits, body, box, design, role, box_fill(shape, surface)):
                    inventory['text_size_retained_or_inherited'] += 1
                if role == 'title' and geometry_known and static and not institutional:
                    align_title(edits, shape, box, boxes, common_left, canvas)
            else:
                inventory['graphic_shape_retained'] += 1
        elif tables := nodes(shape, './a:graphic/a:graphicData/a:tbl'):
            format_table(edits, tables[0], design)
            inventory['native_tables'] += 1
        elif nodes(shape, './a:graphic/a:graphicData/c:chart'):
            inventory['native_charts'] += 1
        else:
            inventory[{'pic': 'pictures_retained', 'grpSp': 'groups_retained',
                       'cxnSp': 'connectors_retained'}.get(etree.QName(shape).localname, 'complex_objects_retained')] += 1
    inventory['alternate_content_retained'] = len(nodes(root, '//*[local-name()="AlternateContent"]'))
    return dict(inventory)


def format_chart(edits, design):
    chart = edits.root
    # A default font lets charts without explicit text overrides participate in the design.
    # Existing explicit size, color and per-series preferences continue to take precedence.
    if chart.find(q('c:txPr')) is None:
        style = etree.Element(q('c:txPr'), nsmap={'c': NS['c'], 'a': NS['a']})
        etree.SubElement(style, q('a:bodyPr'))
        etree.SubElement(style, q('a:lstStyle'))
        paragraph = etree.SubElement(style, q('a:p'))
        properties = etree.SubElement(etree.SubElement(paragraph, q('a:pPr')), q('a:defRPr'))
        etree.SubElement(properties, q('a:latin'), typeface=design['font'])
        position = next((i for i, child in enumerate(chart) if child.tag in {
            q('c:externalData'), q('c:printSettings'), q('c:userShapes'), q('c:extLst')
        }), len(chart))
        edits.insert_style(chart, style, position)
    for prop in nodes(chart, './/c:txPr/a:p/a:pPr/a:defRPr | .//c:txPr/a:p/a:endParaRPr | .//c:title/c:tx/c:rich/a:p/a:r/a:rPr'):
        latin = prop.find(q('a:latin'))
        if latin is not None and not latin.get('typeface', '').startswith('+'):
            edits.set(latin, 'typeface', design['font'])
        # Never reduce a chart label or enlarge it enough to substantially affect chart layout.
        if prop.get('sz', '').isdecimal():
            size = int(prop.get('sz')) / 100
            proposed = design['tick_pt']
            if size < proposed <= 1.15 * size:
                edits.set(prop, 'sz', str(round(proposed * 100)))
    for color in nodes(chart, './/c:majorGridlines/c:spPr/a:ln/a:solidFill/a:srgbClr | .//c:minorGridlines/c:spPr/a:ln/a:solidFill/a:srgbClr'):
        old = plain_color(color)
        if old and distances(old, design['grid'][1:]) <= 26:
            edits.set(color, 'val', design['grid'][1:].upper())


def decorate(deck, out, fallback, preferred=None, *, institution=None):
    deck, out = Path(deck).resolve(), Path(out).resolve()
    if deck.suffix.lower() != '.pptx' or out.suffix.lower() != '.pptx' or deck == out or out.exists():
        raise ValueError('Provide a PPTX and a new, different PPTX output path.')
    before_hash = sha(deck)
    presentation = Presentation(deck)
    names = [str(slide.part.partname).lstrip('/') for slide in presentation.slides]
    if not names:
        raise ValueError('Presentation has no slides.')
    canvas = (presentation.slide_width / EMU, presentation.slide_height / EMU)
    with ZipFile(deck) as original:
        entries = original.namelist()
        if len(set(entries)) != len(entries) or any(name.startswith('_xmlsignatures/') for name in entries):
            raise ValueError('Signed or duplicate-entry PPTX packages require a native editing workflow.')
        slides = {name: parse(original.read(name)) for name in names}
        inferred, margin = profile_from_slides(slides.values(), fallback)
        design = preferred if preferred is not None else inferred
        font(design['font'], 20)
        edits_by_part = {}
        inventory = []
        for number, (name, root) in enumerate(slides.items(), 1):
            edits = PartEdits(root)
            facts=({'protected_template_seed':True} if institution and number<=institution.get('seed_slides',0)
                   else format_slide(edits,design,margin,canvas,institutional=institution is not None))
            inventory.append({'slide':number,**facts,'property_edits':len(edits.operations)})
            edits_by_part[name] = edits
        charts = {}
        for name in entries:
            if CHART.fullmatch(name) and not institution:
                edits = PartEdits(parse(original.read(name)))
                if edits.root.tag == q('c:chartSpace'):
                    format_chart(edits, design)
                    edits_by_part[name] = edits
                    charts[name] = len(edits.operations)
        updates = {name: xml_bytes(edits.root) for name, edits in edits_by_part.items() if edits.operations}
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out.parent) as temp:
            candidate = Path(temp) / out.name
            with ZipFile(candidate, 'w') as archive:
                for entry in original.infolist():
                    archive.writestr(copy(entry), updates[entry.filename] if entry.filename in updates else original.read(entry))
            with ZipFile(candidate) as revised:
                if revised.namelist() != entries:
                    raise ValueError('The decorated deck has different package parts.')
                for name in entries:
                    before, after = original.read(name), revised.read(name)
                    if name in updates:
                        edits_by_part[name].check(before, after)
                    elif before != after:
                        raise ValueError(f'Unexpected change to a protected part: {name}')
            if sha(deck) != before_hash:
                raise ValueError('The input changed during formatting.')
            # Link without replacing an existing output, including one created during the operation.
            out.hardlink_to(candidate)
    return {'status': 'decorated' if updates else 'no_supported_format_changes',
            'original_sha256': before_hash, 'revised_sha256': sha(out), 'slide_count': len(names),
            'profile_source': 'supplied' if preferred else 'deck_derived', 'profile': design,
            'title_margin_inches': margin, 'changed_parts': sorted(updates), 'charts': charts, 'slides': inventory,
            'unchanged_parts': len(entries) - len(updates),
            'content_verification': 'Exact package verification outside recorded formatting attributes and native chart text styles.',
            'limitations': [
                'Theme-inherited slide text and chart extensions may require native PowerPoint editing.',
                'Text fit estimates are conservative. Grouped drawings, SmartArt, media, rich layouts and image pixels are retained.',
                'Position harmonization only applies to nearby title positions where geometry is available and a collision check passes.',
                'Animation markup, notes, relationships, chart data caches, and embedded source files remain in place.',
            ]}


def graphical_text(shape):
    """Explicit label styles for projection auditing of native graphics."""
    if shape.has_table:
        properties = nodes(shape._element, './/a:tbl//a:txBody/a:p/a:r/a:rPr')
    elif shape.has_chart:
        chart = shape.chart._element
        properties = nodes(chart, './/c:txPr/a:p/a:pPr/a:defRPr | .//c:title/c:tx/c:rich/a:p/a:r/a:rPr')
    else:
        return []
    rows = []
    for prop in properties:
        size = prop.get('sz', '')
        latin = prop.find(q('a:latin'))
        color = plain_color(prop.find(f'{q("a:solidFill")}/{q("a:srgbClr")}'))
        rows.append({'font': latin.get('typeface') if latin is not None else None,
                     'size_pt': int(size) / 100 if size.isdecimal() else None,
                     'color': '#' + color if color else None,
                     'bold': prop.get('b') in ('1', 'true')})
    return rows


def compare_pages(before, after):
    def text_pages(file):
        root = etree.parse(str(file), etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
        pages = []
        for page in root.findall('.//{*}page'):
            words = [''.join(word.itertext()) for word in page.findall('.//{*}word')]
            key = normalized(' '.join(words)).replace('\u00ad', '')
            counts = Counter(c for c in key if not c.isspace())
            numbers = Counter(re.findall(r'(?<!\w)[−-]?\d+(?:[.,/–-]\d+)*%?', key))
            pages.append((counts, numbers))
        return pages
    a, b = text_pages(before), text_pages(after)
    if len(a) != len(b):
        raise ValueError('Rendered before and after slide counts differ.')
    return [{'slide': n, 'status': 'same_rendered_characters' if x == y and nx == ny else 'review_render_text_difference',
             'removed_characters': sum((x-y).values()), 'added_characters': sum((y-x).values()),
             'numeric_token_counts_match': nx == ny}
            for n, ((x, nx), (y, ny)) in enumerate(zip(a, b), 1)]
