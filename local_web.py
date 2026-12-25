"""Local reader. Only same-origin deposits and explicitly versioned approvals can write."""
from __future__ import annotations
from contextlib import closing
from urllib.parse import urlsplit, parse_qs, quote
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json, re, threading, webbrowser, sqlite3, secrets
from kb4.archive import APP
from intake_lab.workbench import make_ref
from runtime import VERSION
import deposit

STATIC={'/':'index.html','/reading.css':'reading.css','/reading.js':'reading.js',
        '/deposit.css':'deposit.css','/deposit.js':'deposit.js',
        '/graph.js':'graph.js','/graph.css':'graph.css',
        '/finish.js':'finish.js','/finish.css':'finish.css','/portal.css':'portal.css','/portal.js':'portal.js',
        '/pdf.css':'pdf.css','/pdf.js':'pdf.js','/island.svg':'island.svg'}
MIME={'css':'text/css','html':'text/html','svg':'image/svg+xml','js':'text/javascript'}

def find_in(lib,sid,q,offset,limit):
    lib.get_doc(sid)
    q=q.strip()
    if not q or len(q)>512 or offset<0 or not 1<=limit<=100:raise ValueError('请检查关键词和读取范围。')
    pattern=re.compile(r'\s+'.join(re.escape(word) for word in q.split()),re.I)
    total=0
    items=[]
    with closing(lib.viewer.db()) as db:
        db.execute('begin')
        for p in db.execute("""select a.* from active_pages a join publications u using(sid)
                                  where a.sid=? and u.visible=1 order by n""",(sid,)):
            page,ch,rev=p['n'],p['channel'],p['revision']
            text=lib.viewer._read_page(db,sid,page,ch,rev)
            for m in pattern.finditer(text):
                if offset<=total<offset+limit:
                    lo,hi=m.span()
                    items.append(dict(page=page,offset=lo,end=hi,preview=text[max(0,lo-42):hi+75],
                                      reference=make_ref(sid,page,ch,rev,lo,hi)))
                total+=1
    return dict(items=items,total=total,next_offset=offset+limit if offset+limit<total else None)

class Web(ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,hub,port=0,instance=None):
        super().__init__(('127.0.0.1',port),Handler)
        self.hub=hub
        self.host='127.0.0.1:'+str(self.server_port)
        self.origin='http://'+self.host
        self.instance=instance or secrets.token_hex(16)
        self.lookup_lock=threading.Lock()
        self.deposit_token=secrets.token_urlsafe(32)
        self.deposits=threading.BoundedSemaphore(2)

