"""auto knowledge base operator and Agent CLI. Run with --help. No writes or network on import."""
from __future__ import annotations
import argparse,sys,os,time,json,sqlite3,threading,hashlib
from pathlib import Path
sys.dont_write_bytecode=True
if sys.version_info<(3,11):raise SystemExit('需要 Python 3.11 或更高版本。')
from kb4.archive import ROOT,APP,PACKAGE,compact,hash_file,get
from runtime import Hub,VERSION,capabilities

def parser():
    p=argparse.ArgumentParser(description='auto knowledge base · 本地知识库 '+VERSION)
    p.add_argument('--version',action='version',version=VERSION)
    subs=p.add_subparsers(dest='command',required=True)
    def sub(name,help):return subs.add_parser(name,help=help,description=help)
    s=sub('index','更新本机混合检索及四空间索引。默认按已发布版本增量构建。')
    s.add_argument('--rebuild',action='store_true',help='丢弃旧的派生向量并完整重算，原件和审核记录保留')
    s=sub('associate','按指定空间检索已发布知识点的近邻')
    s.add_argument('point_id')
    s.add_argument('--space',choices=('point','mechanism','function','structure'),default='point')
    s.add_argument('--limit',type=int,default=6);s.add_argument('--offset',type=int,default=0)
    s.add_argument('--same-source',action='store_true',help='也允许同一篇资料中的其他知识点')
    sub('init','在当前程序目录初始化，已有资料保留')
    sub('doctor','检查运行环境及分发文件，不建库')
    sub('status','收件、资料、分类与待审概况')
    sub('verify','核对运行文件、原件、可见记录和引文')
    s=sub('serve','启动本机阅读与上传页面，可附带文件夹监听')
    s.add_argument('--open',action='store_true');s.add_argument('--port',type=int,default=0)
    s.add_argument('--watch',action='store_true')
    s.add_argument('--no-watch',dest='watch',action='store_false',help=argparse.SUPPRESS)
    s.set_defaults(watch=False)
    sub('scan','扫描两个输入目录和预输入，按当前开关处理')
    sub('watch','持续扫描，Ctrl+C 停止')
    s=sub('config','设置新来件的自动行为')
    s.add_argument('--model-window',type=int,help='每批模型正文字符预算，默认 24000')
    s.add_argument('--perspectives',choices=('auto','local'),help='旧文和新知识的四空间侧写可只用本地规则')
    s.add_argument('--gap-review',choices=('core','balanced','full'),help='默认 core 只补查核心疑点，balanced 节选复核，full 全部复读')
    s.add_argument('--model-workers',type=int,choices=[0,1,2],help='模型并发 0 自动、1 串行或 2 并行')
    s.add_argument('--archive',choices=['on','off'],help='仅主库是否自动整篇归档')
    s.add_argument('--draft',choices=['on','off'],help='普通资料是否自动编目并提取原句')
    s.add_argument('--maintenance',choices=['on','off'],help='服务运行时自动检查原件并提议新关联')
    s.add_argument('--hours',type=int,help='维护间隔，1 到 720 小时')
    s=sub('maintain','查看最近维护结果和待审关联，默认不执行')
    s.add_argument('--run',action='store_true',help='立即检查原件及关联，不改变定期开关')
    s.add_argument('--limit',type=int,default=8,help='本轮关联建议数量上限，1 到 50')
    s=sub('instruction','创建一条预输入，文本内容视作资料，不执行')
    src=s.add_mutually_exclusive_group(required=True)
    src.add_argument('--text');src.add_argument('--file',type=Path)
    s.add_argument('--main-only',action='store_true')
    s=sub('fetch','独立论文检索与全文定位工具，按明确参数调用。需要 Node.js 20.11+')
    src=s.add_mutually_exclusive_group(required=True)
    src.add_argument('--file')
    src.add_argument('--json')
    s=sub('preinput','只解析协议。加 --submit 才会进入预输入队列')
    src=s.add_mutually_exclusive_group(required=True)
    src.add_argument('--file',type=Path);src.add_argument('--text')
    s.add_argument('--main-only',action='store_true');s.add_argument('--submit',action='store_true')
    s=sub('check-paper','检查本地 PDF 完整性及首页题名、作者和 DOI 字面命中，只提供线索')
    s.add_argument('file')
    for key in ('title','doi','author'):s.add_argument('--'+key,default='')
    sub('queue','查看已扫描的预输入指令')
    s=sub('claim','Agent 领取一条预输入，领取凭据请私密保管')
    s.add_argument('--actor',required=True);s.add_argument('--id')
    s=sub('finish','校验交付、归档指令与回执，完成后请运行 scan')
    s.add_argument('key');s.add_argument('--output',action='append',required=True,help='相对 输入/ 路径，可重复')
    s.add_argument('--notes',default='');s.add_argument('--link',action='append')
    s=sub('release','退回暂时无法完成的预输入')
    s.add_argument('key');s.add_argument('--reason',required=True)
    s=sub('search','检索当前发布内容，保留可回读证据')
    s.add_argument('query',nargs='?',default='');s.add_argument('--also',action='append',default=[])
    s.add_argument('--mode',choices=['all','full','main_only'],default='all')
    s.add_argument('--kind',choices=['all','point','summary','page','document'],default='all')
    s.add_argument('--lexical',action='store_true',help='本次只匹配词项，不调用向量后端')
    s.add_argument('--category');s.add_argument('--facet',default='')
    s.add_argument('--limit',type=int,default=10);s.add_argument('--offset',type=int,default=0)
    s=sub('read','按完整 paper:// 地址回读当前证据')
    s.add_argument('reference');s.add_argument('--offset',type=int,default=0);s.add_argument('--limit',type=int,default=3000)
    s=sub('region','按区域或原文引用回读 PDF 坐标、原文，可导出局部 PNG')
    s.add_argument('reference');s.add_argument('--output')
    sub('graph','本地内容近邻、同读组、保留的关系')
    sub('mcp','只读 stdio MCP 服务。需要可选依赖 mcp')
    for cmd in ('embed','nearest','pipeline'):
        desc=dict(embed='提取已发布的代表性文本并调用本机嵌入服务生成索引',nearest='使用已建向量索引和指定本机模型查相似资料',
                  pipeline='可选 AI 流程。先关闭自动原句草稿。默认一轮、需要人工复核。')
        s=sub(cmd,desc[cmd])
        s.add_argument('--model',required=cmd!='pipeline')
        s.add_argument('--port',type=int,required=cmd!='pipeline')
        if cmd=='nearest':s.add_argument('query');s.add_argument('--limit',type=int,default=10)
        if cmd=='pipeline':
            s.add_argument('--dry-run',action='store_true',help='仅列出已预检且尚未处理的资料，不会扫描或调用服务')
            s.add_argument('--watch',action='store_true');s.add_argument('--limit',type=int,default=4)
            s.add_argument('--auto-publish',action='store_true',help='另一个模型全数复核通过后自动发布')
            s.add_argument('--review-model');s.add_argument('--review-port',type=int)
    s=sub('bundle','把工作台快照整合到新包')
    s.add_argument('bundle');s.add_argument('names',nargs='+')
    s=sub('unbundle','从多代快照中恢复到新目录')
    s.add_argument('bundle');s.add_argument('name');s.add_argument('target')
    sub('paper','论文、版本、复核、备份等。运行 paper --help')
    sub('assist','六项维护、模型评测、提案及复核。运行 assist --help')
    return p

