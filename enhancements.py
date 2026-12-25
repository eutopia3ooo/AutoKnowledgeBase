"""Optional local retrieval settings. No accelerator imports on the basic path."""
from __future__ import annotations

from pathlib import Path

SWITCHES = ("auto", "on", "off")
BACKENDS = ("auto", "off", "cpu", "cuda", "service")
DEFAULT = dict(hybrid="off", four_spaces="off", review_links="off", pdf_cache="off",
               decision="pending", backend="auto", model_path=None, model=None, port=None)


def controls(args):
    new = {k: getattr(args,k) for k in ("hybrid","four_spaces","review_links","pdf_cache","backend","model_path")
           if getattr(args,k) is not None}
    if args.enhancements:
        if any(k in new for k in ("hybrid","four_spaces","review_links","pdf_cache")):
            raise ValueError("请选择整套或逐项设置。")
        mode="auto" if args.enhancements=="auto" else "off"
        new.update(hybrid=mode,four_spaces=mode,review_links=mode,decision=args.enhancements,
                   pdf_cache="on" if mode=="auto" else "off")
    elif any(k in new for k in ("hybrid","four_spaces","review_links","pdf_cache")):
        new["decision"]="custom"
    if "model_path" in new:
        new["model_path"] = str(new["model_path"].expanduser().resolve())
        new.setdefault("backend", "auto")
    if args.embedding_model is not None or args.embedding_port is not None:
        if not args.embedding_model or not args.embedding_port or args.backend not in (None, "service"):
            raise ValueError("本机嵌入服务需要同时填写 --embedding-model 和 --embedding-port。")
        new.update(backend="service", model=args.embedding_model, port=args.embedding_port)
    if new.get("backend") == "service" and "model_path" in new:
        raise ValueError("本机服务和本地权重目录不能同时指定。")
    if "backend" in new and new["backend"] != "service":
        new.update(model=None, port=None)
    if new.get("backend") == "service":
        new["model_path"] = None
    return new


def validate(row):
    if (not isinstance(row,dict) or row.keys() != DEFAULT.keys() or row["backend"] not in BACKENDS
            or row["decision"] not in ("pending","custom","auto","basic")
            or row["pdf_cache"] not in ("on","off")
            or any(row[k] not in SWITCHES for k in ("hybrid","four_spaces","review_links"))):
        raise ValueError("可选模块配置无效。")
    path,model,port = row["model_path"],row["model"],row["port"]
    if path is not None and not (isinstance(path,str) and Path(path).is_absolute() and "\0" not in path):
        raise ValueError("请传入本地模型目录。")
    if row["backend"] == "service":
        if path or not (type(port) is int and 1<=port<=65535 and isinstance(model,str)
                and 0<len(model)<=160 and model.strip()==model and model.isprintable() and "://" not in model):
            raise ValueError("请成对指定本机嵌入模型名和端口号（1 至 65535）。不要输入密钥或网址。")
    elif port is not None or model is not None:
        raise ValueError("只有本机嵌入服务接受端口和模型名。")
    if row["decision"] in ("pending","basic") and any(row[k]!="off" for k in ("hybrid","four_spaces","review_links","pdf_cache")):
        raise ValueError("基础版没有启用可选项。请先确认要开的模块。")


def select(settings):
    import embedding_backend
    conf = settings['enhancements']
    validate(conf)
    mode = conf['backend']
    if conf['hybrid'] == conf['four_spaces'] == 'off':
        mode = 'off'
    try:
        args = {k:conf[k] for k in ('model_path','model','port')} if mode != 'off' else {}
        plan = embedding_backend.plan(mode, **args)
    except Exception as exc:
        plan = dict(enabled=False, backend='off', reason=f"探测未完成（{type(exc).__name__}），使用词法检索。")
    hybrid = bool(plan['enabled'] and conf['hybrid']!='off')
    four = bool(plan['enabled'] and (conf['four_spaces']=='on' or
                (conf['four_spaces']=='auto' and plan.get('four_spaces'))))
    chat = bool(four and settings['automation'] and conf['review_links']!='off')
    return plan,hybrid,four,chat


def offer(settings):
    """A JSON question for agents. No inference, scanning, downloads or configuration writes."""
    c=settings["enhancements"]
    probe=dict(settings,enhancements=dict(c,hybrid="auto",four_spaces="auto",review_links="auto",decision="auto"))
    plan,hybrid,four,review=select(probe)
    pending=c["decision"]=="pending"
    choices=[
        ("hybrid","混合检索",hybrid,"词法加语义，需本地 BGE-M3 或获准的嵌入接口。会编码已发布资料及查询。"),
        ("four_spaces","四空间关联",four,"建立知识点、机制、功能、结构近邻，增加后台计算和索引占用。"),
        ("review_links","模型联想与复核",review,"需四空间和已授权聊天模型。会把已发布原文片段（含历史资料）交给模型进行双篇联想和多篇脉络复核，可能产生费用。"),
        ("pdf_cache","PDF 坐标缓存",True,"只在本机按需存储，最多 64 MiB。关闭后仍可定位。")]
    names="、".join(title for k,title,enabled,note in choices if enabled)
    backend=plan.get("recommended","off")
    missing=plan["reason"] if not plan["enabled"] else ""
    if backend in ("cuda","cpu") and missing:
        missing+=" 硬件适合 "+backend.upper()+"，可另配 BGE-M3。"
    question=(f"当前建议开启{names}。{missing}"
              "可选混合检索、四空间关联、模型联想复核和 PDF 坐标缓存。"
              "要按本机条件自动选配、逐项选择，还是保持基础版？"
              "自动选配会在条件具备时启用这些功能，包括把历史资料片段交给已授权模型。"
              "若网关转发到云端，还需确认资料可外发。")
    return dict(needs_confirmation=pending,decision=c["decision"],question=question if pending else "",
                hardware=plan.get("hardware",{}),recommended_backend=plan.get("recommended","off"),
                reason=plan["reason"],features=[
                    dict(key=k,title=title,requested=c[k],recommended=enabled,notes=note,
                         flag="--"+k.replace('_','-')) for k,title,enabled,note in choices],
                options={"auto":"--enhancements auto","basic":"--enhancements basic","custom":"逐项 on 或 off"})


def preview(updates):
    from kb4.archive import inside,get
    path=inside("运行选项.json")
    stored=get(path) if path.exists() else {}
    c=dict(stored.get("enhancements",DEFAULT),**updates)
    validate(c)
    return offer(dict(enhancements=c,automation=stored.get("automation")))
