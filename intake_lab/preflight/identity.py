"""Local-only publication identifiers. Never consult a resolver or follow a link."""
from __future__ import annotations
from collections import Counter
from difflib import SequenceMatcher
import re
import unicodedata

DOI = re.compile(r"(?i)(?<![a-z0-9])10\.\d{4,9}/[-._;()/:a-z0-9+%]{2,}")
ARXIV = re.compile(r"(?i)(?<![\w])((?:\d{2}(?:0[1-9]|1[012])\.\d{4,5})|(?:[a-z][a-z.-]+/\d{2}(?:0[1-9]|1[012])\d{3}))(?:v([1-9]\d{0,5}))?(?!\d)")
REF_HEADING = re.compile(r"(?i)^\s*(?:[#>*\d.\- ]{0,12})(?:references?|bibliography|literature cited|works cited|参考文献|文献目录)\s*[:：.]?\s*$")
BODY = re.compile(r"(?i)^(?:[#\d.*\s]{0,12})(?:abstract|introduction|background|摘要|引言|方法|methods|related work)\b")
CITATION = re.compile(r"^\s*(?:\[\d+\]|\d{1,4}[.)]\s+|[A-Z][A-Za-z-]{2,},\s+[A-Z]\.)")
AUTHOR = re.compile(r"(?i)\b(?:et al\.?|cited in|available at|see also|retrieved from|adapted from|as reported by|references?|review of|comment on|reply to|this is a correction to)\b")
ARX_TAG = re.compile(r"(?i)(?:arxiv(?:\.org/(?:pdf|abs)/|[:\s.]+)|10\.48550/arxiv\.)\s*$")
DOI_TAG = re.compile(r"(?i)(?:https?://(?:dx\.)?doi\.org/|doi\s*[:：=/]?\s*)$")
STRIP = re.compile(r"[\W_]+", re.UNICODE)

def canonical(s):
    return STRIP.sub("",unicodedata.normalize("NFKC",str(s or "")).casefold())

def clean_doi(value):
    found=DOI.search(str(value or ""))
    if not found:return None
    v=found.group().lower().rstrip(".;,:")
    while v.endswith(")") and v.count(")")>v.count("("):v=v[:-1]
    return v if 8<=len(v)<=256 else None

def identifiers(meta,lines,filename):
    """Metadata fields must be explicit. Inline references are weak at best."""
    candidates={}
    def add(kind,value,source,confidence,version=None):
        if not value:return
        row={"kind":kind,"value":value,"source":source,"confidence":confidence}
        if version is not None:row["version"]=version
        key=kind,value,version
        if key not in candidates or candidates[key]["confidence"]<confidence:candidates[key]=row
    def inspect_line(line,source,base,explicit=False,filename_hint=False):
        text=unicodedata.normalize("NFKC",line).replace("\u200b","").replace("\xad","").strip()
        if not text or len(text)>1800:return
        if not explicit and (CITATION.match(text) or AUTHOR.search(text)):return
        for m in DOI.finditer(text):
            left=text[:m.start()].strip(" \t\"'\x60*_#()[]")
            if not explicit and not DOI_TAG.search(left) and left and len(left)>10:continue
            value=clean_doi(m.group())
            if not value:continue
            if value.startswith("10.48550/arxiv."):continue
            only=not left or bool(re.fullmatch(r"(?i)(?:doi[ :：]*|(?:https?://)?(?:dx\.)?doi\.org/)",left))
            special=bool(re.search(r"(?i)(bioRxiv|medRxiv|preprint doi|scientific reports|published online|cite this article|article doi|article number|preprint server|journal of|nature |volume \d+)",text))
            if not (explicit or only or special or len(left)<28 or filename_hint):continue
            add("doi",value,source,base if explicit or only or special else min(.70,base))
        for m in ARXIV.finditer(text.replace("_"," ")):
            left=text.replace("_"," ")[:m.start()].rstrip()
            tagged=bool(ARX_TAG.search(left))
            if not (tagged or filename_hint or (explicit and ("arxiv" in source or "arxiv" in left.lower()))):continue
            if len(left)>70 and not explicit:continue
            if not explicit and not filename_hint and re.search(r"(?i)(?:\bsee\b|\bcite\b|\bat\b|cf\.|prior work|earlier work|related|version of)",left):continue
            value=m[1].lower()
            add("arxiv",value,source,base if explicit or len(left)<44 else min(.70,base),int(m[2]) if m[2] else None)
    for key,raw in meta.items():
        value=str(raw or "").strip()
        if not value:continue
        if key in ("doi","arxiv","arxiv_id","arxiv-id"):
            inspect_line(value,"field:"+key,1.,True)
        elif key in ("subject","keywords","title","identifier","source","url"):
            if len(value)<=380:inspect_line(value,"metadata:"+key,.96,True)
    in_body=False
    for idx,raw in enumerate(lines):
        line=raw.strip()
        if REF_HEADING.match(line):break
        if BODY.match(line):in_body=True
        if not line:continue
        if in_body or idx>44:
            if not re.match(r"(?i)^(?:arxiv\s*:\s*.{4,60}v\d+|(?:biorxiv|medrxiv) preprint|(?:https?://(?:dx\.)?doi\.org/|doi\s*[:：]\s*)10\.)",line):continue
            if idx>8 and not re.match(r"(?i)^(?:arxiv|(?:biorxiv|medrxiv) preprint)",line):continue
        inspect_line(line,"front:"+str(idx+1),.91)
    inspect_line(filename,"filename",.30,filename_hint=True)
    candidates=sorted(candidates.values(),key=lambda x:(-x["confidence"],x["kind"],x["value"],-(x.get("version") or 0)))
    result={"doi":None,"arxiv":None,"arxiv_version":None,"identifiers":candidates[:24]}
    warnings=[]
    for kind in ("doi","arxiv"):
        approved=[x for x in candidates if x["kind"]==kind and x["confidence"]>=.8]
        if not approved:continue
        values={x["value"] for x in approved}
        if len(values)>1:
            warnings.append("conflicting_"+kind)
            continue
        result[kind]=approved[0]["value"]
        if kind=="arxiv":
            versions={x["version"] for x in approved if x.get("version")}
            if len(versions)==1:result["arxiv_version"]=versions.pop()
            elif len(versions)>1:warnings.append("conflicting_arxiv_version")
    for c in result["identifiers"]:
        c["accepted"]=c["confidence"]>=.8 and result[c["kind"]]==c["value"]
    return result,warnings