class Handler(BaseHTTPRequestHandler):
    server_version='auto-knowledge-base'
    sys_version=''
    def log_message(self,*args):pass
    def send_bin(self,data,mime,code=200,filename=None):
        self.send_response(code)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Cross-Origin-Resource-Policy','same-origin')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; font-src 'self'")
        if filename:self.send_header('Content-Disposition',"attachment; filename*=UTF-8''"+quote(filename,safe=''))
        if code==405:self.send_header('Allow','GET, HEAD, POST' if self.path in ('/api/deposit','/api/approve-core') else 'GET, HEAD')
        self.end_headers()
        if self.command!='HEAD':self.wfile.write(data)
    def send_json(self,obj,code=200):
        self.send_bin(json.dumps(obj,ensure_ascii=False,allow_nan=False).encode(),'application/json; charset=utf-8',code)
    def do_GET(self):
        try:self.dispatch()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):pass
        except (ValueError,KeyError,IndexError) as e:self.send_json(dict(error=str(e)[:280]),400)
        except (FileNotFoundError,PermissionError):self.send_json(dict(error='找不到该原件或页面。'),404)
        except (OSError,sqlite3.Error):self.send_json(dict(error='读取暂时不可用，请稍后重试。'),503)
        except Exception:self.send_json(dict(error='无法读取，请通过本机诊断检查数据和依赖。'),500)
    do_HEAD=do_GET
    def readonly(self):self.send_json(dict(error='此处不支持该操作。'),405)
    do_PUT=do_PATCH=do_DELETE=do_OPTIONS=do_TRACE=readonly
    def do_POST(self):
        self.close_connection=True
        if self.path not in ('/api/deposit','/api/approve-core'):return self.readonly()
        try:self.receive_file()
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
        except (ValueError,IndexError) as e:self.send_json(dict(error=str(e)[:200]),400)
        except TimeoutError:self.send_json(dict(error='上传超时，请重试。'),408)
        except (OSError,sqlite3.Error,RuntimeError):
            self.send_json(dict(error='收件暂未完成，请稍后重试。'),503)
        except Exception:self.send_json(dict(error='无法确认收件，请查看进度后重试。'),500)
    def receive_file(self):
        s=self.server;h=self.headers
        keys=h.get_all('X-AKB-Token',[])
        if (h.get_all('Host')!=[s.host] or h.get_all('Origin')!=[s.origin]
            or h.get_all('Sec-Fetch-Site',[]) not in ([],['same-origin'])
            or len(keys)!=1 or not keys[0].isascii() or not secrets.compare_digest(keys[0],s.deposit_token)):
            return self.send_json(dict(error='本机服务已更换或请求来源不匹配，请重试。'),403)
        sizes=h.get_all('Content-Length',[])
        if ('Transfer-Encoding' in h or len(sizes)!=1 or not re.fullmatch(r'[1-9][0-9]{0,11}',sizes[0])):
            return self.send_json(dict(error='文件为空或长度不明确。'),400)
        if self.path=='/api/approve-core':
            from core_flow import approve_core
            size=int(sizes[0])
            if (h.get_all('Content-Type')!=['application/json'] or 'Content-Encoding' in h or size>512):
                return self.send_json(dict(ok=False,error='批准请求格式无效。'),400)
            self.connection.settimeout(8)
            raw=self.rfile.read(size)
            if len(raw)!=size:raise ValueError('请求未传完。')
            try:
                obj=json.loads(raw.decode('utf8'))
                if (not isinstance(obj,dict) or set(obj)!={'sid','revision'} or
                        not all(isinstance(v,str) and re.fullmatch('[0-9a-f]{64}',v) for v in obj.values())):
                    raise ValueError('缺少有效的资料版本。')
                return self.send_json(approve_core(s.hub,**obj))
            except (KeyError,ValueError) as e:
                return self.send_json(dict(ok=False,error=str(e)[:200]),409)
        if h.get_all('Content-Type')!=['application/octet-stream'] or 'Content-Encoding' in h:
            return self.send_json(dict(error='请直接选择原文件。'),415)
        size=int(sizes[0])
        meta=deposit.metadata(h)
        note=meta[1]=='preinput' and meta[-1] in deposit.NOTES
        if size>(deposit.MAX_NOTE if note else deposit.MAX_BYTES):
            return self.send_json(dict(error='文字要求最多 2 MB。' if note else '超过 128 MB，请让 AI 助手用本机文件夹导入。'),413)
        if not s.deposits.acquire(blocking=False):
            return self.send_json(dict(error='还有文件正在上传，请稍后重试。'),429)
        try:
            self.connection.settimeout(45)
            data=self.rfile.read(size)
            if len(data)!=size:raise ValueError('文件没有传完，请重试。')
            self.send_json(deposit.submit(s.hub,meta,data))
        finally:s.deposits.release()
    def dispatch(self):
        u=urlsplit(self.path);s=self.server;h=s.hub
        if (len(self.path)>16000 or u.scheme or u.netloc or self.headers.get_all('Host')!=[s.host]
            or self.headers.get_all('Origin',[]) not in ([],[s.origin])
            or self.headers.get_all('Sec-Fetch-Site',[]) not in ([],['same-origin'],['none'])):
            return self.send_json(dict(error='仅限本机同源请求。'),403)
        if u.path in STATIC:
            file=STATIC[u.path];mime=MIME[file.rsplit('.',1)[1]]
            return self.send_bin((APP/'ui'/file).read_bytes(),mime+'; charset=utf-8')
        if u.path=='/favicon.ico':return self.send_bin(b'','image/x-icon',204)
        values=parse_qs(u.query,max_num_fields=60)
        def param(k,default=''):return values.get(k,[default])[0]
        def n(k,d):return int(param(k,d))
        lib=h.lib
        h.engine.background=True
        sid=param('sid')
        if u.path=='/api/health':
            return self.send_json(dict(version=VERSION,instance=s.instance,ready=True,watching=h.watching,
                                       lastScan=h.last_scan,scanError=bool(h.failure)))
        if u.path=='/api/home':return self.send_json(h.home())
        if self.path=='/api/deposit':return self.send_json(deposit.options(s.deposit_token))
        if u.path=='/api/graph':
            from knowledge_graph import view
            return self.send_json(view(h,param('q'),n('offset',0),sid))
        if u.path=='/api/library':
            with s.lookup_lock:
                out=lib.library(h.desk,param('q'),values.get('also',[]),param('facet'),
                    category=param('category'),mode=param('mode','all'),kind=param('kind','all'),
                    limit=n('limit',20),offset=n('offset',0))
            return self.send_json(out)
        if u.path=='/api/read':
            return self.send_json(lib.read(sid,n('page',1),n('offset',0),n('limit',5000)))
        if u.path=='/api/layout':
            import layout
            return self.send_json(layout.reflow(lib,sid,n('page',1)))
        if u.path=='/api/find':
            return self.send_json(find_in(lib,sid,param('q'),n('offset',0),n('limit',100)))
        if u.path in ('/api/pdf.png','/api/locate'):
            import pdfview
            box=[float(v) for v in param('box').split(',')] if 'box' in values else None
            page=n('page',1)
            if u.path=='/api/pdf.png':
                return self.send_bin(pdfview.render(lib,sid,page,box,float(param('scale',1.8))),'image/png')
            return self.send_json(pdfview.locate(lib,sid,page,n('start',0) if 'start' in values else None,
                                                 n('end',0) if 'end' in values else None,box))
        if u.path=='/api/original':
            d=lib.get_doc(sid)
            data=lib.viewer.original(sid)
            lib.get_doc(sid)
            return self.send_bin(data,'application/octet-stream',filename=d['name'])
        self.send_json(dict(error='无此页面。'),404)

def serve(hub,port=0,launch=False,watch=False):
    stop=threading.Event()
    with Web(hub,port) as s:
        if watch:
            worker=threading.Thread(target=hub.watch,args=(stop,),name='local-inbox',daemon=True)
            worker.start()
        print(s.origin+'/',flush=True)
        if launch:webbrowser.open(s.origin+'/',new=2)
        try:s.serve_forever()
        except KeyboardInterrupt:pass
        finally:
            stop.set()
            if watch:worker.join(20)
