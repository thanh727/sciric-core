"""Language and evidence-preserving preparation for APS Scientific Speech Engine."""
from decimal import Decimal
import hashlib
import json
import re
from pathlib import Path

from speech_numbers import spoken
from speech_context import discovered

ROOT = Path(__file__).parent
DIGITS = r'[+−-]?(?:\d+(?:[.,]\d+)*|[.,]\d+)'
SUPERSCRIPT = '⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺'
NUMBER = re.compile(rf'(?<![\w.,])(?P<value>{DIGITS})(?P<power>\^[+−-]?\d+|[{SUPERSCRIPT}]+)?(?:(?!\w|[.,]\d)|(?=(?:CFU/mL|[μµ]g/mL|mg/L|ng/μL)))')
PUNCTUATION = re.compile(r'(?<=[.!?…])\s+|\n\s*\n+')
INITIALISM = re.compile(r'(?:\b[A-Za-z]\.\s*){2,}$|\b(?:[A-HJ-Z]|Fig|Dr|Prof|vs|et al|No|e\.g|i\.e)\.$')
# Symbol names are presentation conventions. Units preserve their numerator and denominator.
UNITS = {
    'CFU/mL': ('đơn vị hình thành khuẩn lạc trên mi li lít', 'colony-forming units per milliliter'),
    'μg/mL': ('mi crô gam trên mi li lít', 'micrograms per milliliter'),
    'µg/mL': ('mi crô gam trên mi li lít', 'micrograms per milliliter'),
    'mg/L': ('mi li gam trên lít', 'milligrams per liter'),
    'ng/μL': ('na nô gam trên mi crô lít', 'nanograms per microliter'),
    '°C': ('độ xê', 'degrees Celsius'),
    '%': ('phần trăm', 'percent'),
}
SYMBOLS = {'=': ('bằng', 'equals'), '<': ('nhỏ hơn', 'less than'), '>': ('lớn hơn', 'greater than'),
           '≤': ('nhỏ hơn hoặc bằng', 'at most'), '≥': ('lớn hơn hoặc bằng', 'at least'),
           '±': ('cộng trừ', 'plus or minus'), '×': ('nhân', 'times'),
           'κ': ('kappa', 'kappa')}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def lexical_files(personal=None, project=None):
    """Read approved entries with precedence project, personal, domain, core."""
    profiles = [json.loads((ROOT/'speech-lexicon.json').read_text(encoding='utf-8'))]
    profiles.extend(personal_project for personal_project in (personal, project) if personal_project is not None)
    entries = {}
    for profile in profiles:
        if profile.get('schema') != 1 or not isinstance(profile.get('entries'), list):
            raise ValueError('Use pronunciation profile schema 1.')
        for entry in profile['entries']:
            if entry.get('status') != 'approved':
                continue
            required = ('term','context','language','pronunciation','source','version')
            if any(not isinstance(entry.get(key), str) or not entry[key].strip() for key in required):
                raise ValueError('Approved pronunciation entries need language, context, rationale and version.')
            if entry['context'] not in ('vi','en','any') or entry['language'] not in ('vi','en','la','same'):
                raise ValueError('Unsupported pronunciation language or sentence context.')
            term=entry['term'].strip()
            if NUMBER.search(term) or term.casefold() in {k.casefold() for k in (*UNITS,*SYMBOLS)}:
                raise ValueError('Pronunciation profiles cannot replace a scientific number, unit or operator.')
            numeric_words = set(('không một hai ba bốn tư năm sáu bảy tám chín mốt lăm mười mươi '
                                 'trăm nghìn ngàn triệu tỷ phẩy âm dương trên '
                                 'zero one two three four five six seven eight nine ten eleven twelve '
                                 'hundred thousand million billion point minus plus').split())
            if set(term.casefold().split()) <= numeric_words:
                raise ValueError('Pronunciation profiles cannot replace spoken numeric expressions.')
            if not isinstance(entry.get('backends', {}), dict) or any(
                    not isinstance(v,str) or not v.strip() or any(ch in v for ch in '\r\n')
                    for v in entry.get('backends',{}).values()):
                raise ValueError('Backend pronunciation forms must be nonempty single-line strings.')
            entries[(entry['term'].casefold(),entry['context'])] = entry
    return entries