def _sha(row):
    val=str(row.get("sha256") or "").lower()
    return val if re.fullmatch("[a-f0-9]{64}",val) else None

def _article(row):
    found=ARXIV.search(str(row.get("arxiv") or ""))
    return found[1].lower() if found else None

def _title(row):
    return canonical(row.get("display_title") or row.get("title"))

def _useful_title(title):
    return (len(title)>=16 or len(re.findall("[一-鿿]",title))>=7) and not title.isdigit()

def _overlap(a,b):
    """Omit blank and short pages shared by unrelated documents."""
    aa=Counter(a.get("page_fingerprints") or [])
    bb=Counter(b.get("page_fingerprints") or [])
    if not aa or not bb:return 0,0.
    matched=sum((aa&bb).values())
    return matched,matched/max(sum(aa.values()),sum(bb.values()))

def find_duplicates(record,existing):
    """Only SHA-256 equality is an exact duplicate. Candidates require manual review."""
    digest=_sha(record)
    a_title=_title(record)
    doi,arxiv=clean_doi(record.get("doi")),_article(record)
    results=[]
    rows=existing.values() if isinstance(existing,dict) else existing
    for known in rows:
        if not isinstance(known,dict):continue
        other=_sha(known)
        sid=known.get("source_id") or other
        base={"source_id":sid,"sha256":other,"filename":known.get("filename","")}
        if digest and digest==other:
            results.append(dict(base,kind="exact",reasons=["sha256"],score=1.,requires_review=False))
            continue
        reason=[]
        confidence=0.
        doi2,arxiv2=clean_doi(known.get("doi")),_article(known)
        if doi and doi==doi2:
            reason.append("doi")
            confidence=.98
        if arxiv and arxiv==arxiv2:
            reason.append("arxiv")
            confidence=.98
            va,vb=record.get("arxiv_version"),known.get("arxiv_version")
            if va and vb and str(va)!=str(vb):reason.append("arxiv_version_changed")
        count,share=_overlap(record,known)
        if (count>=2 and share>=.55) or (count and share==1.):
            reason.append("shared_pages")
            confidence=max(confidence,.96)
        b_title=_title(known)
        similarity=None
        if _useful_title(a_title) and _useful_title(b_title) and min(len(a_title),len(b_title))>=.70*max(len(a_title),len(b_title)):
            matcher=SequenceMatcher(None,a_title,b_title,autojunk=False)
            if matcher.quick_ratio()>=.86:
                similarity=round(matcher.ratio(),4)
                if similarity>=.91 or (min(len(a_title),len(b_title))>=35 and similarity>=.875):
                    reason.append("title" if a_title==b_title else "near_title")
                    confidence=max(confidence,min(.91,similarity))
        if not reason:continue
        if (doi and doi2 and doi!=doi2) or (arxiv and arxiv2 and arxiv!=arxiv2):reason.append("identifier_conflict")
        if record.get("page_count") and known.get("page_count") and record["page_count"]!=known["page_count"]:
            reason.append("page_count_changed")
        results.append(dict(base,kind="candidate",reasons=reason,score=confidence,
                            title_similarity=similarity,shared_pages=count,requires_review=True))
    return sorted(results,key=lambda x:(-x["score"],str(x.get("source_id") or "")))
