"""Byte-only intake checks. Does not execute PDF actions, fetch URLs or modify source files."""
from __future__ import annotations
from collections import Counter
from hashlib import sha256
from pathlib import PurePath
from threading import RLock
import re
import unicodedata as ud
from .formats import decode_text, media_header, office_pages, MEDIA, TEXT, OFFICE
from .identity import find_duplicates,identifiers
from .titles import pdf_titles,markdown_details,rank_titles

__all__=["inspect_document","find_duplicates"]
SCHEMA=1
_PDF_LOCK=RLock()
_MATH=re.compile(r"[∀-⋿⟀-⟿⨀-⫿𝔀-𝟿]|\\(?:frac|int|sum|mathbb|lim|alpha|beta|begin\{equation)\b|(?:[A-Za-z0-9)]\s*[=≔]\s*[A-Za-z0-9(])")
_UNFAMILIAR=re.compile(r"[\u0590-\u1fff]")
_INVALID=re.compile(r"[\ufffd\ud800-\udfff\ue000-\uf8ff\ufdd0-\ufdef]|(?:\(cid:\d+\))")
_SPACE=re.compile(r"\s+")
_CN=re.compile(r"[一-鿿]")
def _empty(data,name):
    return {"schema":SCHEMA,"status":"error","filename":name,"sha256":sha256(data).hexdigest(),
            "size":len(data),"format":None,"page_count":0,"title":None,"title_candidates":[],
            "doi":None,"arxiv":None,"arxiv_version":None,"identifiers":[],"quality":"unreadable",
            "page_quality":[],"needs_ocr":False,"ocr_pages":[],"page_fingerprints":[],"warnings":[],"error":None}

