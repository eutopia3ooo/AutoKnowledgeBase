"""Conservative bibliography gate. No storage, model, service or network dependencies.

Only 'skip_references' can bypass point extraction. ALWAYS archive the original bytes,
whole text and page provenance, including for bibliographies. 'review' must preserve
the text for inspection or normal extraction. Do not pass an auto-generated label
as a verified original title.
"""
from __future__ import annotations
import re
import unicodedata as ud

VERSION='1.1'
REF=re.compile(r'^(?:(?:[0-9]+(?:\.[0-9]+)*|[ivxlcdm]+)[.)、]?\s+)?(?:references|bibliography|works\s+cited|literature\s+cited|参考文献|引用文献|参考书目)\s*[.:：]?\s*$',re.I)
MD=re.compile(r'^\s*#{1,6}\s+(.+?)\s*#*\s*$')
TEX=re.compile(r'^\s*\\(?:sub)*section\*?\s*\{(.+?)\}\s*$')
HTML=re.compile(r'^\s*<h[1-6](?:\s[^>]*)?>(.*?)</h[1-6]>\s*$',re.I)
META=re.compile(r'^<!--\s*(?:page:\d+|block:[A-Za-z0-9_-]+(?:\s+page:\d+)?(?:\s+kind:([A-Za-z0-9_-]+))?)\s*-->$')
BODY=re.compile(r'^(?:\d+(?:\.\d+)*[.\s)、-]*)?(?:abstract|introduction|overview|background|related\s+work|discussion|results?|conclusions?|experiments?|methods?|materials?(?:\s+and\s+methods?)?|data\s+analysis|data\s+acquisition|supplementary\s+(?:methods|results|information)|appendix|proof|theorem|acknowledg(?:e)?ments?|author\s+contributions|funding|competing\s+interests?|additional\s+information|limitations?|figure\s+\d+|table\s+\d+|正文|摘要|引言|前言|方法|材料与方法|实验(?:结果|设计|方法)?|结果|讨论|结论|总结|致谢|附录|证明|定理|习题|例题|补充材料|数据分析)(?:\s*[:：.。-]|\s*$)',re.I)
PROSE=re.compile(r'\b(?:we|i)\s+(?:then\s+|also\s+|further\s+)?(?:measured|discuss|found|show(?:ed)?|observed?|evaluated?|performed?|tested?|use[ds]?|propose[d]?|compare[d]?|analysed?|analyzed?|present|argue|demonstrate[d]?|recommend|consider|assume|proceed|report(?:ed)?|derive[d]?|prove[d]?)\b|(?:本文(?:研究|分析|提出|采用|讨论|将)|我们(?:在|将|采用|发现|观察|提出|证明|建议)|结果表明|由此可见|综上所述|具体步骤|如下所示|可以得到|可得下式|需要注意)',re.I)
PREFIX=re.compile(r'^(?:[-*•‣]\s+)?(?:\[\s*\d+\s*\]\s*|\d{1,4}[.)、]\s+)?')
YEAR=re.compile(r'(?<!\d)(?:17|18|19|20)\d{2}[a-z]?(?!\d)',re.I)
ID=re.compile(r'(?i)(?:\bdoi\s*:\s*10\.\d{4,9}/|\b10\.\d{4,9}/\S+|\barxiv(?:\.org/abs/|\s*:\s*)\d{4}\.\d{4,5}|\bisbn[- :0-9]{10,}|\bpmid\s*:?\s*\d{5,})')
LOCATION=re.compile(r'(?i)(?:\b(?:pp?\.|vol\.|proc\.|proceedings\s+of|journal\s+of|arxiv\s+preprint|springer|elsevier|nature|science|university\s+press|icml|neurips|acl|iclr|cvpr)\b|(?:\d+\s*[-–—]\s*\d+)|(?:\d+\s*\(\s*\d+\s*\)\s*[:,])|(?:\b\d+\s*[:,]\s*\d+\b)|\[\s*[jmcdpr]\s*\]|出版社)')
AUTHOR=re.compile(r"(?:\bet\s+al\.|^[A-Z][\wÀ-ÖØ-öø-ÿ'’.-]+(?:\s+[A-Z][\wÀ-ÖØ-öø-ÿ'’.-]+){0,2},\s*[A-Z]\.|^[A-Z]\.(?:\s*[A-Z]\.)?\s+[A-Z][\w'’.-]+|^[A-Z][\w'’.-]+\s+[A-Z][\w'’.-]+(?:,|\.|\s+and\b)|^[一-鿿]{2,5}(?:\s*[、,]\s*[一-鿿]{2,5})*(?:等)?\s*[.。])")
CN=re.compile(r'[\u3400-\u9fff]')
LONG_RUN=re.compile(r'[.!?。！？;；\n]')
def _clean_title(s:str)->str:
    return ud.normalize('NFKC',s).strip().strip('*_').strip()
