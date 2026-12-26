"""Inspect and use approved institutional PowerPoint geometry and original package parts."""

from copy import deepcopy
import hashlib
from io import BytesIO
import math
import re
from pathlib import Path
import tempfile
from zipfile import ZipFile

from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Inches

from decoration import parse, xml_bytes
from director import required_text, safe_file, sha

EMU = 914400
WIDE = [40/3,7.5]
PACKAGE_EDITS = {'[Content_Types].xml','ppt/presentation.xml','ppt/_rels/presentation.xml.rels'}
CT_TEMPLATE = 'application/vnd.openxmlformats-officedocument.presentationml.template.main+xml'
CT_PRESENTATION = 'application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml'
NON_CONTENT = {PP_PLACEHOLDER.DATE,PP_PLACEHOLDER.FOOTER,PP_PLACEHOLDER.HEADER,PP_PLACEHOLDER.SLIDE_NUMBER}


def package(path):
    with ZipFile(path) as book:
        entries=[i for i in book.infolist() if not i.is_dir()]
        if len({i.filename for i in entries})!=len(entries):
            raise ValueError('Duplicate PowerPoint package parts require a verified native workflow.')
        files={i.filename:book.read(i) for i in entries}
    names=files.keys()
    if not PACKAGE_EDITS<=names:
        raise ValueError('Supply an Open XML PowerPoint PPTX or POTX.')
    if any(name.startswith('_xmlsignatures/') or name.endswith('vbaProject.bin') for name in names):
        raise ValueError('Use native PowerPoint for digitally signed or macro-enabled institutional files.')
    ct=parse(files['[Content_Types].xml'])
    main=next((item for item in ct if item.get('PartName')=='/ppt/presentation.xml'),None)
    kind=main.get('ContentType') if main is not None else None
    if kind not in (CT_TEMPLATE,CT_PRESENTATION):
        raise ValueError('Unsupported PowerPoint package type.')
    return files,kind


def open_native(files,kind):
    data=dict(files)
    if kind==CT_TEMPLATE:
        ct=parse(data['[Content_Types].xml'])
        next(item for item in ct if item.get('PartName')=='/ppt/presentation.xml').set('ContentType',CT_PRESENTATION)
        data['[Content_Types].xml']=xml_bytes(ct)
    buffer=BytesIO()
    with ZipFile(buffer,'w') as z:
        for name,body in data.items():
            z.writestr(name,body)
    buffer.seek(0)
    return Presentation(buffer)


def box(shape):
    raw=[shape.left,shape.top,shape.width,shape.height]
    if any(x is None for x in raw) or min(raw[2:])<=0:
        return None
    return [round(x/EMU,6) for x in raw]


def rect(raw,canvas):
    if not isinstance(raw,(tuple,list)) or len(raw)!=4 or any(type(v) not in (float,int) or not math.isfinite(v) for v in raw):
        raise ValueError('Use [left, top, width, height] in inches.')
    x,y,w,h=raw
    if min(x,y)<-.001 or min(w,h)<=0 or x+w>canvas[0]+.001 or y+h>canvas[1]+.001:
        raise ValueError('Institutional region is outside the slide canvas.')
    return list(raw)


def intersection(a,b):
    x=max(a[0],b[0]); y=max(a[1],b[1])
    w=min(a[0]+a[2],b[0]+b[2])-x; h=min(a[1]+a[3],b[1]+b[3])-y
    return [x,y,w,h] if min(w,h)>1e-5 else None


def contains(area,child):
    common=intersection(area,child)
    return bool(common and abs(child[2]*child[3]-common[2]*common[3])<.001)


