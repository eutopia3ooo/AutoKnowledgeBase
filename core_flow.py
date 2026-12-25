"""Evidence-first publication and resumable core review, for explicitly enrolled receipts only."""
from __future__ import annotations
from contextlib import closing
from intake_lab.workbench import compact, parse, code
from intake_lab.published import tokenize_publication
from batch_review import review_core, _revision
from core_select import select_core
from core_extract import extract_core, _context, _request, _overview
from pipeline import (_ask, _Changed, _Defer, _INSTRUCTIONS, _OneDocument, _check_stop,
                      _check_coverage, _eligible, _submit)


def staged(db, allowed, pending=False):
    where = '' if allowed is None else ' and p.sid in (' + ','.join('?' for _ in allowed) + ')'
    for row in db.execute("""select p.*,u.manifest,u.id as publication,
               (select max(seq) from events e where e.sid=p.sid) as last_event
               from papers p join publications u using(sid)
               where p.status='published' and u.visible=1
               and not exists(select 1 from mode_conflicts m where m.sid=p.sid)""" + where, tuple(allowed or ())):
        manifest = parse(row['manifest'])
        if manifest.get('core_stage') != ('pending' if pending else 'original'):
            continue
        yield dict(sid=row['sid'], name=row['name'], policy=parse(row['policy']), identity=parse(row['identity']),
                   rev=row['rev'], event=row['last_event'], publication=row['publication'],
                   stamp=row['work_rev'], rounds=manifest.get('review_rounds',0), gaps=manifest.get('gaps_pending', {}))


def cached_model(w, src, primary, reviewer, stop):
    """A cache hit still has to pass the task's current validation. Never cache a network error."""
    sid = src['sid']
    def ask(task, _validate=None, **data):
        _check_stop(stop)
        endpoint = reviewer if task in ('review_batch','review_gap_batch','confirm_drop') else primary
        key = code(['wire-3',sid, src['rev'], src.get('publication'), src.get('event'), task,
                    _INSTRUCTIONS[task], endpoint, data])
        with closing(w.db()) as db:
            row = db.execute("select reply from core_cache where sid=? and k=?", (sid,key)).fetchone()
        reply = parse(row[0]) if row else _ask(endpoint, task, stop=stop, **data)
        if _validate:
            _validate(reply)
        if not row and not reply.get('defer') and not reply.get('needs_review'):
            with w.tx() as db:
                if db.execute("select max(seq) from events where sid=?", (sid,)).fetchone()[0] == src['event']:
                    db.execute("insert or replace into core_cache values(?,?,?)", (sid,key,compact(reply)))
        return reply
    return ask


def _snapshot(batch, db, sid, actor, reason, gaps, *, original=False, rounds=0):
    batch._allow_mode(db,sid)
    batch._assert_unique(db,sid,sid)
    paper = db.execute("select * from papers where sid=?", (sid,)).fetchone()
    policy, identity = parse(paper['policy']), parse(paper['identity'])
    if (policy['main_only'] or policy['kb_mode']!='full' or paper['prior'] or identity.get('duplicates')
            or identity.get('ocr_pages') or identity.get('needs_ocr') or identity.get('status')!='ok'):
        raise _Changed('当前原件不符合分阶段发布条件')
    pages = [tuple(x) for x in db.execute("select n,channel,revision from active_pages where sid=? order by n",(sid,))]
    if [x[0] for x in pages] != list(range(1,identity['page_count']+1)):
        raise _Changed('原件页不完整')
    accepted = [dict(x) for x in db.execute("select * from points where sid=? and state='accepted' order by pid",(sid,))]
    remaining = db.execute("select count(*) from points where sid=? and state in ('pending','needs_edit')",(sid,)).fetchone()[0]
    stage = 'original' if original else 'pending' if remaining or gaps else 'complete'
    manifest = dict(sid=sid, prior=None, mode='full', metadata=policy, rev=paper['rev'], pages=pages,
                    work_rev=paper['work_rev'], points=[(x['pid'],code(x)) for x in accepted], actor=actor,
                    reason=reason, core_stage=stage, gaps_pending=gaps, review_rounds=rounds)
    pub = code(manifest)
    db.execute("delete from publication_fts where sid=?", (sid,))
    db.executemany("insert into publication_fts values(?,?,?)",tokenize_publication(sid,policy,accepted))
    db.execute("""insert into publications values(?,?,?,?,1) on conflict(sid) do update set
                  id=excluded.id,manifest=excluded.manifest,ts=excluded.ts,visible=1""",
               (pub,sid,compact(manifest),batch.clock()))
    batch._transition(db,sid,'published',manifest=pub,actor=actor,core_stage=stage)
    batch._check_publication(db,sid)
    db.execute("delete from core_cache where sid=?", (sid,))
    return dict(publication=pub, approved=len(accepted), pending=remaining, gaps_pending=len(gaps),
                status='published' if stage=='complete' else 'pending', category=policy['category'], readable=True)