def decimal_value(raw, language, conventions):
    token = raw.replace('−','-')
    sign = token[0] if token[0] in '+-' else ''
    text = token[len(sign):]
    if text.startswith(('.',',')):
        text='0'+text
    if not re.fullmatch(r'\d+(?:[.,]\d+)*', text):
        raise ValueError(f'Unsupported numeric expression {raw!r}.')
    pieces = re.split(r'[.,]',text)
    if len(pieces)==1:
        canonical = text
        if len(text) > 1 and text.startswith('0'):
            raise ValueError(f'Confirm whether {raw!r} is a number or an identifier.')
    else:
        dot, comma = text.rfind('.'), text.rfind(',')
        sep = '.' if dot > comma else ','
        if dot != -1 and comma != -1:
            integer, fraction = text.rsplit(sep,1)
            grouping = ',' if sep == '.' else '.'
            groups = integer.split(grouping)
            if not re.fullmatch(r'\d{1,3}',groups[0]) or any(len(g)!=3 or not g.isdecimal() for g in groups[1:]):
                raise ValueError(f'Invalid grouping in {raw!r}.')
            canonical = ''.join(groups)+'.'+fraction
        elif len(pieces)>2:
            if len(pieces[0])>3 or pieces[0]=='0' or any(len(g)!=3 for g in pieces[1:]):
                raise ValueError(f'Invalid grouping in {raw!r}.')
            canonical = ''.join(pieces)
        else:
            left,right=pieces
            decimal = left+'.'+right
            grouped = left+right
            if len(right)==3 and 1<=len(left)<=3 and left!='0':
                confirmed = conventions.get(raw)
                if confirmed not in (sign+decimal,sign+grouped):
                    raise ValueError(f'Ambiguous number {raw!r}. Confirm its canonical value against the approved source.')
                return confirmed
            canonical = decimal
    if len(canonical.split('.')[0])>12:
        raise ValueError(f'Number out of supported speech range: {raw!r}.')
    return sign+canonical


def number_words(canonical, language):
    value=Decimal(canonical)
    words=spoken(value, language)
    if canonical.startswith('-') and not value:
        return ('âm ' if language=='vi' else 'minus ')+words
    return ('dương ' if language=='vi' else 'plus ')+words if canonical.startswith('+') else words


def boundaries(text):
    start=0
    for match in PUNCTUATION.finditer(text):
        end=match.start()
        if '\n\n' not in match.group() and INITIALISM.search(text[start:end]):
            # A Latin genus abbreviation is followed by a lowercase species name.
            after=text[match.end():match.end()+1]
            trailing=text[start:end].rsplit(maxsplit=1)[-1]
            if len(trailing)>2 or after.islower():
                continue
        if text[start:end].strip():
            yield start,end
        start=match.end()
    if text[start:].strip():
        yield start,len(text)


def unit_plan(text, language, entries, conventions):
    offset=0
    spans=[]
    fields = {pair[0] for pair in entries if pair[1] in (language,'any')}
    terms = '|'.join(re.escape(t) for t in sorted(fields,key=lambda x:(-len(x),x))) or r'(?!)'
    unit_symbols = '|'.join(re.escape(t) for t in sorted(UNITS,key=len,reverse=True))
    symbol_group = ''.join(re.escape(s) for s in SYMBOLS)
    # Match compound units and registered scientific expressions before ordinary numbers.
    token = re.compile(
        rf'(?P<term>(?<!\w)(?:{terms})(?!\w))|(?P<unit>(?:{unit_symbols})(?!\w))|'
        rf'(?P<number>{NUMBER.pattern})|(?P<range>(?<=[\d{SUPERSCRIPT}])\s*[-–—]\s*(?=[+−-]?\d))|'
        rf'(?P<ratio>(?<=\d)\s*/\s*(?=\d))|(?P<symbol>[{symbol_group}])',
        re.IGNORECASE
    )
    english_quotes=[]
    if language=='vi':
        for quoted in re.finditer(r'[“"]([^”"]+)[”"]',text):
            anchors=set(re.findall(r'\b(?:the|what|does|how|which|data|show|can|did|this|these|to|is|do)\b',
                                   quoted[1].casefold()))
            if len(anchors)>=3 and re.fullmatch(r'[\x00-\x7f]+',quoted[1]):
                english_quotes.append((quoted.start(1),quoted.end(1)))
    for match in token.finditer(text):
        if offset<match.start():
            raw=text[offset:match.start()]
            spans.append({'kind':'text','raw':raw,'spoken':raw,'language':language})
        raw=match[0]
        kind=next(k for k in ('term','unit','number','range','ratio','symbol') if match[k] is not None)
        item={'kind':kind,'raw':raw,'language':language}
        if kind=='term':
            context='en' if any(a<=match.start()<b for a,b in english_quotes) else language
            term=entries.get((raw.casefold(),context)) or entries.get((raw.casefold(),'any'))
            if term is None:
                item.update(spoken=raw,language=context)
                spans.append(item)
                offset=match.end()
                continue
            item.update(spoken=raw if term['pronunciation']=='preserve' else term['pronunciation'],
                        language=language if term['language']=='same' else term['language'],entry=term)
        elif kind=='number':
            value=decimal_value(match['value'],language,conventions)
            translated=number_words(value,language)
            power=match['power']
            if power:
                normalized=power.lstrip('^').translate(str.maketrans(SUPERSCRIPT,'0123456789-+'))
                exponent=decimal_value(normalized,language,{})
                translated+=(' mũ ' if language=='vi' else ' to the power of ')+number_words(exponent,language)
                item['exponent']=exponent
            item.update(spoken=translated,value=value)
        elif kind=='unit':
            found=next(key for key in UNITS if key.casefold()==raw.casefold())
            item.update(spoken=UNITS[found][language=='en'],unit=found)
        elif kind=='range':
            item['spoken']='đến' if language=='vi' else 'to'
        elif kind=='ratio':
            item['spoken']='trên' if language=='vi' else 'out of'
        else:
            item['spoken']=SYMBOLS[raw.casefold()][language=='en']
        spans.append(item)
        offset=match.end()
    if offset<len(text):
        raw=text[offset:]
        spans.append({'kind':'text','raw':raw,'spoken':raw,'language':language})
    if ''.join(row['raw'] for row in spans)!=text:
        raise ValueError('Synthesis spans do not reconstruct the approved text.')
    return spans


