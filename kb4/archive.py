"""Only lightweight, relocatable storage primitives. No corpus on import."""
import hashlib,json,sqlite3,os,secrets
from pathlib import Path
APP=Path(__file__).resolve().parents[1]
# A checkout is flat. The official ZIP separates executable code and mutable data.
PACKAGED=APP.name=="app" and (APP.parent/"deploy.py").is_file() and not (APP/"deploy.py").exists()
PACKAGE=APP.parent if PACKAGED else APP
ROOT=PACKAGE/"data" if PACKAGED else PACKAGE
def get(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def compact(x):return json.dumps(x,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def digest(b):return hashlib.sha256(b).hexdigest()
def hash_file(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def ro(path):
    db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=8)
    db.row_factory=sqlite3.Row
    db.execute('pragma query_only=on')
    db.execute('pragma trusted_schema=off')
    return db
def inside(name):
    p=ROOT/name
    if p.resolve()!=p or p.parent!=ROOT:raise ValueError('组件路径越界')
    return p
def save(path,value):
    p=Path(path)
    if p.resolve()!=p or not p.is_relative_to(ROOT):raise ValueError('写入路径越界')
    tmp=p.with_name('.'+secrets.token_hex(12)+'.part')
    with tmp.open('xb') as f:
        f.write((json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode())
        f.flush();os.fsync(f.fileno())
    os.replace(tmp,p)
