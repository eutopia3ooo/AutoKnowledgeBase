"""Conservative metadata, page typography, and Markdown title candidates."""
from __future__ import annotations
from collections import Counter
from difflib import SequenceMatcher
from pathlib import PurePath
import re
import unicodedata
from .identity import canonical,REF_HEADING

BLOCKED=re.compile(r"(?ix)^(?:\d+\s*[:.]?\s*|untitled(?:\s+document)?|document\d*|scan(?:ned\s+document)?|manuscript|(?:cover|title)\s+page|table\s+of\s+contents|contents|abstract|summary|references|bibliography|目\s*录|绪论|前言|序言|致谢|introduction|discussion|methods|highlights|letter|article(?:\s+in\s+press)?|research\s+(?:article|letter)|report|open\s+access|original\s+research|preprint|accepted\s+manuscript|supplementary\s+(?:information|materials)|research|index|science|nature|cell|neuron|review|articles?|page\s*\d+)[\s.:：]*$")
SKIP=re.compile(r"(?i)^(?:arxiv[:\s]|https?://|doi\b|©|copyright|fig(?:ure)?\s*[0-9]|table\s+[0-9]|chapter\s+\d|第.{1,5}[章节]|received[:\s]|accepted[:\s]|published[:\s]|university\s+of|school\s+of|department\s+of|supplementary\s+fig|published\s+as|submitted\s+to|correspondence\b|available\s+online|abstract[:\s]|contents\b|\d+(?:\.\d+)+\s)")
SUSPICIOUS=re.compile(r"(?i)(?:\.\.\.|\b(?:biorxiv|medrxiv)\s+preprint|www\.|https?://|@|10\.\d{4,}/|\.(pdf|docx?|tex|dvi)\s*$|\.{2,}\s*\d+$|(?:,?\s+\d{1,2}){5})")
def clean(value):
    value=unicodedata.normalize("NFKC",str(value or "")).replace("\u00ad","").replace("\u200b","").replace("\ufeff","")
    value=re.sub(r"(?<=\w)-\s+(?=\w)","-",value)
    return " ".join(value.split()).strip(" \x60*#\"'|,;:")

def plausible(t):
    if not 5<=len(t)<=315 or BLOCKED.match(t) or SKIP.match(t) or SUSPICIOUS.search(t):return False
    if re.match(r"(?i)^(?:microsoft\s+word|adobe\s+acrobat|(?:s?\d+|\w{1,6})_[a-z\d_-]+$|PII[:\s]|[a-f0-9]{16,})",t):return False
    if len(re.findall(r"[A-Za-z\u3400-\u9fff\u00c0-\u02ff]",t))<5:return False
    if len(re.findall(r"[†*‡✉]|,\d+|\d+,",t))>2 or t.count(",")>=5:return False
    if re.search(r"(?i)\b(?:ph\.?d\.?|corresponding\s+author|et al\.|and colleagues)\b",t):return False
    if len(t.split())<2 and len(re.findall("[一-鿿]",t))<4 and len(t)<11:return False
    return True

def _file_title(name):
    t=PurePath(name).stem
    t=re.sub(r"(?i)^(?:arxiv[:\s_-]*)?(?:\d{4}\.\d{4,5}(?:v\d+)?|\d{1,12})[ _-]+","",t)
    return clean(re.sub(r"[_]+"," ",t))

