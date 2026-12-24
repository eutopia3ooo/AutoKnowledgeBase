"""Keep user-chosen scope on every search branch and every attached reference."""
from .evidence import primary,strings
def scope(lib,viewer,spec,facets):
    sid,_=primary(lib,viewer,spec.get('source'),False)
    category=spec.get('category') or None
    facet=spec.get('facet') or None
    kind=spec.get('scope') or 'all'
    checked=spec.get('verified_only',False)
    if type(checked)!=bool or kind not in ('all','point','page','summary','document'):
        raise ValueError('范围为 all、point、page、document 或 summary')
    if checked and kind not in ('point','all'):raise ValueError('仅核验适用于已审核知识点。')
    allowed=None
    if facet:allowed={e['sid'] for f in facets if f['label']==facet for e in f['sources']}
    if sid:allowed={sid} if allowed is None else allowed&{sid}
    return category,checked,allowed,kind
def permits(row,filters):
    category,checked,allowed,kind=filters
    if not row.get('ok') or not row.get('public'):return False
    if category and category!=row.get('category'):return False
    if allowed is not None and row.get('sid') not in allowed:return False
    if checked:return 'point' in row.get('support',[])
    if kind in ('summary','point'):return kind in row.get('support',[])
    return kind=='all' or row.get('whole_page',False)
def compare(lib,viewer,spec,facets=(),*,limit=6,offset=0):
    category,verified,allowed,kind=scope(lib,viewer,spec,facets)
    query=(spec.get('query') or '').strip()
    results=[]
    if not 1<=limit<=30 or offset<0:raise ValueError('分页无效。')
    for q in strings([query]+strings(spec.get('queries'))):
        data=lib.find(q,category=category,allowed=allowed,kind='point' if verified else kind,limit=limit,offset=offset)
        results.append(dict(query=q,role='original' if query==q else 'alternative',
            items=data['items'],next_offset=data['next_offset'],total=data['total']))
    return dict(original=query,paths=results,filters=dict(category=category,verified_only=verified,
        source=spec.get('source'),scope=kind,facet=spec.get('facet')),order='每条查询独立检索。命中预览请结合原文核对。')