def capacity(content,reserved):
    clipped=[part for b in reserved if (part:=intersection(content,b))]
    xs=sorted({content[0],content[0]+content[2],*(x for a in clipped for x in (a[0],a[0]+a[2]))})
    ys=sorted({content[1],content[1]+content[3],*(y for a in clipped for y in (a[1],a[1]+a[3]))})
    occupied=[]
    for a,b in zip(xs,xs[1:]):
        row=[]
        for c,d in zip(ys,ys[1:]):
            row.append(any(intersection([a,c,b-a,d-c],item) for item in clipped))
        occupied.append(row)
    free=0
    best=[0,0,0,0]
    for i,(a,b) in enumerate(zip(xs,xs[1:])):
        free+=sum((b-a)*(d-c) for j,(c,d) in enumerate(zip(ys,ys[1:])) if not occupied[i][j])
        allowed=[True]*(len(ys)-1)
        for k in range(i,len(xs)-1):
            allowed=[existing and not blocked for existing,blocked in zip(allowed,occupied[k],strict=True)]
            anchor=None
            for j,available in enumerate([*allowed,False]):
                if available and anchor is None:
                    anchor=j
                elif not available and anchor is not None:
                    candidate=[a,ys[anchor],xs[k+1]-a,ys[j]-ys[anchor]]
                    if candidate[2]*candidate[3]>best[2]*best[3]:
                        best=candidate
                    anchor=None
    return {'content_area_inches2':round(content[2]*content[3],4),
            'usable_area_inches2':round(free,4),
            'reserved_union_inches2':round(content[2]*content[3]-free,4),
            'largest_clear_box_inches':[round(x,5) for x in best],
            'meaning':'Geometric estimate. Verify rendered readability at the declared venue.'}


def shape_record(shape,scope):
    row={'id':f'{scope}:{shape.shape_id}','name':shape.name,'box_inches':box(shape),
         'shape_type':str(shape.shape_type),'rotated':bool(shape.rotation)}
    if shape.is_placeholder:
        row['placeholder']={'type':str(shape.placeholder_format.type),'index':shape.placeholder_format.idx}
    if shape.has_text_frame and shape.text.strip():
        row['text']=shape.text.strip()
    if shape.shape_type==MSO_SHAPE_TYPE.PICTURE:
        row['image_sha256']=hashlib.sha256(shape.image.blob).hexdigest()
    return row


def inspect(path):
    files,kind=package(path)
    deck=open_native(files,kind)
    size=[round(deck.slide_width/EMU,6),round(deck.slide_height/EMU,6)]
    layouts={}
    for master in deck.slide_masters:
        for layout in master.slide_layouts:
            key=str(layout.part.partname).removeprefix('/')
            master_key=str(master.part.partname).removeprefix('/')
            master_shapes=[shape_record(s,'master') for s in master.shapes]
            use_master=layout._element.get('showMasterSp') not in ('0','false')
            fixed=[s for s in [*(master_shapes if use_master else []),*(shape_record(s,'layout') for s in layout.shapes)]
                   if 'placeholder' not in s]
            titles=[shape_record(s,'layout') for s in layout.placeholders if s.placeholder_format.type in
                    (PP_PLACEHOLDER.TITLE,PP_PLACEHOLDER.CENTER_TITLE)]
            placeholders=[shape_record(s,'layout') for s in layout.placeholders]
            layouts[key]={'name':layout.name,'master':master_key,'title':titles[0] if len(titles)==1 else None,
                          'placeholders':placeholders,'fixed':fixed,'shows_master_shapes':use_master}
    themes={}
    for name,content in files.items():
        if name.startswith('ppt/theme/') and name.endswith('.xml'):
            theme=parse(content)
            themes[name]={
                'fonts':{x.getparent().tag.split('}')[-1]:x.get('typeface') for x in theme.xpath(
                    './/*[local-name()="majorFont" or local-name()="minorFont"]/*[local-name()="latin"]')},
                'colors':{x.tag.split('}')[-1]:x[0].get('val') or x[0].get('lastClr') for x in theme.xpath(
                    './/*[local-name()="clrScheme"]/*') if len(x)}
            }
    structural=[name for name in files if name.startswith(('ppt/slideMasters/','ppt/slideLayouts/','ppt/theme/'))]
    limits=['Template edit permissions require explicit confirmation.',
            'Grouped, rotated or unmeasurable fixed shapes require verified native placement.',
            'Automatic header/footer placeholder fields and layout-specific backgrounds require native review.']
    return {'source_sha256':sha(path),'format':'potx' if kind==CT_TEMPLATE else 'pptx','size_inches':size,
            'aspect_ratio':round(size[0]/size[1],5),'seed_slide_count':len(deck.slides),
            'layouts':layouts,'themes':themes,'structural_fingerprints':{
                name:hashlib.sha256(files[name]).hexdigest() for name in sorted(structural)},'limitations':limits}