def _open(w, src, primary, route, stop):
    sid = src['sid']
    with w.tx() as db:
        _check_stop(stop)
        if next(_eligible(db,allowed={sid}),None) != src:
            raise _Changed('该资料已变化')
        batch = _OneDocument(w,db)
        actor = 'AI/'+primary[0]
        plan = batch.plan(sid, actor=actor, **route)
        if plan['ocr'] or plan['mode']!='full' or not plan['packets']:
            raise _Defer('资料需复查原页')
        count = db.execute("""update jobs set status='parked' where sid=? and stamp=?
                           and stage='packet' and status='ready' and attempt=0""",(sid,plan['work_rev'])).rowcount
        if count != plan['packets']:
            raise _Changed('工作包已变化')
        _snapshot(batch, db, sid, actor, '原文已核验，可阅读与检索。核心知识另行复核。', {}, original=True)
        _check_stop(stop)
        return next(staged(db,{sid}))


def _pin(w,db,src,pending):
    sid = src['sid']
    if next(staged(db,{sid},pending=pending),None) != src:
        raise _Changed('资料版本、人工决定或审核状态已经发生变化')
    w._check_publication(db,sid)
    w._allow_mode(db,sid)
    for row in db.execute("select identity from papers where sid!=? and status not in ('failed','withdrawn') and instr(identity,?)>0",(sid,sid)):
        if any(x['source_id']==sid for x in parse(row[0]).get('duplicates',[])):
            raise _Changed('发现疑似重复版本')
    return _OneDocument(w,db)


