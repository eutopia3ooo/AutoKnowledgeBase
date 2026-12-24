/* Read-only display details. All counters and timing come from the actual local service. */
(() => {
  const get = id => document.getElementById(id);
  const sizes = ['B','KB','MB','GB','TB'];
  function bytes(n) {
    let i=0;
    while(n>=1024 && i+1<sizes.length){n/=1024;i++;}
    return n.toLocaleString('zh-CN',{maximumFractionDigits:1})+' '+sizes[i];
  }
  function offline() {
    document.documentElement.dataset.signal='failed';
    get('compact-label').textContent='离线';
    get('watch').textContent='工作台暂时离线';
    get('heartbeat').textContent='上次读取的进度可能已过期';
    get('availability').hidden=true;
  }
  function home(h) {
    const active=h.watching && !h.scanError, c=h.counts;
    document.documentElement.dataset.signal=h.scanError?'failed':active?'live':'off';
    if(!h.watching&&!h.scanError)get('watch').textContent='';
    const label=h.scanError?'监听异常':active?'监听中':'监听已停';
    get('local-status').textContent=get('compact-label').textContent=label;
    get('heartbeat').textContent=h.lastScan?'上次扫描  '+new Date(h.lastScan*1000).toLocaleTimeString('zh-CN',{hour12:false}):
        active?'正在进行首次扫描':'资料仍可正常检索与阅读';
    get('volume').textContent=bytes(c.bytes)+'  ·  原件';
    get('availability').hidden=!c.received;
    get('ratio').textContent=c.published.toLocaleString('zh-CN')+' / '+c.received.toLocaleString('zh-CN')+' 篇可读';
    get('fraction').style.width=(c.received?Math.min(100,c.published/c.received*100):0)+'%';
  }
  function doc(node,d) {
    const type=String(d.format||d.name?.split('.').pop()||'').replace(/[^a-z0-9]/gi,'').toUpperCase();
    if(!type)return;
    const stamp=document.createElement('span');
    stamp.className='folio';
    stamp.dataset.type=type;
    stamp.textContent=type==='MARKDOWN'?'MD':type.slice(0,5);
    stamp.title=type+(d.page_count?' · '+d.page_count+' 页':'');
    const side=document.createElement('div');
    side.className='shelf-edge';
    side.append(stamp);
    if(type==='PDF'&&d.page_count) {
      const pages=document.createElement('small');
      pages.textContent=d.page_count+' 页';
      side.append(pages);
    }
    node.append(side);
  }
  window.Finish={home,doc,offline};
})();

/* Keep the real selects as form state. Both menus use the same paper, keyboard and pointer behavior. */
(() => {
  let current;
  for(const id of ['category','mode']){
    const input=document.getElementById(id),wrap=input.parentElement;
    const trigger=document.createElement('button');
    trigger.type='button';
    trigger.id=id+'-trigger';
    trigger.className='pick';
    trigger.setAttribute('aria-haspopup','listbox');
    trigger.setAttribute('aria-expanded','false');
    const label=document.createElement('span'), list=document.createElement('div');
    list.id=id+'-options';list.className='pick-list';list.hidden=true;
    list.setAttribute('role','listbox');
    list.setAttribute('aria-label',input.getAttribute('aria-label'));
    trigger.setAttribute('aria-controls',list.id);
    trigger.append(label,wrap.querySelector('i,svg'));
    wrap.append(trigger,list);input.hidden=true;
    let focus=-1;
    function sync(){
      label.textContent=input.selectedOptions[0]?.textContent||'';
      trigger.title=label.textContent;
      trigger.setAttribute('aria-label',input.getAttribute('aria-label')+'，'+label.textContent);
      trigger.classList.toggle('active',input.selectedIndex>0);
    }
    function close(){
      if(list.hidden)return;
      trigger.setAttribute('aria-expanded','false');
      trigger.removeAttribute('aria-activedescendant');
      list.inert=true;list.hidden=true;
      current=null;
    }
    function align(){
      if(list.hidden)return;
      const r=trigger.getBoundingClientRect();
      const below=window.innerHeight-r.bottom-17,above=r.top-17;
      const up=below<Math.min(260,list.scrollHeight)&&above>below;
      list.classList.toggle('pick-up',up);
      list.style.maxHeight=Math.max(60,Math.min(330,up?above:below))+'px';
      const maxLeft=window.innerWidth-list.offsetWidth-13;
      list.style.left=Math.round(Math.max(12,Math.min(maxLeft,r.left))-r.left)+'px';
    }
    function move(to,show=true){
      if(!list.children.length)return;
      focus=(to+list.children.length)%list.children.length;
      const active=list.children[focus];
      for(const node of list.children)node.classList.toggle('cursor',node===active);
      trigger.setAttribute('aria-activedescendant',active.id);
      if(show){
        const y=active.offsetTop, end=y+active.offsetHeight;
        if(y<list.scrollTop+5)list.scrollTop=y-5;
        else if(end>list.scrollTop+list.clientHeight-5)list.scrollTop=end-list.clientHeight+5;
      }
    }
    function choose(n){
      if(n<0||n>=input.options.length)return;
      const changed=input.selectedIndex!==n;
      input.selectedIndex=n;sync();close();
      trigger.focus({preventScroll:true});
      if(changed)input.dispatchEvent(new Event('change',{bubbles:true}));
    }
    function open(){
      current?.();
      current=close;
      list.replaceChildren();
      for(const [i,opt] of Array.from(input.options).entries()){
        const item=document.createElement('div');
        item.setAttribute('role','option');item.id=id+'-item-'+i;
        item.setAttribute('aria-selected',String(i===input.selectedIndex));
        item.textContent=opt.textContent;
        item.addEventListener('pointermove',e=>{if(e.pointerType==='mouse'&&focus!==i)move(i,false);});
        item.onclick=()=>choose(i);
        list.append(item);
      }
      list.inert=false;list.hidden=false;
      trigger.setAttribute('aria-expanded','true');
      align();move(Math.max(0,input.selectedIndex));
    }
    trigger.onclick=()=>list.hidden?open():close();
    trigger.addEventListener('keydown',e=>{
      if(e.key==='Tab'){close();return;}
      if(e.key==='Escape'&&!list.hidden){e.stopPropagation();e.preventDefault();close();return;}
      if(!['ArrowUp','ArrowDown','Home','End','Enter',' '].includes(e.key))return;
      e.preventDefault();
      if(list.hidden){open();if(e.key==='Enter'||e.key===' ')return;}
      if(e.key==='Enter'||e.key===' '){choose(focus);return;}
      if(e.key==='Home')move(0);
      else if(e.key==='End')move(list.children.length-1);
      else move(focus+(e.key==='ArrowUp'?-1:1));
    });
    document.addEventListener('pointerdown',e=>{if(!wrap.contains(e.target))close();});
    document.addEventListener('focusin',e=>{if(!wrap.contains(e.target))close();});
    document.addEventListener('keydown',e=>{if(e.key==='Escape')close();});
    window.addEventListener('resize',align);
    window.addEventListener('hashchange',close);
    window.addEventListener('blur',close);
    input.addEventListener('input',sync);
    input.addEventListener('change',sync);
    new MutationObserver(()=>{close();sync();}).observe(input,{childList:true});
    sync();
  }
})();