def _measure(text,n,coverage=0.,has_ink=None):
    folded=_SPACE.sub("",text)
    length=len(folded)
    flags=[]
    bad=len(_INVALID.findall(folded))
    cn=len(_CN.findall(folded))
    odd=_UNFAMILIAR.findall(folded)
    families={ord(c)//128 for c in odd}
    garbage=(cn>=3 and len(odd)>=3 and len(families)>=2 and len(odd)/max(1,length)>.018)
    math=len(_MATH.findall(text))>=3 or bool(re.search(r"\\frac\b|\\begin\{equation\}|\$\$.{1,}",text))
    if math:flags.append("formula")
    if coverage>=.72:flags.append("raster_background")
    if garbage:flags.append("mixed_script_glyphs")
    if bad:flags.append("unmapped_chars")
    route=False
    if not length:
        if has_ink is False and coverage<.08:
            state="blank"
        else:
            state="scan"
            if has_ink is False:flags.append("faint_scan_or_blank")
            route=True
    elif (length<45 and coverage>=.08) or (length<24 and has_ink) or (n==1 and length<145 and coverage>=.72):
        state="sparse"
        route=True
    elif garbage or (bad>=3 and bad/max(1,length)>.012):
        state="glyph"
        route=True
    elif coverage>=.72 and (length<70 or (bad>=2 and length<300)):
        state="sparse"
        route=True
    elif coverage>=.72:
        state="image_text"
    elif length<24:state="short"
    else:state="native"
    row={"page":n,"quality":state,"chars":length,"image_coverage":round(min(1.,coverage),3),
         "needs_ocr":route,"formula":math,"flags":flags}
    fp=sha256(ud.normalize("NFKC",folded).encode("utf8","replace")).hexdigest() if length>=100 and not route else None
    return row,fp

def _pdf_page(page,number):
    import pymupdf as pdf
    blocks=page.get_text("blocks",flags=pdf.TEXTFLAGS_BLOCKS|pdf.TEXT_PRESERVE_IMAGES)
    text="\n".join(b[4] for b in blocks if b[6]==0)
    w,h=page.cropbox.width,page.cropbox.height
    bounds=pdf.Rect(0,0,w,h)
    area=max(1,bounds.get_area())
    cover=min(1.,sum((pdf.Rect(b[:4]) & bounds).get_area()/area for b in blocks if b[6]==1))
    ink=None
    if len(_SPACE.sub("",text))<24:
        # No extracted text may mean a real blank, vector outlines or a scanned page.
        pix=page.get_pixmap(matrix=pdf.Matrix(240/max(1,w,h),240/max(1,w,h)),colorspace=pdf.csGRAY,alpha=False,annots=False)
        content=pix.samples
        dark=sum(count for val,count in Counter(content).items() if val<216)
        ink=dark>=max(12,len(content)*.0012)
    row,fp=_measure(text,number,cover,ink)
    return row,fp,text

def _markdown_bytes(data):
    return decode_text(data).replace("\r\r\n","\n").replace("\r\n","\n").replace("\r","\n")

def _inspect_pdf(data,result):
    import pymupdf as pdf
    if b"%%EOF" not in data[-8192:]:raise ValueError("missing_pdf_eof")
    with pdf.open(stream=data,filetype="pdf") as doc:
        if doc.needs_pass:raise ValueError("encrypted_pdf")
        if not doc.is_pdf or len(doc)<1:raise ValueError("empty_pdf")
        if doc.is_repaired:result["warnings"].append("pdf_repaired_in_memory")
        rows=result["page_quality"]
        result["page_count"]=len(doc)
        first=[]
        for i in range(len(doc)):
            try:
                row,fp,txt=_pdf_page(doc[i],i+1)
                if not i:
                    first=txt.splitlines()
                    if "first_page" in result:result["first_page"]=txt[:8000]
                if fp:result["page_fingerprints"].append(fp)
            except (RuntimeError,ValueError,IndexError,OverflowError,TypeError):
                row=dict(page=i+1,quality="error",chars=0,needs_ocr=True,formula=False,flags=["page_read_error"])
            rows.append(row)
        if all(r["quality"]=="error" for r in rows):raise ValueError("pdf_pages_unreadable")
        try:
            titles,toc=pdf_titles(doc)
        except (RuntimeError,ValueError,IndexError,OverflowError,TypeError):
            titles,toc=[],False
            result["warnings"].append("cover_layout_unreadable")
        if toc:result["warnings"].append("contents_first_page")
        if len(titles)>1 and titles[0]["source"]=="pdf_metadata" and .70<=titles[0]["confidence"]<.75:result["warnings"].append("title_disagreement")
        if rows[0]["quality"] in ("scan","error","blank","glyph"):result["warnings"].append("cover_requires_review")
        if len(rows)>=4 and sum("mixed_script_glyphs" in r["flags"] for r in rows)>=len(rows)*.30:
            result["warnings"].append("document_font_mapping_suspect")
            for row in rows:
                if row["quality"] not in ("blank","error") and not row["needs_ocr"]:
                    row["needs_ocr"]=True
                    row["flags"].append("document_font_mapping_suspect")
        return titles,dict(doc.metadata or {}),first

def inspect_document(data:bytes,filename:str,*,include_first_page:bool=False)->dict:
    """Analyze local bytes without writing them. OCR routing is advisory. Page numbers are one-based."""
    if not isinstance(data,(bytes,bytearray,memoryview)):raise TypeError("data must contain bytes")
    data=bytes(data)
    name=str(filename).replace("\\","/").split("/")[-1]
    suffix=PurePath(name).suffix.lower()
    result=_empty(data,name)
    if include_first_page:result["first_page"]=""
    warnings=result["warnings"]
    try:
        if not data:raise ValueError("empty_file")
        if re.search(rb"%PDF-\d\.\d",data[:1024]):
            result.update(format="pdf",media="pdf",page_unit="physical")
            if suffix!=".pdf":warnings.append("extension_mismatch")
            with _PDF_LOCK:
                choices,meta,first=_inspect_pdf(data,result)
        elif suffix[1:] in TEXT:
            kind=TEXT[suffix[1:]]
            result.update(format=kind,media="document",page_count=1,page_unit="logical")
            text=_markdown_bytes(data)
            if include_first_page:result["first_page"]=text[:8000]
            if kind=="md":
                choices,meta,first=markdown_details(text)
            else:
                choices,meta,first=[],{},text[:8000].splitlines()
                stem=PurePath(name).stem.strip()
                if stem:choices.append(dict(title=stem[:512],source="filename",page=None,confidence=.72))
            row,fp=_measure(text,1)
            row["quality"]="logical"
            row["needs_ocr"]=False
            result["page_quality"].append(row)
            if fp:result["page_fingerprints"].append(fp)
        elif suffix[1:] in OFFICE:
            kind=suffix[1:]
            pages,labels,alerts=office_pages(data,kind)
            warnings.extend(alerts)
            result.update(format=kind,media="document",page_count=len(pages),page_unit="logical",page_labels=labels)
            choices=[dict(title=PurePath(name).stem[:512],source="filename",page=None,confidence=.72)]
            meta,first={},pages[0][:8000].splitlines()
            if include_first_page:result["first_page"]=pages[0][:8000]
            for n,text in enumerate(pages,1):
                row,fp=_measure(text,n)
                row["quality"]="logical" if text.strip() else "missing_text"
                row["needs_ocr"]=not bool(text.strip())
                result["page_quality"].append(row)
                if fp:result["page_fingerprints"].append(fp)
        elif suffix[1:] in MEDIA:
            kind=suffix[1:]
            if not media_header(data, kind):raise ValueError("invalid_media_header")
            result.update(format=kind,media=MEDIA[kind],page_unit="logical",page_count=1)
            choices=[dict(title=PurePath(name).stem[:512],source="filename",page=None,confidence=.72)]
            meta,first={},[]
            row,_=_measure("",1)
            row.update(quality="transcription_required",needs_ocr=True)
            result["page_quality"].append(row)
            warnings.append("transcription_required")
        elif suffix==".pdf":
            result["format"]="pdf"
            raise ValueError("invalid_pdf_header")
        else:raise ValueError("unsupported_format")
    except UnicodeError:
        result["error"]="invalid_text_encoding"
        return result
    except ImportError:
        result["error"]="missing_pdf_reader"
        return result
    except Exception as exc:
        reason=str(exc)
        result["error"]=reason if isinstance(exc,ValueError) and re.fullmatch("[a-z_]+",reason) else "document_unreadable"
        return result
    ids,alerts=identifiers(meta,first,PurePath(name).stem)
    result.update(ids)
    warnings.extend(alerts)
    choices=rank_titles(choices,name)
    result["title_candidates"]=choices
    if choices:
        result["title"]=choices[0]["title"]
        if choices[0]["confidence"]<.70:warnings.append("title_requires_review")
        if re.search(r"\b[A-Z]{2,}l\b",result["title"]):warnings.append("possible_glyph_confusion")
    else:warnings.append("no_title")
    rows=result["page_quality"]
    ocr=[r["page"] for r in rows if r["needs_ocr"]]
    result["ocr_pages"]=ocr
    result["needs_ocr"]=bool(ocr)
    if ocr:warnings.append("needs_ocr")
    if any(r["quality"]=="error" for r in rows):warnings.append("page_read_error")
    if any(r["quality"]=="blank" for r in rows):warnings.append("blank_page")
    if any(r["formula"] for r in rows):warnings.append("verify_formulas_on_original")
    if any(r["quality"]=="image_text" for r in rows):warnings.append("existing_text_on_raster")
    issues=set(warnings)-{"verify_formulas_on_original","existing_text_on_raster","office_text_only","spreadsheet_raw_values_and_formulas"}
    result.update(quality="needs_ocr" if len(ocr)/max(len(rows),1)>=.65 else "mixed" if ocr or "blank_page" in warnings else "clean",
                  status="review" if issues else "ok")
    return result
