"""One-shot PDF bridge. Input is a byte stream and never an executable path."""
import json,sys
from pathlib import Path
from uuid import uuid4

def run(data,action,opt):
    import pymupdf as pdf
    if len(data)>180*1024**2 or b'%PDF-' not in data[:1024]:raise ValueError('不是可解析的 PDF，或超过单次桥接大小。')
    with pdf.open(stream=data,filetype='pdf') as doc:
        if not doc.is_pdf or doc.needs_pass or not len(doc):raise ValueError('PDF 已加密或无有效页面。')
        if action=='info':
            meta=doc.metadata or {}
            return dict(format='pdf',totalItems=len(doc),itemUnit='page',title=meta.get('title') or '',
                author=meta.get('author'),outline=[dict(depth=i-1,title=t,page=n) for i,t,n in doc.get_toc()[:120]])
        if action=='read':
            a=int(opt.get('startItem',1))
            b=min(len(doc),int(opt.get('endItem') or len(doc)))
            if not 1<=a<=b:raise ValueError('请核对页码。')
            at=int(opt.get('offset',0));limit=int(opt.get('maxChars',16000))
            if at<0 or not 1<=limit<=50000:raise ValueError('请核对读取范围。')
            chunks=[];total=0
            for n in range(a,b+1):
                part=('\n\n' if n>a else '')+'[p. '+str(n)+']\n'+doc[n-1].get_text()
                if total+len(part)>at and total<at+limit:
                    chunks.append(part[max(0,at-total):at+limit-total])
                total+=len(part)
            return dict(content=''.join(chunks),startPage=a,endPage=b,totalPages=len(doc),offset=at,
                        nextOffset=at+limit if at+limit<total else None,totalChars=total)
        if action!='figures':raise ValueError('无此操作。')
        pages=opt['pages'];width=int(opt.get('width',1440))
        if not 64<=width<=4096 or not 1<=len(pages)<=20 or not all(type(n)==int and 1<=n<=len(doc) for n in pages):
            raise ValueError('渲染页码、数量或宽度超出范围。')
        out=Path(opt['outDir'])
        root=Path(__file__).resolve().parents[4]
        if not out.resolve().is_relative_to(root) or out.resolve()!=out:raise ValueError('临时输出越界。')
        out.mkdir(parents=True,exist_ok=True)
        rendered=[]
        for n in pages:
            pg=doc[n-1];scale=width/pg.rect.width
            if width*pg.rect.height*scale>20000000:raise ValueError('图片过大。')
            pix=pg.get_pixmap(matrix=pdf.Matrix(scale,scale),alpha=False)
            p=out/(f'page-{n}-'+uuid4().hex[:10]+'.png')
            with p.open('xb') as f:f.write(pix.tobytes('png'))
            rendered.append(dict(page=n,path=str(p),width=pix.width,height=pix.height))
        return dict(pages=rendered,totalPages=len(doc))

if __name__=='__main__':
    try:
        print(json.dumps(run(sys.stdin.buffer.read(180*1024**2+1),sys.argv[1],json.loads(sys.argv[2])),ensure_ascii=False))
    except Exception as e:
        print(str(e),file=sys.stderr)
        sys.exit(2)
