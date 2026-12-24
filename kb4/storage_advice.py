"""Independent, deduplicated backup bundles."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED
import zlib

from .archive import ROOT, compact, digest, get, hash_file, ro
from intake_lab import backup as bk
from intake_lab.workbench import Workbench, stamp_id

FORMAT = 'kb4-paper-blocks-v1'
BUNDLES = '工作台整合备份'
BLOCK = 65536


def _path(root, relative, is_dir, optional=False):
    """Validate each path component *before* any traversal or resolution."""
    rel = Path(relative)
    if (rel.anchor or not rel.parts or '..' in rel.parts or
            any(':' in s or s.rstrip('. ') != s for s in rel.parts)):
        raise ValueError('非本地相对路径')
    p = root
    for i, part in enumerate(rel.parts):
        p = p / part
        if not bk._check(p, i < len(rel.parts)-1 or is_dir, optional=optional):
            return None
    return p


def _stamp(p):
    st = p.lstat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _sum(p):
    bk._check(p, False)
    before = _stamp(p)
    sha = hash_file(p)
    bk._check(p, False)
    if _stamp(p) != before:
        raise ValueError('文件读取期间变化')
    return sha


def _files(folder):
    """Reject links including broken links, hard links and Windows junctions."""
    for path in sorted(folder.iterdir()):
        folder_entry = stat.S_ISDIR(path.lstat().st_mode)
        bk._check(path, folder_entry)
        if folder_entry:
            yield from _files(path)
        else:
            yield path


def _add_database(zf, path, spec, known):
    bk._file_check(path, spec['gzip_sha256'], spec['gzip_bytes'])
    expected = spec['bytes']
    if type(expected) != int or expected <= 0:
        raise ValueError('数据库大小无效')
    stream = hashlib.sha256()
    blocks = []
    with gzip.open(path,'rb') as fp:
        remaining = expected
        while remaining:
            chunk = fp.read(min(BLOCK,remaining))
            if not chunk:
                raise ValueError('截断的数据库')
            stream.update(chunk)
            remaining -= len(chunk)
            key = digest(chunk)
            if key not in known:
                zf.writestr('db/'+key,chunk)
                known.add(key)
            blocks.append(key)
        if fp.read(1) or stream.hexdigest()!=spec['sha256']:
            raise ValueError('原快照数据库校验失败')
    return blocks


def _transfer(src, out, size, sid):
    if type(size)!=int or size<0:
        raise ValueError('错误的文件长度')
    h = hashlib.sha256()
    count = 0
    for chunk in iter(lambda:src.read(1024**2), b''):
        count += len(chunk)
        if count > size:
            raise ValueError('原件超出记录字节数')
        if out is not None:
            out.write(chunk)
        h.update(chunk)
    if count != size or h.hexdigest()!=stamp_id(sid):
        raise ValueError('原件不完整或内容变化')


def _catalog(zf):
    if len(zf.namelist()) != len(set(zf.namelist())):
        raise ValueError('整合包路径重复')
    if zf.getinfo('index.json').file_size > 64*1024**2:
        raise ValueError('整合包索引太大，请将快照分批打包')
    raw = zf.read('index.json')
    if digest(raw).encode('ascii')!=zf.comment:
        raise ValueError('整合包索引摘要不符')
    index = json.loads(raw)
    if (index['format']!=FORMAT or index['block_size']!=BLOCK or
            not isinstance(index['snapshots'],dict) or not index['snapshots']):
        raise ValueError('整合包版本不符')
    return index


def _read_database(zf,name,entry,out=None):
    manifest = entry['manifest']
    if (manifest['name']!=name or manifest['format']!=bk.FORMAT or
            manifest['version']!=bk.VERSION):
        raise ValueError('快照元数据不匹配')
    spec = manifest['database']
    remaining = spec['bytes']
    if (type(remaining)!=int or remaining<=0 or
            len(entry['blocks'])!=(remaining+BLOCK-1)//BLOCK):
        raise ValueError('数据库块数不符')
    h = hashlib.sha256()
    for sid in entry['blocks']:
        key = 'db/'+stamp_id(sid)
        if zf.getinfo(key).file_size!=min(remaining,BLOCK):
            raise ValueError('数据库块长度不符')
        chunk = zf.read(key)
        if digest(chunk)!=sid:
            raise ValueError('数据库块摘要不符')
        remaining -= len(chunk)
        h.update(chunk)
        if out is not None:
            out.write(chunk)
    if remaining or h.hexdigest()!=stamp_id(spec['sha256']):
        raise ValueError('数据库未能完整还原')


def _read_object(zf,sid,size,out=None):
    key = 'objects/'+stamp_id(sid)
    if zf.getinfo(key).file_size!=size:
        raise ValueError('整合包中原件长度不符')
    with zf.open(key) as fp:
        _transfer(fp,out,size,sid)


def pack_snapshots(names,bundle):
    """Package pre-existing verified backups without modifying or replacing any file."""
    if not isinstance(names,(list,tuple)) or not names:
        raise ValueError('至少需要一个已有工作台快照')
    if len(set(bk._valid_name(v).casefold() for v in names))!=len(names):
        raise ValueError('快照名重复')
    root = bk._workspace()
    dest = root/BUNDLES/bk._valid_name(bundle)
    _,vault,store = bk._vault(False)
    parent = bk._folder(root,BUNDLES,create=True)
    bk._absent(dest)
    refs,objects,blocks = {},{},set()
    legacy_bytes = block_count = 0
    with tempfile.TemporaryDirectory(dir=parent,prefix='.pack-') as work:
        stage = Path(work)
        archive = stage/'snapshots.zip'
        with archive.open('xb') as handle:
            with ZipFile(handle,'w',compression=ZIP_DEFLATED,compresslevel=6) as zf:
                for name in names:
                    folder = bk._folder(vault,name)
                    manifest,ident = bk._read_manifest(folder,name)
                    chunks = _add_database(zf,folder/'work.sqlite.gz',manifest['database'],blocks)
                    block_count += len(chunks)
                    refs[name] = dict(manifest=manifest,source_manifest_sha256=ident,blocks=chunks)
                    legacy_bytes += sum((folder/f).stat().st_size for f in
                                        ('manifest.json','manifest.sha256','work.sqlite.gz'))
                    for sid,size in manifest['inventory']['objects'].items():
                        if sid in objects:
                            if objects[sid]!=size:
                                raise ValueError('同一原件大小不符')
                            continue
                        path = bk._object(store,sid)
                        bk._check(path,False)
                        with path.open('rb') as src,zf.open('objects/'+sid,'w',force_zip64=True) as dst:
                            _transfer(src,dst,size,sid)
                        objects[sid] = size
                        legacy_bytes += size
                data = compact(dict(format=FORMAT,block_size=BLOCK,snapshots=refs)).encode()
                zf.writestr('index.json',data)
                zf.comment = digest(data).encode('ascii')
            bk._sync(handle)
        with ZipFile(archive) as zf:
            check = _catalog(zf)['snapshots']
            if check != refs:
                raise ValueError('回读整合清单失败')
            for name,entry in check.items():
                _read_database(zf,name,entry)
            for sid,size in objects.items():
                _read_object(zf,sid,size)
        size,sha = archive.stat().st_size,_sum(archive)
        bk._install(stage,dest)
    return dict(bundle=bundle,names=list(names),objects=len(objects),original_bytes=sum(objects.values()),
                blocks=block_count,unique_blocks=len(blocks),prior_bytes=legacy_bytes,packed_bytes=size,
                difference_bytes=legacy_bytes-size,sha256=sha,verified=True,
                note='已在全新目录保存整合包。原快照未删。此数值是文件长度对比，不是实际释放空间。')


def restore_snapshot(bundle,name,target):
    """Restore one complete workbench to a new sibling. Never activate a workspace."""
    bk._valid_name(bundle)
    bk._valid_name(name)
    if Path(target).name.casefold() in {BUNDLES.casefold(),'入库工作台','维护工作台','维护备份'}:
        raise ValueError('请使用独立新目录，禁止覆盖或启用工作台')
    target = bk._restore_path(target)
    root = bk._workspace()
    archive = _path(root,Path(BUNDLES)/bundle/'snapshots.zip',False)
    with tempfile.TemporaryDirectory(dir=root,prefix='.unpack-') as work:
        stage = bk._folder(Path(work),'workspace',create=True)
        dbfile = stage/'work.sqlite'
        output = bk._folder(stage,'objects',create=True)
        with ZipFile(archive) as zf:
            entry = _catalog(zf)['snapshots'][name]
            with dbfile.open('xb') as fp:
                _read_database(zf,name,entry,fp)
                bk._sync(fp)
            d = entry['manifest']['database']
            bk._file_check(dbfile,d['sha256'],d['bytes'])
            with closing(ro(dbfile)) as c:
                inventory = bk._validate(c)
            if inventory!=entry['manifest']['inventory']:
                raise ValueError('原件和数据库清单不符')
            for sid,size in inventory['objects'].items():
                path = bk._object(output,sid,create=True)
                with path.open('xb') as fp:
                    _read_object(zf,sid,size,fp)
                    bk._sync(fp)
                bk._file_check(path,sid,size)
        w = Workbench(stage,bootstrap=False)
        verified = w.verify()
        if not verified['passed']:
            raise ValueError('恢复后证据或发布状态不符')
        bk._install(stage,target)
    return dict(bundle=bundle,name=name,target=target.name,verified=verified,
                db_sha256_before_open=d['sha256'],counts=inventory['counts'],activated=False)


