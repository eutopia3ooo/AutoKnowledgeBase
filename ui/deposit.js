(() => {
  'use strict';
  const $=id=>document.getElementById('deposit-'+id);
  const form=$('form'), picker=$('files'), drop=$('drop'), only=$('only'), note=$('note');
  const list=$('list'), results=$('results'), send=$('submit'), hint=$('hint');
  const route=()=>form.elements.route.value;
  const isPre=()=>route()==='preinput';
  const routes=Array.from(form.querySelectorAll('[name="route"]'));
  const suffix=name=>name.slice(name.lastIndexOf('.')).toLowerCase();
  const id=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
  const size=n=>n<1024?n+' B':n<1048576?Math.ceil(n/1024)+' KB':(n/1048576).toFixed(1)+' MB';
  let settings, get, batch=[], writing=null, busy=false, openCount=0;
  function piece(tag,text){
    const el=document.createElement(tag);el.textContent=text;return el;
  }
  function error(message=''){
    $('error').textContent=message;$('error').hidden=!message;
  }
  function resetFeedback(){
    error();results.hidden=true;results.replaceChildren();
  }
  function validate(file){
    if(!file.size)return '文件是空的';
    if(!settings)return '';
    if(!settings[route()].includes(suffix(file.name)))return '不支持这个格式';
    const text=isPre()&&settings.notes.includes(suffix(file.name));
    if(file.size>(text?settings.maxNoteBytes:settings.maxBytes))return text?'文字要求最多 2 MB':'每个文件最多 128 MB';
    return '';
  }
  function draw(){
    const pre=isPre(), hasText=pre&&!!note.value.trim()&&!batch.length;
    $('writing').hidden=!pre||!!batch.length;
    drop.hidden=hasText;
    picker.accept=settings?settings[route()].join(','):'';
    $('types').textContent=pre?'文本作要求，PDF 等作附件':'PDF、Word、图片等 · 可多选';
    for(const el of [...routes,only,note,picker])el.disabled=busy;
    form.setAttribute('aria-busy',String(busy));
    list.hidden=!batch.length;list.replaceChildren();
    let invalid=false;
    for(const item of batch){
      const file=item.file, reason=validate(file)||item.error;
      const row=piece('li',''), remove=piece('button','×');
      remove.type='button';remove.disabled=busy;
      remove.setAttribute('aria-label','移除 '+file.name);
      remove.onclick=()=>{
        const i=batch.indexOf(item);batch.splice(i,1);error();draw();
        (list.children[Math.min(i,batch.length-1)]?.querySelector('button')||picker).focus({preventScroll:true});
      };
      row.append(piece('span',file.name),piece('small',reason||size(file.size)),remove);
      if(reason)row.classList.add('problem');
      list.append(row);
      if(validate(file))invalid=true;
    }
    hint.textContent=hasText?'提交后由 AI 助手处理':batch.length?'已选 '+batch.length+' 个文件':
      pre?'文字最多 2 MB，附件最多 128 MB':'每个文件最多 128 MB';
    send.disabled=busy||!settings||invalid||(!hasText&&!batch.length);
    if(!busy)send.textContent='提交';
  }
  function change(){
    resetFeedback();writing=null;
    for(const item of batch){item.key=id();item.error='';}
    draw();
  }
  for(const el of [...routes,only])el.addEventListener('change',change);
  note.addEventListener('input',()=>{writing=null;resetFeedback();draw();});
  function add(files){
    if(busy||!files.length||drop.hidden)return;
    resetFeedback();
    let repeated=false;
    for(const file of files){
      if(batch.some(x=>x.file.name===file.name&&x.file.size===file.size&&x.file.lastModified===file.lastModified)){
        repeated=true;continue;
      }
      batch.push({file,key:id()});
    }
    if(repeated)error('已有同名、同大小和同一修改时间的文件。请检查所选列表。');
    draw();
  }
  picker.addEventListener('change',()=>{add(Array.from(picker.files));picker.value='';});
  // Keep the native input accessible to the keyboard and to the phone's file picker.
  for(const name of ['dragenter','dragover','dragleave','drop']){
    drop.addEventListener(name,e=>{
      if(!e.dataTransfer?.types.includes('Files'))return;
      e.preventDefault();
      if(busy)return;
      drop.classList.toggle('drag',name==='dragenter'||name==='dragover');
      if(name==='drop')add(Array.from(e.dataTransfer.files));
    });
  }
  for(const name of ['dragover','drop']){
    window.addEventListener(name,e=>{
      if(!document.getElementById('upload').hidden&&e.dataTransfer?.types.includes('Files'))e.preventDefault();
    });
  }
  function receipt(label,message,bad=false){
    const row=piece('li','');
    if(bad)row.classList.add('problem');
    row.append(piece('span',label),piece('small',message));
    results.append(row);results.hidden=false;
  }
  async function submit(item,token,target,main){
    const response=await fetch('/api/deposit',{
      method:'POST',mode:'same-origin',redirect:'error',cache:'no-store',referrerPolicy:'same-origin',
      headers:{'Content-Type':'application/octet-stream','X-AKB-Token':token,'X-AKB-Route':target,
        'X-AKB-Only':main?'1':'0','X-AKB-Id':item.key,'X-AKB-Name':encodeURIComponent(item.file.name)},
      body:item.file
    });
    const data=await response.json();
    if(!response.ok||data.ok!==true){
      const error=Error('upload');
      error.status=response.status;
      throw error;
    }
    return data;
  }
  form.onsubmit=async e=>{
    e.preventDefault();
    if(busy||send.disabled)return;
    const target=route(),main=only.checked,typed=isPre()&&!batch.length;
    if(typed&&!writing)writing={file:new File([note.value],'文字要求.txt',{type:'text/plain'}),key:id()};
    const items=typed?[writing]:batch.slice();
    if(!items.length)return;
    busy=true;resetFeedback();draw();send.textContent='提交中…';
    try{
      const options=await get('deposit');
      for(const [index,item] of items.entries()){
        if(items.length>1)send.textContent=(index+1)+' / '+items.length;
        try{
          const data=await submit(item,options.token,target,main);
          receipt(typed?'文字要求':item.file.name,data.message,data.status==='failed'||data.conflict);
          if(typed){note.value='';writing=null;}
          else batch=batch.filter(x=>x!==item);
        }catch(ex){
          const detail=ex.status===413?'文件太大。':ex.status===403?'请刷新后重试。':
            ex.status===400?'请检查文件后重试。':'提交未确认，请查看进度。';
          if(typed)error(detail);
          else item.error=detail;
        }
      }
    }catch{error('暂时连不上电脑里的知识库，请启动后再试。');}
    finally{
      busy=false;draw();
      if(!document.getElementById('upload').hidden){
        const target=!$('error').hidden?$('error'):list.querySelector('.problem')||results;
        if(!target.hidden)target.scrollIntoView({block:'nearest'});
      }
    }
  };
  window.Deposit={async open(read){
    get=read;
    const n=++openCount;
    if(busy)return;
    const opts=await read('deposit');
    if(n!==openCount||busy)return;
    settings=opts;draw();
  }};
})();