def profile(workspace,rules):
    required_text(rules,'policy','event','confirmed_by')
    policy=rules['policy']
    if policy not in ('logo_required','flexible_template','mandatory_template') or rules.get('approval')!='confirmed':
        raise ValueError('Use an explicitly confirmed institutional branding policy.')
    unresolved=list(rules.get('unresolved',[]))
    fonts=rules.get('typography',{})
    if set(fonts)-{'font','title_pt','body_pt','label_pt','tick_pt','caption_pt','reference_pt',
                  'background','foreground','primary','secondary','grid'}:
        raise ValueError('Institutional typography must use APS design-profile fields.')
    for field,value in fonts.items():
        if field=='font':
            valid=isinstance(value,str) and bool(value.strip())
        elif field.endswith('_pt'):
            valid=type(value) in (float,int) and 8<=value<=60
        else:
            valid=isinstance(value,str) and re.fullmatch(r'#[0-9A-Fa-f]{6}',value)
        if not valid:
            raise ValueError(f'Invalid approved institutional typography or color field: {field}')
    assets=[]
    for row in rules.get('logos',[]):
        required_text(row,'path','alt')
        file=safe_file(workspace,row['path'])
        with Image.open(file) as image:
            if image.format not in ('PNG','JPEG'):
                raise ValueError('Use an authorized PNG or JPEG logo.')
            dims=list(image.size)
        assets.append({**row,'sha256':sha(file),'pixel_size':dims})
    result={'version':1,'policy':policy,'approval':'confirmed','event':rules['event'],
            'confirmed_by':rules['confirmed_by'],'unresolved':unresolved,'typography':fonts,
            'required_attribution':rules.get('required_attribution',[]),'assets':assets,
            'permitted_adaptations':{'edit_native_title_placeholder':True,'add_content_to_approved_regions':True,
                                      'edit_masters_layouts_or_protected_branding':False}}
    if any(not isinstance(x,str) or not x.strip() for x in result['required_attribution']):
        raise ValueError('Required attribution must be explicit visible text.')
    if policy=='logo_required':
        if rules.get('template') or not assets:
            raise ValueError('Logo-only policy needs approved logos and their placement.')
        reserved=[]
        for row in assets:
            bx=rect(row['box'],WIDE)
            if not math.isclose(bx[2]/bx[3],row['pixel_size'][0]/row['pixel_size'][1],rel_tol=.01):
                raise ValueError('Preserve the authorized logo aspect ratio.')
            padding=row.get('clear_space',0)
            if type(padding) not in (int,float) or not math.isfinite(padding) or padding<0:
                raise ValueError('Logo clear space must be a finite nonnegative distance.')
            x,y,w,h=bx
            clear=rect([x-padding,y-padding,w+2*padding,h+2*padding],WIDE)
            if any(intersection(clear,other['box']) for other in reserved):
                raise ValueError('Logo clear-space regions overlap.')
            reserved.append({'box':clear,'reason':row['alt']})
        content=rect(rules.get('content_area',[0,0,*WIDE]),WIDE)
        result.update(canvas=WIDE,layouts={'logo':{'content':content,'reserved':reserved}},
                      capacity={'logo':capacity(content,[r['box'] for r in reserved])})
        return result
    required_text(rules,'template')
    source=safe_file(workspace,rules['template'])
    inventory=inspect(source)
    if inventory['seed_slide_count'] and rules.get('seed_slides')!='retain':
        raise ValueError('Confirm retention of existing template slides or supply a layout-only template.')
    if not rules.get('layouts'):
        raise ValueError('Approve the institutional layouts and content areas before producing slides.')
    canvas=inventory['size_inches']
    layouts={}
    for key,review in rules['layouts'].items():
        item=inventory['layouts'].get(key)
        if not item or not item['title'] or not item['title']['box_inches'] or item['title']['rotated']:
            raise ValueError('Approve a layout with one measurable native title, or use verified native PowerPoint placement.')
        title=item['title']['box_inches']
        rect(title,canvas)
        content=rect(review['content_area'],canvas)
        reserved=[]
        background=review.get('approved_background_shapes',[])
        known={row['id'] for row in item['fixed']}
        if not set(background)<=known:
            raise ValueError('Approved background IDs must exist on the selected original master or layout.')
        for row in item['fixed']:
            if row['id'] in background:
                continue
            if row['shape_type']==str(MSO_SHAPE_TYPE.GROUP) or row['rotated'] or not row['box_inches']:
                raise ValueError(f'Fixed shape {row["name"]!r} needs native placement or an explicitly approved background.')
            visible=intersection([0,0,*canvas],row['box_inches'])
            if visible:
                reserved.append({'box':visible,'reason':row['name']})
        for row in review.get('protected_regions',[]):
            required_text(row,'reason')
            reserved.append({'box':rect(row['box'],canvas),'reason':row['reason']})
        if any(intersection(title,row['box']) for row in reserved):
            raise ValueError('The native title intersects protected artwork. Select a compatible original layout.')
        available={r.get('image_sha256') for r in item['fixed']}
        if any(row['sha256'] not in available for row in assets):
            raise ValueError('The approved logo is not embedded as fixed artwork in this layout or visible master.')
        layouts[key]={'content':content,'title':title,'reserved':reserved,'background':background,
                      'name':item['name'],'master':item['master']}
    result.update(template=rules['template'],template_sha256=inventory['source_sha256'],
                  template_format=inventory['format'],canvas=canvas,layouts=layouts,
                  seed_slides=inventory['seed_slide_count'],
                  structural_fingerprints=inventory['structural_fingerprints'],
                  capacity={key:capacity(val['content'],[r['box'] for r in val['reserved']]+[val['title']])
                            for key,val in layouts.items()})
    return result


