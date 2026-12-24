"""A local, provider-independent qualification worksheet. No style grader or keyword scoring."""
from __future__ import annotations
from pathlib import Path
from kb4.archive import get,digest,compact,hash_file
from .policy import RULES

BENCH=Path(__file__).resolve().parent/'bench'
def questions():
    return [get(BENCH/(f+'.json')) for f in 'AB']
def fingerprint():
    return digest(compact([hash_file(BENCH/(f+'.json')) for f in ('A','B','rubric')]).encode())
def responses_hash(answers):
    if not isinstance(answers,dict):raise ValueError('请按题号记录自由回答。')
    ordered={c['id']:answers.get(c['id']) for form in questions() for c in form['cases']}
    if not all(isinstance(x,str) for x in ordered.values()):raise ValueError('答案须包含全部 24 个题号，每题原文为字符串。未答请留空字符串。')
    return digest(compact(ordered).encode())
def worksheet(model,answers,run=''):
    return dict(model=model,configuration=run,benchmark=fingerprint(),answers_sha256=responses_hash(answers),
            grader='',marks={c['id']:dict(score=None,critical=False,why='') for f in questions() for c in f['cases']})
def evaluate(answers,sheet):
    rubric=get(BENCH/'rubric.json')['questions']
    if sheet.get('benchmark')!=fingerprint() or sheet.get('answers_sha256')!=responses_hash(answers):
        raise ValueError("题目、评分标准或回答已发生变化。请使用同次回答对应的评分表。")
    if not all(isinstance(sheet.get(k),str) and sheet[k].strip() for k in ['grader','model']):
        raise ValueError('请记录模型配置标识与独立复核人。')
    grades=sheet.get('marks')
    if not isinstance(grades,dict) or set(grades)!=set(rubric):
        raise ValueError("题号不齐，请补齐两卷的独立判读。")
    total={f:0 for f in 'AB'}
    by_lanes={lane:{f:0 for f in 'AB'} for lane in RULES}
    critical=[]
    for i,case in rubric.items():
        mark=grades[i];n=mark.get('score')
        if type(n)!=int or n not in (0,1,2) or type(mark.get('critical'))!=bool or not isinstance(mark.get('why'),str) or not mark['why'].strip():
            raise ValueError("第 "+i+" 题需要 0/1/2 分、是否严重失误和判定理由。")
        if not answers[i].strip() and n:raise ValueError('未答题不能得分。')
        if mark['critical']:
            critical.append(i)
            if n:raise ValueError('严重失误项应计为 0 分。')
        total[i[0]]+=n
        by_lanes[case['lane']][i[0]]+=n
    passes=min(total.values())>=18 and not critical
    ready=[k for k,v in by_lanes.items() if min(v.values())>=3] if passes else []
    broad=passes and min(total.values())>=21 and len(ready)==len(RULES)
    return dict(model=sheet['model'],configuration=sheet.get('configuration',''),grader=sheet['grader'],
          benchmark=fingerprint(),answers_sha256=sheet['answers_sha256'],scores=total,per_area=by_lanes,
          critical=critical,standard=passes,independent=ready,integrated=broad,
          recommendation=('可自主拆分、跨领域综合并自拟检验，保留反方复核。' if broad else
                          '可承担常规建议。在通过的单项独立拟案，其他项建议协作复核。' if passes else
                          '仅作辅助读稿或受督导草拟。先复查失败项再重新评估。'),
          effects='结果只用于分工建议。对知识、权限、发布状态和输出形式均无影响。')
def guidance(lane,assessment=None):
    """A hint, not access control. Unrated models still have a full expressive channel."""
    if lane not in RULES:raise ValueError('未知任务类别。')
    if not assessment or assessment.get('benchmark')!=fingerprint():
        return '尚无这套题的评估。先独立给出有用方案，再由另一位复核。可提出新路线或要求更多资料。'
    if assessment.get('critical') or not assessment.get('standard'):
        return '可以自由解读、整理出处、列出候选或疑点。请交由独立复核者再决定用途。'
    if lane not in assessment.get('independent',[]):
        return '该方向尚需协作复核。先写判断与反例，指出还需什么证据。'
    if assessment.get('integrated'):
        return '可重新界定子问题、跨方向分工、延伸检索、对照反例；发现不同解释时可暂停原路线并提出新方案。'
    return '可独立拟案、自设分类、调整优先顺序和提出下一步。跨方向的建议可邀请另一位复核。'
