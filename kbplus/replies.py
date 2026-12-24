"""Interpret optional view hints, never model-supplied commands, facts or privileges."""
from __future__ import annotations
import json,re
from .evidence import strings,as_list
from kb4.archive import compact

def _unique(pairs):
    obj={}
    for k,v in pairs:
        if k in obj:raise ValueError("重复字段")
        obj[k]=v
    return obj

def parse_reply(raw):
    """Unfamiliar JSON, malformed structured hints and free text all have a lossless path."""
    if not isinstance(raw,str):return raw,''
    s=raw.strip()
    if not s:raise ValueError('回复为空。可以明确写暂不处理或请求补充资料。')
    fenced=re.fullmatch(r'~~~(?:json)?\s*(.+?)\s*~~~|```(?:json)?\s*(.+?)\s*```',s,flags=re.I|re.S)
    if fenced:s=fenced.group(1) or fenced.group(2)
    if not s.startswith(('{','[')):return raw,''
    try:
        value=json.loads(s,object_pairs_hook=_unique)
        compact(value).encode()
        return value,''
    except (ValueError,UnicodeError,RecursionError,OverflowError):
        return raw,'结构未能唯一解析，整份按原文保留。'
def groups(raw,task,*,is_point=lambda key:False):
    value,warn=parse_reply(raw)
    def matches(x):
        if not isinstance(x,dict):return True
        if 'task_id' in x and x['task_id']!=task['id']:return False
        for field in ('id','task'):
            addr=x.get(field)
            if isinstance(addr,str) and re.fullmatch(r'[a-fA-F0-9]{32}',addr) and addr.lower()!=task['id']:
                if field=='id' and is_point(addr.lower()):continue
                return False
        return True
    proposals=value.get('suggestions') if isinstance(value,dict) else value
    if not isinstance(proposals,list) or not proposals:proposals=[value]
    index={r['key']:r['ref'] for r in task['references']}
    for part in proposals:
        alerts=[warn] if warn else []
        if not matches(value) or not matches(part):
            alerts.append("回包声明的任务编号不符，仅保存原文，不生成入口。")
            yield dict(action='note',text=part if isinstance(part,str) else compact(part),
                       tags=[],refs=[],notes=alerts,extra={})
            continue
        d=part if isinstance(part,dict) else {}
        def field(*keys):
            return next((d[k] for k in keys if isinstance(d.get(k),str) and d[k].strip()),None)
        text=field('text','claim','summary','idea','question','note','reason') or (part if isinstance(part,str) else compact(part))
        action=field('action','kind') or 'note'
        tags=strings(d.get('tags',d.get('labels',d.get('tag'))))
        references=[]
        for item in as_list(d.get('refs',d.get('references',d.get('ref')))):
            if isinstance(item,dict):item=item.get('ref') or item.get('reference') or item.get('key')
            if not isinstance(item,str) or not item.strip():
                alerts.append('一条引用格式不明确，详见原始回复。')
                continue
            r=item.strip()
            references.append(index.get(r,r))
        if not references and isinstance(part,str):
            # Free text has no side effects. Convenient R-numbers are hints, never tag/link activation.
            mentions=re.findall(r'(?<![A-Za-z0-9_])R[1-9][0-9]*(?![A-Za-z0-9_])',part)
            references.extend(index[r] for r in mentions if r in index)
            if references:alerts.append("按正文中的任务编号带出引用，供回读。编号本身不能验证陈述。")
            if any(r not in index for r in mentions):alerts.append("部分编号不属于本任务。")
        references=strings(references)
        if not references:alerts.append('未附可校验出处，保留为自由建议。')
        if action=='tag' and not tags:alerts.append('副入口缺少标签。')
        if action=='link' and len(references)<2:alerts.append('关系视图需要至少两处不同的引用。')
        # Preserve unknown fields for new reasoning patterns; never dispatch dynamically by action name.
        extra={k:v for k,v in d.items() if k not in ['action','text','refs','tags']}
        yield dict(text=text,action=action,tags=tags,refs=references,notes=list(dict.fromkeys(alerts)),extra=extra)
