"""Language and scientific terminology planning keyed to the approved script."""
import re

# Established terms used in scientific talks. Unknown expressions can be annotated by
# the Presentation Director against the exact script and slide context.
TERMS = {
    'english_scientific_term': (
        'whole genome sequencing','whole-genome sequencing','antimicrobial resistance',
        'serotype','RNA-seq','RNA sequencing','single-cell RNA sequencing','transcriptomics',
        'proteomics','mass spectrometry','fold change','log fold change','differential expression',
        'principal component analysis','volcano plot','read depth','quality control','sequencing depth',
        'biological replicates','technical replicates','multiple testing','false discovery rate',
        'reference genome','genome assembly','data visualization','batch effect','batch effects',
        'library size','normalization','confidence interval','effect size','baseline','workflow',
        'heat map','heatmap','pathway enrichment','machine learning','random forest','XGBoost',
        'multilocus sequence typing','population genomics','polymerase chain reaction',
        'innate immunity','adaptive immunity','immune response','vaccine efficacy',
    ),
    'species_name': (
        'Homo sapiens','Escherichia coli','E. coli','Streptococcus suis','Helicobacter pylori',
    ),
    'gene_or_protein': ('BRCA1','TP53','GAPDH','ACTB'),
    'abbreviation': ('PCR','MIC','FICI','AUC','CI','FDR','PCA','DNA','RNA','mRNA','QC','16S','23S'),
    'loanword': ('slide','caption','video','micro','mô hình'),
}
TERM_TYPES={term.casefold():category for category,terms in TERMS.items() for term in terms}
ANNOTATION_TYPES=frozenset(TERMS)|{'proper_name','drug_name','scientific_nomenclature',
                                   'english_text','vietnamese_text','homograph'}


def context_annotations(config, report):
    if config is None:
        return {}
    if (not isinstance(config,dict) or config.get('schema')!=1
            or config.get('script_payload_sha256')!=report.get('script_payload_sha256')
            or not isinstance(config.get('segments'),dict)):
        raise ValueError('Context annotations must be bound to the exact Presenter Script.')
    source={f'{row["slide"]}.{i}':seg['speech'] for row in report['slides']
            for i,seg in enumerate(row['segments'],1)}
    annotations={}
    for key,rows in config['segments'].items():
        if key not in source or not isinstance(rows,list):
            raise ValueError('Context annotations must target an existing speech segment.')
        last=0
        for row in rows:
            if not isinstance(row,dict):
                raise ValueError('Context annotation must be an object.')
            start,end=row.get('start'),row.get('end')
            if (type(start) is not int or type(end) is not int or start<last or
                    not start<end<=len(source[key]) or row.get('text')!=source[key][start:end]
                    or row.get('language') not in ('vi','en','la') or row.get('category') not in ANNOTATION_TYPES
                    or not isinstance(row.get('meaning'),str) or not row['meaning'].strip()):
                raise ValueError('Context annotation has an invalid offset, source, category or meaning.')
            last=end
        annotations[key]=rows
    return annotations


def discovered(text,language):
    # Whole phrases take precedence over nested terms. Ordinary ASCII words are
    # retained in the surrounding language unless supported by lexical context.
    pattern='|'.join(re.escape(term) for term in sorted(TERM_TYPES,key=lambda term:-len(term)))
    pattern=pattern.replace(r'\ ',r'[\s-]+')
    rows=[]
    for match in re.finditer(rf'(?<!\w)(?:{pattern})(?!\w)',text,re.IGNORECASE):
        raw=match[0].casefold()
        category=TERM_TYPES.get(raw) or TERM_TYPES.get(re.sub(r'[\s-]+',' ',raw))
        if not category:
            continue
        intended='en' if category=='english_scientific_term' else 'la' if category=='species_name' else language
        rows.append({'start':match.start(),'end':match.end(),'category':category,'language':intended,
                     'meaning':match[0],'source':'core terminology','confidence':'lexical'})
    # The abbreviation is defined by its existing approved reading convention if present.
    for match in re.finditer(r'(?<!\w)do(?!\w)',text,re.IGNORECASE):
        if language=='en':
            intended='en'
        else:
            quote=re.search(r'[“"]([^”"]{4,})[”"]',text)
            inside=quote and quote.start(1)<=match.start()<quote.end(1)
            concepts=set(re.findall(r'\b(?:how|why|these|what|the|they|does|we|which|say|you|data|show)\b',
                                    quote[1].casefold())) if inside else set()
            intended='en' if len(concepts)>=3 else 'vi'
        rows.append({'start':match.start(),'end':match.end(),'category':'homograph','language':intended,
                     'meaning':('Vietnamese causal connective' if intended=='vi' else 'English verb or auxiliary'),
                     'source':'sentence context','confidence':'contextual'})
    return sorted(rows,key=lambda r:r['start'])
