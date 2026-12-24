"""Only explicit intake controls and user-entered category names."""
from __future__ import annotations
import re
import unicodedata as ud
from pathlib import PurePosixPath
VERSION = 'local-1'
MAIN_DIR=frozenset({"仅主库","main_only","main-only"})
MAIN_TAG=re.compile(r"(?:\[|【)\s*(?:仅主库|main[_-]?only)\s*(?:\]|】)",re.I)
MAIN_BODY=re.compile(
    r"<!--\s*kb\s*:\s*main[_-]?only\s*-->|"
    r"^\s*(?:kb_mode\s*:\s*main[_-]?only|main_only\s*:\s*true)\s*$|"
    r"^\s*(?:#{1,3}\s*)?(?:\[|【)\s*(?:仅主库|main[_-]?only)\s*(?:\]|】)",re.I|re.M)

def main_markers(original_name="",input_path="",metadata=None,first_page=""):
    meta=metadata or {}
    parts=[p.strip().lower() for p in PurePosixPath(str(input_path).replace("\\","/")).parts[:-1]]
    signals=[]
    if meta.get('main_only') is True or str(meta.get('kb_mode') or '').strip().lower() in MAIN_DIR:
        signals.append("metadata")
    if any(m in p for p in parts for m in MAIN_DIR):signals.append("directory")
    if MAIN_TAG.search(original_name) or any(m in original_name.casefold() for m in MAIN_DIR):signals.append("filename")
    if MAIN_BODY.search(first_page[:1500]):signals.append("document_marker")
    return signals

def label(value):
    if not isinstance(value, str):
        raise ValueError('分类层级必须为文本')
    s = ud.normalize("NFC", value).strip()
    if not s or len(s) > 150 or '\0' in s:
        raise ValueError('分类需要非空名称，最多 150 字')
    return s

def validate_route(route):
    if route is None:return {}
    if isinstance(route,str):
        route=route.strip()
        lower=route.casefold()
        if lower in MAIN_DIR or lower in ("full","完整","完整收录"):
            return dict(main_only=lower in MAIN_DIR)
        parts=route.split('/')
        route=dict(category=parts[0],topic_path=parts[1:])
    if not isinstance(route,dict) or not route:raise ValueError('人工分流格式无效')
    allowed={'category','topic_path','secondary_topics','main_only','kb_mode','material_type'}
    if set(route)-allowed:raise ValueError('人工分流包含未知字段')
    out={}
    if 'category' in route:out['category']=label(route['category'])
    for k in ('topic_path','secondary_topics'):
        if k not in route:continue
        items=route[k]
        if not isinstance(items,list):
            raise ValueError('主题层级或附加主题无效')
        out[k]=[label(x) for x in items]
    if out.get('topic_path') and not out.get('category'):raise ValueError('人工主题缺少大类')
    if 'main_only' in route:
        if type(route['main_only']) is not bool:raise ValueError('main_only 必须是布尔值')
        out['main_only']=route['main_only']
    if 'kb_mode' in route:
        mode=str(route['kb_mode']).strip().lower()
        if mode not in MAIN_DIR and mode!='full':raise ValueError('未知入库模式')
        value=mode in MAIN_DIR
        if 'main_only' in out and value!=out['main_only']:raise ValueError('人工分流模式互相冲突')
        out['main_only']=value
    if 'material_type' in route:out['material_type']=label(route['material_type']).lower().lstrip('.')
    return out