def _finish(batch,db,src,primary,reviewer,ids,result,coverage,stop,*,retry=False):
    sid = src['sid']
    yes, wait, gaps = result['approved'], result['pending'], result['gaps_pending']
    omitted=result.get('omitted',{})
    if (set(ids)!=yes.keys()|wait.keys()|omitted.keys() or len(ids)!=len(yes)+len(wait)+len(omitted)
            or len(set(ids.values()))!=len(ids)):
        raise _Changed('复核记录与提案不一致')
    actor = '复核/'+reviewer[0]
    for key,pid in ids.items():
        if key in yes:
            batch.review(pid,'accepted',actor,yes[key])
        elif key in omitted:
            batch.review(pid,'rejected',actor,'只保留原文。'+omitted[key][:1500])
        else:
            db.execute("update points set note=? where pid=? and state='pending'",(wait[key],pid))
            batch._event(db,sid,'core_deferred',pid=pid,reason=wait[key])
    for bid,section in coverage.items():
        fields = {k:v for k,v in section.items() if k!='context'}
        if section.get('extraction_pending'):
            gaps[bid] = section['extraction_pending']
            fields.pop('confirmation',None)
        source_only=fields.get('review_scope')=='source_only'
        if section['decision']=='no_claim' and not source_only and not fields.get('confirmation') and bid not in gaps:
            raise _Changed('留空未复核')
        batch._event(db,sid,'ai_section_review',bid=bid,stamp=src['stamp'],reviewer=None if source_only else actor,
                     objection=gaps.get(bid),**fields)
    mode = 'same_model_fresh_context' if primary[0].casefold()==reviewer[0].casefold() else 'separate_models'
    batch._event(db,sid,'ai_pipeline',producer='AI/'+primary[0],reviewer=actor,review_mode=mode,
                 primary_model=primary[0],review_model=reviewer[0],retry=retry,drafts=len(ids),approved=len(yes),
                 unresolved=len(wait),source_only=len(omitted),gaps_pending=len(gaps),repaired=result['repaired'],main_only=False)
    rounds = src['rounds'] + int(retry)
    archived = len(omitted)
    if retry and (wait or gaps):
        # No silent approval. Preserve every disputed draft, objection and source block in the journal.
        for key,note in wait.items():
            batch.review(ids[key],'rejected',actor,'补查后仍缺乏可靠依据，本轮不收为知识点。'+note[:1650])
        archived += len(wait)+len(gaps)
        batch._event(db,sid,'core_unresolved_archived',gaps=gaps,items=[ids[k] for k in wait],rounds=rounds)
        wait, gaps = {}, {}
    reason = '核心知识复核完成' if not wait and not gaps else '仅发布已核实的知识，疑点自动回队'
    out = _snapshot(batch,db,sid,actor,reason,gaps,rounds=rounds)
    _check_stop(stop)
    note = f"已通过 {out['approved']} 条"
    if archived:
        note += f"，{archived} 处仅保留原文和处理记录"
    if wait or gaps:
        note += f"，{len(wait)} 条知识、{len(gaps)} 处原文将自动复核。"+next(iter(wait.values() or gaps.values()),'')
    return dict(out,drafts=len(ids),gaps=len(coverage),repaired=result['repaired'],reason=note[:300],archived=archived)


def run_core(w,src,primary,reviewer,pages,route,stop=None,progress=None,workers=1,*,gap_review='core',window=24000):
    sid = src['sid']
    if not src.get('publication'):
        src = _open(w,src,primary,route,stop)
    policy = src['policy']
    route = dict(category=policy['category'],topics=policy['topic_path'])
    ask = cached_model(w,src,primary,reviewer,stop)
    rows,checks,gaps,coverage = extract_core(w,src,pages,route,ask,progress,workers=workers,window_chars=window,auto_requeue=True)
    excluded = [] if gap_review=='core' else select_core(rows,checks,coverage,pages,policy['title'],ask,progress,window=window)
    gaps = len(coverage)
    result = review_core(rows,checks,coverage,pages,ask,progress,workers=workers,
                         gap_policy=gap_review,window=window,repair=False)
    if progress:
        progress('commit',0,1)
    with w.tx() as db:
        _check_stop(stop)
        batch = _pin(w,db,src,False)
        db.execute("update papers set status='planned' where sid=?",(sid,))
        count = db.execute("""update jobs set status='ready' where sid=? and stage='packet' and
                           status='parked' and stamp=? and attempt=0""",(sid,src['stamp'])).rowcount
        ids = _submit(batch,sid,src['stamp'],count,rows,'AI/'+primary[0])
        _check_coverage(db,sid,coverage,gaps,publishing=False)
        omitted=result.get('omitted',{})
        batch._event(db,sid,'core_selection',retained=len(checks)-len(omitted),excluded=len(excluded)+len(omitted),
                     reasons=sorted({r['reason'] for r in excluded}|set(omitted.values())))
        return _finish(batch,db,src,primary,reviewer,ids,result,coverage,stop)


def _review_edits(ask,unresolved,contexts,window):
    """Bound work by input size. Bad or unbound edits leave the original for independent audit."""
    batch,used=[],0
    def send(items):
        if len(items)==1:
            item=items[0]
            try:
                response=ask('reconsider',**{k:v for k,v in item.items() if k!='id'})
                return {item['id']:response}
            except ValueError:
                return {}
        try:
            resp=ask('reconsider_batch',proposals=items)
        except ValueError:
            return {}
        if resp.get('defer') or resp.get('needs_review') or not isinstance(resp.get('items'),list):
            return {}
        answers={}
        allowed={item['id'] for item in items}
        for entry in resp['items']:
            if isinstance(entry,dict) and isinstance(entry.get('id'),str):
                key=entry['id']
                if key in allowed:answers[key]=entry if key not in answers else {}
        return answers
    result={}
    for i,p in enumerate(unresolved,1):
        ctx=contexts[p['bid']]
        record=dict(id=f'p{i}',proposal=p['proposal'],reason=(p['note'] or '')[:300],**ctx)
        cost=len(compact(record))
        if batch and (used+cost>window or len(batch)>=32):
            result.update(send(batch))
            batch,used=[],0
        batch.append(record)
        used+=cost
    if batch:result.update(send(batch))
    return result