def applicable(workspace,record,event,policy=None):
    if (record.get('version')!=1 or record.get('approval')!='confirmed' or record.get('event')!=event
            or (policy and policy!=record.get('policy'))):
        raise ValueError('Confirm that the institutional profile applies to this event and branding policy.')
    if record['policy'] not in ('logo_required','flexible_template','mandatory_template'):
        raise ValueError('Unknown institutional policy.')
    for item in record['assets']:
        if sha(safe_file(workspace,item['path']))!=item['sha256']:
            raise ValueError('An approved institutional logo changed.')
    if 'template' in record and sha(safe_file(workspace,record['template']))!=record['template_sha256']:
        raise ValueError('The approved institutional template changed.')
    return record


def effective(personal,record):
    if record['unresolved']:
        raise ValueError('Resolve institutional restrictions before composing slides.')
    return {**personal,**record['typography']}


def constrain(spec,record):
    selected=[]
    for slide in spec['slides']:
        key=slide.get('institutional_layout','logo' if record['policy']=='logo_required' else None)
        if key not in record['layouts']:
            raise ValueError('Specify an approved institutional layout on each slide.')
        layout=record['layouts'][key]
        protected=[r['box'] for r in layout['reserved']]
        titles=[block for block in slide['blocks'] if block.get('role')=='title']
        if len(titles)!=1:
            raise ValueError('Use exactly one title in the branded layout.')
        native=layout.get('title')
        if native:
            title=titles[0]
            title.update(dict(zip(('x','y','w','h'),native,strict=True)))
        for block in slide['blocks']:
            b=rect([block[f] for f in ('x','y','w','h')],record['canvas'])
            if any(intersection(b,p) for p in protected):
                raise ValueError('A block intersects protected branding. Split the content or select a compatible layout.')
            if block.get('role')!='title' or not native:
                if not contains(layout['content'],b):
                    raise ValueError('A block exceeds the approved content area. Split content or use another approved layout.')
        for note in slide.get('annotations',[]):
            if note.get('box'):
                b=rect([note['box'][f] for f in ('x','y','w','h')],record['canvas'])
                if not contains(layout['content'],b) or any(intersection(b,p) for p in protected):
                    raise ValueError('An annotation exceeds the usable institutional area.')
        selected.append(key)
    return selected