def manifest():
    meta=APP/'manifest.json'
    if not meta.is_file():raise ValueError('缺少 manifest.json，请从完整分发包重新解压。')
    table=get(meta)
    if table['version']!=VERSION or not table.get('files'):raise ValueError('分发清单版本不符。')
    for rel,record in table['files'].items():
        p=PACKAGE/rel
        if not p.is_relative_to(PACKAGE) or p.resolve()!=p or not p.is_file() or p.stat().st_size!=record['bytes'] or hash_file(p)!=record['sha256']:
            raise ValueError('缺失或有改动 '+rel)
    return dict(version=VERSION,checked=len(table['files']),passed=True)

def pipeline(h,a):
    from pipeline import run
    if a.dry_run and a.watch:raise ValueError('预演为单轮，不能同时持续运行。')
    if not a.dry_run:
        if not a.model or not a.model.strip() or not a.port or not 1<=a.port<=65535 or a.limit<1:
            raise ValueError('请指定有效的 --model、--port 和任务数量。')
        if a.auto_publish and (not (a.review_model or '').strip() or a.review_model.strip().casefold()==a.model.strip().casefold()
                  or (a.review_port is not None and not 1<=a.review_port<=65535)):
            raise ValueError('需要独立的复核模型和有效端口。')
        if not a.auto_publish and (a.review_model or a.review_port):raise ValueError('只有明确开启自动发布才能使用复核端点。')
    while True:
        if not a.dry_run:
            if h.read_settings()['automation']:raise ValueError('已由常驻模型处理新来件。切换到独立流水线前用 deploy.py --disconnect-model。')
            if h.read_settings()['autoDraft']:raise ValueError('请先执行 python kb.py config --draft off，避免原句草稿占用任务。')
            h.scan(force=not a.watch)
        r=run(h,a.model,a.port,auto_publish=a.auto_publish,review_model=a.review_model,
              review_port=a.review_port,limit=a.limit,dry_run=a.dry_run)
        if not a.watch:return r
        if r['items']:print(compact(r),flush=True)
        time.sleep(h.settings['interval'] if r['ok'] else max(30,h.settings['interval']))