def _gap_recheck(ask,gaps,contexts,route,pages,window):
    """Collect all outstanding blocks for one pass, keeping each note local to its source."""
    batch,used=[],0
    overview=_overview(pages)[:1]
    def send(group):
        pending={}
        replies=_request(group,route,ask,overview,'仅检查各块 issue 涉及的核心贡献。普通细节直接留空。',pending=pending)
        for bid,ctx,claims,reason in replies:
            yield bid,ctx,claims,reason,({'extraction_pending':pending[bid]} if bid in pending else {})
    for i,(bid,note) in enumerate(sorted(gaps.items(),key=lambda kv:(contexts[kv[0]]['page'],contexts[kv[0]]['page_start'])),1):
        ctx=dict(contexts[bid],issue=str(note)[:220])
        cost=len(ctx['text'])+len(ctx['issue'])+64
        if batch and used+cost>window:
            yield from send(batch)
            batch,used=[],0
        batch.append((f'b{i}',bid,ctx))
        used+=cost
    if batch:yield from send(batch)


def recheck_core(w,src,primary,reviewer,pages,route,stop=None,progress=None,workers=1,*,gap_review='core',window=24000):
    """Re-open only contested assertions and uncovered blocks, never re-extract reviewed material."""
    sid = src['sid']
    ask = cached_model(w,src,primary,reviewer,stop)
    policy = src['policy']
    route = dict(category=policy['category'],topics=policy['topic_path'])
    rows, checks, coverage, ids, edits, drops, new_rows = {}, [], {}, {}, {}, {}, {}
    with closing(w.db()) as db:
        db.execute("begin")
        _pin(w,db,src,True)
        unresolved = [dict(r) for r in db.execute("""select * from points where sid=?
                       and state in ('pending','needs_edit') order by bid,lo,pid""",(sid,))]
        previous = [dict(r) for r in db.execute("""select x.claim,b.n as page from points x join blocks b using(bid) where x.sid=? and x.state='accepted' order by b.n,x.lo""",(sid,))]
        contexts = {}
        for bid in {p['bid'] for p in unresolved}|src['gaps'].keys():
            b = w._block(db,bid)
            ctx = _context(policy['title'],pages,b['page'],b['start'],b['end'])
            if b['source_id']!=sid or ctx['text']!=b['text']:
                raise _Changed('重审原文已变化')
            contexts[bid] = ctx
        for p in unresolved:
            ctx = contexts[p['bid']]
            p['proposal'] = dict(kind=p['kind'],claim=p['claim'],quote=w._proof(db,p)['quote'],
                                 start=p['lo']-ctx['page_start'],end=p['hi']-ctx['page_start'])
    total = len(unresolved)+len(src['gaps'])
    if progress:
        progress('recheck',0,total)
    if src['rounds']>=1:
        # A migrated item already used its one pass. Do not replay a previous model decision.
        with w.tx() as db:
            batch=_pin(w,db,src,True)
            db.execute("update papers set status='review' where sid=?",(sid,))
            for p in unresolved:
                batch.review(p['pid'],'rejected','自动归档','已补查，证据不足，原文和历史保留。')
            batch._event(db,sid,'core_unresolved_archived',gaps=src['gaps'],items=[r['pid'] for r in unresolved],rounds=src['rounds'])
            out=_snapshot(batch,db,sid,'自动归档','保留已核证的知识和原文。',{},rounds=src['rounds'])
            _check_stop(stop)
            return dict(out,archived=total,reason='此前已补查，未获证实的内容只保留在原文和记录中。')
    suggestions=_review_edits(ask,unresolved,contexts,window)
    for index, p in enumerate(unresolved,1):
        bid,old,pid = p['bid'],p['proposal'],p['pid']
        ctx = contexts[bid]
        proposal = old
        try:
            reply = suggestions.get(f'p{index}',{})
            if (reply.get('action')=='drop' and not reply.get('defer') and not reply.get('needs_review')
                    and isinstance(reply.get('reason'),str) and reply['reason'].strip()):
                drops[pid] = reply['reason'][:1500]
            elif reply.get('action')=='revise' and not reply.get('defer') and not reply.get('needs_review'):
                proposal = _revision(reply.get('proposal'),old,ctx['text'])
        except ValueError:
            pass  # A bad edit is discarded. The original still needs independent review.
        if pid not in drops:
            key = code([bid,proposal])
            if key in ids:
                proposal = old
                key = code([bid,proposal])
            if proposal!=old:
                edits[pid] = proposal
            ids[key] = pid
            rows.setdefault(bid,dict(bid=bid,claims=[]))['claims'].append(proposal)
            checks.append((ctx,bid,proposal))
        if progress:
            progress('recheck',index,total)
    for index,(bid,ctx,claims,reason,issue) in enumerate(
            _gap_recheck(ask,src['gaps'],contexts,route,pages,window),len(unresolved)+1):
        row = new_rows[bid] = rows[bid] = dict(bid=bid,claims=claims)
        if not claims:
            row['reason'] = reason
            coverage[bid] = dict(decision='no_claim',page=ctx['page'],reason=reason,context=ctx,**issue)
        checks.extend((ctx,bid,x) for x in claims)
        if progress:
            progress('recheck',index,total)
    # A gap retry is still subordinate to the article's existing contributions.
    additional = [c for c in checks if c[1] in new_rows]
    if additional and gap_review!='core':
        checks = [c for c in checks if c[1] not in new_rows]
        select_core(new_rows,additional,coverage,pages,policy['title'],ask,progress,previous=previous,window=window)
        checks.extend(additional)
    result = review_core(rows,checks,coverage,pages,ask,progress,workers=workers,repair=False,window=window,previous=previous,
                         gap_policy='core' if gap_review=='core' else 'full')
    if progress:progress('commit',0,1)
    with w.tx() as db:
        _check_stop(stop)
        batch = _pin(w,db,src,True)
        db.execute("update papers set status='review' where sid=?",(sid,))
        for pid,reason in drops.items():
            batch.review(pid,'rejected','补查/'+primary[0],reason)
        for key,pid in ids.items():
            if pid in edits:
                item = edits[pid]
                ids[key] = batch.revise(pid,item['claim'],'AI/'+primary[0],'根据上次复核疑点修订',
                                        start=item['start'],end=item['end'],quote=item['quote'])['pid']
        for bid,row in new_rows.items():
            if row['claims']:
                job = code(['core_retry',sid,bid,src['publication'],src['event']])
                db.execute("""insert into jobs(id,sid,stage,target,stamp,status,created)
                           values(?,?,'packet',?,?,'ready',?)""",(job,sid,compact([bid]),src['stamp'],batch.clock()))
                ids.update(_submit(batch,sid,src['stamp'],1,{bid:row},'AI/'+primary[0]))
        final=_finish(batch,db,src,primary,reviewer,ids,result,coverage,stop,retry=True)
        final['archived']+=len(drops)
        return final