def promote_relationships(element,source,target):
    namespace='{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
    mapped={}
    for node in element.iter():
        for name,value in list(node.attrib.items()):
            if not name.startswith(namespace):
                continue
            if value not in mapped:
                relationship=source.rels[value]
                if relationship.is_external and relationship.reltype==RT.HYPERLINK:
                    mapped[value]=target.relate_to(relationship.target_ref,RT.HYPERLINK,is_external=True)
                elif not relationship.is_external and relationship.reltype==RT.IMAGE:
                    _,mapped[value]=target.get_or_add_image_part(BytesIO(relationship.target_part.blob))
                else:
                    raise ValueError('Use native PowerPoint to transfer a donor chart, embedded object, internal link or media.')
            node.set(name,mapped[value])


def append_slides(base,donor,selected):
    layouts={str(layout.part.partname).removeprefix('/'):layout
             for master in base.slide_masters for layout in master.slide_layouts}
    for source,key in zip(donor.slides,selected,strict=True):
        if source._element.find(qn('p:timing')) is not None:
            raise ValueError('Use native PowerPoint to transfer authored animations or build APS progressive states.')
        target=base.slides.add_slide(layouts[key])
        title=target.shapes.title
        for shape in list(target.placeholders):
            if shape.shape_id!=title.shape_id:
                shape._element.getparent().remove(shape._element)
        title_candidates=[shape for shape in source.shapes if shape.name=='APS:text:title' and shape.has_text_frame]
        if len(title_candidates)!=1:
            raise ValueError('The authored slide must have one APS title.')
        source_title=title_candidates[0]
        title.name=source_title.name
        body=deepcopy(source_title._element.find(qn('p:txBody')))
        promote_relationships(body,source.part,target.part)
        old=title._element.find(qn('p:txBody'))
        title._element.replace(old,body)
        for shape in source.shapes:
            if shape.shape_id==source_title.shape_id:
                continue
            node=deepcopy(shape._element)
            promote_relationships(node,source.part,target.part)
            for props in node.iter(qn('p:cNvPr')):
                props.set('id',str(target.shapes._next_shape_id))
            target.shapes._spTree.insert_element_before(node,'p:extLst')
        if source.has_notes_slide and source.notes_slide.notes_text_frame is not None:
            target.notes_slide.notes_text_frame.text=source.notes_slide.notes_text_frame.text


