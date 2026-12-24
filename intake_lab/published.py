"""Read-only publication and full-text lookup."""
from __future__ import annotations
from contextlib import closing
from pathlib import Path
import sqlite3,json,re
from .workbench import Workbench,DEFAULT,make_ref,parse,stamp_id,nonempty
from .terms import query_terms,cut,extract,norm
from .workbench import ROOT,BASE
def tokenize_publication(sid,meta,approved):
    terms=lambda s:' '.join(extract(s))
    head=' '.join([meta['title'],meta['category'],*meta.get('topic_path',[])])
    return [(sid,'',terms(head))]+[(sid,row['pid'],terms(row['claim'])) for row in approved]

class Viewer(Workbench):
    """Private read adapter. No writes even if a mutating method is mistakenly called."""
    def __init__(self,home=DEFAULT):
        self.home=Path(home).resolve()
        if self.home==ROOT or self.home.is_relative_to(BASE) or self.home.is_relative_to(ROOT/'工作台备份'):raise ValueError('工作台路径越界')
        self.dbfile=self.home/'work.sqlite'
        self.objects=self.home/'objects'
        if self.dbfile.is_symlink() or self.dbfile.resolve().parent!=self.home or self.objects.resolve().parent!=self.home:
            raise ValueError('工作台引用无效')
    def db(self):
        c=sqlite3.connect(self.dbfile.resolve().as_uri()+'?mode=ro',uri=True,timeout=1.5,isolation_level=None)
        c.row_factory=sqlite3.Row
        c.execute('pragma query_only=on')
        c.execute('pragma temp_store=memory')
        c.execute('pragma trusted_schema=off')
        return c
    def _store(self,*args,**kw):raise PermissionError('只读检索')
    def lookup(self,query,limit=6,*,source_id=None,category=None,main_only=None,verified_only=False,topic=None,offset=0,allowed=None):
        # A document's availability never implies that all of its statements have been checked.
        if type(offset)!=int or offset<0:raise ValueError('偏移应为非负整数')
        self.matched_total=0
        if type(verified_only)!=bool:raise ValueError('请明确是否只查已复核陈述')
        if not self.dbfile.exists():return []
        if source_id and not re.fullmatch(r'[a-f0-9]{6,64}',source_id):raise ValueError('来源标识至少需要 6 位')
        q=nonempty(query,'关键词',512)
        terms=query_terms(q)[:32]
        if not terms:return []
        if not 1<=limit<=100:raise ValueError('数量无效')
        cond=' OR '.join('"'+t.replace('"','""')+'"' for t in terms)
        with closing(self.db()) as db:
            db.execute('begin')
            opened={}
            for r in db.execute("""select p.sid,p.policy,p.identity,p.name,p.prior,u.id,p.rev,u.manifest
                  from papers p join publications u using(sid) where u.visible=1 and p.status='published'"""):
                if allowed is not None and r['sid'] not in allowed:continue
                meta=parse(r['policy'])
                whole=bool(parse(r['manifest']).get('archive_whole'))
                if source_id and not r['sid'].startswith(source_id):continue
                if category and category!=meta['category']:continue
                if main_only is not None and bool(main_only)!=meta['main_only']:continue
                if topic and not '/'.join(meta['topic_path']).startswith(topic):continue
                opened[r['sid']]=dict(sid=r['sid'],source_id=r['sid'],title=meta['title'],name=r['name'],category=meta['category'],
                           mode=meta['kb_mode'],topic_path=meta['topic_path'],prior=r['prior'],publication=r['id'],local_review=not whole,archive_whole=whole,main_only=meta['main_only'],
                           original_format=parse(r['identity'])['format'])
            if source_id and len(opened)>1:raise ValueError('请提供更长的来源标识')
            if not opened:return []
            # Exact phrases and term coverage dominate.
            best={}
            def add(sid,kind,content,ref,n,score,evidence=None):
                match=norm(content);raw=norm(q)
                pos=match.find(raw)
                count=sum(t in match for t in terms)
                if pos==-1 and (not count or (len(terms)>2 and count/len(terms)<.38)):return
                if pos>=0:score+=5
                else:pos=min((match.index(t) for t in terms if t in match),default=0)
                score+=count/len(terms)*1.6
                if sid in best and score<=best[sid][0]:return
                exact=re.search(re.escape(q),content,re.I)
                if exact:pos=exact.start()
                a=max(0,pos-60)
                item=dict(**opened[sid],scope=kind,page=n,reference=ref,preview=cut(content[a:a+250]),
                          evidence=[evidence] if evidence else [],evidence_reference=evidence['reference'] if evidence else None)
                if kind=='published_page':
                    item['match_offset']=pos
                    if exact:item['match_reference']=ref+'&start='+str(exact.start())+'&end='+str(exact.end())
                best[sid]=(score,item)
            hits=db.execute("""select f.sid,f.pid from publication_fts f join publications u using(sid)
                    where publication_fts match ? and u.visible=1 order by rank""",(cond,))
            for sid,pid in hits:
                if sid not in opened:continue
                if not pid:
                    if verified_only:continue
                    r=db.execute('select n,channel,revision from active_pages where sid=? order by n limit 1',(sid,)).fetchone()
                    value=opened[sid]
                    add(sid,'published_title',' · '.join([value['title'],value['category'],*value['topic_path']]),make_ref(sid,*r),r[0],2.1)
                    continue
                row=db.execute("select * from points where pid=? and sid=? and state='accepted'",(pid,sid)).fetchone()
                if not row:continue
                x=self._proof(db,row)
                add(sid,'published_'+row['kind'],x['claim'],x['reference'],x['page'],2.0,x)
            if not verified_only:
                hits=db.execute("""select f.sid,f.n,a.channel,a.revision from page_fts f join active_pages a on f.sid=a.sid and f.n=a.n
                            join publications u on u.sid=f.sid where page_fts match ? and u.visible=1 order by rank""",(cond,))
                for sid,n,ch,rev in hits:
                    if sid not in opened:continue
                    text=self._read_page(db,sid,n,ch,rev)
                    add(sid,'published_page',text,make_ref(sid,n,ch,rev),n,0)
            self.matched_total=len(best)
            return [v[1] for v in sorted(best.values(),key=lambda x:(-x[0],x[1]['sid']))[offset:offset+limit]]
    def window(self,reference,offset=0,limit=3000):
        if not 100<=limit<=16000 or offset<0:raise ValueError('每次可读 100 至 16000 字符')
        value=self.read(reference)
        body=value['text'];end=min(len(body),offset+limit)
        if offset>len(body):raise ValueError('偏移越界')
        return dict(**{k:v for k,v in value.items() if k!='text'},source_id=value['sid'],kind='paper',text=body[offset:end],
                 offset=offset,total_chars=len(body),next_offset=end if end<len(body) else None,scope='published_overlay')
    def file(self,sid):
        stamp_id(sid)
        with closing(self.db()) as db:
            db.execute('begin')
            r=db.execute("""select name,identity from papers join publications using(sid)
                        where sid=? and visible=1 and status='published'""",(sid,)).fetchone()
            if not r:raise KeyError('未发布的来源')
            return r['name'],parse(r['identity'])['format'],self.original(sid)

