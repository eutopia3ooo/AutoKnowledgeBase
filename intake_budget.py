"""Savings apply to repeated context, never to the first read or evidence of a claim."""
from __future__ import annotations

import re
from intake_lab.workbench import compact

# An uncertain abstention, substantive exception, or unusually structured page gets a second full read.
_RISK = re.compile(
    r"\b(?:limitations?|contradict\w*|unexpected\w*|in contrast|we (?:found|find|show|demonstrate|conclude)|"
    r"our (?:main )?(?:result|finding|contribution)s?|we (?:hypothesize|propose)|counterexample|contrary to|"
    r"fails? to|does not support|underestimate\w*|overestimate\w*|in conclusion)\b|"
    r"本文(?:发现|提出|证明)|我们(?:发现|证明|提出)|主要(?:贡献|结论)|反例|矛盾|与此相反|未能|局限|推翻|结论与讨论", re.I)
_UNCERTAIN = re.compile(r"疑点|不确定|难以|不清|不完整|截断|缺失|遗漏|看不清|待复|待核|存疑|核对原页|uncertain|incomplete|unsure|truncat", re.I)
_CUE = re.compile(r"\b(?:only|except|however|unlike|not|significant\w*|suggest\w*|increase\w*|"
                  r"reduc\w*|improv\w*|effect\w*|outperform\w*|model predicts)\b|然而|除非|表明|显著|优于|但是|限制|仅在",re.I)


# An exception can be lost between the three excerpts even if adjacent text looks routine.
_CONDITION = re.compile(
    r"\b(?:(?:only|solely|exclusively)\s+(?:if|when|depend\w*|under|applies|in\s+the\s+case)|"
    r"depend\w*\s+(?:only|solely|exclusively)|but\s+not\s+(?:on|in|for)|"
    r"not\s+(?:significant\w*|sufficient|necessary|observed)|no\s+(?:longer|significant|evidence|effect|difference))\b|"
    r"仅当|仅在|只取决于|不适用|无显著|未观察到|不显著|不足以|未发现",re.I)
_MECHANISM = re.compile(
    r"\b(?:key (?:idea|insight|mechanism)|(?:we|this (?:work|paper|study))\s+(?:develop|introduc|present|design)\w*|"
    r"(?:focuses|relies|is based)\s+on|operates by|underlying mechanism)\b|"
    r"主要机制|核心(?:思路|机制|方法)|关键在于|本文(?:设计|构建)|依赖于",re.I)
_COMPARISON = re.compile(
    r"(?:\b(?:however|yet|whereas|although|nevertheless|despite|instead|by\s+contrast|ablat\w*|"
    r"replac\w*|remov\w*|exclud\w*|counterfactual\w*|control\s+group|compared\s+(?:with|to)|rather\s+than)\b|"
    r"但|尽管|然而|相反|消融|移除|替换|对照组|相比|对比)[^。;!?]{0,250}\d\s*(?:[%％]|pp\b|倍|个百分点)",re.I)


def excerpts(text):
    """Verbatim head, tail and a central passage, with no ellipsis inside a quotation."""
    width = 192 if sum(ord(c)>0x2fff for c in text[:500])<80 else 112
    if len(text)<width*5 or _RISK.search(text):
        return []
    start=width
    end=len(text)-width
    centers=[m.start() for m in _CUE.finditer(text,start,end)]
    mid=min(centers,key=lambda p:abs(p-len(text)//2)) if centers else len(text)//2
    pos=min(end-width,max(start,mid-width//3))
    # Include signals crossing a cut, even if only the number or negation is hidden.
    for pattern in (_CONDITION, _COMPARISON, _MECHANISM):
        if any((m.start()<pos and m.end()>width) or (m.start()<end and m.end()>pos+width)
               for m in pattern.finditer(text)):
            return []
    return [text[:width],text[pos:pos+width],text[-width:]]


def gap_batches(blocks, *, balanced, budget=11200):
    """Group only compatible requests. Explicitly record which second reads saw excerpts."""
    payload, cost = [], 0
    for record in blocks:
        entry = dict(record)
        short = excerpts(entry['text']) if balanced and not _UNCERTAIN.search(entry['reason']) else []
        if short:
            entry = dict(id=entry['id'],page=entry['page'],excerpts=short)
        else:
            # Avoid anchoring the independent reviewer on the extractor's own assessment.
            entry.pop('reason',None)
            entry.pop('title',None)
        length=len(compact(entry))
        if payload and (cost+length>budget or len(payload)>=max(12,min(48,budget//900))):
            yield payload
            payload,cost=[],0
        payload.append(entry)
        cost+=length
    if payload:
        yield payload


def wire(task, data):
    """Remove duplicated fallback fields just before sending; retain canonical cache and proofs."""
    out = dict(data)
    if task=='extract' and data.get('blocks'):
        blocks = data['blocks']
        if len(blocks)==1 and data.get('text')==blocks[0]['text']:
            out.pop('text',None)
        if data.get('overview') and not data.get('correction'):
            # A short orientation accompanies each window. Selection still reads the full overview.
            out['overview']=[dict(page=o['page'],text=o['text'][:420 if o['page']==1 else 150])
                             for o in data['overview'] if not any(
                             o['page']==b['page'] and o['text'] in b['text'] for b in blocks)]
    if task=='review_batch' and len(data.get('proposals',()))==1:
        if data.get('proposal')=={k:v for k,v in data['proposals'][0].items() if k!='id'}:
            out.pop('proposal',None)
    return out