def approval_target(db,sid):
    """A revision binds the button to exactly the visible draft set, including edits."""
    row = db.execute("""select p.status,p.prior,p.policy,p.identity,u.manifest,u.visible,
               (select max(seq) from events where sid=p.sid) as seq,
               (select count(*) from points where sid=p.sid and state in ('pending','needs_edit')) as remaining
               from papers p left join publications u using(sid) where p.sid=? and p.work_rev is not null
               and not exists(select 1 from mode_conflicts where sid=p.sid)
               and not exists(select 1 from jobs where sid=p.sid and status not in ('done','superseded'))""",(sid,)).fetchone()
    if not row or row['prior'] or not row['remaining'] or parse(row['policy']).get('main_only'):
        return None
    info = parse(row['identity'])
    if info.get('duplicates') or info.get('needs_ocr') or info.get('ocr_pages') or info.get('status')!='ok':
        return None
    if row['status']=='published':
        if not row['visible'] or parse(row['manifest']).get('core_stage')!='pending':
            return None
    elif row['status']!='review' or row['manifest']:
        return None
    if db.execute("select 1 from papers where sid!=? and status not in ('failed','withdrawn') and instr(identity,?)>0 limit 1",(sid,sid)).fetchone():
        return None
    return code([sid,row['seq'],row['remaining']])