def semantic_units(speech, limit=280):
    for start,end in boundaries(speech):
        while end-start>limit:
            cuts=[start+match.end() for match in re.finditer(r'[,;:]\s+', speech[start:end])
                  if limit//2<=match.end()<=limit]
            if not cuts:
                break
            cut=cuts[-1]
            yield start,cut
            start=cut
        yield start,end


def annotated_spans(text, planned, language, offset, annotations):
    analyzed=discovered(text,language)
    for item in annotations:
        if not offset<=item['start']<item['end']<=offset+len(text):
            continue
        start,end=item['start']-offset,item['end']-offset
        analyzed=[r for r in analyzed if r['end']<=start or r['start']>=end]
        analyzed.append({**item,'start':start,'end':end,'source':'Presenter Script context','confidence':'contextual'})
    output=[]
    cursor=0
    for span in planned:
        right=cursor+len(span['raw'])
        overlaps=[r for r in analyzed if r['start']<right and r['end']>cursor]
        if span['kind']=='text':
            cuts=sorted({cursor,right,*[max(cursor,min(right,r[k])) for r in overlaps for k in ('start','end')]})
        else:
            cuts=[cursor,right]
        for a,b in zip(cuts,cuts[1:]):
            raw=text[a:b]
            piece={**span,'start':offset+a,'end':offset+b,'raw':raw}
            if span['kind']=='text':
                piece['spoken']=raw
            match=next((r for r in overlaps if r['start']<=a and b<=r['end']),None)
            if match and span['kind'] in ('text','term'):
                # Approved pronunciation and case-specific acronyms maintain their lexical form.
                if span['kind']=='text' or match['category']=='homograph':
                    piece['language']=match['language']
                piece.update(category=match['category'],meaning=match['meaning'],
                             classification=match['source'],confidence=match['confidence'])
            else:
                defaults={'number':'numerical_value','unit':'measurement_unit','range':'statistical_expression',
                          'ratio':'statistical_expression','symbol':'mathematical_expression','term':'scientific_term'}
                piece.update(category=defaults.get(span['kind'],'vietnamese_text' if language=='vi' else 'english_text'),
                             classification='approved normalization',confidence='unambiguous_source')
            output.append(piece)
        cursor=right
    return output


def plan(speech, locale, entries, conventions=None, *, annotations=(), multilingual=True):
    language=locale.split('-')[0].lower()
    if language not in ('vi','en'):
        raise ValueError('APS-SSE supports Vietnamese and English presentation scripts.')
    result=[]
    for a,b in semantic_units(speech):
        text=speech[a:b]
        spans=unit_plan(text,language,entries,conventions or {})
        if multilingual:
            spans=annotated_spans(text,spans,language,a,annotations)
        result.append({'text':text,'start':a,'end':b,'language':language,'spans':spans})
    return result


def synthesis_text(unit, backend):
    words=[]
    for span in unit['spans']:
        raw=span['spoken']
        if span['kind']=='text':
            words.append(raw)
            continue
        if span.get('entry'):
            raw=span['entry'].get('backends',{}).get(backend,raw)
        words.append(' '+raw+' ')
    return re.sub(r'\s+([,.;:!?])',r'\1',' '.join(''.join(words).split()))