def new_members(original,generated,kind):
    delta={name:data for name,data in generated.items() if name not in original}
    binary=[name for name in original if name in generated and name.startswith(('ppt/media/','ppt/embeddings/'))]
    if any(original[name]!=generated[name] for name in binary):
        raise ValueError('A native media or workbook part name collides with template content.')
    # Keep the original presentation and add only the relationships and slide IDs created for the appended slides.
    for name in PACKAGE_EDITS:
        before=parse(original[name])
        after=parse(generated[name])
        if name=='ppt/presentation.xml':
            incoming=after.find(qn('p:sldIdLst'))
            existing=before.find(qn('p:sldIdLst'))
            if incoming is not None:
                if existing is None:
                    existing=etree.Element(qn('p:sldIdLst'))
                    position=next((i for i,node in enumerate(before)
                                   if node.tag not in {qn('p:sldMasterIdLst'),qn('p:notesMasterIdLst'),qn('p:handoutMasterIdLst')}),len(before))
                    before.insert(position,existing)
                seen={el.get(qn('r:id')) for el in existing}
                for item in incoming:
                    if item.get(qn('r:id')) not in seen:
                        existing.append(deepcopy(item))
            if before.find(qn('p:notesMasterIdLst')) is None:
                rels=parse(generated['ppt/_rels/presentation.xml.rels'])
                note=next((node for node in rels if node.get('Type')==RT.NOTES_MASTER),None)
                if note is not None:
                    notes=etree.Element(qn('p:notesMasterIdLst'))
                    etree.SubElement(notes,qn('p:notesMasterId'),{qn('r:id'):note.get('Id')})
                    index=next((i for i,node in enumerate(before) if node.tag!=qn('p:sldMasterIdLst')),len(before))
                    before.insert(index,notes)
        else:
            identity=lambda el: el.get('Id') if name.endswith('.rels') else el.get('PartName') or el.get('Extension')
            current={identity(el):el for el in before}
            for el in after:
                key=identity(el)
                if key not in current:
                    before.append(deepcopy(el))
                elif name.endswith('.rels') and dict(el.attrib)!=dict(current[key].attrib):
                    raise ValueError('A presentation relationship changed during template composition.')
            if name=='[Content_Types].xml' and kind==CT_TEMPLATE:
                current['/ppt/presentation.xml'].set('ContentType',CT_PRESENTATION)
        delta[name]=xml_bytes(before)
    return {**original,**delta}


def compose(workspace,donor_path,record,selected,out):
    donor=Presentation(donor_path)
    if record['policy']=='logo_required':
        for slide in donor.slides:
            for approved in record['assets']:
                picture=slide.shapes.add_picture(str(safe_file(workspace,approved['path'])),
                                                *(Inches(x) for x in approved['box']))
                picture.name='APS:brand:'+approved['sha256']
                picture._element.xpath('.//p:cNvPr')[0].set('descr',approved['alt'])
        authored=donor
        original=None
    else:
        source=safe_file(workspace,record['template'])
        original,kind=package(source)
        authored=open_native(original,kind)
        append_slides(authored,donor,selected)
        inventory=inspect(source)['layouts']
    for index,slide in enumerate(list(authored.slides)[record.get('seed_slides',0):]):
        text='\n'.join(s.text for s in slide.shapes if s.has_text_frame)
        if original:
            text+='\n'+'\n'.join(x.get('text','') for x in inventory[selected[index]]['fixed'])
        for attribution in record['required_attribution']:
            if attribution not in text:
                raise ValueError(f'The required visible attribution is missing: {attribution}')
    with tempfile.TemporaryDirectory(dir=Path(out).parent) as scratch:
        stage=Path(scratch)/'working.pptx'
        authored.save(stage)
        if original:
            generated,_=package(stage)
            merged=new_members(original,generated,kind)
            with ZipFile(stage,'w') as target:
                for name,data in merged.items():
                    target.writestr(name,data)
        report=audit(workspace,stage,record,selected)
        Path(out).hardlink_to(stage)
    return report


def audit_slide_geometry(slide,layout,canvas):
    protected=[row['box'] for row in layout['reserved']]
    title=slide.shapes.title
    for shape in slide.shapes:
        if shape.name.startswith('APS:brand:'):
            continue
        bounds=box(shape)
        if not bounds:
            raise ValueError('Verify unsupported authored geometry in native PowerPoint.')
        rect(bounds,canvas)
        if any(intersection(bounds,b) for b in protected):
            raise ValueError('Authored geometry intersects protected institutional artwork.')
        if title is not None and shape.shape_id==title.shape_id and layout.get('title'):
            if any(abs(a-b)>.002 for a,b in zip(bounds,layout['title'],strict=True)):
                raise ValueError('The native title moved beyond the approved template position.')
        elif not contains(layout['content'],bounds):
            raise ValueError('Authored geometry moved outside the approved institutional content area.')