def _entry(line:str)->tuple[bool,bool,bool]:
    prefix=PREFIX.match(line).end()
    s=line[prefix:].strip()
    year=bool(YEAR.search(s));pid=bool(ID.search(s));location=bool(LOCATION.search(s))
    author=bool(AUTHOR.search(s[:150]))
    # Years and page-like numbers alone also occur in ordinary experimental results.
    # In numbered lists, require names or a persistent identifier as separate evidence.
    names=author or bool(prefix and line.count('.')+line.count(',')>=4 and
        (len(re.findall(r'\b[A-Z]\.',s))>=2 or len(re.findall(r'[A-Z][a-z]+',s))>=4))
    strong=(year and (author or pid or (location and names))) or (pid and (author or location))
    probable=strong or (author and (year or location)) or (pid and prefix>0)
    # Treat long narrative sentences and mixed prose as content even if they cite a DOI.
    # Bibliographic lists of names often have long lines but few words per sentence.
    prose=bool(PROSE.search(s)) or len(s)>520
    for chunk in LONG_RUN.split(s):
        if len(CN.findall(chunk))>=65 or len(re.findall(r"[A-Za-z]{2,}",chunk))>=30:
            prose=True;break
    if len(s)>=150 and not names:prose=True
    if not names and any(len(re.findall(r'[A-Za-z]{2,}',c))>=20 or len(CN.findall(c))>=45 for c in LONG_RUN.split(s)):
        prose=True
    if len(s)>=150 and not probable:prose=True
    if prefix==0 and not strong and len(s)>=80:prose=True
    return bool(strong),bool(probable),prose

def assess_section(text:str,title:str='')->dict:
    """Return action and reasons. skip_references only exempts automatic concept extraction."""
    if not isinstance(text,str) or not isinstance(title,str):raise TypeError('text and title must be strings')
    counts=dict(lines=0,reference_headings=0,body_headings=0,body_blocks=0,strong_entries=0,possible_entries=0,
                prose_lines=0,unclassified_lines=0,markers=0)
    reason=[]
    def result(action,*extra):
        return dict(action=action,reasons=list(dict.fromkeys(reason+list(extra))),metrics=counts,version=VERSION)
    if not text.strip():return result('review','empty_section')
    if len(text)>2_000_000:return result('review','oversize_section')
    heading=_clean_title(title)
    if heading:
        match=MD.fullmatch(heading)
        if match:heading=_clean_title(match[1])
        counts['reference_headings' if REF.fullmatch(heading) else 'body_headings']+=1
    before_heading=False;next_kind=None;previous=None
    for raw in text.splitlines():
        line=ud.normalize('NFKC',raw).strip()
        if not line:continue
        meta=META.fullmatch(line)
        if meta:
            counts['markers']+=1;next_kind=meta[1]
            if next_kind in {'figure_caption','table','formula','code','theorem','equation','image','figure'}:counts['body_blocks']+=1
            continue
        if len(line)>10000:return result('keep','very_long_line')
        if line.startswith(('$$','\x60\x60\x60','~~~')) or re.match(r'(?i)^<table(?:\s|>)',line):counts['body_blocks']+=1
        if previous and re.fullmatch(r'(?:={3,}|-{3,})',line):
            if not REF.fullmatch(_clean_title(previous)):counts['body_headings']+=1
            continue
        previous=line
        h=MD.fullmatch(line) or TEX.fullmatch(line) or HTML.fullmatch(line)
        label=_clean_title(h[1] if h else line)
        if REF.fullmatch(label):
            if counts['lines'] and not counts['reference_headings']:before_heading=True
            counts['reference_headings']+=1;next_kind=None
            continue
        if h or next_kind=='heading' or BODY.match(label):
            counts['body_headings']+=1;next_kind=None
            continue
        next_kind=None
        counts['lines']+=1
        strong,plausible,prose=_entry(line)
        counts['strong_entries']+=int(strong)
        counts['possible_entries']+=int(plausible)
        counts['prose_lines']+=int(prose)
        counts['unclassified_lines']+=int(not plausible)
    if counts['body_headings']:reason.append('non_reference_heading')
    if counts['body_blocks']:reason.append('substantive_block')
    if counts['prose_lines']:reason.append('narrative_or_long_text')
    if before_heading:reason.append('content_before_heading')
    if reason:return result('keep')
    if not counts['reference_headings']:
        return result('review' if counts['possible_entries']>=3 else 'keep','no_explicit_reference_heading')
    if counts['strong_entries']<3:reason.append('few_strong_entries')
    if counts['unclassified_lines']:reason.append('unclassified_text')
    if counts['strong_entries']<.85*counts['lines']:reason.append('insufficient_citation_density')
    if reason:return result('review')
    return result('skip_references','explicit_reference_heading','bibliography_only','archive_and_index_original')
