(() => {
  'use strict';
  const $=(tag,cls,text)=>{
    const e=document.createElement(tag);
    if(cls)e.className=cls;
    if(text!==undefined)e.textContent=text;
    return e;
  };
  const length=s=>Array.from(s).length;
  const prefix=/^(?:(?:\[仅主库\]|【仅主库】|<!--\s*kb:main_only\s*-->)\s*)+/i;
  const strip=s=>s.trim().replace(prefix,'').replace(/^#{1,6}\s+/,'').replace(prefix,'').trim();
  const cleanTitle=s=>strip(s).replace(/\s*(?:\[仅主库\]|【仅主库】|<!--\s*kb:main_only\s*-->)$/i,'').trim();
  const declaration=/^(?:main_only\s*:\s*true|kb_mode\s*:\s*main_only|<!--\s*kb:main_only\s*-->|【仅主库】|\[仅主库\])$/i;
  const cjk=/[\u3040-\u30ff\u3400-\u9fff\uff00-\uffef]/u;
  const join=(a,b)=>!a||!b||/[\s\-‐‑/]$/.test(a)||/^[，、。！？；：）】》,.;:!?)]/.test(b)||
    cjk.test(a.slice(-1))||cjk.test(b[0])?'':' ';
  function rows(text,start){
    let at=start;
    const result=[];
    for(const m of text.matchAll(/([^\n\r]*)(?:\r+\n|\r+|\n|$)/g)){
      if(!m[0])continue;
      result.push({at,text:m[1]});at+=length(m[0]);
    }
    return result;
  }
  // A divider alone never starts a metadata section.
  function frontmatter(lines){
    if(lines[0]?.text.trim()!=='---')return -1;
    let known=false;
    for(let i=1;i<Math.min(lines.length,128);i++){
      const s=lines[i].text;
      if(/^(?:---|\.\.\.)$/.test(s.trim()))return known?i:-1;
      if(/^(?:title|doi|document_type|authors?|topics?|category|kb_mode|main_only|tags|publication|标题|分类)\s*:/i.test(s))known=true;
      if(s.trim()&&!/^(?:[\w.\-\u3400-\u9fff]+\s*:|\s|-\s|#)/.test(s))return -1;
    }
    return -1;
  }
  const imageKinds={figure:'插图',table:'表格',equation:'公式'};
  const validBox=a=>Array.isArray(a)&&a.length===4&&a.every(x=>Number.isFinite(x)&&x>=0&&x<=1)&&a[0]<a[2]&&a[1]<a[3];
  function mount(root,options){
    const {doc,reference,page,openOriginal}=options;
    const pageLayout=options.layout?.reference===reference?options.layout:null;
    const chunks=[],sourceNodes=new WeakMap(),pictures=[],omitted=[];
    let current=null;
    root.replaceChildren();
    function original(start,stop){
      let answer='',cursor=start;
      for(const record of chunks){
        if(record.end<=cursor)continue;
        if(record.start>cursor)break;
        const right=Math.min(record.end,stop);
        answer+=record.chars.slice(cursor-record.start,right-record.start).join('');
        cursor=right;if(cursor===stop)break;
      }
      return cursor===stop?answer:undefined;
    }
    // Every selectable run is a literal source interval. Formatting is kept outside these runs.
    function run(parent,text,start,tag='span'){
      if(!text)return;
      const span=$(tag,'reading-run',text);
      sourceNodes.set(span,{start,end:start+length(text),text});parent.append(span);
    }
    function inline(parent,text,at){
      let cursor=0;
      const re=/\*\*([^*\r\n]+?)\*\*|(?<!\w)__([^\r\n]+?)__(?!\w)|\x60([^\x60\n]+?)\x60|(?<![\w*])\*([^\s*][^*\r\n]*?)\*(?![\w*])/g;
      for(const m of text.matchAll(re)){
        const left=text.slice(cursor,m.index),full=m[0],inside=m[1]||m[2]||m[3]||m[4];
        run(parent,left,at);at+=length(left);
        run(parent,inside,at+(m[1]||m[2]?2:1),m[3]?'code':m[4]?'em':'strong');
        at+=length(full);cursor=m.index+full.length;
      }
      run(parent,text.slice(cursor),at);
    }
    function hide(parent,text,at){
      if(!text)return;
      const el=$('p','reading-hidden');
      el.hidden=true;run(el,text,at);parent.append(el);
      omitted.push({el,start:at,end:at+length(text)});
    }
    function flow(parent,text,start,kind='',top=false){
      const lines=rows(text,start);
      const yaml=top?frontmatter(lines):-1;
      let para,previous='',code=false,fence='',first=top,table;
      for(let n=0;n<lines.length;n++){
        const row=lines[n],raw=row.text;
        let s=raw.trim(),at=row.at+length(raw.slice(0,raw.length-raw.trimStart().length));
        if(n<=yaml){hide(parent,raw,row.at);continue;}
        if(code){
          if(s.startsWith(fence)){code=false;para=null;continue;}
          if(n>0)code.append('\n');run(code,raw,row.at);continue;
        }
        if(!s){para=null;table=null;continue;}
        if(declaration.test(s)){hide(parent,s,at);continue;}
        if(/^(\x60{3}|~{3})/.test(s)){
          fence=s.slice(0,3);code=$('pre','reading-code');parent.append(code);continue;
        }
        if(s.includes('|')&&(table||/^\s*\|?\s*:?-{3,}:?\s*\|/.test(lines[n+1]?.text||''))){
          if(!table){table=$('table','reading-table');const wrap=$('div','reading-scroll');wrap.append(table);parent.append(wrap);}
          const head=!table.firstChild;
          if(!/^[:|\s-]+$/.test(s)){
            const tr=$('tr');let pos=at;
            const cells=s.split('|');
            cells.forEach((t,i)=>{
              if(t||i>0&&i<cells.length-1){
                const td=$(head?'th':'td');inline(td,t.trim(),pos+length(t.slice(0,t.length-t.trimStart().length)));tr.append(td);
              }
              pos+=length(t)+1;
            });
            table.append(tr);
          }
          para=null;first=false;continue;
        }
        table=null;
        const clean=s.replace(prefix,'');
        at+=length(s.slice(0,s.length-clean.length));s=clean;
        const heading=s.match(/^(#{1,6})\s+/);
        if(heading){
          at+=length(heading[0]);s=s.slice(heading[0].length);
          const useful=cleanTitle(s);
          if(!useful){hide(parent,s,at);continue;}
          at+=length(s.slice(0,s.indexOf(useful)));s=useful;
        }
        if(first&&cleanTitle(s)===cleanTitle(doc.title||doc.name||'')){
          hide(parent,s,at);first=false;continue;
        }
        first=false;
        const item=/^[-+*]\s+/.exec(s),quote=/^>\s+/.exec(s);
        const label=!kind&&/^(?:abstract|introduction|conclusions?|discussion|references|methods|results|摘要|引言|结语|参考文献|第[〇零一二三四五六七八九十百\d]+[章节篇])\s*$/i.test(s);
        const numbered=/^(?:[0-9]{1,3}[.)、]|\[\d{1,4}\])\s+/.test(s);
        const type=(heading||label||kind==='heading')?'h3':item||numbered||kind==='list'?'li':quote?'blockquote':'p';
        if(!para||type!=='p'||/^ {2,}/.test(raw)&&!kind){
          para=$(type==='li'?'p':type,kind==='caption'?'reading-caption':type==='li'?'reading-list':'');
          if(item)para.classList.add('reading-bullet');
          if(heading&&heading[1].length>=3)para.classList.add('reading-minor');
          parent.append(para);
        }else{
          const separator=join(previous,s);
          if(separator)para.append(separator);
        }
        const lead=item?.[0]||quote?.[0]||'';
        s=s.slice(lead.length);at+=length(lead);
        inline(para,s,at);previous=s;
        if(type!=='p')para=null;
      }
    }
    function picture(parent,block,ranges){
      const label=imageKinds[block.kind],figure=$('figure','reading-figure');
      const button=$('button','reading-image'),img=$('img');
      button.type='button';button.title='在原页查看'+label;button.setAttribute('aria-label',button.title);
      const src=new URLSearchParams({sid:doc.sid,page,box:block.box.join(','),scale:2.25});
      img.loading='lazy';img.decoding='async';img.alt=label+' · 第 '+page+' 页';
      // Reserve the rendered footprint before a lazy page crop arrives.
      if(pageLayout.width>0&&pageLayout.height>0){
        const [x0,y0,x1,y1]=block.box;
        img.width=Math.max(1,Math.round((x1-x0)*pageLayout.width*2.25));
        img.height=Math.max(1,Math.round((y1-y0)*pageLayout.height*2.25));
        img.style.aspectRatio=img.width+' / '+img.height;
        img.style.width='min(100%, '+img.width+'px, '+(82*img.width/img.height)+'vh)';
      }
      img.onerror=()=>{
        if(!figure.isConnected)return;
        button.replaceChildren($('span','hint','在原页查看'+label));
        for(const r of ranges){const s=original(r.start,r.end);if(s)flow(figure,s,r.start);}
      };
      const match=$('span','reading-figure-note','命中'+label+'中的文字，查看原页');match.hidden=true;
      button.append(img,match);figure.append(button);parent.append(figure);
      img.src='/api/pdf.png?'+src;
      const pic={button,ranges,match,box:block.box};
      button.onclick=()=>openOriginal({...pic.hit,page,box:block.box});
      pictures.push(pic);
    }
    function drawLayout(container,chunk,blocks){
      const lo=chunk.start,hi=chunk.end,covered=[];
      function valid(r){return Number.isInteger(r?.start)&&Number.isInteger(r?.end)&&r.end>r.start&&r.end>lo&&r.start<hi;}
      for(const b of blocks){
        if(!b||typeof b.kind!=='string')continue;
        if(imageKinds[b.kind]&&validBox(b.box)){
          const ranges=(Array.isArray(b.ranges)?b.ranges:[b]).filter(valid);
          if((b.start>=lo&&b.start<hi)||(lo===0&&hi===0)||ranges.length||b.start===hi&&hi===chunk.total){
            picture(container,b,ranges);covered.push(...ranges);
          }
          continue;
        }
        if(!valid(b))continue;
        covered.push(b);
        const start=Math.max(lo,b.start),end=Math.min(hi,b.end),raw=original(start,end);
        if(!raw?.trim())continue;
        if(b.kind==='margin')hide(container,raw,start);
        else flow(container,raw,start,b.kind,page===1&&start===0);
      }
      // Unassigned source text remains accessible even if a layout heuristic missed it.
      let cursor=lo;
      const extra=$('details','reading-rest');extra.append($('summary','','其他原文片段'));
      for(const interval of [...covered.sort((a,b)=>a.start-b.start),{start:hi,end:hi}]){
        if(interval.start>cursor){
          const text=original(cursor,Math.min(hi,interval.start));
          if(text?.trim())flow(extra,text,cursor);
        }
        cursor=Math.max(cursor,interval.end);
      }
      if(extra.children.length>1)container.append(extra);
    }
    function add(d,before=false){
      const chars=Array.from(d.text),start=d.offset;
      const record={start,end:start+chars.length,chars,total:d.characters};
      if(before)chunks.unshift(record);else chunks.push(record);
      const part=$('div','reading-part');
      if(pageLayout?.blocks?.length)drawLayout(part,record,pageLayout.blocks);
      else if(d.text)flow(part,d.text,start,'',page===1&&start===0);
      else part.append($('p','hint','此页没有可用文字。可查看原件核对。'));
      if(before)root.prepend(part);else root.append(part);
    }
    function highlight(hit,center=true){
      current=hit;
      const intersects=r=>!!hit&&r.end>hit.offset&&r.start<hit.end;
      for(const hidden of omitted)hidden.el.hidden=!intersects(hidden);
      for(const m of root.querySelectorAll('mark')){
        const host=m.parentNode;host.textContent=sourceNodes.get(host).text;
      }
      let focus;
      for(const pic of pictures){
        const active=pic.ranges.some(intersects);
        pic.button.classList.toggle('reading-match',active);
        pic.match.hidden=!active;pic.hit=active?hit:null;
        if(active&&!focus)focus=pic.button;
      }
      if(!hit)return;
      for(const host of root.querySelectorAll('.reading-run')){
        const rec=sourceNodes.get(host);
        if(!intersects(rec))continue;
        const a=Math.max(0,hit.offset-rec.start),b=Math.min(rec.end-rec.start,hit.end-rec.start);
        const chars=Array.from(rec.text),mark=$('mark','',chars.slice(a,b).join(''));
        host.replaceChildren(chars.slice(0,a).join(''),mark,chars.slice(b).join(''));
        const details=host.closest('details');if(details)details.open=true;
        if(!focus)focus=mark;
      }
      if(focus&&center)focus.scrollIntoView({block:'center'});
    }
    function selection(){
      const sel=window.getSelection();
      if(!sel.rangeCount||sel.isCollapsed)return;
      const r=sel.getRangeAt(0);
      if(!root.contains(r.startContainer)||!root.contains(r.endContainer))return;
      const parts=[];
      const local=(host,container,index)=>{
        const x=document.createRange();x.selectNodeContents(host);x.setEnd(container,index);
        return length(x.toString());
      };
      for(const host of root.querySelectorAll('.reading-run')){
        if(!r.intersectsNode(host)||host.closest('[hidden]')||!host.getClientRects().length)continue;
        const v=sourceNodes.get(host);
        const start=host.contains(r.startContainer)?v.start+local(host,r.startContainer,r.startOffset):v.start;
        const end=host.contains(r.endContainer)?v.start+local(host,r.endContainer,r.endOffset):v.end;
        if(start>=end)continue;
        const last=parts.at(-1);
        const gap=last&&start>=last.end&&start-last.end<500?original(last.end,start):null;
        // A selection crossing columns must never cite intervening, unseen prose.
        if(last&&gap!=null&&/^[\s*_~\x60#>|-]*$/.test(gap))last.end=end;
        else parts.push({offset:start,end});
      }
      const ranges=parts.map(r=>({...r,page,text:original(r.offset,r.end),
        reference:reference+'&start='+r.offset+'&end='+r.end})).filter(r=>r.text?.trim());
      if(!ranges.length)return;
      return {...ranges[0],parts:ranges};
    }
    return {add,highlight,selection};
  }
  window.ReadingText=Object.freeze({mount,cleanTitle});
})();