def audit(workspace,deck_path,record,selected=()):
    doc=Presentation(deck_path)
    expected=record['canvas']
    actual=[doc.slide_width/EMU,doc.slide_height/EMU]
    if not all(math.isclose(a,b,abs_tol=.001) for a,b in zip(actual,expected,strict=True)):
        raise ValueError('The final canvas differs from the approved institutional canvas.')
    if record['policy']=='logo_required':
        slides=[]
        for number,slide in enumerate(doc.slides,1):
            verified=[]
            for approved in record['assets']:
                matches=[picture for picture in slide.shapes if picture.shape_type==MSO_SHAPE_TYPE.PICTURE
                         and picture.name=='APS:brand:'+approved['sha256']]
                if (len(matches)!=1 or hashlib.sha256(matches[0].image.blob).hexdigest()!=approved['sha256'] or
                        any(abs(a-b)>.001 for a,b in zip(box(matches[0]),approved['box'],strict=True)) or
                        matches[0]._element.xpath('.//p:cNvPr')[0].get('descr')!=approved['alt']):
                    raise ValueError('The final deck is missing a required logo or changed its placement or image.')
                verified.append(approved['sha256'])
            audit_slide_geometry(slide,record['layouts']['logo'],expected)
            slides.append({'slide':number,'logos':verified})
        return {'status':'verified','policy':record['policy'],'slides':slides,'capacity':record['capacity']}
    original,kind=package(safe_file(workspace,record['template']))
    final,final_kind=package(deck_path)
    mismatched=[name for name in original.keys()-PACKAGE_EDITS if final.get(name)!=original[name]]
    if final_kind!=CT_PRESENTATION or mismatched:
        raise ValueError(f'Protected institutional package parts differ: {mismatched[:5]}')
    key='ppt/_rels/presentation.xml.rels'
    relations=lambda body: {row.get('Id'):dict(row.attrib) for row in parse(body)}
    before_relations=relations(original[key])
    final_relations=relations(final[key])
    if any(final_relations.get(rid)!=value for rid,value in before_relations.items()):
        raise ValueError('An original institutional presentation relationship changed.')
    base=open_native(original,kind)
    if [str(m.part.partname) for m in doc.slide_masters]!=[str(m.part.partname) for m in base.slide_masters]:
        raise ValueError('Original institutional master order changed.')
    slides=list(doc.slides)
    source_slides=list(base.slides)
    if [s.slide_id for s in slides[:len(source_slides)]]!=[s.slide_id for s in source_slides]:
        raise ValueError('Original template slide order changed.')
    used=[str(s.slide_layout.part.partname).removeprefix('/') for s in slides[len(source_slides):]]
    if (selected and list(selected)!=used) or any(key not in record['layouts'] for key in used):
        raise ValueError('An authored slide uses a layout outside the approved set.')
    if any(s.shapes.title is None for s in slides[len(source_slides):]):
        raise ValueError('An authored slide lost its native institutional title placeholder.')
    for slide,key in zip(slides[len(source_slides):],used,strict=True):
        if (slide._element.get('showMasterSp') in ('0','false')
                or slide._element.find(f'{qn("p:cSld")}/{qn("p:bg")}') is not None):
            raise ValueError('An authored slide hides or overrides original template artwork.')
        audit_slide_geometry(slide,record['layouts'][key],expected)
    return {'status':'verified','policy':record['policy'],'template_sha256':record['template_sha256'],
            'protected_parts':len(original.keys()-PACKAGE_EDITS),'protected_structural_parts':len(record['structural_fingerprints']),
            'original_slides_preserved':len(source_slides),'authored_layouts':used,'capacity':record['capacity']}
