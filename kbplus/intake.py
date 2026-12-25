"""Non-leasing workbench and archive context. No task transition is performed here."""
from contextlib import closing
from intake_lab.workbench import make_ref,extract_native
from intake_lab.gaps import _scan

def part(rows,offset,limit):
    return dict(total=len(rows),offset=offset,items=rows[offset:offset+limit],
                next_offset=offset+limit if offset+limit<len(rows) else None)

def inbox(viewer,offset,limit):
    if not viewer.dbfile.is_file():return part([],offset,limit)
    with closing(viewer.db()) as db:
        rows=[dict(r) for r in db.execute("""select sid,name,status,rev from papers
                order by updated desc,sid""")]
    for r in rows:r['source']='paper:'+r['sid']
    return part(rows,offset,limit)

def _short(row,keys):
    return {k:row[k] for k in keys.split() if k in row}
def paper_record(viewer,sid,offset,limit,add):
    """Never expose job lease secrets. Stage decisions and the text of approved OCR pages are separate."""
    rec=viewer.describe(sid)
    info=rec['identity']
    stage=rec['status']
    meta=_short(rec,'sid status name size work_rev rev prior jobs claims mode_conflict')
    meta["identity"]=_short(info,'title title_candidates format page_count status doi arxiv duplicates warnings needs_ocr ocr_pages')
    meta["catalog"]=_short(rec['policy'],'title category topic_path secondary_topics main_only kb_mode confidence candidates suggested_secondary_topics reasons warning')
    if stage in ('withdrawn','superseded'):
        meta["notice"]="此版本已撤回或由新版替代。未将旧正文带入当前任务。"
        return meta
    with closing(viewer.db()) as db:
        db.execute('begin')
        current=db.execute('select * from papers where sid=?',(sid,)).fetchone()
        if current['rev']!=rec['rev'] or current['status']!=stage or current['work_rev']!=rec['work_rev']:
            raise ValueError("入库版本已变更，请重新取资料。")
        # Only the current, readable pages. A page awaiting OCR never supplies a citation.
        rows=[dict(r) for r in db.execute("""select b.bid,b.n,b.channel,b.revision,b.role,b.lo,b.hi
               from blocks b join active_pages a using(sid,n,channel,revision)
               where b.sid=? order by b.n,b.lo""",(sid,))]
        meta['blocks']=part(rows,offset,limit)
        def bind(address):
            if stage!='published':address=address.replace('paper://','draft://',1)
            add(address)
            return address
        for row in meta['blocks']['items']:
            row['reference']=bind(make_ref(sid,row['n'],row['channel'],row['revision'],row['lo'],row['hi']))
        controls=list(_scan(db,current))
        meta['gaps']=part([_short(c,'bid page role kind note can_retry retry_pending') for c in controls],offset,limit)
        for g in meta['gaps']['items']:
            g['reference']=bind(viewer._block(db,g['bid'])['reference'])
        drafts=list(db.execute("""select * from points where sid=? and state not in ('replaced','rejected','retired')
                          and (? !='published' or state='accepted') order by pid""",(sid,stage)))
        claims=part(drafts,offset,limit)
        cards=[]
        for p in claims['items']:
            proof=viewer._proof(db,p)
            cards.append(dict(claim=p['claim'],state=p['state'],kind=p['kind'],pid=p['pid'],
                          reference=bind(proof['reference'])))
        meta["current_claims"]={**claims,'items':cards}
    if not rec['work_rev'] and info.get("format") in ("md","pdf") and info.get('status')!='error':
        pages=extract_native(viewer.original(sid),info['format'])
        # Pre-catalog sample only. Do not use as evidence.
        meta['before_plan']=part([dict(page=n,preview=t[:900]) for n,t in enumerate(pages,1)],offset,limit)
    meta['notice']="原文预览仅供分流。未领取任务，不占用提炼者租约。草稿及未校页不能支撑副入口或关系视图。"
    return meta
