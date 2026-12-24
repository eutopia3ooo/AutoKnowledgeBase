"""CLI for the local paper workbench. Workspace paths are supplied by the operator."""
from __future__ import annotations
import argparse,json,sys,sqlite3
from pathlib import Path
from .workbench import Workbench,DEFAULT,compact
from . import handoff as io

def parser():
    p=argparse.ArgumentParser(prog='paper',description='本地资料入库、检索与维护')
    p.add_argument('--home',type=Path,default=DEFAULT,help='工作台目录')
    p.add_argument('--compact',action='store_true',help='单行 JSON')
    sub=p.add_subparsers(dest='cmd',required=True)
    def op(name,help,params='',sid=False,actor=False,note=False):
        q=sub.add_parser(name,help=help,description=help)
        if sid:q.add_argument('sid',help='原件 SHA-256 或不重复的前六位以上')
        for s in params.split():q.add_argument(s)
        if actor:q.add_argument('--actor',required=True,help='记录操作人')
        if note:q.add_argument('--reason',required=True,help='写明复核依据')
        return q
    op('status','查看来源、任务、重复件、未确认回包和失败队列')
    op('backup','备份入库数据库、原件和审核历史到独立快照','name')
    op('restore-backup','在全新的工作台恢复快照并验证，原工作台保持不变','name target')
    q=op('desk','启动只读阅览室')
    q.add_argument('--open',action='store_true')
    q.add_argument('--port',type=int,default=0)
    op('scan','一次检查工作台的「输入」目录并预检，保留投递文件')
    q=op('add','接收一个文件，保存原件并排队','file')
    q.add_argument('--receipt');q.add_argument('--main-only',action='store_true')
    q=op('inspect','领取并执行原件预检');q.add_argument('--limit',type=int,default=200)
    q=op('show','检查单个来源的质量、分类、重复嫌疑和进度',sid=True)
    q.add_argument('--detail',action='store_true',help='包含逐页预检数据')
    for name,help in [('plan','确认编目、建立正文和 OCR 任务'),('edit','修订已计划书目，不使同内容的提炼任务失效')]:
        q=op(name,help,sid=True,actor=True,note=True)
        q.add_argument('--title');q.add_argument('--category')
        q.add_argument('--topic',dest='topics',action='append',help='按层级重复传入')
        if name=='plan':
            q.add_argument('--decision',choices=['independent','new_version'])
            q.add_argument('--prior',help='唯一替换对象的完整来源 ID')
            q.add_argument('--packet-chars',type=int,default=24000,choices=[12000,18000,24000,32000,36000,42000,48000])
        else:q.add_argument('--rev',type=int)
    q=op('draft','本地逐块提取原句供预览，全部进入待审区',sid=True)
    q.add_argument('--limit',type=int,default=500)
    q=op('take','领取并导出任务，处理程序只读任务文件即可')
    q.add_argument('--stage',choices=['packet','ocr'],default='packet')
    q.add_argument('--sid');q.add_argument('--recognize',action='store_true',help='用本地识别器生成 OCR 建议及坐标')
    q.add_argument('--lines',action='store_true',help='同时导出供提炼者选择原文行号的简式任务')
    op('brief','重新导出已领取正文包的行号任务与模板','key')
    q=op('bind','将行号回复还原成可回读的标准引文，核对后另行提交','key response')
    q.add_argument('--partial',action='store_true',help='显式跳过缺失或无效块，列出原因。之后仅允许以 submit --salvage 交付')
    q=op('submit','检查正文回包并写入待审区','key response',actor=True)
    q.add_argument('--salvage',action='store_true',help='显式保留通过逐块校验的草稿，只重派缺失或无效的块')
    q=op('ocr','人工核对后接纳页级转写或明确标为空白','key',actor=True,note=True)
    group=q.add_mutually_exclusive_group(required=True)
    group.add_argument('--file');group.add_argument('--blank',action='store_true')
    q.add_argument('--confirmed',action='store_true',required=True)
    op('redeliver','重交已留档且未经更改的回复，旧租约不能越权','key saved')
    q=op('fail','记录一次失败，释放任务进入退避或待处理队列','key',note=True)
    op('retry','人工重试一个已用尽机会的任务','job')
    q=op('gaps','逐块查阅未提炼的正文与原因',sid=True)
    q.add_argument('--limit',type=int,default=10);q.add_argument('--offset',type=int,default=0)
    op('retry-gap','只重新派发一个未提炼块，其他审核记录不变','bid token',sid=True,actor=True,note=True)
    q=op('pending','逐页核对知识草稿和引用',sid=True)
    q.add_argument('--all',action='store_true');q.add_argument('--limit',type=int,default=10);q.add_argument('--offset',type=int,default=0)
    q=op('review','审核单条知识草稿','pid',actor=True,note=True)
    q.add_argument('decision',choices=['accepted','rejected','needs_edit'])
    op('undo-review','撤销未发布的误审，保存原判定','pid',actor=True,note=True)
    q=op('revise','修订陈述或同块引用，保留旧稿，再次审核','pid claim',actor=True,note=True)
    q.add_argument('--start',type=int);q.add_argument('--end',type=int)
    q.add_argument('--kind',choices=['point','summary'],help='修订知识点或摘要类型，遵从仅主库规则')
    q.add_argument('--quote-file',help='同一块内确定的完整连续引文，UTF-8，和 start、end 一起使用')
    q=op('archive-whole','归档已明确仅主库的全文，不生成知识点',sid=True,actor=True,note=True);q.add_argument('--rev',type=int)
    q=op('publish','逐项核验后发布到本地工作台',sid=True,actor=True,note=True);q.add_argument('--rev',type=int)
    q=op('withdraw','撤回版本，保留存档引用',sid=True,actor=True,note=True);q.add_argument('--revert',action='store_true')
    op('restore','恢复误撤回的工作或历史版本',sid=True,actor=True,note=True)
    q=op('reopen','重开零草稿或已全退回的提炼任务',sid=True,actor=True,note=True);q.add_argument('--include-skipped',action='store_true')
    op('retry-format','纠正损坏的文件名或扩展名并重新排预检','filename',sid=True,actor=True,note=True)
    q=op('resolve-mode','判定重复投件的收录冲突，不能放宽已有仅主库限制',sid=True,actor=True,note=True)
    q.add_argument('mode',choices=['main_only','full'])
    q=op('search','检索本地已发布内容','query')
    q.add_argument('--limit',type=int,default=8);q.add_argument('--offset',type=int,default=0)
    q.add_argument('--verified-only',action='store_true',help='只查已经复核通过的陈述')
    q=op('read','按引用回读原页、摘录','reference')
    q.add_argument('--archive',action='store_true',help='显式允许查阅未发布或已撤回的原页版本')
    op('verify','验证原件、引用、页版本和可见发布清单')
    op('history','查看单份原件的入库审计事件',sid=True)
    return p

