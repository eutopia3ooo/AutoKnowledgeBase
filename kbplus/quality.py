"""Deterministic review leads. No scores can approve, edit, reject or suppress an item."""
from collections import Counter,defaultdict
import re,unicodedata
from .intake import part
from .evidence import safe_peek

def marks(claim):
    return ' '.join(unicodedata.normalize('NFKC',claim).casefold().split())
def conflict_leads(records):
    exact=defaultdict(list)
    amounts=defaultdict(list)
    directions=defaultdict(list)
    for r in records:
        text=marks(r.get('claim',''))
        if not text:continue
        exact[text].append(r)
        digits=re.sub(r'(?<![a-z])[+−-]?\d+(?:[.,]\d+)*','〔数〕',text)
        if digits!=text and len(text)>=10:amounts[digits].append(r)
        polarity=re.sub(r'增加|减少|上升|下降|升高|降低|增强|减弱|提高|抑制|促进|\bincreases?\b|\bdecreases?\b','〔方向〕',text)
        if polarity!=text and len(text)>=8:directions[polarity].append(r)
    out=[]
    for signal,buckets in [('文字重复',exact),('数字差异',amounts),('方向词差异',directions)]:
        for group in buckets.values():
            if len(group)<2 or signal!='文字重复' and len({marks(r['claim']) for r in group})==1:continue
            out.append(dict(signal=signal,count=len(group),examples=group[:5]))
    return out

def local_scan(meta):
    samples=meta.get('current_claims',{}).get('items',[])
    return dict(scope='当前草稿分页，不含其他页。',similar=conflict_leads(samples),
        pending_ocr=meta.get('identity',{}).get('ocr_pages',[]),
        gaps=meta.get('gaps',{}).get('total',0),mode_conflict=meta.get('mode_conflict',False),
        warning='未提炼、版次不明和文字差异只提供定位线索。可建议暂不拆点、补核或维持原状。')
