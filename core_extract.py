"""Document-aware core claims, grounded in the workbench's original text blocks.

The provider wrapper owns durable caching. Every request is independent of the
completion order of its peers. Character budgets bound *input* only. A response
can contain as many distinct contributions as the material supports, or none.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from collections import deque
from json import JSONDecodeError
import re

from intake_lab.workbench import nonempty

EXTRACT_INSTRUCTIONS = (
    '通读题名、全篇抽样 overview 和相邻语境，自主判断这篇材料想解决的问题和核心贡献。'
    '只从 blocks 选取对理解整篇不可替代、可独立复用的核心知识。依材料决定数量，可以为空。'
    '不要逐句拆点、凑数量或输出摘要。合并重复结论。背景、例举、常规步骤、辅助数值等只留在全文；'
    '若方法本身构成创新、关键反例改变结论等，按实际意义判断。保留必要条件、范围、否定、数值及单位。'
    '每条要能由同一块中一段连续原文完整支撑；宁可缩小主张，也不拼接或猜测。'
    'overview、before、after 仅供理解，不得从中取证。'
    '只返回 JSON 对象 {"claims":[{"block":"b1","claim":"核心陈述","quote":"该块连续逐字原文"}],'
    '"reason":"结合内容说明其余块为何没有新增核心知识"}。block 使用所给 id。'
    '引文在块内重复时，另给 start（块内从 0 开始的字符位置）。'
    '也可用 lines:[首行号,末行号] 代替 quote，按该块换行从 1 起编号，含首尾。'
    '有不同留空理由可另给 empty:[{"block":"b2","reason":"本块留空依据"}]。'
    '常规步骤、资料性细节和重复内容直接留空，不因格式、措辞或缺少单独价值要求重读。'
    '只有可能漏掉核心贡献或改变主结论的条件时，在对应 empty 条目中加 "defer":true 并写明疑点。'
    '若 blocks 带 issue，按各块的疑点独立补查。不同块可能不连续，不能拼接取证。'
    '整组无新增核心知识时返回空 claims 和具体 reason。无法判断时可返回 {"defer":true,"reason":"疑点"}。'
)


def _overview(pages):
    """Use a title-side excerpt and distributed samples, without guessing sections."""
    size = len(pages)
    result = []
    for i in sorted({0, (size - 1) // 4, (size - 1) // 2, 3 * (size - 1) // 4, size - 1}):
        text = pages[i]
        result.append(dict(page=i + 1, text=text[:800 if not i else 350]))
    if size == 1 and len(pages[0]) > 1200:
        text = pages[0]
        result += [dict(page=1, text=text[len(text)//2:len(text)//2+400]),
                   dict(page=1, text=text[-450:])]
    return result


def _context(title, pages, n, lo, hi):
    body = pages[n - 1]
    before, after = body[max(0, lo - 480):lo], body[hi:hi + 480]
    if len(before) < 480 and n > 1:
        before = (pages[n - 2][-480:] + '\n' + before)[-480:]
    if len(after) < 480 and n < len(pages):
        after = (after + '\n' + pages[n][:480])[:480]
    return dict(title=title, page=n, page_start=lo, text=body[lo:hi], before=before, after=after)


def _groups(w, source, pages, coverage, budget):
    from pipeline import _Changed, _Defer
    info = source['identity']
    title = info.get('title') or source['name']
    if len(pages) != info['page_count']:
        raise _Changed('原页数已变化')
    groups, batch, used, number = [], [], 0, 0
    for n, page in enumerate(pages, 1):
        layer = w._layer(source['sid'], n, 'native', page, info['page_quality'][n-1]['quality'])
        if not layer['blocks']:
            raise _Defer('缺少可直接读取的正文，待补全原页文字后再提炼')
        for bid, _, _, _, _, lo, hi, role in layer['blocks']:
            if role == 'skip_references':
                coverage[bid] = dict(decision=role, page=n, reason='页和分块均被参考文献规则识别，已保留原文')
                continue
            if batch and used + hi - lo > budget:
                groups.append(batch)
                batch, used = [], 0
            number += 1
            batch.append((f'b{number}', bid, _context(title, pages, n, lo, hi)))
            used += hi - lo
    if batch:
        groups.append(batch)
    if not groups:
        raise _Defer('全文没有可提炼的正文块')
    return groups


def _folded_span(text, quote):
    """Map one unique whitespace-equivalent occurrence to raw offsets.

    Keep one character for every whitespace run, including at the edges.
    No case folding, punctuation, hyphen, Unicode or word-boundary edits.
    """
    key = re.sub(r'\s+', ' ', quote)
    folded = re.sub(r'\s+', ' ', text)
    first = folded.find(key)
    if first < 0:
        raise ValueError('引文无法在本块逐字定位')
    if folded.find(key, first + 1) >= 0:
        raise ValueError('折叠空白后引文不唯一，请提供原文和位置')
    offsets = [m.start() for m in re.finditer(r'\s+|\S', text)]
    offsets.append(len(text))
    return offsets[first], offsets[first + len(key)]


def _quote(text, item):
    from pipeline import _claim
    if item.get('kind', 'point') != 'point':
        raise ValueError('只接收核心知识点')
    if 'lines' in item:
        span = item['lines']
        if not isinstance(span, list) or len(span) != 2 or not all(type(v) is int for v in span):
            raise ValueError('引文行号无效')
        lines = text.split('\n')
        a, b = span
        if not 1 <= a <= b <= len(lines):
            raise ValueError('引文行号超出正文块')
        lo = sum(len(line) + 1 for line in lines[:a-1])
        quote = '\n'.join(lines[a-1:b])
        start = item.get('start', lo)
        if item.get('quote', quote) != quote or type(start) is not int or start != lo:
            raise ValueError('引文与行号不一致')
        item = dict(item, quote=quote, start=lo)
    else:
        quote = item.get('quote')
        if isinstance(quote, str) and quote.strip() and quote not in text:
            lo, hi = _folded_span(text, quote)
            # Explicit positions refer to the original block, never to a normalized copy.
            item = dict(item, quote=text[lo:hi], start=item.get('start', lo))
    return _claim(text, item)


class _InvalidReply(ValueError):
    """A malformed answer can be re-requested without repeating valid blocks."""

    def __init__(self, message, valid=(), partial=None, deferred=None):
        super().__init__(message)
        self.valid = valid
        self.partial = partial or {}
        self.deferred = deferred or {}


def _decode(batch, answer):
    from pipeline import _Defer
    by_id = {key: ctx for key, _, ctx in batch}
    if isinstance(answer, dict) and (answer.get('defer') or answer.get('needs_review')):
        raise _Defer(str(answer.get('reason') or '模型暂无法判断核心知识')[:300])
    if not isinstance(answer, dict) or not isinstance(answer.get('claims'), list):
        raise _InvalidReply('缺少核心知识列表')
    parts = {key: [] for key in by_id}
    deferred = {}
    for item in answer['claims']:
        if not isinstance(item, dict):
            raise _InvalidReply('核心知识需为对象')
        key = item.get('block')
        if key is None and len(batch) == 1:
            key = batch[0][0]
        if key is None and isinstance(item.get('quote'), str):
            matches = [k for k, ctx in by_id.items() if item['quote'] in ctx['text']]
            if len(matches) == 1:
                key = matches[0]
        if not isinstance(key, str) or key not in by_id:
            raise _InvalidReply('缺少可唯一定位的块号')
        if item.get('defer') or item.get('needs_review'):
            deferred[key] = item.get('reason') or '该块的核心知识需要再次判断'
        else:
            parts[key].append(item)
    reasons = {}
    empty = answer.get('empty', [])
    if not isinstance(empty, list):
        raise _InvalidReply('留空记录须为列表')
    for note in empty:
        k = note.get('block') if isinstance(note, dict) else None
        if not isinstance(k, str) or k not in by_id or k in reasons:
            raise _InvalidReply('留空块号错误、重复或与提炼结果冲突')
        reasons[k] = note.get('reason')
        if note.get('defer') or note.get('needs_review'):
            deferred[k] = note.get('reason') or '该块的核心知识需要再次判断'
        elif parts[k]:
            raise _InvalidReply('留空与提炼结果冲突')
    valid, partial, held, errors = [], {}, {}, []
    for key, bid, ctx in batch:
        items, reason, issue = [], None, None
        for item in parts[key]:
            try:
                items.append(_quote(ctx['text'], item))
            except ValueError as exc:
                issue = str(exc)
        if key in deferred:
            issue = held[bid] = str(deferred[key])[:300]
        elif not parts[key]:
            try:
                reason = nonempty(reasons.get(key, answer.get('reason')), '留空原因', 1200)
            except ValueError as exc:
                issue = str(exc)
        if issue is None:
            valid.append((bid, ctx, items, reason))
        else:
            partial[bid] = items
            errors.append(f'{key} {issue}')
    if errors:
        raise _InvalidReply(errors[0], valid, partial, held)
    return valid


def _pending_reason(ctx, issue, candidates):
    """Keep evidence hints for another attempt, never as a publishable claim."""
    detail = str(issue).replace('\0', '').strip()[:300] or '无法判断核心知识'
    note = f"第 {ctx['page']} 页核心知识待重提。{detail}"
    if candidates:
        hints = dict.fromkeys(f"[{x['start']},{x['end']}) {x['claim']}" for x in candidates)
        note += '。本块已有逐字定位、待复核的候选 ' + ' / '.join(hints)
    return note[:1200]


def _request(batch, route, ask, overview, correction='', *, pending=None, retained=()):
    """Repair defective blocks only. A pending map opts in to automatic re-extraction."""
    from pipeline import _Changed, _Defer
    first = batch[0][2]
    payload = dict(title=first['title'], page=first['page'], category=route['category'],
                   topics=route['topics'], before=first['before'], after=batch[-1][2]['after'],
                   blocks=[dict(id=k, page=ctx['page'], text=ctx['text']) for k, _, ctx in batch],
                   overview=overview)
    for block,(_,_,ctx) in zip(payload['blocks'],batch):
        if ctx.get('issue'):block['issue']=ctx['issue']
    if len(batch) == 1:
        payload['text'] = first['text']
    if correction:
        payload['correction'] = correction

    def hold(bid, ctx, issue, candidates=()):
        reason = _pending_reason(ctx, issue, candidates)
        if pending is None:
            raise _Defer(reason)
        pending[bid] = reason
        return bid, ctx, [], reason

    try:
        answer = ask('extract', _validate=lambda a: _decode(batch, a), **payload)
        result = _decode(batch, answer)
        if retained:
            # An isolated repair may return only the missing evidence.
            bid, ctx, items, _ = result[0]
            return [(bid, ctx, [*retained, *items], None)]
        return result
    except _Changed:
        raise
    except _Defer as exc:
        if pending is None:
            raise
        return [hold(bid, ctx, exc, retained) for _, bid, ctx in batch]
    except ValueError as exc:
        # Never fan out transport, rate limit, cache or service failures.
        if not (isinstance(exc, (_InvalidReply, JSONDecodeError))
                or str(exc).startswith(('回复被模型服务截断', '本次返回超过', '请分次取材料',
                                        '回包有重复字段', '自动处理需要单个 JSON 对象'))):
            raise
        partial = getattr(exc, 'partial', {})
        deferred = getattr(exc, 'deferred', {})
        if correction:
            return [hold(bid, ctx, exc, [*retained, *partial.get(bid, ())]) for _, bid, ctx in batch]
        valid = {row[0]: row for row in getattr(exc, 'valid', ())}
        remaining = [item for item in batch if item[1] not in valid]
        if pending is not None and len(remaining)>1 and partial:
            # A partially invalid multi-block reply must not trigger one extra CLI launch per block.
            fixed=[hold(bid,ctx,deferred.get(bid,'核对核心引文及原文位置'),partial.get(bid,()))
                   for _,bid,ctx in remaining]
        elif partial or len(remaining) == 1:
            fixed = []
            for item in remaining:
                key, bid, ctx = item
                candidates = partial.get(bid, [])
                if bid in deferred:
                    fixed.append(hold(bid, ctx, deferred[bid], candidates))
                    continue
                hint = str(exc)[:220] if len(remaining) == 1 else f'{key} 请重新检查本块的引文或留空依据'
                if candidates and pending is not None:
                    hint += '。已定位的候选会保留，请补全其余有直接证据的核心知识。'
                fixed.extend(_request([item], route, ask, overview, hint, pending=pending,
                                      retained=candidates if pending is not None else ()))
        elif pending is not None and isinstance(exc, _InvalidReply):
            # Unattributable malformed answers get one group repair, not N calls.
            fixed = _request(remaining, route, ask, overview, str(exc)[:220], pending=pending)
        else:
            cut = len(remaining) // 2
            # At most one split on the automatic path. A broken gateway cannot cause
            # a binary tree of fresh CLI sessions. Keep unresolved blocks for the shared pass.
            hint = '上一批返回不完整，按所列块提取核心信息。' if pending is not None else ''
            fixed = (_request(remaining[:cut], route, ask, overview, hint, pending=pending)
                     + _request(remaining[cut:], route, ask, overview, hint, pending=pending))
        valid.update((row[0], row) for row in fixed)
        return [valid[bid] for _, bid, _ in batch]


def _ordered(run, groups, workers):
    """At most two outstanding calls, no background fan-out after a failed window."""
    if workers == 1 or len(groups) < 2:
        yield from map(run, groups)
        return
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = deque()
        for group in groups:
            if len(pending) == 2:
                yield pending.popleft().result()
            pending.append(pool.submit(run, group))
        for future in pending:
            yield future.result()


def extract_core(w, source, pages, route, ask, progress=None, *, workers=1, window_chars=9600,
                 auto_requeue=False):
    """Return (rows, checks, gaps, coverage) for the original workbench commit.

    ask(task, _validate=validator, **payload) must only checkpoint valid answers.
    A skipped or non-core block has a reason, never an inferred approval.
    With auto_requeue=True a block still in doubt has no draft and carries
    extraction_pending in coverage. It must be extracted again before closure.
    """
    if type(workers) is not int or workers not in (1, 2):
        raise ValueError('提炼并发度需为 1 或 2')
    if type(window_chars) is not int or window_chars < 1:
        raise ValueError('提炼窗口需为正整数字符数')
    if type(auto_requeue) is not bool:
        raise ValueError('重新排队选项必须为布尔值')
    coverage, rows, checks = {}, {}, []
    groups = _groups(w, source, pages, coverage, window_chars)
    overview = _overview(pages)
    seen = set()

    def run(group):
        pending = {} if auto_requeue else None
        output = _request(group, route, ask, overview if len(groups) > 1 else [], pending=pending)
        return output, pending

    if progress:
        progress('extract', 0, len(groups), points=0)
    for index, (output, pending) in enumerate(_ordered(run, groups, workers), 1):
        for bid, ctx, items, reason in output:
            row = rows[bid] = dict(bid=bid, claims=[])
            for x in items:
                identity = (x['claim'], x['quote'])
                if identity not in seen:
                    seen.add(identity)
                    row['claims'].append(x)
                    checks.append((ctx, bid, x))
            if not row['claims']:
                reason = reason or '核心陈述及逐字证据已在前文保留，本块没有新增信息。'
                row['reason'] = reason
                coverage[bid] = dict(decision='no_claim', page=ctx['page'], reason=reason, context=ctx)
                if pending and bid in pending:
                    coverage[bid]['extraction_pending'] = pending[bid]
        if progress:
            progress('extract', index, len(groups), points=len(checks))
    return rows, checks, len(coverage), coverage
