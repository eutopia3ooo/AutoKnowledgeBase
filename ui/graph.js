/* A small local reading graph. No network dependencies and no perpetual simulation. */
(() => {
  'use strict';
  const $=id=>document.getElementById(id),root=$('graph'),canvas=$('map-canvas'),
    sheet=$('map-detail'),content=$('map-content'),input=$('map-query');
  const svgNS='http://www.w3.org/2000/svg';
  const reduced=matchMedia('(prefers-reduced-motion:reduce)');
  const names={document:'资料',point:'知识点',topic:'共同主题',link:'保留关联'};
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
  let nodes=[],edges=[],index=new Map(),selected=null,hover=null,view,overview;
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
    if(selected&&!full){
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
    if(!nodes.length)return {x:0,y:0,k:1};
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
    const isTopic=n.kind==='topic',small=narrow();
    const limit=small?116:185;
    const pixels=(small?12:13)+(isTopic?2:0);
    measure.font=(isTopic?'600 ':'500 ')+pixels+'px "Segoe UI","Microsoft YaHei UI",sans-serif';
    const pieces=shorten(n).match(/[a-zA-Z0-9_’.'’-]+|\s+|./gu)||[];
    let lines=[],row='';
    for(const part of pieces){
      if(!row&&!part.trim())continue;
      if(measure.measureText(row+part).width>limit){
        if(row&&lines.length===0){lines.push(row.trim());row='';}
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
    const w=canvas.clientWidth,h=canvas.clientHeight;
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
      n.weight=rank+(n.match?400:0)+n.edges.length*4+(n.kind==='point'?3:0);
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
        for(const [u,v] of [[cx,sy+gap],[cx,sy-gap-lh],[sx+gap+lw/2,cy],[sx-gap-lw/2,cy]]){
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
    if(restore&&old)moveTo(overview||fit());
    overview=null;
  }
  function select(n,key=false,animate=true){
    if(!n){dismiss();return;}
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
  function mount(payload){
    const stamp=JSON.stringify([scope,offset,input.value,payload.nodes,payload.edges]);
    const same=signature===stamp,prior=same?selected?.id:null;
    const prevView=same&&viewport===dimensions()?view:null,priorPositions=same?index:null,prevOverview=overview;
    signature=stamp;data=payload;activeQuery=input.value;
    dismiss(false);pointers.clear();canvas.classList.remove('dragging');drag=null;
    const layer=$('map-nodes'),lines=$('map-lines');
    layer.replaceChildren();lines.replaceChildren();
    const query=normalize(input.value);
    nodes=data.nodes.map(d=>({...d,label:readingTitle(d),edges:[],match:!!query&&normalize(d.label).includes(query)}));
    index=new Map(nodes.map(n=>[n.id,n]));
    edges=[];
    for(const edge of data.edges){
      const a=index.get(edge.a),b=index.get(edge.b);
      if(!a||!b)continue;
      const el=svg('line',{class:edge.kind});
      el.style.setProperty('--accent',edge.kind==='topic'?'var(--g-topic)':edge.kind==='kept'?'var(--g-link)':'var(--g-point)');
      const e={...edge,a,b,el};a.edges.push(e);b.edges.push(e);edges.push(e);lines.append(el);
    }
    for(const [i,n] of nodes.entries()){
      n.radius=(n.kind==='document'?6.8:n.kind==='point'?8.6:10.4)+Math.min(5,Math.sqrt(n.edges.length)*1.35);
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
    const empty=$('map-blank');
    empty.hidden=!!nodes.length;
    if(!nodes.length){
      empty.replaceChildren(element('div','',query?'没有找到相关内容':'暂无可展示的资料'),
        element('p','',query?'试试题名、主题或知识点中的词语。':'资料发布后，知识点和原文会在这里相连。'));
    }
    const legend=$('map-key');legend.replaceChildren();
    for(const kind of ['point','document','topic','link']){
      const count=nodes.filter(n=>n.kind===kind).length;
      if(!count)continue;
      const entry=element('span','',names[kind]+' '+count);entry.dataset.kind=kind;legend.append(entry);
    }
    if(edges.some(e=>e.kind==='words'))legend.append(element('span','common','共同用词'));
    for(const id of ['map-in','map-out'])$(id).disabled=!nodes.length;
    $('map-fit').disabled=!nodes.length&&!activeQuery&&!scope&&!offset;
    $('map-back').hidden=!scope;fitHint();
    $('map-pages').hidden=data.previous_offset===null&&data.next_offset===null;
    $('map-help').hidden=!$('map-pages').hidden||!nodes.length;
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
  $('map-close').onclick=e=>{const old=selected;dismiss();if(!e.detail)old?.el.focus({preventScroll:true});};
  document.addEventListener('keydown',e=>{
    if(!on||e.key!=='Escape'||e.isComposing||!$('veil').hidden||$('dialog').open)return;
    if(selected){e.preventDefault();$('map-close').click();}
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
      if(selected){overview=fit(true);moveTo(central(selected),false);}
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
