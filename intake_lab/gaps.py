"""Make no-extraction outcomes reviewable alongside successful blocks. Never alter a published revision."""
from __future__ import annotations
from contextlib import closing
import json
from .workbench import VERSION,code,compact,stamp_id,nonempty

def _scan(db,paper):
    sid=paper['sid'];stamp=paper['work_rev']
    if not stamp:return []
    conflict=db.execute('select 1 from mode_conflicts where sid=?',(sid,)).fetchone()
    eligible=not conflict and paper['status'] in ('planned','working','review')
    waiting=set()
    for row in db.execute("""select target from jobs where sid=? and stamp=? and stage='packet'
                           and status not in ('done','superseded')""",(sid,stamp)):
        waiting.update(json.loads(row[0]))
    # Completed decisions are append-only for a work revision. A new one supersedes the previous no-claim.
    rows=db.execute("""with latest as (
            select d.bid,d.job_id,d.decision,d.note,row_number() over(partition by d.bid order by j.rowid desc) as rn
            from decisions d join jobs j on j.id=d.job_id
            where j.sid=? and j.stamp=? and j.stage='packet' and j.status='done'
        )
        select b.bid,b.n,b.role,d.decision,d.note,d.job_id
        from blocks b join active_pages a on a.sid=b.sid and a.n=b.n and a.channel=b.channel and a.revision=b.revision
        left join latest d on d.bid=b.bid and d.rn=1
        where b.sid=? and ((d.decision is null and b.role in ('skip_references','review_reference')) or d.decision='no_claim')
        order by b.n,b.lo,b.bid""",(sid,stamp,sid))
    values=[]
    for row in rows:
        bid=row['bid']
        kind=row['decision'] or 'skip_references'
        marker=code([VERSION,'gap',sid,stamp,bid,kind,row['job_id'],row['note']])
        values.append(dict(bid=bid,page=row['n'],role=row['role'],kind=kind,
          note=row['note'] or '规则判断为参考文献，原文仍保留。',can_retry=eligible and bid not in waiting,
          retry_pending=bid in waiting,token=marker))
    return values

def list_gaps(w,sid,offset=0,limit=10):
    sid=w.resolve(sid)
    if type(offset)!=int or offset<0 or type(limit)!=int or not 1<=limit<=100:raise ValueError('分页无效')
    with closing(w.db()) as db:
        db.execute('begin')
        paper=db.execute('select * from papers where sid=?',(sid,)).fetchone()
        rows=_scan(db,paper)
        items=rows[offset:offset+limit]
        for item in items:
            b=w._block(db,item['bid'])
            if b['source_id']!=sid:raise ValueError('原文不属于该资料')
            item.update(reference=b['reference'],text=b['text'],channel=b['channel'],start=b['start'],end=b['end'])
        return dict(total=len(rows),items=items,next_offset=offset+limit if offset+limit<len(rows) else None,offset=offset)

def retry_gap(w,sid,bid,token,actor,reason):
    sid=w.resolve(sid);bid=stamp_id(bid);token=stamp_id(token)
    actor=nonempty(actor,'重派人');reason=nonempty(reason,'重新提炼依据',1400)
    w.original(sid)
    with w.tx() as db:
        w._allow_mode(db,sid)
        paper=db.execute('select * from papers where sid=?',(sid,)).fetchone()
        current=next((item for item in _scan(db,paper) if item['bid']==bid),None)
        if not current or current['token']!=token or not current['can_retry']:
            raise ValueError('该块已有提炼、版本已变、不可编辑或已重派，请刷新资料')
        b=w._block(db,bid)
        if b['source_id']!=sid:raise ValueError('该块来源不符')
        if db.execute("""select 1 from points p join jobs j on j.id=p.job_id
            where p.sid=? and p.bid=? and j.stamp=? and p.state not in ('retired','replaced')""",
            (sid,bid,paper['work_rev'])).fetchone():raise ValueError('该块已有草稿，请在草稿区核对')
        if current['kind']=='skip_references':
            db.execute("update blocks set role='review_reference' where sid=? and bid=? and role='skip_references'",(sid,bid))
        # Retrying a singleton must create a distinct ticket even when the original packet held only this block.
        job=code([VERSION,'gap-retry',token])
        if db.execute('select 1 from jobs where id=?',(job,)).fetchone():raise ValueError('此项已重派')
        db.execute("""insert into jobs(id,sid,stage,target,stamp,status,created)
            values(?,?,'packet',?,?,'ready',?)""",(job,sid,compact([bid]),paper['work_rev'],w.clock()))
        w._event(db,sid,'retry_gap',job=job,bid=bid,previous=current['kind'],previous_note=current['note'],
                 actor=actor,reason=reason,stamp=paper['work_rev'])
        w._transition(db,sid,'working',job=job,rescheduled=1)
        return dict(sid=sid,bid=bid,job=job,status='working',rescheduled=1)