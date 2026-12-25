/* A small local reading graph. No network dependencies and no perpetual simulation. */
(() => {
  'use strict';
  const $=id=>document.getElementById(id),root=$('graph'),canvas=$('map-canvas'),
    sheet=$('map-detail'),content=$('map-content'),input=$('map-query');
  const svgNS='http://www.w3.org/2000/svg';
  const reduced=matchMedia('(prefers-reduced-motion:reduce)');
  const names={document:'资料',point:'知识点',topic:'共同主题',link:'保留关联',thread:'研究脉络',
    fact:'原文事实',synthesis:'综合归纳',analogy:'跨域类比',hypothesis:'研究假设'};
  const stages=['fact','synthesis','analogy','hypothesis'];
  const helpText=$('map-help').textContent;
  const clamp=(n,lo,hi)=>Math.max(lo,Math.min(hi,n));
  const element=(tag,cls,label)=>{
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    if(label!=null)node.textContent=label;
    return node;
  };
  const svg=(tag,attrs={})=>{
    const node=document.createElementNS(svgNS,tag);
    for(const key in attrs)node.setAttribute(key,attrs[key]);
    return node;
  };
  function action(label,fn){
    const b=element('button','quiet',label);b.type='button';b.onclick=fn;return b;
  }
  let on=false,request,delay,urlOf,data,scope='',offset=0,signature='';
  let nodes=[],edges=[],index=new Map(),selected=null,hover=null,view,overview,branch=null;
  let frame=0,redraw=0,resizeFrame=0,metric=0,priorQuery='',priorOffset=0,activeQuery='';
  const pointers=new Map();
  let viewport='';
  // The scroll bar can appear briefly while routes swap. It is not a device resize.
  const dimensions=()=>[innerWidth,innerHeight,document.documentElement.classList.contains('rail-closed')].join('/');
  const narrow=()=>root.clientWidth<=745;
  const searchHint=input.placeholder;
  function fitHint(){
    input.placeholder=scope?'搜本篇':root.clientWidth<=445?'搜索图谱':searchHint;
  }
  const bounds=(full=false)=>{
    let w=canvas.clientWidth,h=canvas.clientHeight;
    if((selected||branch)&&!full){
      if(narrow())h-=sheet.offsetHeight+12;
      else w-=sheet.offsetWidth+18;
    }
    return {w,h};
  };
  const readingTitle=d=>d.kind==='document'?window.ReadingText.cleanTitle(d.label)||d.label:d.label;
  const normalize=s=>s.normalize('NFKC').toLowerCase().replace(/\s+/g,' ').trim();
  function shorten(node){
    const s=node.label.replace(/\s+/g,' ').trim();
    if(node.kind==='point')return s.replace(/^(在这项研究中|本研究表明|结果显示|研究发现)[，,：:]\s*/,'');
    return s;
  }
  // Deterministic spring layout. Only a bounded page is laid out, then the simulation stops.
  function arrange(){
    if(!nodes.length)return;
    if(branch){
      // Keep the argument in reading order. Put each source near the middle
      // of the steps using it, leaving both outer margins for text.
      const {w,h}=bounds(),steps=nodes.slice(0,branch.steps),papers=nodes.slice(branch.steps);
      const indent=group=>Math.max(...group.map(n=>n.lw))+25;
      const left=Math.min(w*.38,Math.max(w*.21,indent(steps)));
      const right=w-Math.min(w*.47,Math.max(w*.26,indent(papers)));
      const column=(group,x)=>{
        const dy=Math.min(113,(h-52)/Math.max(1,group.length-1));
        group.forEach((n,i)=>{
          n.x=x;n.y=h/2+dy*(i-(group.length-1)/2);
          n.radius=Math.min(n.baseRadius,Math.max(4,dy*.27));
          n.el.firstChild.setAttribute('r',clamp(dy*.47,7,19));
        });
      };
      for(const n of papers)n.order=n.edges.reduce((sum,e)=>sum+Number(e.a.number),0)/n.edges.length;
      column(steps,left);column(papers.sort((a,b)=>a.order-b.order),right);
      return;
    }
    const width=canvas.clientWidth,height=canvas.clientHeight;
    const ratio=clamp(width/Math.max(1,height),.53,2.4);
    const unit=164,scale=Math.sqrt(Math.max(4,nodes.length))*unit;
    const sx=scale*Math.sqrt(ratio),sy=scale/Math.sqrt(ratio);
    const sorted=[...nodes].sort((a,b)=>b.edges.length-a.edges.length);
    sorted.forEach((n,i)=>{
      const angle=2.399963*i-.62,r=Math.sqrt((i+.01)/nodes.length)*.4;
      n.x=Math.cos(angle)*sx*r;n.y=Math.sin(angle)*sy*r;
    });
    for(let t=0;t<145;t++){
      const amount=.41*(1-t/153);
      for(const n of nodes){
        n.dx=-n.x*.058/ratio;n.dy=-n.y*.058*ratio;
      }
      for(let i=0;i<nodes.length;i++){
        const a=nodes[i];
        for(let j=0;j<i;j++){
          const b=nodes[j],x=a.x-b.x,y=a.y-b.y,d=Math.max(1,Math.hypot(x,y));
          const f=Math.min(38,4000/(d+30)+Math.max(0,105-d)*.44)/d;
          a.dx+=x*f;a.dy+=y*f;b.dx-=x*f;b.dy-=y*f;
        }
      }
      for(const {a,b,kind} of edges){
        const x=a.x-b.x,y=a.y-b.y,d=Math.max(1,Math.hypot(x,y));
        const f=(d-(kind==='words'?unit*1.4:unit))*(kind==='words'?.09:.35)/d;
        a.dx-=x*f;a.dy-=y*f;b.dx+=x*f;b.dy+=y*f;
      }
      for(const n of nodes){
        n.x+=clamp(n.dx,-38,38)*amount;n.y+=clamp(n.dy,-38,38)*amount;
      }
    }
  }
  function fit(full=false){
    if(!nodes.length||branch)return {x:0,y:0,k:1};
    const {w,h}=bounds(full);
    const xs=nodes.map(n=>n.x),ys=nodes.map(n=>n.y);
    const l=Math.min(...xs),r=Math.max(...xs),t=Math.min(...ys),b=Math.max(...ys);
    const mx=Math.min(w*.17,110),my=Math.min(h*.17,74);
    const k=clamp(Math.min((w-2*mx)/Math.max(1,r-l),(h-2*my)/Math.max(1,b-t)),.035,1.38);
    return {x:w/2-(l+r)*k/2,y:h/2-(t+b)*k/2-7,k};
  }
  function central(n){
    const {w,h}=bounds();
    const k=clamp(Math.max(fit().k*1.1,view.k),.68,2.65);
    return {x:w/2-n.x*k,y:h/2-n.y*k-13,k};
  }
  function moveTo(dest,animate=true,from=null){
    cancelAnimationFrame(frame);
    const start=view,begin=performance.now();
    if(!animate||!start||reduced.matches){view=dest;paint();return;}
    // Only a manual reset moves the nodes themselves. Zoom and focus move the camera.
    const targets=from&&nodes.map(n=>[n.x,n.y]);
    const step=now=>{
      const t=clamp((now-begin)/245,0,1),f=1-(1-t)**3;
      if(from)nodes.forEach((n,i)=>{
        n.x=from[i][0]+(targets[i][0]-from[i][0])*f;
        n.y=from[i][1]+(targets[i][1]-from[i][1])*f;
      });
      view={x:start.x+(dest.x-start.x)*f,y:start.y+(dest.y-start.y)*f,k:start.k+(dest.k-start.k)*f};
      paint();
      if(t<1)frame=requestAnimationFrame(step);
    };
    frame=requestAnimationFrame(step);
  }
  const measure=document.createElement('canvas').getContext('2d');
  function prepareLabel(n){
    const isTopic=n.kind==='topic'||n.kind==='thread',small=narrow();
    const limit=branch?clamp(bounds().w*.42-25,86,185):small?116:185;
    const dense=branch&&!n.step&&(bounds().h-52)<42*(nodes.length-branch.steps-1);
    const pixels=(small?12:13)+(isTopic?2:0);
    measure.font=(isTopic?'600 ':'500 ')+pixels+'px "Segoe UI","Microsoft YaHei UI",sans-serif';
    const pieces=shorten(n).match(/[a-zA-Z0-9_’.'’-]+|\s+|./gu)||[];
    let lines=[],row='';
    for(const part of pieces){
      if(!row&&!part.trim())continue;
      if(measure.measureText(row+part).width>limit){
        if(row&&lines.length===0&&!dense){lines.push(row.trim());row='';}
        else {
          while(row.length&&measure.measureText(row+'…').width>limit)row=Array.from(row).slice(0,-1).join('');
          row=row.trimEnd()+'…';break;
        }
      }
      if(measure.measureText(part).width>limit){
        let clipped='';
        for(const ch of part){if(measure.measureText(clipped+ch+'…').width>limit)break;clipped+=ch;}
        row=clipped+'…';break;
      }
      row+=part;
    }
    if(row.trim())lines.push(row.trim());
    n.lw=Math.max(12,...lines.map(l=>measure.measureText(l).width))+10;
    n.lh=lines.length*(pixels+5)+3;
    n.caption.replaceChildren(...lines.map((text,i)=>{
      const t=svg('tspan',{x:0,dy:i===0?pixels:pixels+5});t.textContent=text;return t;
    }));
  }
  function queuePaint(){
    if(!redraw)redraw=requestAnimationFrame(()=>{redraw=0;paint();});
  }
  function paint(){
    if(!view||!on||!nodes.length)return;
    const {w,h}=bounds(!branch);
    if(!w||!h)return;
    const {x,y,k}=view;
    const focus=hover||selected;
    const group=new Set(focus?[focus,...focus.edges.map(e=>e.a===focus?e.b:e.a)]:[]);
    const size=clamp(Math.sqrt(k),.57,1.5);
    const taken=[];
    for(const n of nodes){
      n.sx=n.x*k+x;n.sy=n.y*k+y;n.r=n.radius*size;
      const off=n.sx<-28||n.sy<-28||n.sx>w+28||n.sy>h+28;
      n.el.setAttribute('transform','translate('+n.sx+' '+n.sy+')');
      n.el.classList.toggle('dim',!!focus&&!group.has(n));
      n.el.classList.toggle('is-active',n===selected||n===hover);
      n.dot.setAttribute('r',n.r);n.halo.setAttribute('r',n.r+5);
      // Hover changes ink only. Reordering labels under the cursor can trigger
      // repeated pointerleave/pointerenter and make the entire branch flicker.
      const rank=n===selected?3500:selected&&n.edges.some(e=>e.a===selected||e.b===selected)?850:0;
      n.weight=rank+(n.match?400:0)+n.edges.length*4+(n.kind==='thread'||n.step?120:n.kind==='point'?3:0);
      n.off=off;
      if(!off)taken.push([n.sx-n.r-3,n.sy-n.r-3,n.sx+n.r+3,n.sy+n.r+3]);
    }
    for(const e of edges){
      const line=e.el;
      line.setAttribute('x1',e.a.sx);line.setAttribute('x2',e.b.sx);
      line.setAttribute('y1',e.a.sy);line.setAttribute('y2',e.b.sy);
      const near=focus&&(e.a===focus||e.b===focus);
      line.classList.toggle('lit',!!near);line.classList.toggle('dim',!!focus&&!near);
    }
    // Labels never shrink into hairlines. Lower-priority ones yield to nearby text.
    for(const n of [...nodes].sort((a,b)=>b.weight-a.weight)){
      const {sx,sy,lw,lh,r}=n;
      let spot=null,alternative=null;
      if(!n.off){
        const cx=clamp(sx,lw/2+4,w-lw/2-4),gap=r+8,cy=sy-lh/2;
        const positions=[[cx,sy+gap],[cx,sy-gap-lh],[sx+gap+lw/2,cy],[sx-gap-lw/2,cy]];
        if(branch)positions.unshift([sx+(n.step?-1:1)*(gap+lw/2),cy]);
        for(const [u,v] of positions){
          const l=u-lw/2,b=v+lh;
          if(l<1||l+lw>w-1||v<1||b>h-1)continue;
          if(taken.some(([x0,y0,x1,y1])=>l<x1+1&&l+lw>x0-1&&v<y1+1&&b>y0-1))continue;
          // Prefer placing a caption outside the first segment of its own links.
          const crosses=n.edges.some(e=>{
            const other=e.a===n?e.b:e.a;
            const dx=other.sx-sx,dy=other.sy-sy;
            const f=Math.min(1,(gap+lh/2)/Math.max(1,Math.hypot(dx,dy)));
            return Math.abs(sx+f*dx-u)<lw/2&&Math.abs(sy+f*dy-v-lh/2)<lh/2;
          });
          if(crosses){alternative??=[u,v];continue;}
          spot=[u,v];break;
        }
        spot??=alternative;
        if(!spot&&n===focus)spot=[cx,sy+gap+lh<h?sy+gap:Math.max(0,sy-gap-lh)];
        if(spot){
          const [u,v]=spot;taken.push([u-lw/2,v,u+lw/2,v+lh]);
          spot=[u-sx,v-sy];
        }
      }
      n.caption.style.display=spot?'':'none';
      if(spot)n.caption.setAttribute('transform','translate('+spot[0]+' '+spot[1]+')');
    }
    $('map-in').disabled=k>=3.99;$('map-out').disabled=k<=.041;
  }
  function resetView(){
    dismiss(false);
    // No response already in flight may restore a view from before this reset.
    if(root.hasAttribute('aria-busy'))signature='';
    if(scope||offset||input.value||activeQuery||!nodes.length){
      scope=priorQuery=input.value=signature='';offset=priorOffset=0;
      refresh();return;
    }
    const from=nodes.map(n=>[n.x,n.y]);
    arrange();moveTo(fit(),true,from);
  }
  function dismiss(restore=true){
    const old=selected;
    if(old)old.el.setAttribute('aria-pressed','false');
    selected=hover=null;sheet.inert=true;sheet.hidden=true;
    if(branch){
      cancelAnimationFrame(frame);
      const saved=branch.saved;branch=null;
      nodes=saved.nodes;edges=saved.edges;index=saved.index;
      $('map-nodes').replaceChildren(...nodes.map(n=>n.el));
      $('map-lines').replaceChildren(...edges.map(e=>e.el));
      root.classList.remove('thread-open');
      showKey();
      view=saved.view;overview=null;
      if(viewport!==saved.viewport){
        for(const n of nodes)prepareLabel(n);
        arrange();view=fit();
      }
      paint();
      return;
    }
    if(restore&&old)moveTo(overview||fit());
    overview=null;
  }
  function select(n,key=false,animate=true){
    if(!n){dismiss();return;}
    if(branch){inspectBranch(n,key);return;}
    if(n.kind==='thread'){openBranch(n,key);return;}
    if(!selected)overview=view;
    selected=n;hover=null;
    for(const other of nodes)other.el.setAttribute('aria-pressed',String(other===n));
    const d=index.get('d'+n.sid);
    $('map-kind').dataset.kind=n.kind;$('map-kind').textContent=names[n.kind];
    content.replaceChildren(element('h2','',n.label));
    if(d){
      const meta=n.kind==='point'?['第 '+n.page+' 页',d.label]:
        [d.category,...d.topics,d.main_only?'仅主库':d.points+' 个知识点'];
      content.append(element('div','map-meta',meta.filter(Boolean).join(' · ')));
      const actions=element('div','map-actions');
      const a=element('a','inline map-source',n.kind==='point'?'定位原文':'阅读原文');
      a.href=urlOf(n);actions.append(a);
      if(!scope&&n.kind==='document'&&n.points>n.shown){
        actions.append(action('展开本篇知识点',()=>{scope=n.sid;priorOffset=offset;offset=0;priorQuery=input.value;input.value='';refresh();}));
      }
      content.append(actions);
    }
    if(n.edges.length){
      const related=element('div','map-related');
      related.append(element('h3','','直接关联 · '+n.edges.length));
      for(const e of n.edges){
        const other=e.a===n?e.b:e.a;
        const b=element('button','');b.type='button';
        const title=e.kind==='source'?(other.kind==='point'?'知识点 · 第 '+other.page+' 页':'原文出处'):
          e.kind==='topic'?names[other.kind]:e.label;
        const tag=element('span','',title);tag.dataset.kind=other.kind;
        b.append(tag,element('p','',other.label));b.onclick=event=>select(other,!event.detail);related.append(b);
      }
      content.append(related);
    }
    sheet.inert=false;sheet.hidden=false;content.scrollTop=0;
    if(key)$('map-close').focus({preventScroll:true});
    moveTo(central(n),animate);
  }
  // The detailed view is bipartite. Each step connects only to its cited papers,
  // never to all other steps or to inferred causal relationships.
  function openBranch(owner,key){
    cancelAnimationFrame(frame);
    const home=overview||view;
    dismiss(false);
    const byId=new Map(owner.sources.map(s=>[s.id,s])),papers=new Map(),steps=[],links=[];
    for(const [i,step] of owner.steps.entries()){
      const sources=step.ids.map(id=>byId.get(id));
      const number=String(i+1).padStart(2,'0'),label=number+' · '+names[step.kind];
      const node={id:'s'+i,kind:step.kind,step,label,number,sources};steps.push(node);
      for(const s of sources){
        const id='d'+s.sid;
        if(!papers.has(id))papers.set(id,{id,kind:'document',sid:s.sid,label:s.title,sources:[]});
        const paper=papers.get(id);
        if(!paper.sources.includes(s))paper.sources.push(s);
      }
      for(const sid of new Set(sources.map(s=>s.sid)))links.push({a:node.id,b:'d'+sid,kind:'evidence'});
    }
    branch={owner,saved:{nodes,edges,index,view:home,viewport},scroll:0,steps:steps.length};
    root.classList.add('thread-open');
    sheet.inert=false;sheet.hidden=false;
    drawNetwork({nodes:[...steps,...papers.values()],edges:links});
    inspectBranch(null,key);
    arrange();moveTo(fit(),false);
    if(!reduced.matches)canvas.classList.add('arrive');
  }
  function threadStep(n){
    const button=element('button','thread-step');button.type='button';
    const tag=element('span','',n.label);tag.dataset.kind=n.kind;
    const count=new Set(n.sources.map(s=>s.sid)).size;
    button.append(tag,element('small','',count+' 篇 · 查看依据'),element('p','',n.step.text));
    button.onclick=e=>inspectBranch(n,!e.detail);
    return button;
  }
  function evidence(s,showTitle){
    const item=element('div','thread-source');
    if(showTitle)item.append(element('h4','',window.ReadingText.cleanTitle(s.title)||s.title));
    item.append(element('blockquote','',s.quote+(s.clipped?'…':'')));
    const link=element('a','', '定位原文 · 第 '+s.page+' 页');
    link.href=urlOf(s);item.append(link);
    return item;
  }
  function inspectBranch(n,key){
    if(!selected&&n)branch.scroll=content.scrollTop;
    selected=n;hover=null;
    for(const other of nodes)other.el.setAttribute('aria-pressed',String(other===n));
    const owner=branch.owner;
    $('map-kind').dataset.kind=n?.kind||'thread';
    $('map-kind').textContent=n?.step?n.label:n?'资料来源':'研究脉络';
    content.replaceChildren();
    if(n){
      const back=action('‹  完整脉络',e=>inspectBranch(null,!e.detail));
      back.className='thread-back';content.append(back);
      content.append(element('h2','',n.step?n.step.text:n.label));
      content.append(element('h3','thread-divider','原文依据 · '+n.sources.length+' 处'));
      for(const s of n.sources)content.append(evidence(s,!!n.step));
      if(!n.step){
        content.append(element('h3','thread-divider','相关步骤'));
        for(const e of n.edges)content.append(threadStep(e.a===n?e.b:e.a));
      }
    }else{
      const docs=nodes.length-branch.steps;
      content.append(element('h2','',owner.label),element('div','map-meta',docs+' 篇资料 · '+owner.sources.length+' 处依据'));
      content.append(element('p','thread-summary',owner.summary));
      for(const step of nodes)if(step.step)content.append(threadStep(step));
      if(owner.questions.length){
        content.append(element('h3','thread-divider','待探索的问题'));
        for(const question of owner.questions)content.append(element('p','thread-question',question));
      }
    }
    content.scrollTop=n?0:branch.scroll;
    if(key)(n?content.firstChild:$('map-close')).focus({preventScroll:true});
    const {w,h}=bounds();
    if(n&&(n.sx<10||n.sx>w-10||n.sy<10||n.sy>h-10))moveTo(central(n));
    else queuePaint();
  }
  function drawNetwork(payload,query=''){
    const layer=$('map-nodes'),lines=$('map-lines');
    layer.replaceChildren();lines.replaceChildren();
    nodes=payload.nodes.map(d=>({...d,label:readingTitle(d),edges:[],match:!!query&&normalize(d.label).includes(query)}));
    index=new Map(nodes.map(n=>[n.id,n]));
    edges=[];
    for(const edge of payload.edges){
      const a=index.get(edge.a),b=index.get(edge.b);
      if(!a||!b)continue;
      const el=svg('line',{class:edge.kind});
      el.style.setProperty('--accent',edge.kind==='topic'?'var(--g-topic)':edge.kind==='kept'?'var(--g-link)':
        ['thread','evidence'].includes(edge.kind)?'var(--g-thread)':'var(--g-point)');
      const e={...edge,a,b,el};a.edges.push(e);b.edges.push(e);edges.push(e);lines.append(el);
    }
    for(const [i,n] of nodes.entries()){
      n.baseRadius=n.radius=(n.kind==='document'?6.8:n.kind==='point'?8.6:10.4)+Math.min(5,Math.sqrt(n.edges.length)*1.35);
      const g=svg('g',{class:'map-node','data-kind':n.kind,role:'button',tabindex:i?'-1':'0',
        'aria-label':names[n.kind]+'，'+n.label,'aria-pressed':'false'});
      n.el=g;n.dot=svg('circle',{class:'dot'});n.halo=svg('circle',{class:'aura'});
      n.caption=svg('text');
      g.append(svg('circle',{class:'target',r:19}),n.halo,n.dot,n.caption);layer.append(g);
      prepareLabel(n);
      g.addEventListener('pointerenter',event=>{
        if(event.pointerType!=='mouse'||pointers.size||selected)return;
        hover=n;queuePaint();
      });
      g.addEventListener('pointerleave',()=>{if(hover===n){hover=null;queuePaint();}});
      g.addEventListener('click',event=>{if(event.detail===0)select(n,true);});
      g.addEventListener('focus',()=>{if(!pointers.size){hover=n;queuePaint();}});
      g.addEventListener('blur',()=>{if(hover===n){hover=null;queuePaint();}});
      g.addEventListener('keydown',event=>{
        if(['Enter',' '].includes(event.key)){event.preventDefault();select(n,true);return;}
        const delta=({ArrowLeft:-1,ArrowUp:-1,ArrowDown:1,ArrowRight:1})[event.key];
        if(!delta)return;
        event.preventDefault();const next=nodes[(i+delta+nodes.length)%nodes.length];
        g.setAttribute('tabindex','-1');next.el.setAttribute('tabindex','0');next.el.focus({preventScroll:true});
        if(next.off)moveTo(central(next));
      });
    }
    showKey();
  }
  function showKey(){
    const legend=$('map-key');legend.replaceChildren();
    const kinds=branch?[...stages,'document']:['point','document','topic','link','thread'];
    for(const kind of kinds){
      const count=nodes.filter(n=>n.kind===kind).length;
      if(!count)continue;
      const entry=element('span','',names[kind]+' '+count);entry.dataset.kind=kind;legend.append(entry);
    }
    if(edges.some(e=>e.kind==='words'))legend.append(element('span','common','共同用词'));
    $('map-pages').hidden=!!branch||(data.previous_offset===null&&data.next_offset===null);
    $('map-help').hidden=!$('map-pages').hidden||!nodes.length;
    $('map-help').textContent=branch?'点步骤或资料查看证据，按 Esc 收起':helpText;
  }
  function mount(payload){
    const stamp=JSON.stringify([scope,offset,input.value,payload.nodes,payload.edges]);
    const same=signature===stamp;
    if(same&&branch){if(viewport!==dimensions())resize();return;}
    if(branch)dismiss(false);
    const prior=same?selected?.id:null;
    const prevView=same&&viewport===dimensions()?view:null,priorPositions=same?index:null,prevOverview=overview;
    signature=stamp;data=payload;activeQuery=input.value;
    dismiss(false);pointers.clear();canvas.classList.remove('dragging');drag=null;
    const query=normalize(input.value);
    drawNetwork(data,query);
    const empty=$('map-blank');
    empty.hidden=!!nodes.length;
    if(!nodes.length){
      empty.replaceChildren(element('div','',query?'没有找到相关内容':'暂无可展示的资料'),
        element('p','',query?'试试题名、主题或知识点中的词语。':'资料发布后，知识点和原文会在这里相连。'));
    }
    for(const id of ['map-in','map-out'])$(id).disabled=!nodes.length;
    $('map-fit').disabled=!nodes.length&&!activeQuery&&!scope&&!offset;
    $('map-back').hidden=!scope;fitHint();
    $('map-prev').disabled=data.previous_offset===null;
    $('map-next').disabled=data.next_offset===null;
    $('map-page').textContent=(1+Math.floor(offset/data.step))+' / '+Math.max(1,Math.ceil(data.total/data.step));
    metric=canvas.clientWidth/canvas.clientHeight;
    viewport=dimensions();
    if(prevView&&nodes.every(n=>priorPositions.has(n.id))){
      for(const n of nodes){const p=priorPositions.get(n.id);n.x=p.x;n.y=p.y;}
      view=prevView;
      if(prior&&index.has(prior)){select(index.get(prior),false,false);overview=prevOverview;}
      moveTo(prevView,false);
    }else{
      arrange();moveTo(fit(),false);
      if(prior&&index.has(prior))select(index.get(prior),false,false);
      if(!reduced.matches)canvas.classList.add('arrive');
    }
  }
  canvas.addEventListener('animationend',()=>canvas.classList.remove('arrive'));
  async function refresh(){
    clearTimeout(delay);
    request?.abort();
    const call=request=new AbortController();
    const q=input.value.trim();
    $('map-clear').hidden=!input.value;
    root.setAttribute('aria-busy','true');
    try{
      const result=await fetch('/api/graph?'+new URLSearchParams({q,offset,sid:scope}),
        {signal:call.signal,mode:'same-origin',cache:'no-store',redirect:'error'});
      const payload=await result.json();
      if(!on||call!==request)return;
      if(!result.ok||payload.error)throw Error('读取失败');
      if(!payload.nodes.length&&offset){offset=0;return refresh();}
      if(!payload.nodes.length&&scope&&!q){scope='';return refresh();}
      mount(payload);
    }catch(error){
      if(!on||call!==request||call.signal.aborted)return;
      mount({nodes:[],edges:[],previous_offset:null,next_offset:null,total:0,step:1});
      $('map-blank').textContent='图谱暂时无法读取，请刷新重试。';
      if(error.name!=='TypeError'&&error.message!=='读取失败')console.error(error);
    }finally{if(call===request)root.removeAttribute('aria-busy');}
  }
  function search(){
    offset=0;request?.abort();clearTimeout(delay);
    $('map-clear').hidden=!input.value;
    delay=setTimeout(refresh,235);
  }
  input.addEventListener('input',e=>{if(!e.isComposing)search();});
  input.addEventListener('compositionend',search);
  $('map-search').onsubmit=e=>{e.preventDefault();offset=0;refresh();};
  $('map-clear').onclick=()=>{input.value='';offset=0;input.focus();refresh();};
  $('map-back').onclick=()=>{scope='';offset=priorOffset;input.value=priorQuery;priorQuery='';refresh();};
  $('map-prev').onclick=()=>{offset=data.previous_offset??0;refresh();};
  $('map-next').onclick=()=>{offset=data.next_offset??0;refresh();};
  $('map-close').onclick=e=>{const old=branch?.owner||selected;dismiss();if(!e.detail)old?.el.focus({preventScroll:true});};
  document.addEventListener('keydown',e=>{
    if(!on||e.key!=='Escape'||e.isComposing||!$('veil').hidden||$('dialog').open)return;
    if(selected||branch){e.preventDefault();$('map-close').click();}
    else if(input.value){e.preventDefault();$('map-clear').click();}
    else if(scope){e.preventDefault();$('map-back').click();}
  });
  function zoomAt(factor,center=null,animate=true){
    if(!view||!nodes.length)return;
    const {w,h}=bounds(),{x,y,k}=view;
    const point=center||{x:w/2,y:h/2},scale=clamp(k*factor,.04,4);
    moveTo({x:point.x-(point.x-x)*scale/k,y:point.y-(point.y-y)*scale/k,k:scale},animate);
  }
  $('map-fit').onclick=resetView;
  $('map-in').onclick=()=>zoomAt(1.3);
  $('map-out').onclick=()=>zoomAt(1/1.3);
  function local(e){
    const r=canvas.getBoundingClientRect();return {x:e.clientX-r.left,y:e.clientY-r.top};
  }
  canvas.addEventListener('wheel',e=>{
    if(!nodes.length)return;
    e.preventDefault();
    const dy=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?200:1);
    zoomAt(Math.exp(-clamp(dy,-180,180)*.00165),local(e),false);
  },{passive:false});
  let drag=null;
  function pinch(){
    const [a,b]=pointers.values();
    return {x:(a.x+b.x)/2,y:(a.y+b.y)/2,d:Math.max(2,Math.hypot(b.x-a.x,b.y-a.y))};
  }
  canvas.addEventListener('pointerdown',e=>{
    if(e.button!==0||!view||!nodes.length||pointers.size>=2)return;
    e.preventDefault();cancelAnimationFrame(frame);
    const p=local(e),g=e.target.closest('.map-node'),n=g&&nodes.find(a=>a.el===g);
    pointers.set(e.pointerId,p);canvas.setPointerCapture(e.pointerId);
    hover=null;
    if(pointers.size===2){drag={multi:true,base:pinch(),start:view};return;}
    drag={p,n,start:view,nx:n?.x,ny:n?.y,moved:false};
  });
  canvas.addEventListener('pointermove',e=>{
    if(!drag||!pointers.has(e.pointerId))return;
    const p=local(e),start=drag.start;
    pointers.set(e.pointerId,p);
    if(drag.multi){
      if(pointers.size<2)return;
      const at=pinch(),base=drag.base;
      const k=clamp(start.k*at.d/base.d,.04,4);
      view={x:at.x-(base.x-start.x)*k/start.k,y:at.y-(base.y-start.y)*k/start.k,k};
    }else{
      const dx=p.x-drag.p.x,dy=p.y-drag.p.y;
      if(!drag.moved&&Math.hypot(dx,dy)<(e.pointerType==='touch'?7:4))return;
      drag.moved=true;canvas.classList.add('dragging');
      if(drag.n){
        drag.n.x=drag.nx+dx/start.k;drag.n.y=drag.ny+dy/start.k;
      }else view={x:start.x+dx,y:start.y+dy,k:start.k};
    }
    queuePaint();
  });
  function finish(e){
    if(!pointers.delete(e.pointerId)||pointers.size)return;
    const was=drag;drag=null;canvas.classList.remove('dragging');
    if(was&&e.type==='pointerup'&&!was.multi&&!was.moved){
      if(was.n)select(was.n);else dismiss();
    }
    queuePaint();
  }
  for(const name of ['pointerup','pointercancel','lostpointercapture'])canvas.addEventListener(name,finish);
  function resize(){
    fitHint();
    if(!on||!canvas.clientWidth||!nodes.length||!view)return;
    cancelAnimationFrame(resizeFrame);
    resizeFrame=requestAnimationFrame(()=>{
      if(!on||!canvas.clientWidth||!canvas.clientHeight)return;
      const ratio=canvas.clientWidth/canvas.clientHeight;
      viewport=dimensions();
      if(Math.abs(Math.log(metric/ratio))>.4){arrange();metric=ratio;}
      for(const n of nodes)prepareLabel(n);
      if(branch){arrange();moveTo(fit(),false);}
      else if(selected){overview=fit(true);moveTo(central(selected),false);}
      else moveTo(fit(),false);
    });
  }
  if('ResizeObserver' in window)new ResizeObserver(resize).observe(canvas);
  else window.addEventListener('resize',resize);
  window.KnowledgeMap={
    show(readURL){on=true;urlOf=readURL;return refresh();},
    hide(){
      on=false;request?.abort();clearTimeout(delay);cancelAnimationFrame(frame);cancelAnimationFrame(resizeFrame);
      pointers.clear();drag=hover=null;
    }
  };
})();
