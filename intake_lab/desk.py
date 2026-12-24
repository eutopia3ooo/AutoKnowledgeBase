"""Read-only status queries and programmatic file ingestion."""
import base64
from contextlib import closing
from .workbench import parse
def yes(v):
    if type(v)!=bool:raise ValueError('需要明确的选择')
    return v
def overview(w):
    state={}
    with closing(w.db()) as db:
        db.execute('begin')
        state['sources']=[]
        for r in db.execute("""select p.sid,p.name,p.rev,p.status,p.updated,p.policy,p.identity,c.receipt
                from papers p left join mode_conflicts c using(sid) order by p.updated desc,p.sid"""):
            policy=parse(r['policy'])
            state['sources'].append(dict(sid=r['sid'],name=r['name'],title=policy.get('title') or parse(r['identity']).get('title') or r['name'],
               rev=r['rev'],status=r['status'],updated=r['updated'],main_only=bool(policy.get('main_only')),category=policy.get('category'),conflict=bool(r['receipt'])))
        state['pending_pages']=db.execute("""select count(*) from jobs where stage='ocr' and status in ('ready','dead','leased')""").fetchone()[0]
        state['pending_drafts']=db.execute("""select count(*) from points join papers using(sid)
                where state='pending' and status not in ('withdrawn','superseded')""").fetchone()[0]
    return state
def action(w,v):
    op=v['op']
    get=lambda names:{k:v[k] for k in names.split() if k in v}
    def actor():return v['actor'],v['reason']
    if op=='verify':return w.verify()
    if op=='upload':
        data=base64.b64decode(v['data'],validate=True)
        if len(data)>64*2**20:raise ValueError('大文件请投递到工作台输入目录')
        r=w.receive(data,v['name'],metadata={'main_only':True} if yes(v.get('main_only',False)) else None)
        return dict(**r,inspected=w.inspect_pending(200))
    raise ValueError('无此本地操作')