def main():
    if sys.argv[1:2]==['paper']:
        args=sys.argv[2:]
        if args==['scan']:sys.argv[1:]=args
        elif args[:1]==['desk']:sys.argv[1:]=['serve',*args[1:]]
        else:
            from intake_lab.__main__ import main as paper
            sys.argv[1:]=args
            sys.exit(paper())
    if sys.argv[1:2]==['assist']:
        from kbplus.__main__ import main as assist
        sys.argv.pop(1)
        return assist()
    a=parser().parse_args()
    cmd=a.command
    if cmd=='check-paper':
        from preinput import check_pdf
        return check_pdf(a.file,a.title,a.doi,a.author)
    if cmd=='preinput':
        from preinput import parse
        raw=a.text if a.text is not None else a.file.read_text('utf-8-sig')
        envelope=parse(raw,a.main_only)
        if not envelope['ok'] or not a.submit:return envelope
        return dict(envelope,receipt=Hub().inbox.instruction(raw,envelope['mode']=='main_only'))
    if cmd=='fetch':
        import subprocess,shutil
        node=shutil.which('node')
        if not node:raise ValueError('未检测到 Node.js，请按 skills/paper-retrieval/METHODS.md 使用本地等效工具。')
        call=[node,str(APP/'skills/paper-retrieval/paper.mjs'),*(['--file',a.file] if a.file else ['--json',a.json])]
        result=subprocess.run(call,env=dict(os.environ,AKB_PYTHON=sys.executable),capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        sys.stdout.buffer.write(result.stdout)
        sys.stderr.buffer.write(result.stderr)
        sys.exit(result.returncode)
    if cmd=='doctor':
        info=capabilities()
        return dict(ok=info['fts5'],runtime=info,package=manifest())
    if cmd=='mcp' and not capabilities()['mcp']:raise ValueError('当前 Python 环境缺少 mcp，见部署说明。')
    if cmd=='verify':checked=manifest()
    h=Hub();q=h.inbox
    if cmd=='index':
        result=h.engine.build(rebuild=a.rebuild)
        return dict(result,enhancements=h.engine.status())
    if cmd=='associate':
        from agent_tools import _Public
        return _Public(h).associate(a.point_id,a.space,a.limit,not a.same_source,a.offset)
    if cmd=='init':return dict(ok=True,version=VERSION,directory=str(ROOT),counts=h.home()['counts'])
    if cmd=='status':
        from enhancements import offer
        return dict(h.home(),enhancement_offer=offer(h.settings))
    if cmd=='verify':return dict(package=checked,library=h.w.verify())
    if cmd=='serve':
        from local_web import serve
        return serve(h,a.port,a.open,a.watch)
    if cmd=='watch':return h.watch(threading.Event())
    if cmd=='scan':return h.scan(True)
    if cmd=='maintain':
        import maintenance
        if not 1<=a.limit<=50:raise ValueError('请求数量应在 1 到 50 之间。')
        return maintenance.run(h,limit=a.limit) if a.run else maintenance.summary(h,limit=a.limit)
    if cmd=='config':
        v={k:b=='on' for k,b in [('autoArchive',a.archive),('autoDraft',a.draft),('maintenance',a.maintenance)] if b is not None}
        if a.model_window is not None:v['modelWindow']=a.model_window
        if a.perspectives is not None:v['perspectives']=a.perspectives
        if a.gap_review is not None:v['gapReview']=a.gap_review
        if a.model_workers is not None:v['modelWorkers']=a.model_workers
        if a.hours is not None:v['maintenanceHours']=a.hours
        return h.configure(v) if v else h.settings
    if cmd=='instruction':return q.instruction(a.text if a.text is not None else a.file.read_text('utf-8-sig'),a.main_only)
    if cmd=='queue':return dict(items=q.queue(),issues=q.issues())
    if cmd=='claim':return q.claim(a.actor,a.id)
    if cmd=='finish':return q.finish(a.key,a.output,notes=a.notes,links=a.link)
    if cmd=='release':return q.release(a.key,a.reason)
    if cmd=='search':return h.lib.library(h.desk,a.query,a.also,a.facet,mode=a.mode,kind=a.kind,
                    category=a.category,limit=a.limit,offset=a.offset,lexical=a.lexical)
    if cmd=='read':return h.lib.viewer.window(a.reference,a.offset,a.limit)
    if cmd=='region':
        from region import run
        return run(h.lib,a.reference,a.output)
    if cmd=='graph':return h.lib.graph(h.desk)
    if cmd=='pipeline':return pipeline(h,a)
    if cmd=='mcp':
        import agent_tools
        return agent_tools.run(h)
    if cmd in ('embed','nearest'):
        from similarity import build,nearest
        if cmd=='embed':return build(h.lib,a.model,a.port)
        return nearest(h.lib,a.query,a.model,a.port,a.limit)
    if cmd in ('bundle','unbundle'):
        from kb4.storage_advice import pack_snapshots,restore_snapshot
        if cmd=='bundle':return pack_snapshots(a.names,a.bundle)
        return restore_snapshot(a.bundle,a.name,a.target)
    raise ValueError('未知命令。')

if __name__=='__main__':
    try:
        if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
        r=main()
        if r is not None:
            print(compact(r))
            if isinstance(r,dict) and r.get('ok') is False:sys.exit(2)
    except KeyboardInterrupt:pass
    except (ValueError,RuntimeError,TypeError,KeyError,IndexError,sqlite3.Error,ImportError,OSError,OverflowError) as exc:
        print(compact(dict(error=str(exc)[:700],type=type(exc).__name__)),file=sys.stderr)
        sys.exit(2)
