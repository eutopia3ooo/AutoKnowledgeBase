"""Model proposals are inert. Only a separate explicit decision can activate a local view."""
from __future__ import annotations
from kb4.archive import digest,compact
from intake_lab.published import Viewer
from .context import compose,check_size
from .evidence import safe_peek,catalog
from .search import scope,permits,compare
from .policy import all_policies
from .replies import groups
from .ledger import Ledger

class Desk:
    def __init__(self,lib,folder=None,viewer=None):
        self.lib=lib
        self.ledger=Ledger(folder)
        self.viewer=viewer or Viewer()
        self.release=catalog(lib)
    def prepare(self,spec):
        facets=self.views()['facets'] if spec.get('facet') else []
        parent=spec.get('parent')
        if parent:
            v=self.item(parent)
            previous=self.ledger.task(v['task'])
            inherited={k:v[k] for k in ('id','action','state','active')}
            guarded=spec.get('lane')=='search' and any(spec.get(k) for k in ('category','source','facet','verified_only'))
            guarded=guarded or spec.get('lane')=='search' and spec.get('scope','all')!='all'
            inherited['note']='上轮 R 编号仅属于父任务。新建议请用本轮编号或完整地址。'
            old_private=any(not r.get('public') for r in previous['references']) or v['lane'] in ('storage','quality','intake')
            if guarded or (old_private and spec.get('lane')=='search') or not v['active'] or any(not entry['ok'] for entry in v['refs']):
                inherited['note']+='当前范围受限或依据失效，不自动带入旧陈述与出处。'
            else:
                inherited.update({k:v[k] for k in ('text','extra','notes')})
                used={entry['ref'] for entry in v['refs'] if entry['ok']}
                inherited['reference_map']={x['key']:x['ref'] for x in previous['references'] if x.get('ok') and x['ref'] in used}
                inherited['previous_task']=v['task']
            spec=dict(spec,context=dict(parent=inherited,user_material=spec.get('context')))
        data=compose(self.lib,self.viewer,spec,facets=facets)
        if parent:data['parent']=parent
        return self.ledger.create(data)
    def window(self,id,key,offset=0,limit=3000):
        from .evidence import peek
        if not 100<=limit<=16000 or offset<0:raise ValueError('一次可取 100 至 16000 字。')
        task=self.ledger.task(id)
        row=next((r for r in task['references'] if r['key']==key),None)
        if not row or not row['ok'] or task['catalog']!=self.release:raise ValueError('找不到任务内有效材料。')
        data=peek(self.lib,self.viewer,row['ref'],private=task['lane']!='search',limit=limit,offset=offset)
        if any(row[k]!=data[k] for k in ('sid','anchor','pin','public')):raise ValueError("此材料版本已改变。")
        if task['lane']=='search':
            f=task['filters']
            if not permits(data,scope(self.lib,self.viewer,f,self.views()['facets'] if f.get('facet') else ())):
                raise ValueError('来源不在当前允许的检索范围内。')
        end=offset+len(data['excerpt'])
        return dict(ref=row['ref'],offset=offset,characters=data['characters'],title=data['title'],
                    text=data['excerpt'],next_offset=end if end<data['characters'] else None)

    def ask(self,spec,propose):
        """Trusted caller supplies a pure adapter. No provider is installed or selected here."""
        task=self.prepare(spec)
        key=task["id"]
        raw=propose(task)
        return self.submit(key,raw)
    def submit(self,key,reply,*,producer='本地交接'):
        # Replaying an identical task and return is idempotent, regardless of subsequent decisions.
        task=self.ledger.task(key)
        check_size(reply)
        if reply is None:raise ValueError("需要回复内容。")
        original={x['ref']:x for x in task['references']}
        restrictions=None
        stale_scope=False
        if task['lane']=='search':
            f=task['filters']
            try:
                restrictions=scope(self.lib,self.viewer,f,self.views()['facets'] if f.get('facet') else ())
                stale_scope=bool(f.get('facet')) and not restrictions[2]
            except ValueError:
                stale_scope=True
        def generate():
            memo={}
            def is_point(key):
                return False
            for row in groups(reply,task,is_point=is_point):
                proof=[]
                if stale_scope:
                    row['notes'].append('任务检索范围已失效，仅留存原文供重新核对。')
                    row['stale_scope']=True
                for r in row.pop('refs'):
                    if stale_scope:
                        proof.append(dict(ref=r,ok=False))
                        continue
                    prior=original.get(r)
                    if r not in memo:
                        memo[r]=safe_peek(self.lib,self.viewer,r,private=bool(prior and task['lane']!='search'))
                    live=memo[r]
                    if restrictions and not permits(live,restrictions):
                        row['notes'].append('所附地址不满足本次检索范围，保留原话，不引入范围外内容。')
                        proof.append(dict(ref=r,ok=False))
                        continue
                    if not live['ok'] or prior and not prior['ok']:
                        row['notes'].append('有出处尚不能定位。可补充材料后另交回复。')
                        proof.append(dict(ref=r,ok=False))
                        continue
                    pinned=prior or live
                    if not pinned['public']:row['notes'].append('引用包含工作台草稿，只供本机复核。')
                    if pinned.get('audit')=='review_needed':row['notes'].append('包含待复核的知识点。')
                    if pinned.get('kind') in ('ocr','glyph','edit'):row['notes'].append('含辅助转写，应核对原图。')
                    proof.append({k:pinned[k] for k in ('ref','ok','public','pin','anchor','sid')})
                row.update(pins=proof,catalog=task['catalog'],producer=producer)
                yield row
        keys,duplicate=self.ledger.save(task,reply,generate(),producer)
        _,rows=self.ledger.listing()
        selected=set(keys)
        items=[self.render(r) for r in rows if r['id'] in selected]
        return dict(task=key,items=items,duplicate=duplicate,knowledge_changed=False)
    def render(self,row,cache=None):
        result=dict(row)
        notes=list(row['notes'])
        fresh=row["catalog"]==self.release and not row.get('stale_scope')
        refs=[]
        cache={} if cache is None else cache
        for p in result.pop('pins'):
            ref=p['ref']
            if not p.get('ok'):
                refs.append(dict(ref=ref,ok=False,title='待补充',excerpt='',public=False))
                continue
            if ref not in cache:
                cache[ref]=safe_peek(self.lib,self.viewer,ref,private=True)
            cur=cache[ref]
            if not cur['ok'] or any(p[key]!=cur[key] for key in ('sid','anchor','pin','public')):
                fresh=False
                refs.append(dict(ref=ref,ok=False,title='原依据已变化或撤回',excerpt='',public=False))
            else:refs.append(cur)
        unresolved=any(x.get('audit') in ('review_needed','historical') for x in refs)
        if unresolved:
            notes.append('待核或旧版可保存，选择当前原文、已核验引文或当前资料简介后再建副入口或关系。')
        ready=bool(fresh and refs and not unresolved and all(x['ok'] and x['public'] for x in refs))
        if not fresh:notes.append('原依据或版本已经变化，停止在副入口和关系中展示。可重新取资料提交。')
        if row['action']=='tag':
            if len({(a.get('sid'),a['ref'].split('://',1)[0]) for a in refs})!=1:
                notes.append('副入口只对应一份来源。多篇内容仍保留，可按篇分别给入口。')
                ready=False
            ready=ready and bool(row['tags'])
        elif row['action']=='link':
            if len({a.get('anchor') for a in refs if a['ok']})<2:
                notes.append('关系线索缺少两处独立定位。')
                ready=False
        else:ready=False
        if '一条引用格式不明确，详见原始回复。' in notes:ready=False
        result.update(active=fresh,refs=refs,notes=list(dict.fromkeys(notes)),eligible=bool(ready),
                      visible=bool(ready and result['state']=='keep'))
        return result
    def item(self,key):
        if not isinstance(key,str) or not key:raise ValueError('请传入建议编号。')
        _,rows=self.ledger.listing(key)
        if len(rows)!=1:raise ValueError("未找到建议。")
        return self.render(rows[0])
    def review(self,id,state,actor,reason,expected_state=None,expected_rev=None):
        # No model payload field flows into this method. Keep records even if only a free-form note.
        item=self.item(id)
        if expected_rev is None:expected_rev=item['rev']
        self.ledger.review(id,state,actor,reason,expected_state,expected_rev)
        return self.item(id)
    def views(self,rows=None):
        if rows is None:
            memo={}
            rows=[self.render(v,memo) for v in self.ledger.listing(only_kept=True)[1]]
        labels={}
        links=[]
        for r in rows:
            if not r['visible']:continue
            if r['action']=='link':links.append(r)
            if r['action']=='tag':
                first=r['refs'][0]
                for label in r['tags']:
                    entry={k:first[k] for k in ['sid','title','ref','category']}
                    origin=entry['ref'].split('://',1)[0]
                    entry['origin']=origin
                    labels.setdefault(label,{}).setdefault((entry['sid'],origin),entry)
        return dict(facets=[dict(label=k,sources=list(v.values())) for k,v in labels.items()],links=links)
    def state(self):
        tasks,items=self.ledger.listing()
        memo={}
        rows=[self.render(v,memo) for v in items]
        catalog=self.lib.docs(public=False)
        options=all_policies()
        for option in options:
            option['example']={}
            if catalog and option['id'] not in ('search','storage'):
                option['example']['source']=catalog[0]['sid'][:12]
            elif option['id']=='search' and catalog:
                option['example']['query']=catalog[0]['title'][:55]
        return dict(sources=[dict(sid=d['sid'],title=d['title']) for d in catalog],version="1.0.1",policy=options,tasks=tasks,items=rows,**self.views(rows))
