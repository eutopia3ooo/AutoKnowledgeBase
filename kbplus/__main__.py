"""Operator CLI. Nothing is sent to a model unless an explicit local-* command is chosen."""
from __future__ import annotations
from pathlib import Path
import argparse,sys,json,sqlite3,os
from kb4.archive import compact,get,hash_file,ROOT
from .policy import RULES,all_policies
from .level import evaluate,worksheet,questions
from .context import MAX

def textfile(name):
    if name=='-':b=sys.stdin.buffer.read(MAX+1)
    else:
        with Path(name).open('rb') as f:b=f.read(MAX+1)
    if len(b)>MAX:raise ValueError('单个输入限 8 MiB，可拆开处理。')
    return b.decode('utf-16' if b.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig')
def jsonfile(name):
    from .replies import _unique
    return json.loads(textfile(name),object_pairs_hook=_unique)
def target(p):
    p.add_argument('--model',required=True)
    p.add_argument('--port',type=int,required=True)
def query(p):
    p.add_argument('--query',default='')
    p.add_argument('--also',dest='queries',action='append')
    p.add_argument('--source',default='')
    p.add_argument('--category',default='')
    p.add_argument('--facet',default='')
    p.add_argument('--verified-only',action='store_true')
    p.add_argument('--scope',default='all')
    p.add_argument('--limit',type=int,default=6)
    p.add_argument('--offset',type=int,default=0)
def arguments():
    p=argparse.ArgumentParser(description='六项本机建议、回读与模型实测。不会自动写入知识库。')
    sub=p.add_subparsers(dest='op',required=True)
    sub.add_parser('rules');sub.add_parser('state');sub.add_parser('views')
    s=sub.add_parser('search',help='不写日志的扩展检索');query(s)
    s=sub.add_parser('prepare',help='创建本地建议任务');s.add_argument('lane',choices=RULES)
    query(s)
    s.add_argument('--goal',default='');s.add_argument('--candidate',default='')
    s.add_argument('--ref',dest='refs',action='append');s.add_argument('--context')
    s.add_argument('--parent');s.add_argument('--no-neighbors',dest='neighbors',action='store_false')
    s.add_argument('--no-seeds',dest='seeds',action='store_false')
    for op in ('task','item','submit','review','local-propose'):
        s=sub.add_parser(op)
        s.add_argument('id')
        if op=='submit':
            s.add_argument('file',help='UTF8 或带 BOM 的 UTF16 回复文件，- 表示标准输入')
            s.add_argument('--producer',default='本地交接')
        if op=='review':
            s.add_argument('state',choices=['keep','dismiss','pending','defer'])
            s.add_argument('--actor',required=True);s.add_argument('--reason',required=True)
            s.add_argument('--rev',type=int,required=True,help='本次查看时的建议修订号，初次为 0')
        if op=='local-propose':
            target(s);s.add_argument('--assessment')
    s=sub.add_parser('window',help='按任务号和材料号继续读原文')
    s.add_argument('id');s.add_argument('key');s.add_argument('--offset',type=int,default=0);s.add_argument('--limit',type=int,default=3000)
    sub.add_parser('questions',help='只导出题干，不含评分标准')
    s=sub.add_parser('worksheet',help='根据已保存的答卷生成独立评分空表')
    s.add_argument('answers');s.add_argument('--model',required=True);s.add_argument('--configuration',default='')
    s=sub.add_parser('assess');s.add_argument('answers');s.add_argument('sheet')
    s=sub.add_parser('local-test',help='明确向本机指定端口逐题发送 24 条模拟题，不带知识库内容')
    target(s)
    s=sub.add_parser('snapshot',help='只备份本地协作记录至新文件')
    s.add_argument('name')
    return p.parse_args()

def main():
    a=arguments()
    op=a.op
    if op=='rules':return all_policies()
    if op=='questions':return questions()
    if op=='worksheet':return worksheet(a.model,jsonfile(a.answers),a.configuration)
    if op=='assess':return evaluate(jsonfile(a.answers),jsonfile(a.sheet))
    if op=='local-test':
        from .providers import trial,local_chat
        return trial(lambda msgs:local_chat(a.model,a.port,msgs))
    if op=='snapshot':
        from .ledger import Ledger
        return Ledger().snapshot(a.name)
    from runtime import Hub
    hub=Hub()
    desk=hub.desk
    lib=hub.lib
    if op=='state':return desk.state()
    if op=='views':return desk.views()
    if op=='task':return desk.ledger.task(a.id)
    if op=='window':return desk.window(a.id,a.key,a.offset,a.limit)
    if op=='item':return desk.item(a.id)
    if op=='submit':return desk.submit(a.id,textfile(a.file),producer=a.producer)
    if op=='review':return desk.review(a.id,a.state,a.actor,a.reason,expected_rev=a.rev)
    if op=='local-propose':
        from .providers import apply_local
        return apply_local(desk,a.id,a.model,a.port,jsonfile(a.assessment) if a.assessment else None)
    fields={k:v for k,v in vars(a).items() if k not in ('op',) and v is not None}
    if op=='prepare':return desk.prepare(fields)
    if op=='search':
        from .search import compare
        return compare(lib,desk.viewer,fields,desk.views()['facets'] if a.facet else (),limit=a.limit,offset=a.offset)
    raise ValueError('未知操作')
if __name__=='__main__':
    try:
        answer=main()
        if answer is not None:print(compact(answer))
    except (OSError,KeyError,IndexError,TypeError,ValueError,RuntimeError,sqlite3.Error) as exc:
        print('未完成：'+str(exc),file=sys.stderr)
        sys.exit(2)