def run(args):
    if args.cmd=='restore-backup':
        from .backup import restore
        return restore(args.name,args.target)
    w=Workbench(args.home)
    if args.cmd=='backup':
        from .backup import create
        return create(w,args.name)
    cmd=args.cmd
    fields=vars(args)
    chosen=lambda parts:{s:fields[s] for s in parts.split()}
    if cmd=='desk':
        from local_web import serve
        from runtime import Hub
        return serve(Hub(),args.port,args.open) or {'closed':True}
    if cmd=='status':
        io.inside(w.home,'输入')
        return dict(**w.status(),unacknowledged=io.unacknowledged(w))
    if cmd=='verify':return w.verify()
    if cmd=='scan':return io.scan(w)
    if cmd=='add':return w.add_file(args.file,receipt=args.receipt,metadata={'main_only':True} if args.main_only else None)
    if cmd=='inspect':return w.inspect_pending(args.limit)
    if cmd=='show':
        item=w.describe(args.sid)
        if not args.detail:
            for k in ['page_fingerprints','page_quality']:item['identity'].pop(k,None)
        return item
    if cmd=='plan':return w.plan(args.sid,**chosen('title category topics actor reason prior decision packet_chars'))
    if cmd=='edit':return w.catalog_edit(args.sid,**chosen('title category topics actor reason'),expected_rev=args.rev)
    if cmd=='draft':return w.preview_drafts(args.sid,limit=args.limit)
    if cmd=='take':return io.take(w,args.stage,args.sid,ocr=args.recognize,lines=args.lines)
    if cmd in ('brief','bind'):
        from .lineform import write_brief,bind_file
        if cmd=='brief':return write_brief(w,args.key)
        return bind_file(w,args.key,args.response,partial=args.partial)
    if cmd=='submit':
        record=json.loads(io.input_bytes(args.response).decode('utf-8-sig'))
        if not isinstance(record,dict):raise ValueError('回复必须是 JSON 对象')
        return io.submit(w,args.key,record,args.actor,salvage=args.salvage)
    if cmd=='ocr':
        text='' if args.blank else io.input_bytes(args.file).decode('utf-8-sig')
        return io.approve_page(w,args.key,text,args.actor,args.reason,confirmed=args.confirmed,blank=args.blank)
    if cmd=='redeliver':return io.retry_delivery(w,args.key,args.saved)
    if cmd=='fail':return io.reject(w,args.key,args.reason)
    if cmd=='retry':
        w.retry(args.job);return dict(id=args.job,state='ready')
    if cmd in ('gaps','retry-gap'):
        from .gaps import list_gaps,retry_gap
        if cmd=='gaps':return list_gaps(w,args.sid,args.offset,args.limit)
        return retry_gap(w,args.sid,args.bid,args.token,args.actor,args.reason)
    if cmd=='pending':return w.pending(args.sid,args.offset,args.limit,all_states=args.all)
    if cmd=='review':return w.review(args.pid,args.decision,args.actor,args.reason)
    if cmd=='undo-review':return w.undo_review(args.pid,args.actor,args.reason)
    if cmd=='revise':
        quote=io.input_bytes(args.quote_file).decode('utf-8-sig') if args.quote_file else None
        return w.revise(args.pid,args.claim,args.actor,args.reason,start=args.start,end=args.end,quote=quote,kind=args.kind)
    if cmd=='archive-whole':return w.archive_whole(args.sid,actor=args.actor,reason=args.reason,expected_rev=args.rev)
    if cmd=='publish':return w.publish(args.sid,actor=args.actor,reason=args.reason,expected_rev=args.rev)
    if cmd=='withdraw':return w.withdraw(args.sid,args.actor,args.reason,revert=args.revert)
    if cmd=='restore':return w.restore(args.sid,args.actor,args.reason)
    if cmd=='reopen':return w.reopen(args.sid,args.actor,args.reason,include_skipped=args.include_skipped)
    if cmd=='retry-format':return w.retry_format(args.sid,args.filename,args.actor,args.reason)
    if cmd=='resolve-mode':return w.resolve_mode(args.sid,args.mode=='main_only',args.actor,args.reason)
    if cmd=='search':
        from .published import Viewer
        response=dict(published=Viewer(w.home).lookup(args.query,args.limit,offset=args.offset,verified_only=args.verified_only))
        return response
    if cmd=='read':
        return w.read(args.reference,archive=args.archive)
    if cmd=='history':
        from contextlib import closing
        sid=w.resolve(args.sid)
        with closing(w.db()) as db:
            return [dict(seq=r[0],action=r[1],detail=json.loads(r[2]),ts=r[3]) for r in db.execute(
                'select seq,kind,detail,ts from events where sid=? order by seq',(sid,))]
    raise ValueError('未识别指令')
def main():
    args=parser().parse_args()
    try:
        result=run(args)
        print(compact(result) if args.compact else json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
        if args.cmd=='scan' and any(x.get('error') for x in result['files']):return 2
    except (ValueError,KeyError,TypeError,ImportError,OSError,sqlite3.Error,RuntimeError) as e:
        print(compact({'error':str(e)[:700],'type':type(e).__name__}),file=sys.stderr)
        return 2
    return 0
if __name__=='__main__':sys.exit(main())