def approve_core(hub,sid,revision):
    from intake_lab.workbench import stamp_id
    stamp_id(sid)
    stamp_id(revision)
    w = hub.w
    w.original(sid)
    with w.tx() as db:
        if approval_target(db,sid)!=revision:
            raise ValueError('审核状态已变化，请刷新后重试。')
        src = next(staged(db,{sid},pending=True),None)
        batch = _pin(w,db,src,True) if src else _OneDocument(w,db)
        if src:
            db.execute("update papers set status='review' where sid=?",(sid,))
        actor = '本机用户/进度页'
        note = '用户直接批准，已校验原文、引文坐标和摘要。'
        pids = [r[0] for r in db.execute("select pid from points where sid=? and state in ('pending','needs_edit')",(sid,))]
        for pid in pids:
            batch.review(pid,'accepted',actor,note)
        batch._event(db,sid,'direct_approval',actor=actor,approved=len(pids),revision=revision)
        if src:
            # Unresolved text gaps have no claims to approve. They stay in the automatic queue.
            out = _snapshot(batch,db,sid,actor,note,src['gaps'],rounds=src['rounds'])
        else:
            batch.publish(sid,actor=actor,reason=note)
            out = dict(status='published')
    import model_service
    model_service.sync_approval(hub,sid,out['status'])
    return dict(ok=True,approved=len(pids),gaps_pending=out.get('gaps_pending',0))


def resume_legacy(w,sid,stop):
    """Re-plan only a previously enrolled, untouched automatic batch. Retain its audit trail."""
    with w.tx() as db:
        p=db.execute("""select * from papers p where p.sid=? and p.status='review' and p.prior is null
                        and not exists(select 1 from publications u where u.sid=p.sid)
                        and not exists(select 1 from mode_conflicts m where m.sid=p.sid)
                        and not exists(select 1 from points x where x.sid=p.sid and (state!='pending' or producer not like 'AI/%'))
                        and not exists(select 1 from jobs j where j.sid=p.sid and j.status!='done')""",(sid,)).fetchone()
        if not p or not p['work_rev']:return False
        last=db.execute("select kind,detail from events where sid=? order by seq desc limit 1",(sid,)).fetchone()
        if not last or last['kind']!='ai_pipeline' or not parse(last['detail']).get('review_mode'):return False
        w.original(sid)
        actor='自动复核/核心知识'
        previous=p['work_rev']
        stamp=code([previous,'core-v1.0.4'])
        jobs=db.execute("select target from jobs where sid=? and stamp=? and stage='packet' order by rowid",(sid,previous)).fetchall()
        if not jobs:return False
        batch=_OneDocument(w,db)
        db.execute("update papers set work_rev=?,rev=rev+1 where sid=?",(stamp,sid))
        for target, in jobs:
            batch._job(db,sid,'packet',target,stamp)
        db.execute("update jobs set status='parked' where sid=? and stamp=?",(sid,stamp))
        count=db.execute("update points set state='retired' where sid=? and state='pending'",(sid,)).rowcount
        batch._event(db,sid,'legacy_recheck',prior_work=previous,prior_drafts=count)
        _snapshot(batch,db,sid,actor,'旧版自动草稿留档，原文按整篇贡献重新提炼。',{},original=True)
        _check_stop(stop)
        return True