def _headings(page,number):
    import pymupdf as pdf
    flags=pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES
    obj=page.get_text("dict",flags=flags)
    width,height=obj["width"],obj["height"]
    lines=[]
    histogram=Counter()
    for block in obj["blocks"]:
        for line in block.get("lines",[]):
            if abs(line.get("dir",[1,0])[0])<.85:continue
            spans=[s for s in line["spans"] if s.get("text","").strip()]
            if not spans:continue
            t=clean("".join(s["text"] for s in line["spans"]))
            if not t:continue
            main=max(spans,key=lambda s:len(s["text"]))
            size=main.get("size",0.)
            if not .1<size<height:continue
            histogram[round(size*2)/2]+=len(t)
            x,y,xx,yy=line["bbox"]
            if y<height*.92:
                lines.append((y,x,yy,xx,size,t,main["flags"],main["font"]))
    if not lines:return [],False
    lines.sort()
    front=lines[:8]
    toc=any(re.match(r"(?i)^(?:table of contents|contents|目\s*录)$",t.strip()) for *_,t,f,ft in front)
    if toc:return [],True
    body=histogram.most_common(1)[0][0] or 10.
    # Join adjacent lines of comparable type. Keep unrelated columns and bylines separate.
    groups=[]
    merged=[]
    for line in lines[:235]:
        y,x,end,xx,size,t,flags,font=line
        if merged:
            a,b,c,d,e,f,g,h=merged[-1]
            if h==font and abs(a-y)<size*.18 and abs(e-size)<size*.13 and 0<=x-d<=size*1.25:
                merged[-1]=(a,b,max(c,end),xx,e,f+" "+t,g,h)
                continue
        merged.append(line)
    for y,x,end,xx,size,t,flags,font in merged:
        if re.match(r"^(?:BY\s+|By\s+[A-Z]\.\s*|From\s+the\s+(?:Department|Division)|UC .{1,35} Previously Published Works$)",t):continue
        if size<max(7.,body*.88) or BLOCKED.fullmatch(t) or SKIP.match(t) or REF_HEADING.match(t):continue
        last=None
        for group in reversed(groups[-14:]):
            close=-size*.62<=y-group["end"]<=size*.60 and abs(size-group["size"])<=size*.079
            aligned=abs(group["x"]-x)<size*1.5 or abs(group["mid"]-(xx+x)/2)<width*.115
            if close and aligned and len(group["lines"])<7 and group["font"]==font:
                last=group
                break
        if last:
            last["lines"].append(t)
            last["end"]=end
            continue
        groups.append(dict(lines=[t],x=x,y=y,end=end,mid=(x+xx)/2,size=size,flags=flags,font=font))
    out=[]
    labelled=[end for _,_,end,_,_,t,_,_ in merged if t.lower() in ("title","article title","题名","标题")]
    for g in groups:
        t=clean(" ".join(g["lines"]))
        if not plausible(t):continue
        size=g["size"]
        ratio=size/body
        relative=size/max(1,width)
        y=g["y"]/max(1,height)
        if relative<.015 and ratio<1.10:continue
        score=.43+min(.21,max(0,ratio-1)*.29)+min(.13,max(0,relative-.014)*8)
        score+=.07 if y<.40 else 0
        score+=.055 if g["flags"]&16 else 0
        score+=.05 if 24<=len(t)<=190 else 0
        score+=.03 if len(g["lines"])>1 else 0
        if len(t)<18 and len(re.findall("[一-鿿]",t))<4:score-=.18
        if y<.048 or size>height*.105:score-=.17
        if len(g["lines"])>5 or t.count(",")>=3:score-=.13
        if t.count(".")>4 or re.search(r"\b[A-Z]\.\s*[A-Z][a-z]+,",t):score-=.16
        if t.endswith(".") and size<=body*1.1:score-=.08
        if any(-1<=g["y"]-label<=2*size for label in labelled):score=max(score,.96)
        if number>1:score=min(.69,score-.12)
        out.append(dict(title=t,source="pdf_layout",page=number,confidence=round(max(.1,min(.97,score)),3)))
    return sorted(out,key=lambda x:-x["confidence"])[:5],False

def pdf_titles(doc):
    choices=[]
    meta=clean(doc.metadata.get("title"))
    if plausible(meta):choices.append(dict(title=meta,source="pdf_metadata",page=None,confidence=.78))
    page_one,toc=_headings(doc[0],1)
    choices.extend(page_one)
    if not page_one or page_one[0]["confidence"]<.64:
        for i in range(1,min(3,len(doc))):
            alt,_=_headings(doc[i],i+1)
            choices.extend(alt[:2])
            if alt and alt[0]["confidence"]>=.66:break
    if choices and choices[0]["source"]=="pdf_metadata":
        base=canonical(meta)
        if any(SequenceMatcher(None,base,canonical(x["title"]),autojunk=False).ratio()>=.985 for x in choices[1:]):
            choices[0]["confidence"]=.99
        elif page_one and re.match(r"^.{1,32}\s+\(\d{4}\)\s+",meta) and canonical(page_one[0]["title"]) in base:
            choices[0]["confidence"]=.56
            page_one[0]["confidence"]=.96
        elif page_one and page_one[0]["confidence"]>=.79:
            choices[0]["confidence"]=.72
    return choices,toc

def markdown_details(text):
    lines=text.splitlines()
    meta={}
    i=0
    if lines and lines[0].strip()=="---":
        close=next((j for j in range(1,min(len(lines),140)) if lines[j].strip() in ("---","...")),0)
        if close:
            for l in lines[1:close]:
                m=re.match(r'^([a-zA-Z][\w-]{0,40}):\s*(.{1,1400})$',l)
                if m:meta[m[1].strip().lower()]=m[2].strip(" \"'")
            i=close+1
    choices=[]
    t=clean(meta.get("title"))
    if plausible(t):choices.append(dict(title=t,source="markdown_front",page=1,confidence=.99))
    slices=[]
    fenced=False
    for j,line in enumerate(lines[i:i+95],i):
        if re.match(r'^\s*(?:\x60{3,}|~{3,})',line):
            fenced=not fenced
            continue
        if fenced:continue
        slices.append(line)
        heading=re.match(r"^#\s+(.+)",line)
        if heading or (j+1<len(lines) and re.match(r"^={3,}\s*$",lines[j+1])):
            title=clean(heading[1] if heading else line)
            if plausible(title):
                choices.append(dict(title=title,source="markdown_heading",page=1,confidence=.95))
                break
    return choices,meta,lines[i:i+55]

def rank_titles(choices,name):
    title=_file_title(name)
    if plausible(title):choices.append(dict(title=title,source="filename",page=None,confidence=.24))
    unique={}
    for row in sorted(choices,key=lambda c:-c["confidence"]):
        key=canonical(row["title"])
        if key and key not in unique:unique[key]=row
    return list(unique.values())[:6]
