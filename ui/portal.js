(() => {
  'use strict';
  const $=id=>document.getElementById(id), all=s=>Array.from(document.querySelectorAll(s));
  const svgNS='http://www.w3.org/2000/svg';
  function svg(tag,attrs={}) {
    const node=document.createElementNS(svgNS,tag);
    for(const [k,v] of Object.entries(attrs))node.setAttribute(k,v);
    return node;
  }
  function icon(id) {
    const s=svg('svg',{class:'icon','aria-hidden':'true'});
    s.append(svg('use',{href:'#i-'+id}));return s;
  }
  all('[data-i]').forEach(node=>node.replaceWith(icon(node.dataset.i)));
  function el(tag,cls,...children) {
    const e=document.createElement(tag);
    if(cls)e.className=cls;
    for(const node of children.flat())if(node!==false&&node!=null)e.append(node);
    return e;
  }
  const small=t=>el('small','',t);
  function action(name,fn,cls='quiet',glyph) {
    const b=el('button',cls,glyph&&icon(glyph),name);
    b.type='button';b.addEventListener('click',fn);return b;
  }
  function link(href,text,cls='inline',glyph) {
    const a=el('a',cls,text,glyph&&icon(glyph));a.href=href;
    return a;
  }
  function blank(title,hint,buttons,glyph='books') {
    return el('div','blank',icon(glyph),el('h2','',title),el('p','',hint),buttons);
  }
  function choices(input,first,items){
    const selected=input.value;
    input.replaceChildren(new Option(first,''),...items.map(x=>new Option(x,x)));
    if(items.includes(selected))input.value=selected;
  }
  function size(n){
    if(!n)return '0 B';
    const p=Math.min(3,Math.floor(Math.log(n)/Math.log(1024)));
    return (n/1024**p).toFixed(p?1:0)+' '+['B','KiB','MiB','GiB'][p];
  }
  const fmt=n=>Number(n||0).toLocaleString('zh-CN');
  const date=n=>n?new Date(n*1000).toLocaleDateString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit'}):'';
  const statusText={received:'已收件',inspecting:'预检中',identity_review:'核对版本',class_review:'核对分类',quality_review:'质量复核',proposed:'待编目',planned:'已编目',working:'处理中',review:'待审核',published:'已发布',withdrawn:'已撤回',superseded:'已有新版',failed:'处理失败',leased:'已领取',ready:'待领取'};
  const readable=d=>d.status==='published';
  const nameOf=d=>d.title||d.name||'未命名资料';
  function readURL(d){
    const params=new URLSearchParams((d.match_reference||d.evidence_reference||d.reference||'').split('?')[1]||'');
    const start=Number(params.get('start')??d.match_offset??0);
    return '#read/'+encodeURIComponent(d.sid)+'/'+(d.page||1)+'/'+start+'/'+(Number(params.get('end'))||0);
  }
  const meta=(...values)=>el('div','meta',values.filter(Boolean).map(s=>el('span','',s)));
  const headings={library:'资料库',graph:'图谱',upload:'上传资料',status:'进度',readme:'使用说明',reader:'阅读'};
  let home,view,seq=0,timer,offset=0,backTo='#library',savedY=0,book,focusSearch=false;
  const compact=matchMedia('(max-width: 810px)');
  function toast(t){
    clearTimeout(timer);$('toast').textContent=t;$('toast').hidden=false;
    timer=setTimeout(()=>{$('toast').hidden=true;},4200);
  }
  function warn(t=''){
    $('error').textContent=t;$('error').hidden=!t;
  }
  function message(e){
    const text=String(e?.message||'');
    if(e?.name==='TypeError'&&/fetch|network/i.test(text))return '暂时连不上知识库。';
    if(/版本|不一致|重新打开/.test(text))return '资料有变化，请重新打开。';
    if(/找不到|不存在|撤回|请选择一份/.test(text))return '找不到这份资料，请返回资料库。';
    if(/关键词|检索最多/.test(text))return '请缩短关键词。';
    return '暂时无法读取，请稍后再试。';
  }
  async function get(path,params={}){
    const query=new URLSearchParams(params).toString();
    const r=await fetch('/api/'+path+(query?'?'+query:''),{mode:'same-origin',redirect:'error',cache:'no-store',headers:{Accept:'application/json'}});
    let data;
    try{data=await r.json();}catch{throw Error('本机服务未返回预期的数据。');}
    if(!r.ok||data?.ok===false)throw Error(data.error||'本机读取失败。');
    return data;
  }
  async function copy(value,notice='已复制引用'){
    try{await navigator.clipboard.writeText(value);toast(notice);}
    catch{
      $('manual').value=value;$('dialog').showModal();$('manual').select();
    }
  }
  $('close').onclick=()=>$('dialog').close();
  let folded=false,railTimer;
  try{folded=localStorage.getItem('akb.rail')==='closed';}catch{}
  // Animate explicit actions, never the first paint, restoring preferences or a breakpoint change.
  function armRail(open){
    clearTimeout(railTimer);
    if(matchMedia('(prefers-reduced-motion: reduce)').matches)return;
    document.documentElement.dataset.railMotion=open?'open':'close';
    railTimer=setTimeout(()=>delete document.documentElement.dataset.railMotion,320);
  }
  function desktopRail(){
    const closed=folded&&!compact.matches;
    document.documentElement.classList.toggle('rail-closed',closed);
    const control=$('rail-fold');
    control.title=closed?'展开侧栏':'收起侧栏';
    control.setAttribute('aria-label',control.title);
    control.setAttribute('aria-expanded',String(!closed));
  }
  $('rail-fold').onclick=()=>{
    folded=!folded;
    armRail(!folded);
    try{localStorage.setItem('akb.rail',folded?'closed':'open');}catch{}
    rail(false);
  };
  function rail(open){
    desktopRail();
    const narrow=compact.matches;
    if(narrow&&open!==$('rail').classList.contains('open'))armRail(open);
    $('rail').classList.toggle('open',open&&narrow);$('rail').inert=narrow?!open:folded;
    $('menu').setAttribute('aria-expanded',String(open&&narrow));$('veil').hidden=!open||!narrow;
    document.querySelector('main').inert=open&&narrow;
    if(open&&narrow)$('hide-rail').focus({preventScroll:true});
  }
  $('menu').onclick=()=>rail(true);
  $('veil').onclick=$('hide-rail').onclick=()=>{rail(false);$('menu').focus();};
  compact.addEventListener('change',()=>{delete document.documentElement.dataset.railMotion;rail(false);});
  document.addEventListener('keydown',e=>{
    if($('dialog').open||$('approval').open)return;
    if(e.key==='Escape'&&!$('veil').hidden){$('hide-rail').click();return;}
    if(e.key==='/'&&!e.altKey&&!e.ctrlKey&&!e.metaKey&&!e.target.matches('input,textarea,select')){
      e.preventDefault();rail(false);
      if(view==='reader'){$('term').focus();$('term').select();}
      else if(view==='graph')$('map-query').focus();
      else if(view==='library')$('query').focus();
      else {focusSearch=true;location.hash='library';}
    }
  });
  all('#rail a').forEach(a=>a.onclick=()=>rail(false));
  function local(s,ok){
    $('local-status').textContent=s;$('local-status').classList.toggle('on',ok);
    if(s==='服务未连接')window.Finish?.offline();
  }
  function bindHome(h){
    home=h;
    local(h.watching?'监听中':'监听已停',h.watching);
    choices($('category'),'全部分类',(h.categories||[]).map(x=>x.name).filter(Boolean));
    window.Finish?.home(h);
  }
  function route(){
    const [part,sid,p,start,end]=location.hash.slice(1).split('/');
    const name=part==='read'?'reader':['status','graph','upload','readme'].includes(part)?part:'library';
    return {name,sid,page:Math.max(1,Number(p)||1),offset:Math.max(0,Number(start)||0),end:Math.max(0,Number(end)||0)};
  }
  function setScreen(name){
    view=name;
    document.title=headings[name]+' · auto knowledge base';$('heading').textContent=headings[name];
    for(const key of Object.keys(headings))$(key).hidden=key!==view;
    for(const a of all('#rail nav a')){
      if(a.hash===(view==='reader'?backTo:'#'+view))a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');
    }
    const reading=view==='reader';
    document.querySelector('main').classList.toggle('reading',reading);
    document.querySelector('main').classList.toggle('mapping',name==='graph');
    document.querySelector('main').classList.remove('original','pdf-document');
    $('return').hidden=!reading;$('return').href=backTo;
    $('return').querySelector('span').textContent='返回'+headings[backTo.slice(1)];
    $('heading').hidden=reading;$('refresh').hidden=reading||['upload','readme'].includes(view);$('original').hidden=true;
    $('compact-state').hidden=view!=='library';
    $('local-status').hidden=view!=='library';
  }
  async function load(fresh=true){
    const id=++seq,r=route(),old=view;
    if($('approval').open)$('approval').close();
    clearTimeout(timer);$('toast').hidden=true;
    if(r.name==='reader'&&old!=='reader'){
      backTo=old&&headings[old]?'#'+old:'#library';savedY=scrollY;
    }
    stopReader();
    if(old==='graph')window.KnowledgeMap.hide();
    const restoring=old==='reader'&&backTo==='#'+r.name;
    rail(false);warn();setScreen(r.name);
    if(old!==view||view==='reader')window.scrollTo(0,0);
    if(view==='reader')$('reader').hidden=true;
    const indicator=setTimeout(()=>{if(id===seq)$('busy').hidden=false;},350);
    let ready=!fresh&&!!home;
    try{
      if(!ready&&view!=='readme'&&view!=='upload'){
        const h=await get('home');
        if(id!==seq)return;
        bindHome(h);ready=true;
      }
      if(view==='library')await library(id);
      if(view==='graph')await window.KnowledgeMap.show(readURL);
      if(view==='upload')await window.Deposit.open(get);
      if(view==='reader')await beginReading(r);
      if(view==='status')status();
      if(id!==seq)return;
      if(restoring)window.scrollTo(0,savedY);
      if(focusSearch&&view==='library'){$('query').focus();focusSearch=false;}
    }catch(e){
      if(id!==seq)return;
      if(!ready)local('服务未连接',false);
      warn(message(e));
    }finally{
      clearTimeout(indicator);if(id===seq)$('busy').hidden=true;
    }
  }
  window.addEventListener('hashchange',()=>load(true));
  let spin;
  $('refresh').onclick=()=>{
    const icon=$('refresh').querySelector('svg');
    if(icon?.animate&&spin?.playState!=='running'&&!matchMedia('(prefers-reduced-motion: reduce)').matches){
      spin=icon.animate([{transform:'rotate(0turn)'},{transform:'rotate(1turn)'}],
                        {duration:510,easing:'cubic-bezier(.28,.1,.19,1)'});
    }
    load(true);
  };
  function search(){offset=0;load(false);}
  function reset(){
    $('query').value='';$('category').value='';$('mode').value='all';
    for(const control of [$('category'),$('mode')])control.dispatchEvent(new Event('input'));
    search();
  }
  $('search').onsubmit=e=>{e.preventDefault();search();};
  $('category').onchange=$('mode').onchange=search;
  $('reset').onclick=reset;
  function buttonPage(t,offset,glyph){
    const b=action(t,()=>{goPage(offset);},'quiet',glyph);
    b.disabled=offset==null;return b;
  }
  function goPage(n){offset=n;window.scrollTo(0,0);load(false);}
  function textMatch(text,q){
    const p=el('p'),s=String(text||'');
    if(!q){p.textContent=s;return p;}
    const i=s.toLocaleLowerCase().indexOf(q.toLocaleLowerCase());
    if(i<0){p.textContent=s;return p;}
    p.append(s.slice(0,i),el('mark','',s.slice(i,i+q.length)),s.slice(i+q.length));return p;
  }
  function docRow(d,q){
    const word=d.query||q, page=d.page?'第 '+d.page+' 页':'';
    const item=el('article','doc',el('h3','',link(readURL(d),nameOf(d),'name')),
      meta(d.category||'未分类',...(d.topics||[]),d.main_only?'仅主库':fmt(d.points)+' 个知识点',word&&page,date(d.updated)),
      d.preview&&textMatch(d.preview,word));
    window.Finish?.doc(item,d);
    return item;
  }
  async function library(id){
    const q=$('query').value.trim(),category=$('category').value,mode=$('mode').value;
    const filtering=!!(q||category||mode!=='all');
    $('reset').hidden=!filtering;$('category').classList.toggle('picked',!!category);
    const data=await get('library',{q,category,mode,limit:20,offset});
    if(id!==seq)return;
    if(offset>0&&!data.items.length){goPage(0);return;}
    $('total').textContent=filtering?'找到 '+fmt(data.total)+' 条':fmt(data.total)+' 篇资料  ·  '+fmt(home.counts.points)+' 个知识点';
    const shelf=$('shelf');shelf.replaceChildren();shelf.dataset.word=q;$('empty').hidden=true;
    if(data.items.length)shelf.append(...data.items.map(d=>docRow(d,q)));
    else if(filtering)shelf.append(blank('没有找到相符的资料','换个词，或清除筛选。',null,'search'));
    else if(home.counts.received)shelf.append(blank('暂无已发布资料','已收到 '+fmt(home.counts.received)+' 份资料。发布后即可检索和阅读。',
      link('#status','查看进度','secondary'),'books'));
    else $('empty').hidden=false;
    const pages=$('library-pages');pages.hidden=offset===0&&data.next_offset==null;
    pages.replaceChildren(buttonPage('上一页',offset?Math.max(0,offset-20):null,'left'),
      small('第 '+(Math.floor(offset/20)+1)+' / '+Math.max(1,Math.ceil(data.total/20))+' 页'),buttonPage('下一页',data.next_offset));
  }
  const taskStage={
    queued:'等待处理', classify:'自动分类', extract:'提炼核心知识', select:'全篇筛选', review:'筛选与核证',
    gaps:'复读留空段', repair:'补全证据', commit:'正在入库', quality:'核对原页',
    recheck:'集中补查', retry:'处理重试', deferred:'等待补充原文', error:'处理异常', done:'已完成'
  };
  const retrying=t=>t.state==='retry'||t.stage==='retry';
  const requeued=t=>['pending','deferred'].includes(t.state)||t.stage==='deferred';
  function taskLabel(t){
    if(retrying(t))return t.state==='running'?taskStage.retry:'稍后重试';
    if(t.state==='pending')return '等待补查';
    if(requeued(t))return t.stage==='quality'?'等待重新识别原页':'等待重新分类';
    if(t.supplement&&t.stage==='review')return '核对补查结果';
    if(t.stage==='quality'||t.stage==='recheck')return taskStage[t.stage];
    if(t.state==='waiting')return '排队中';
    return taskStage[t.stage]||'处理中';
  }
  const approval=$('approval');
  let approving=false;
  $('approval-cancel').onclick=()=>approval.close();
  function approvalControl(t,title,badges){
    const button=action('直接批准入库',()=>{
      if(approving||approval.open)return;
      $('approval-paper').textContent=title;
      $('approval-confirm').onclick=()=>approveCore(t,button);
      approval.showModal();
    },'quiet task-approve');
    button.setAttribute('aria-haspopup','dialog');
    button.setAttribute('aria-label','直接批准入库 · '+title);
    const menu=el('details','task-options',el('summary','','更多'),button);
    menu.dataset.sid=t.sid;
    menu.open=Array.from(document.querySelectorAll('.task-options[open]')).some(d=>d.dataset.sid===t.sid);
    return el('div','task-side',badges,menu);
  }
  async function approveCore(t,button){
    if(approving||!approval.open||view!=='status'||t.canApprove!==true)return;
    approving=true;
    approval.close();
    button.disabled=true;button.textContent='正在批准…';
    let notice;
    try{
      const {token}=await get('deposit');
      if(!token)throw Error('未取得写入凭证，请刷新后再试。');
      const response=await fetch('/api/approve-core',{
        method:'POST',mode:'same-origin',redirect:'error',cache:'no-store',referrerPolicy:'same-origin',
        headers:{'Content-Type':'application/json','X-AKB-Token':token},
        body:JSON.stringify({sid:t.sid,revision:t.revision})
      });
      const data=await response.json();
      if(!response.ok||data?.ok!==true||!Number.isInteger(data.approved)){
        throw Error(data?.error||'未收到批准回执，请核对最新进度。');
      }
      notice='已批准 '+fmt(data.approved)+' 条知识点。'+(data.gaps_pending>0?'另有 '+fmt(data.gaps_pending)+' 处核心疑点待补查。':'');
    }catch(e){
      notice='请查看最新入库进度。';
    }finally{
      if(view==='status')await load(true);
      approving=false;
      toast(notice);
    }
  }
  function taskRow(t,doc){
    // A readable receipt grants access to the published original only.
    const title=String(t.title||(doc&&nameOf(doc))||'未命名资料');
    const open=t.readable===true&&(!doc||readable(doc));
    const stage=taskLabel(t),running=t.state==='running';
    const info=[],badges=el('small','task-stage',stage);
    if(open)info.push('原文可读');
    if(t.approved>0)info.push('已通过 '+fmt(t.approved)+' 条');
    if(t.pending>0&&!running)info.push(fmt(t.pending)+' 条待补查');
    if(t.gaps_pending>0&&!running)info.push('原文疑点 '+fmt(t.gaps_pending)+' 处');
    if(t.repaired>0)info.push('已修复 '+fmt(t.repaired)+' 条');
    if(Number.isFinite(t.elapsed)&&t.elapsed>=1&&t.state!=='waiting'){
      const m=Math.floor(t.elapsed/60),s=Math.floor(t.elapsed%60);
      info.push(m?fmt(m)+'分'+(s?s+'秒':''):s+'秒');
    }
    const details=el('div','details',open?link(readURL({sid:t.sid}),title,'text-link'):el('span','',title));
    const side=!running&&t.canApprove===true&&t.revision!=null?approvalControl(t,title,badges):badges;
    const row=el('article','file-line task-row',details,side);
    if(running)row.classList.add('running');
    else if(t.stage==='error')row.classList.add('attention');
    if(running&&Number.isFinite(t.total)&&t.total>0&&Number.isFinite(t.done)&&t.done>=0&&t.done<=t.total){
      const track=el('progress','task-meter');
      track.max=t.total;track.value=t.done;
      track.setAttribute('aria-label',title+' · '+stage);
      const unit=({extract:'批',select:'批',review:'条',gaps:'段',quality:'页',recheck:'项'})[t.stage]||'';
      badges.append(el('span','task-count',fmt(t.done)+' / '+fmt(t.total)+unit));
      row.append(track);
    }
    if(info.length)details.append(el('small','task-info',info.map(x=>el('span','',x))));
    return row;
  }
  function paperTasks(){
    const order=['running','waiting','retry','pending','deferred'];
    const recent=new Map((home.recent||[]).map(d=>[d.sid,d]));
    const tasks=new Map();
    const entries=home.automation?.tasks;
    for(const t of Array.isArray(entries)?entries:[]){
      if(!t?.sid||!order.includes(t.state)||tasks.has(t.sid))continue;
      const doc=recent.get(t.sid);
      if(doc&&(['withdrawn','superseded'].includes(doc.status)||(readable(doc)&&t.readable!==true)))continue;
      tasks.set(t.sid,t);
    }
    const sorted=[...tasks.values()].sort((a,b)=>order.indexOf(a.state)-order.indexOf(b.state));
    $('paper-tasks').hidden=!sorted.length;
    const summary=$('tasks-summary'),label=sorted.length?fmt(sorted.length)+' 篇':'';
    if(summary.textContent!==label)summary.textContent=label;
    $('task-list').replaceChildren(...sorted.map(t=>taskRow(t,recent.get(t.sid))));
    return tasks;
  }
  function activity(hasTasks){
    const a=home.automation,m=home.maintenance,note=$('maintenance-info'),requests=$('link-requests');
    const items=[];
    if(a?.enabled&&(!hasTasks||a.error||!a.running)){
      const label=a.error?'模型处理暂缓':!a.running?'已配置模型':a.busy?'模型正在处理':a.retry?'稍后自动重试':a.waiting?'等待模型处理':'自动入库已启用';
      items.push(label);
    }
    const usage=a?.callUsage?.intake;
    if(a?.enabled&&usage?.calls){
      const parts=['本次运行入库请求 '+fmt(usage.calls)+' 次'];
      if(usage.prompt_tokens_reports>0){
        parts.push('输入 '+fmt(usage.prompt_tokens)+' token'+(usage.prompt_tokens_reports<usage.calls?'（部分回报）':''));
      }
      items.push(parts.join('，'));
    }
    if(m?.enabled){
      items.push(!m.ok?'维护稍后继续':m.running?'正在维护':m.lastRun?'上次维护 '+date(m.lastRun):'每 '+fmt(m.hours)+' 小时维护');
    }
    note.hidden=!items.length;
    note.textContent=items.join('　·　');
    const list=m?.requests?.items||[];
    requests.hidden=!list.length;
    if(!list.length){requests.replaceChildren();return;}
    const n=m.requests.count;
    const title=el('h2','','历史关联线索',el('small','',n>list.length?'最近 '+fmt(list.length)+' 条 · 共 '+fmt(n)+' 条':fmt(n)+' 条'));
    requests.replaceChildren(title,...list.map(item=>{
      const row=el('article','proposal',el('p','',item.reason));
      if(item.review)row.append(small('模型复核 · '+item.review));
      for(const s of item.sources){
        const ref=readURL({sid:s.sid,page:s.page,reference:s.ref});
        const source=link(ref,s.title,'text-link');
        source.append(small('第 '+fmt(s.page)+' 页'));
        row.append(source);
      }
      return row;
    }));
  }
  function status(){
    const tasks=paperTasks(),c=home.counts;
    activity(tasks.size>0);
    const issues=home.issues||[];
    const extra=issues.length?[issues.length,'受阻']:[c.instructions||0,'预输入'];
    $('counts').replaceChildren(...[[c.received,'已接收'],[c.published,'原文可读'],[c.pending,'待处理'],[home.automation?.enabled?c.points:c.drafts,home.automation?.enabled?'知识点':'草稿待审'],extra].map(([v,k])=>el('span','',el('strong','',fmt(v)),k)));
    const panel=$('issues'),expanded=panel.querySelector('details')?.open;
    panel.hidden=!issues.length;
    panel.replaceChildren();
    if(issues.length){
      const groups=new Map();
      for(const x of issues){
        const reason=String(x.error||'');
        const label=x.name==='收件服务'?'收件暂时中断':/冲突|模式不同/.test(reason)?'已保留原收录方式':
          /格式|不支持/.test(reason)?'请换用支持的格式':/加密|密码/.test(reason)?'请上传解锁后的文件':'暂时无法收录';
        if(!groups.has(label))groups.set(label,new Set());
        groups.get(label).add(x.name);
      }
      const summary=el('summary','',groups.size===1?[...groups.keys()][0]:'部分资料未收录');
      const fold=el('details','issue-list',summary);
      fold.open=!!expanded;
      for(const [label,names] of groups){
        if(groups.size>1)fold.append(small(label));
        fold.append(el('ul','',[...names].map(n=>el('li','',n))));
      }
      panel.append(fold);
    }
    const recent=(home.recent||[]).filter(d=>!tasks.has(d.sid));
    function recentInfo(d){
      const completed=home.automation?.completed?.[d.sid];
      const count=completed?.publication===d.publication?completed?.archived:0;
      const summary=d.main_only?'仅主库':!readable(d)?'普通收录':d.points?fmt(d.points)+' 条核心知识':'仅保留原文';
      return [d.category,summary,count>0&&d.points>0?fmt(count)+' 处仅留原文':'',date(d.updated)].filter(Boolean).join(' · ');
    }
    $('recent-section').hidden=tasks.size>0&&!recent.length;
    $('recent').replaceChildren(...(recent.length?recent.map(d=>
      el('div','file-line',el('div','details',readable(d)?link(readURL(d),nameOf(d),'text-link'):el('span','',nameOf(d)),
        small(recentInfo(d))),
        small(statusText[d.status]||d.status))):[el('p','hint','暂无收件记录。')]));
    const queue=home.queue||[];
    $('queue').hidden=!queue.length;
    $('queue').replaceChildren(el('h2','','预输入 · '+fmt(queue.length)),...queue.map(x=>el('div','file-line',
      el('div','details',el('p','',x.preview||x.name),x.main_only&&small('仅主库')),
      small(statusText[x.state]||x.state))));
  }
  // Leave the displayed revision in place while an approval is being confirmed.
  let polling=false;
  async function refreshStatus(){
    if(view!=='status'||document.hidden||polling||approving||approval.open||!window.getSelection().isCollapsed)return;
    // Rebuilding task and recent rows must not discard keyboard focus.
    if(document.activeElement?.matches('#status :is(a,button,summary):focus-visible'))return;
    const id=seq;
    polling=true;
    try{
      const latest=await get('home');
      if(id===seq&&!approving&&!approval.open){bindHome(latest);status();warn();}
    }catch(e){if(id===seq){local('服务未连接',false);warn(message(e));}}
    finally{polling=false;}
  }
  // Read frequently during inference, then return to the regular idle interval.
  let idleTicks=0;
  setInterval(()=>{
    if(view!=='status'||document.hidden)return;
    if(!home?.automation?.busy&&++idleTicks<3)return;
    idleTicks=0;
    refreshStatus();
  },4000);
  document.addEventListener('visibilitychange',refreshStatus);

  const CHUNK=30000;
  const count=s=>Array.from(s).length;
  let zoom=compact.matches?1:2;
  const body=$('prose');
  function disposePDF(){
    const pane=$('original-page');
    if(pane)window.PDFPage?.unmount?.(pane);
    $('page-wrap').replaceChildren();
  }
  function discardNext(b){
    if(b.incoming){window.PDFPage.unmount(b.incoming);b.incoming=null;}
  }
  function stopReader(){
    if(!book)return;
    clearTimeout(book.delay);
    book.observer?.disconnect();
    discardNext(book);cancelSwitch(book);book=null;disposePDF();
    body.replaceChildren();
  }
  function note(s=''){
    $('reading-notice').hidden=!s;$('reading-notice').textContent=s;
    if(s)$('reading-notice').scrollIntoView({block:'nearest'});
  }
  function updateZoom(delta){
    zoom=Math.max(0,Math.min(5,zoom+delta));body.dataset.size=zoom;
    $('smaller').disabled=zoom===0;$('larger').disabled=zoom===5;
  }
  $('smaller').onclick=()=>updateZoom(-1);
  $('larger').onclick=()=>updateZoom(1);
  function pdfAvailable(){
    return !!window.PDFPage?.mount;
  }
  function renderMode(b){
    const yes=b.pdf&&b.physical;
    $('tools').classList.toggle('with-pdf',b.pdf);
    for(const el of [$('reader'),document.querySelector('main')])el.classList.toggle('pdf-document',b.pdf);
    $('reader').classList.toggle('original',yes);
    document.querySelector('main').classList.toggle('original',yes);
    $('modes').hidden=!b.pdf;
    $('paper-view').setAttribute('aria-pressed',String(yes));
    $('text-view').setAttribute('aria-pressed',String(!yes));
    $('font-tools').hidden=body.hidden=!!yes;
    $('page-wrap').hidden=!yes;
    $('claims').hidden=yes||!b.data.claims?.length;
    $('earlier').hidden=yes||!b.lo;
    $('continue').hidden=yes||b.hi>=b.data.characters;
    syncSelection();
  }
  function dismissHighlight(b) {
    if(!b?.data||b!==book)return;
    b.ticket++;clearTimeout(b.delay);
    cancelSwitch(b);b.hit=null;b.pdfAnchor='';
    b.text?.highlight(null,false);
    const pane=$('original-page');
    if(pane)window.PDFPage?.clear?.(pane);
    const sel=window.getSelection();
    if(sel?.anchorNode&&body.contains(sel.anchorNode))sel.removeAllRanges();
    setLocation(b);
    if(b.found?.total){
      $('hits').textContent='共 '+fmt(b.found.total);
      $('prior').disabled=$('later').disabled=false;
    }else $('hits').textContent='';
    syncSelection();
  }
  $('clear-highlight').onclick=()=>dismissHighlight(book);
  document.addEventListener('keydown',e=>{
    if(e.key!=='Escape'||e.isComposing||!book?.data||!$('veil').hidden||$('dialog').open||e.target.tagName==='TEXTAREA')return;
    if(!book.hit&&!book.physical&&window.getSelection().isCollapsed)return;
    if(book.hit||book.physical)e.preventDefault();
    dismissHighlight(book);
  },true);
  function setLocation(b){
    $('clear-highlight').hidden=!b.hit;
    $('find').classList.toggle('has-hit',!!b.hit);
    const hit=b.hit;
    history.replaceState(null,'','#read/'+encodeURIComponent(b.sid)+'/'+b.data.page+'/'+(hit?.offset||0)+'/'+(hit?.end||0));
  }
  function controls(b){
    const data=b.data,d=data.doc;
    const title=window.ReadingText.cleanTitle(nameOf(d))||'未命名资料';
    document.title=title+' · auto knowledge base';
    $('title').textContent=title;
    $('byline').replaceChildren(meta(date(d.updated),fmt(data.pages.length)+' 页'));
    $('original').hidden=false;
    $('original').href='/api/original?sid='+encodeURIComponent(b.sid);$('original').download=d.name||'';
    $('page').value=String(data.page);$('pages').textContent='/ '+data.pages[data.pages.length-1];
    $('prev').disabled=b.index<=0;$('next').disabled=b.index+1>=data.pages.length;
    const claims=data.claims||[];
    $('claims').open=false;
    $('claims').replaceChildren(el('summary','','本页摘录 · '+fmt(claims.length)),...claims.map(c=>
      el('div','claim',el('p','',c.claim),c.reference&&action('复制出处',()=>copy(c.reference),'quiet','copy'))));
    renderMode(b);setLocation(b);
  }
  function restoreMarks(){book?.text?.highlight(null);}
  function mark(b,center=true){b.text?.highlight(b.hit,center);}
  async function extend(b,before){
    if(book!==b||b.physical||!b.data||b.extending||b.loading)return;
    const button=before?$('earlier'):$('continue');
    if(button.hidden)return;
    const rev=b.revision;
    b.extending=true;button.disabled=true;
    try{
      const at=before?Math.max(0,b.lo-CHUNK):b.hi;
      const part=await get('read',{sid:b.sid,page:b.data.page,offset:at,limit:before?b.lo-at:CHUNK});
      if(book!==b||b.revision!==rev)return;
      if(part.reference!==b.data.reference||part.characters!==b.data.characters||part.offset!==at||!part.text)
        throw Error('原文版本有变化，请重新打开。');
      if(before){
        const prev=body.firstElementChild;
        const top=prev.getBoundingClientRect().top;
        b.text.add(part,true);b.lo=at;
        $('earlier').hidden=!b.lo;
        window.scrollBy(0,prev.getBoundingClientRect().top-top);
      }else{
        b.text.add(part);b.hi=part.offset+count(part.text);
        $('continue').hidden=part.next_offset==null;
      }
    }catch(e){if(book===b&&b.revision===rev)note(message(e));}
    finally{if(book===b&&b.revision===rev){b.extending=false;button.disabled=false;}}
  }
  function pdfAnchor(hit){
    return hit?JSON.stringify([hit.offset,hit.end,hit.box]):'';
  }
  function mountPDF(b,hit,preparing=false){
    disposePDF();
    const pane=el('div');pane.id='original-page';$('page-wrap').append(pane);
    const page=b.data.page;
    b.pdfAnchor=pdfAnchor(hit);
    const task=window.PDFPage.mount(pane,{sid:b.sid,page,start:hit?.offset??null,end:hit?.end??null,
      title:$('title').textContent,box:hit?.box,deferLocator:preparing,onClear:()=>dismissHighlight(b)});
    b.pdfReady=Promise.resolve(task);
    return b.pdfReady;
  }
  function mountText(b){
    const d=b.data;
    b.text=window.ReadingText.mount(body,{doc:d.doc,page:d.page,reference:d.reference,layout:b.layout,
      openOriginal:hit=>{if(book===b&&b.pdf)switchMode(true,hit);}});
    b.text.add(d);
    if('IntersectionObserver' in window&&d.next_offset!=null){
      b.observer=new IntersectionObserver(entries=>{
        if(entries.some(e=>e.isIntersecting))extend(b,false);
      },{rootMargin:'700px 0px'});
      b.observer.observe($('continue'));
    }
  }
  function display(b,landing,prepared){
    b.observer?.disconnect();
    disposePDF();body.replaceChildren();b.text=null;b.positions=null;
    $('earlier').disabled=$('continue').disabled=false;
    const d=b.data;
    b.lo=d.offset;b.hi=d.offset+count(d.text);
    controls(b);$('reader').hidden=false;
    const align=()=>{
      if(landing==='match')$('tools').scrollIntoView({block:'start',behavior:'instant'});
      else window.scrollTo({top:landing==='bottom'?document.scrollingElement.scrollHeight:0,behavior:'instant'});
    };
    if(b.physical){
      if(prepared){
        prepared.id='original-page';$('page-wrap').append(prepared);
        b.pdfAnchor='';align();return;
      }
      align();
      const rev=b.revision;
      const fail=()=>{if(book===b&&rev===b.revision)note('原页暂时无法显示，可切换到文本。');};
      try{
        mountPDF(b,b.hit).then(()=>{
          if(book!==b||b.revision!==rev||!b.physical||!b.hit)return;
          if($('tools').getBoundingClientRect().top>0){
            $('tools').scrollIntoView({block:'start',behavior:'instant'});
            window.PDFPage.center($('original-page'));
          }
        }).catch(fail);
      }catch{fail();}
    }else{
      mountText(b);align();mark(b);
    }
  }
  async function showPage(b,page,hit=null,landing='match'){
    if(!b||b!==book)return;
    discardNext(b);cancelSwitch(b);
    const revision=++b.revision;
    b.loading=true;b.extending=false;
    note();
    try{
      const off=hit?.offset??0;
      const start=off>=CHUNK-1024?Math.max(0,off-2200):0;
      let data=await get('read',{sid:b.sid,page,offset:start,limit:CHUNK});
      if(b!==book||revision!==b.revision)return;
      if(data.doc.sid!==b.sid)throw Error('原文与所选资料不一致。');
      // A backward turn into a multi-chunk page must start at the real end of the page.
      if(landing==='bottom'&&data.next_offset!=null){
        const tail=await get('read',{sid:b.sid,page,offset:data.characters-CHUNK,limit:CHUNK});
        if(b!==book||revision!==b.revision)return;
        if(tail.reference!==data.reference||tail.next_offset!=null||tail.characters!==data.characters)
          throw Error('原文版本已经变化，请重新打开。');
        data=tail;
      }
      const pdf=data.doc.format==='pdf'&&pdfAvailable(),physical=pdf&&(b.physical??true);
      let prepared=null;
      if(pdf&&!physical&&b.layout?.reference!==data.reference){
        const layout=await get('layout',{sid:b.sid,page:data.page}).catch(()=>null);
        if(b!==book||revision!==b.revision)return;
        b.layout=layout;
      }
      // Render the incoming PDF off screen. The old page remains in place until the
      // new canvas has its final height, so reverse navigation never flashes its top.
      if(physical&&b.data&&!hit&&landing!=='match'){
        prepared=b.incoming=el('div');
        await window.PDFPage.mount(prepared,{sid:b.sid,page:data.page,
          title:window.ReadingText.cleanTitle(nameOf(data.doc)),onClear:()=>dismissHighlight(b)});
        if(b!==book||revision!==b.revision)return;
        b.incoming=null;
      }
      b.pdf=pdf;b.physical=physical;b.data=data;b.index=data.pages.indexOf(data.page);
      b.hit=hit&&hit.page===data.page&&(hit.box||hit.end>hit.offset&&hit.end<=data.characters)?hit:null;
      b.loading=false;
      display(b,landing,prepared);
    }catch(e){
      if(book!==b||revision!==b.revision)return;
      discardNext(b);
      if(!b.data){warn(message(e));return;}
      $('page').value=String(b.data.page);note(message(e));
    }finally{if(book===b&&revision===b.revision)b.loading=false;}
  }
  function movePage(step){
    const b=book;
    if(!b?.data)return;
    const p=b.data.pages[b.index+step];
    if(p!=null){resetFind(b);showPage(b,p,null,step<0?'bottom':'top');}
  }
  $('prev').onclick=()=>movePage(-1);
  $('next').onclick=()=>movePage(1);
  $('jump').onsubmit=e=>{
    e.preventDefault();const b=book,p=Number($('page').value);
    if(!b?.data)return;
    if(!b.data.pages.includes(p)){$('page').value=String(b.data.page);toast('没有这一页');return;}
    $('page').blur();resetFind(b);showPage(b,p,null,p<b.data.page?'bottom':'top');
  };
  $('page').onfocus=()=>$('page').select();
  $('earlier').onclick=()=>extend(book,true);
  $('continue').onclick=()=>extend(book,false);
  $('top').onclick=()=>{
    if(book?.lo&&!book.physical){resetFind(book);showPage(book,book.data.page,null,'top');}
    else window.scrollTo(0,0);
  };
  function selection(){return book?.text?.selection();}
  function syncSelection(){
    const b=book,s=window.getSelection();
    const active=!!(b?.data?.characters&&!b.physical&&!s.isCollapsed&&body.contains(s.anchorNode)&&body.contains(s.focusNode));
    $('cite').classList.toggle('has-selection',active);
    $('cite').querySelector('span').textContent=active?'复制选段':'复制引用';
    // Keep a single, stationary route to the PDF, including when a text range is selected.
    const paper=$('paper-view'),locate=!!(active&&b.pdf);
    if(paper.classList.contains('has-selection')!==locate){
      paper.classList.toggle('has-selection',locate);
      paper.textContent=locate?'定位':'原页';
      paper.title=locate?'在原页定位选段':'查看 PDF 原页';
      if(locate)paper.setAttribute('aria-label',paper.title);
      else paper.removeAttribute('aria-label');
    }
  }
  document.addEventListener('selectionchange',syncSelection);
  for(const id of ['cite','paper-view'])$(id).onmousedown=e=>e.preventDefault();
  $('cite').onclick=()=>{
    if(!book?.data)return;
    const hit=selection();
    if(hit)copy(hit.parts.map(p=>p.text+'\n\n'+p.reference).join('\n\n'),
      hit.parts.length===1?'已复制选段与出处':'已按原文位置分段复制，共 '+hit.parts.length+' 处');
    else copy(book.data.reference,'已复制本页引用');
  };
  function cancelSwitch(b){
    b.turn=null;$('modes').removeAttribute('aria-busy');
  }
  function distanceToEnd(){
    return Math.max(0,document.scrollingElement.scrollHeight-innerHeight);
  }
  // Keep exactly one live pair of panes, discarded on page change or navigation.
  // A hidden target is built first, then swapped in a single paint.
  async function switchMode(physical,requested=null){
    const b=book;
    if(!b?.pdf||b.loading)return;
    if(b.physical===physical){cancelSwitch(b);return;}
    const turn=b.turn={};
    const current=()=>book===b&&turn===b.turn;
    const selected=physical&&!requested?selection():null;
    const hit=requested||selected||b.hit;
    if(hit?.parts?.length>1)toast('选段含多个位置，先定位第一处。');
    const page=b.data.page;
    $('modes').setAttribute('aria-busy','true');
    try{
      // Revalidate the public revision before reusing any cached view.
      const check=await get('read',{sid:b.sid,page,limit:1});
      if(!current())return;
      if(check.reference!==b.data.reference||check.doc.publication!==b.data.doc.publication)
        throw Error('资料版本已经变化，请重新打开。');
      if(physical){
        const pane=$('original-page');
        if(!pane||b.pdfAnchor!==pdfAnchor(hit)||!pane.querySelector('.pdf-viewport:not([hidden])')){
          await mountPDF(b,hit,true);
        }
        if(!current())return;
      }else if(!b.text){
        if(b.layout?.reference!==b.data.reference){
          const layout=await get('layout',{sid:b.sid,page}).catch(()=>null);
          if(!current())return;
          b.layout=layout;
        }
        mountText(b);
      }
      const byline=$('byline'),y=scrollY,top=byline.getBoundingClientRect().bottom+y+parseFloat(getComputedStyle(byline).marginBottom);
      const ratio=Math.max(0,(y-top)/Math.max(1,distanceToEnd()-top));
      const previous=b.positions;
      b.physical=physical;b.hit=hit;
      if(selected)window.getSelection().removeAllRanges();
      renderMode(b);setLocation(b);
      if(!physical)mark(b,false);
      const returnTo=previous&&Math.abs(previous.arrival-y)<2?previous.departure:null;
      const target=y<=top?y:(returnTo??top+ratio*Math.max(0,distanceToEnd()-top));
      window.scrollTo({top:target,behavior:'instant'});
      if(hit){
        if(physical)window.PDFPage.center($('original-page'));
        else {
          const focus=body.querySelector('mark,.reading-match');
          const rect=focus?.getBoundingClientRect();
          if(rect&&(rect.top<$('tools').getBoundingClientRect().bottom||rect.top>innerHeight-36))
            focus.scrollIntoView({block:'center',behavior:'instant'});
        }
      }
      b.positions={departure:y,arrival:scrollY};
    }catch(e){if(current())toast(message(e));}
    finally{if(current())cancelSwitch(b);}
  }
  $('paper-view').onclick=()=>switchMode(true);
  $('text-view').onclick=()=>switchMode(false);

  function resetFind(b,clearInput=true){
    b.ticket++;clearTimeout(b.delay);
    if(clearInput)$('term').value='';
    b.found=null;$('hits').textContent='';$('prior').disabled=$('later').disabled=true;
    if(b.hit)dismissHighlight(b);
  }
  async function find(b,index=0,align=false){
    const q=$('term').value.trim();
    if(!q||!b?.data)return;
    const ticket=++b.ticket;
    clearTimeout(b.delay);note();
    $('hits').textContent='…';$('prior').disabled=$('later').disabled=true;
    try{
      let group=b.found;
      if(!group||group.q!==q||index<group.at||index>=group.at+group.items.length){
        const at=Math.floor(index/100)*100;
        const results=await get('find',{sid:b.sid,q,offset:at,limit:100});
        if(b!==book||b.ticket!==ticket)return;
        group={...results,at,q};b.found=group;
      }
      if(!group.total||!group.items.length){
        $('hits').textContent='无匹配';return;
      }
      if(align&&b.hit){
        const pos=group.items.findIndex(x=>x.page===b.hit.page&&x.offset===b.hit.offset);
        if(pos<0){
          group.index=-1;$('hits').textContent='共 '+fmt(group.total);
          $('prior').disabled=$('later').disabled=false;return;
        }
        index=group.at+pos;
      }
      const hit=group.items[index-group.at];
      if(!hit)return;
      group.index=index;
      $('hits').textContent=fmt(index+1)+' / '+fmt(group.total);
      $('prior').disabled=$('later').disabled=group.total<2;
      if(align&&b.hit?.offset===hit.offset&&b.hit.end===hit.end&&hit.page===b.data.page)return;
      if(!b.physical&&b.data.page===hit.page&&hit.offset>=b.lo&&hit.end<=b.hi&&!b.loading){
        b.hit=hit;mark(b);setLocation(b);
      }else await showPage(b,hit.page,hit);
    }catch(e){
      if(book===b&&ticket===b.ticket){$('hits').textContent='';note(message(e));}
    }
  }
  function moveHit(step){
    const b=book,g=b?.found;
    if(!b||!$('term').value.trim())return;
    if(!g?.total||g.q!==$('term').value.trim())find(b);
    else find(b,g.index<0?(step>0?0:g.total-1):(g.index+step+g.total)%g.total);
  }
  $('prior').onclick=()=>moveHit(-1);
  $('later').onclick=()=>moveHit(1);
  $('find').onsubmit=e=>{e.preventDefault();moveHit(1);};
  $('term').oninput=e=>{
    const b=book;if(!b)return;
    resetFind(b,false);
    if(!e.isComposing&&$('term').value.trim())b.delay=setTimeout(()=>find(b),300);
    else if(!$('term').value.trim()&&b.hit)dismissHighlight(b);
  };
  $('term').onkeydown=e=>{
    if(e.key==='Enter'&&e.shiftKey&&!e.isComposing){e.preventDefault();moveHit(-1);}
  };
  async function beginReading(r){
    if(!r.sid)throw Error('请选择一份已发布资料。');
    const b={sid:r.sid,ticket:0,revision:0};
    book=b;updateZoom(0);resetFind(b);
    const q=backTo==='#library'?$('shelf').dataset.word||'':'';
    const end=r.end>r.offset?r.end:r.offset+(r.offset?1:0);
    const hit=end>r.offset?{page:r.page,offset:r.offset,end}:null;
    await showPage(b,r.page,hit,hit?'match':'top');
    if(b!==book||!b.data)return;
    if(q){
      $('term').value=q;
      await find(b,0,true);
    }
  }
  load();
})();
