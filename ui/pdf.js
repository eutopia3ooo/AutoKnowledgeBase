/* One published PDF page. Page geometry always uses the displayed, rotated unit square. */
(() => {
  'use strict';
  const active = new WeakMap();
  const steps = [50, 67, 80, 90, 100, 110, 125, 150, 175, 200, 250, 300, 400];
  const icons = {
    minus: 'M5 12h14',
    plus: 'M5 12h14M12 5v14',
    fit: 'M3 5v14M21 5v14M6 12h12m-9-3-3 3 3 3m6-6 3 3-3 3',
    locate: 'M12 2v4m0 12v4M2 12h4m12 0h4M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0M14 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
    crop: 'M4 8V4h4m8 0h4v4M4 16v4h4m8 0h4v-4M11 4h2M4 11v2m16-2v2m-9 7h2M9 12h6m-3-3v6',
    image: 'M8 4h12v12H8zM4 8v12h12M8 14l4-4 2 2 2-2 4 4M16 7h.2',
    save: 'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
    text: 'M4 4h16v3M12 4v16M8 20h8',
    cite: 'M9 14a5 5 0 0 0 7 0l4-4a5 5 0 0 0-7-7l-2 2m4 5a5 5 0 0 0-7 0l-4 4a5 5 0 0 0 7 7l2-2',
    close: 'M6 6l12 12M6 18 18 6',
    down: 'm6 9 6 6 6-6',
    retry: 'M3 10V4m0 6h6M3 10a9 9 0 1 1 1.8 8'
  };
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = 'pdf-' + cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function icon(name) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', icons[name]);
    svg.append(path);
    return svg;
  }
  const clamp = (n, min = 0, max = 1) => Math.max(min, Math.min(max, n));
  const valid = b => Array.isArray(b) && b.length === 4 && b.every(Number.isFinite) &&
    b[0] >= 0 && b[1] >= 0 && b[2] <= 1 && b[3] <= 1 && b[2] > b[0] && b[3] > b[1];
  const rect = (x, y, u, v) => [Math.min(x,u), Math.min(y,v), Math.max(x,u), Math.max(y,v)];
  function position(node, [x,y,u,v]) {
    node.style.left = 100 * x + '%';
    node.style.top = 100 * y + '%';
    node.style.width = 100 * (u-x) + '%';
    node.style.height = 100 * (v-y) + '%';
  }

  function unmount(container) {
    active.get(container)?.dispose();
    active.delete(container);
  }

  function mount(container, options) {
    unmount(container);
    const {sid, page, start, end, title} = options;
    let initialBox = valid(options.box) ? options.box.slice() : null;
    let hasHit = !initialBox && Number.isInteger(start) && start >= 0 && Number.isInteger(end) && end > start;
    const abort = new AbortController();
    const controller = {dispose, dismiss, center:()=>centerHit(box || matches[0])};
    active.set(container, controller);
    const live = () => active.get(container) === controller && !abort.signal.aborted;
    const on = (node, type, callback, opt={}) =>
      node.addEventListener(type, callback, {...opt, signal: abort.signal});
    function button(symbol, label, desc, action) {
      const b = el('button', 'button');
      b.type = 'button';
      b.title = desc || label;
      b.setAttribute('aria-label', label || desc);
      if (symbol) b.append(icon(symbol));
      if (label) b.append(el('span', 'label', label));
      on(b, 'click', action);
      return b;
    }

    const root = el('section', 'reader');
    root.setAttribute('aria-label', 'PDF 原文，第 ' + page + ' 页');
    const head = el('div', 'head');
    const bar = el('div', 'bar');
    const left = el('div', 'bar-left');
    const right = el('div', 'bar-right');
    const viewport = el('div', 'viewport');
    const sheet = el('div', 'sheet');
    const canvas = el('canvas', 'raster');
    const markers = el('div', 'markers');
    const frame = el('div', 'frame');
    const readout = el('div', 'measure');
    const busy = el('div', 'busy');
    const status = el('span', 'load', '正在载入原页…');
    const message = el('div', 'message');
    const hint = el('p', 'hint');
    const tools = document.getElementById('tools');
    const select = button('crop', '框选图文', '在原页拖动框选，按 Esc 取消', () => {
      drawing = !drawing;
      refresh();
      if (drawing) sheet.focus({preventScroll:true});
    });
    const recenter = button('locate', '定位原文', '回到搜索命中的原文', () => {
      clearSelection(); centerHit();
    });
    const minus = button('minus', '', '缩小', () => zoomBy(-1));
    const percent = button('fit', '100%', '恢复适合页宽', () => zoomTo(100));
    percent.classList.add('pdf-percent');
    const plus = button('plus', '', '放大', () => zoomBy(1));
    const retry = button('retry', '重试', '', () => mount(container, options));
    const actions = el('div', 'actions');
    const cropCopy = button('image', '复制图片', '复制高清选区 PNG', () => imageAction(false));
    const cropSave = button('save', '下载图片', '下载选区 PNG（3 倍渲染）', () => imageAction(true));
    const textCopy = button('text', '复制文字', '复制选区中的原文', () => copyText(false));
    const citeCopy = button('cite', '复制出处', '复制标题、页码与原文定位', () => copyText(true));
    const clear = button('close', '', '清除选区', () => options.onClear ? options.onClear() : dismiss());
    const inspect = button('down', '选区内容', '查看框内文字与出处', () => {
      toggleDetails(details.hidden);
    });
    const details = el('div', 'details');
    const excerpt = el('div', 'excerpt');
    const sources = el('div', 'sources');
    const detailMsg = el('div', 'detail-msg');
    const chosen = el('div', 'chosen');
    const copyHit = button('cite', '', '复制命中段落与出处', () => copyText(true, true));
    message.setAttribute('role', 'status');
    status.setAttribute('role', 'status');
    hint.setAttribute('role', 'status');
    detailMsg.setAttribute('role', 'status');
    frame.setAttribute('aria-hidden','true');
    markers.setAttribute('aria-hidden','true');
    frame.dataset.handle = 'move';
    for (const at of ['nw','ne','sw','se']) {
      const grip = el('i', 'grip');
      grip.dataset.handle = at;
      frame.append(grip);
    }
    frame.append(readout);
    sheet.tabIndex = 0;
    sheet.setAttribute('role', 'group');
    sheet.setAttribute('aria-label', '原页画布。拖动框选，回车创建选区，方向键微调，按 Esc 清除。');
    canvas.setAttribute('role', 'img');
    canvas.setAttribute('aria-label', (title || 'PDF') + '，第 ' + page + ' 页');
    left.append(select, recenter, copyHit);
    right.append(minus, percent, plus);
    bar.append(left, right);
    actions.append(cropCopy, cropSave, textCopy, citeCopy, inspect, clear);
    details.append(detailMsg, excerpt, sources);
    chosen.append(actions, details);
    head.append(bar, chosen, hint, message);
    sheet.append(canvas, markers, frame);
    viewport.append(sheet);
    busy.append(status, retry);
    root.append(head, busy, viewport);
    for (const node of [recenter,copyHit,viewport,frame,readout,retry,hint,chosen,details,message]) {
      node.hidden = true;
    }
    container.replaceChildren(root);

    let drawing = false, space = false, drag = null, box = null;
    let metadata = null, selection = null, matches = [];
    let zoom = 100, rasterScale = 0, requestedScale = 0;
    let cropTask, rasterTask, notification, redraw, resize, locator;
    let generation = 0, copyBusy = false;
    const pageName = (title || 'PDF') + ' · 第 ' + page + ' 页';

    function dispose() {
      abort.abort();
      cropTask?.abort();
      rasterTask?.abort();
      resize?.disconnect();
      clearTimeout(notification);
      clearTimeout(redraw);
      cancelAnimationFrame(locator);
      if (drag && sheet.hasPointerCapture(drag.id)) sheet.releasePointerCapture(drag.id);
      canvas.width = canvas.height = 1;
      root.remove();
    }
    function url(path, params = {}, bounds = null) {
      const query = new URLSearchParams({sid, page, ...params});
      if (bounds) query.set('box', bounds.map(v => clamp(v).toFixed(7)).join(','));
      return '/api/' + path + '?' + query;
    }
    async function request(path, signal) {
      const r = await fetch(path, {signal, cache:'no-store', credentials:'same-origin'});
      if (!r.ok) throw new Error('unavailable');
      return r;
    }
    async function locate(bounds, signal) {
      const params = !bounds && hasHit ? {start, end} : {};
      const r = await request(url('locate', params, bounds), signal);
      const data = await r.json();
      if (data.error || !data || data.page !== page) throw new Error('location');
      return data;
    }
    async function png(scale, bounds, signal) {
      const r = await request(url('pdf.png', {scale}, bounds), signal);
      const blob = await r.blob();
      if (!blob.type.startsWith('image/png') || !blob.size) throw new Error('image');
      return blob;
    }
    function notify(text, delay = 2600) {
      if (!live()) return;
      clearTimeout(notification);
      message.textContent = text;
      message.hidden = !text;
      if (text) notification = setTimeout(() => { message.hidden = true; }, delay);
    }
    function stickyHeight() {
      const h = tools?.getBoundingClientRect().height || 0;
      const top = tools ? parseFloat(getComputedStyle(tools).top) || 0 : 0;
      head.style.setProperty('--pdf-top', Math.ceil(h + top) + 'px');
      return h + top + head.getBoundingClientRect().height;
    }
    function refresh() {
      const ready = rasterScale > 0;
      select.disabled = percent.disabled = !ready;
      minus.disabled = !ready || zoom === steps[0];
      plus.disabled = !ready || zoom === steps.at(-1);
      percent.querySelector('span').textContent = zoom + '%';
      percent.setAttribute('aria-label', '当前 ' + zoom + '%，恢复适合页宽');
      select.setAttribute('aria-pressed', String(drawing));
      root.classList.toggle('pdf-drawing', drawing);
      root.classList.toggle('pdf-panning', space || drag?.mode === 'pan');
      recenter.hidden = !ready || !matches.length;
      copyHit.hidden = !ready || !hasHit || !metadata?.reference || !!box;
      chosen.hidden = !box;
      frame.hidden = !box;
      markers.hidden = !!box;
      if (box) {
        position(frame, box);
        const label = hasHit ? '清除选区和高亮' : '清除选区';
        clear.setAttribute('aria-label', label);
        clear.title = label + '（Esc）';
      }
      cropCopy.disabled = cropSave.disabled = !!drag || copyBusy;
      textCopy.disabled = !!drag || !selection?.text?.trim();
      citeCopy.disabled = !!drag || !(selection?.visual_reference || selection?.reference);
      inspect.setAttribute('aria-expanded', String(!details.hidden));
      root.classList.toggle('pdf-cropped', !!box);
    }
    function centerHit(first = matches[0]) {
      if (!live() || !first || !rasterScale || !root.isConnected || !root.getClientRects().length) return;
      const r = sheet.getBoundingClientRect();
      const x = (first[0]+first[2])/2 * r.width;
      const y = (first[1]+first[3])/2 * r.height;
      const top = stickyHeight() + 18;
      viewport.scrollLeft = x - viewport.clientWidth / 2;
      if (r.top + y < top || r.top + y > innerHeight - 48) {
        window.scrollBy({top:r.top + y - top - Math.max(0, innerHeight - top) * .38, behavior:'instant'});
      }
    }
    function zoomBy(direction) {
      const at = steps.indexOf(zoom);
      zoomTo(steps[clamp(at + direction, 0, steps.length-1)]);
    }
    function zoomTo(to) {
      if (!rasterScale || to === zoom) return;
      const r = sheet.getBoundingClientRect(), vr = viewport.getBoundingClientRect();
      const y = clamp((Math.max(stickyHeight(),r.top) + Math.min(innerHeight,r.bottom))/2, r.top, r.bottom);
      const x = vr.left + vr.width/2;
      const cx = clamp((x-r.left)/r.width), cy = clamp((y-r.top)/r.height);
      const anchor = box || matches[0];
      const ax = anchor && (anchor[0]+anchor[2])/2, ay = anchor && (anchor[1]+anchor[3])/2;
      const focus = anchor && (r.top+ay*r.height >= stickyHeight() && r.top+ay*r.height < innerHeight);
      zoom = to;
      sheet.style.width = zoom + '%';
      refresh();
      const next = sheet.getBoundingClientRect();
      viewport.scrollLeft += next.left + next.width * (focus ? ax : cx) - x;
      window.scrollBy({top:next.top + next.height*(focus ? ay : cy) -
        (focus ? r.top+r.height*ay : y),behavior:'instant'});
      sharpen();
    }
    function desiredScale() {
      const estimate = (viewport.clientWidth || root.clientWidth) * zoom / 100;
      const ideal = metadata?.width > 0 ? estimate / metadata.width * (window.devicePixelRatio || 1) : 1.8;
      return Math.ceil(clamp(ideal, 1.8, 3) * 10) / 10;
    }
    function sharpen() {
      clearTimeout(redraw);
      if (!rasterScale) return;
      redraw = setTimeout(() => {
        const scale = desiredScale();
        if (live() && scale > Math.max(requestedScale, rasterScale) + .04) render(scale);
      }, 150);
    }
    async function bitmap(blob) {
      if ('createImageBitmap' in window) return createImageBitmap(blob);
      const image = new Image();
      image.src = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = reject;
        reader.readAsDataURL(blob);
      });
      await image.decode();
      return image;
    }
    async function render(scale) {
      rasterTask?.abort();
      const task = rasterTask = new AbortController();
      requestedScale = scale;
      try {
        const image = await bitmap(await png(scale,null,task.signal));
        try {
          if (!live() || task.signal.aborted) return;
          const initial = !rasterScale;
          canvas.width = image.width;
          canvas.height = image.height;
          canvas.getContext('2d', {alpha:false}).drawImage(image,0,0);
          rasterScale = scale;
          busy.hidden = true;
          viewport.hidden = false;
          refresh();
          if (initial && initialBox) commit(initialBox, metadata);
          if (initial && !options.deferLocator && (initialBox || matches.length)) {
            locator = requestAnimationFrame(() => centerHit(initialBox || matches[0]));
          }
        } finally { image.close?.(); }
      } catch {
        if (!live() || task.signal.aborted) return;
        if (rasterScale) { notify('放大渲染暂不可用，已保留原页。'); return; }
        if (scale > 1.8) return render(1.8);
        status.textContent = '原页暂时无法读取，请核对当前发布版本。';
        retry.hidden = false;
      }
    }

    async function open() {
      refresh();
      stickyHeight();
      if ('ResizeObserver' in window) {
        resize = new ResizeObserver(() => { stickyHeight(); sharpen(); });
        if (tools) resize.observe(tools);
        resize.observe(root);
      } else on(window,'resize',() => { stickyHeight(); sharpen(); });
      try {
        metadata = await locate(initialBox, abort.signal);
        if (!live()) return;
        matches = hasHit && metadata.matched ? (metadata.boxes || []).filter(valid) : [];
        for (const b of matches) {
          const mark = el('i', 'marker');
          position(mark,b);
          markers.append(mark);
        }
        if (hasHit && !matches.length) {
          hint.textContent = metadata.notice || '该段暂时没有可靠的版面位置。';
          hint.hidden = false;
        }
      } catch {
        if (!live()) return;
        if (hasHit) {
          hint.hidden = false;
          hint.textContent = '暂时无法定位该段，仍可查看原页。';
        }
      }
      await render(desiredScale());
    }

    function citation(item, includeText = false) {
      const refs = [item?.visual_reference, item?.reference, ...(item?.ranges || []).map(r => r.reference)];
      return [includeText ? item?.text : '', pageName, ...new Set(refs)].filter(Boolean).join('\n');
    }
    function toggleDetails(show) {
      details.hidden = !show;
      inspect.setAttribute('aria-expanded', String(show));
    }
    function dismiss() {
      if (drag && sheet.hasPointerCapture(drag.id)) sheet.releasePointerCapture(drag.id);
      cancelAnimationFrame(locator);
      hasHit=false;initialBox=null;matches=[];
      options = {...options, start:null, end:null, box:null};
      markers.replaceChildren();
      hint.hidden=true;hint.textContent='';
      clearSelection();
    }
    function clearSelection() {
      cropTask?.abort();
      generation++;
      drag = null;
      drawing = false;
      selection = box = null;
      copyBusy = false;
      toggleDetails(false);
      readout.hidden = true;
      message.hidden = true;
      excerpt.textContent = sources.textContent = detailMsg.textContent = '';
      refresh();
    }
    async function commit(bounds, known = null) {
      if (!valid(bounds)) return;
      box = bounds;
      drawing = false;
      const seq = ++generation;
      cropTask?.abort();
      const task = cropTask = new AbortController();
      selection = null;
      copyBusy = false;
      readout.hidden = true;
      detailMsg.textContent = '正在读取框内文字…';
      excerpt.textContent = sources.textContent = '';
      refresh();
      try {
        const data = known || await locate(bounds,task.signal);
        if (!live() || task.signal.aborted || seq !== generation) return;
        selection = data;
        detailMsg.textContent = data.notice || (data.text?.trim() ? '' : '选区内没有可读文字，图片与位置仍可使用。');
        excerpt.textContent = data.text || '';
        sources.textContent = citation(data);
        if (!known && !data.text?.trim()) notify('选区内没有文字，可复制图片或出处。');
      } catch {
        if (!live() || task.signal.aborted) return;
        detailMsg.textContent = '暂时无法读取该选区的文字或出处。请调整范围后重试。';
        notify(detailMsg.textContent);
      }
      refresh();
    }
    async function copyText(reference, matched = false) {
      const item = matched ? metadata : selection;
      const value = reference ? citation(item,matched) : item?.text;
      if (!value) return;
      const seq = generation;
      try {
        await navigator.clipboard.writeText(value);
        if (seq === generation) notify(reference ? '已复制出处' : '已复制文字');
      } catch {
        if (!live() || seq !== generation) return;
        const field = el('textarea','manual');
        field.value = value;
        field.readOnly = true;
        field.setAttribute('aria-label','可手动复制的内容');
        head.append(field);
        field.focus({preventScroll:true});
        field.select();
        let copied = false;
        try { copied = document.execCommand('copy'); } catch {}
        if (copied) {
          field.remove();
          notify('已复制');
        } else {
          field.classList.add('pdf-show');
          field.select();
          on(field, 'blur', () => field.remove(), {once:true});
          notify('浏览器已限制复制，请手动复制选中的内容。');
        }
      }
    }
    async function imageAction(save) {
      if (!box || copyBusy || drag) return;
      const seq = generation;
      copyBusy = true;
      refresh();
      try {
        if (!save && (!navigator.clipboard?.write || !window.ClipboardItem)) {
          notify('浏览器不支持复制图片，请下载高清 PNG。');
          return;
        }
        const task = cropTask;
        const pngData = png(3,box,task.signal);
        if (save) {
          const blob = await pngData;
          if (!live() || seq !== generation) return;
          const name = Array.from((title || 'PDF').replace(/[<>:"/\\|?*\x00-\x1f]/g,'_'))
            .slice(0,65).join('').trim() || 'PDF';
          const a = el('a');
          const href = URL.createObjectURL(blob);
          a.href = href;
          a.download = name + '-第' + page + '页-选区.png';
          root.append(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(href), 10000);
          notify('已请求下载高清 PNG');
        } else {
          // Promise-valued data retains the clipboard activation on touch browsers.
          pngData.catch(() => {});
          await navigator.clipboard.write([new ClipboardItem({'image/png':pngData})]);
          if (seq === generation) notify('已复制高清图片');
        }
      } catch {
        if (seq === generation) notify(save ? '图片下载失败，请重试。' : '无法复制图片，可改用下载。');
      } finally {
        if (live() && seq === generation) {
          copyBusy = false;
          refresh();
        }
      }
    }

    function local(e) {
      const r = sheet.getBoundingClientRect();
      return [clamp((e.clientX-r.left) / r.width),clamp((e.clientY-r.top)/r.height)];
    }
    function shift(b, dx, dy) {
      const x = clamp(dx,-b[0],1-b[2]), y = clamp(dy,-b[1],1-b[3]);
      return [b[0]+x,b[1]+y,b[2]+x,b[3]+y].map(n => clamp(n));
    }
    function begin(e) {
      if (drag || !rasterScale || !e.isPrimary || (e.button !== 0 && e.button !== 1)) return;
      const handle = e.target.closest('[data-handle]')?.dataset.handle;
      if (e.pointerType === 'touch' && !drawing && !handle) return;
      const mode = space || e.button === 1 ? 'pan' : handle || 'draw';
      e.preventDefault();
      sheet.focus({preventScroll:true});
      sheet.setPointerCapture(e.pointerId);
      const [x,y] = local(e);
      drag = {id:e.pointerId, mode, x, y, clientX:e.clientX, clientY:e.clientY,
              prev:box, left:viewport.scrollLeft, top:window.scrollY, next:null};
      if (mode !== 'pan') {
        message.hidden = true;
        cropSave.disabled = cropCopy.disabled = textCopy.disabled = citeCopy.disabled = true;
      }
    }
    function move(e) {
      const d = drag;
      if (!d || e.pointerId !== d.id) return;
      if (d.mode === 'pan') {
        viewport.scrollLeft = d.left + d.clientX - e.clientX;
        window.scrollTo({top:d.top+d.clientY-e.clientY, behavior:'instant'});
        return;
      }
      const [x,y] = local(e);
      const prior = d.prev;
      if (d.mode === 'draw') d.next = rect(d.x,d.y,x,y);
      else if (d.mode === 'move') d.next = shift(prior,x-d.x,y-d.y);
      else d.next = rect(prior[d.mode.endsWith('w')?2:0],prior[d.mode.startsWith('n')?3:1],x,y);
      position(frame,d.next);
      markers.hidden = true;
      frame.hidden = false;
      if (metadata?.width && metadata?.height && d.mode !== 'move') {
        const [a,b,c,h] = d.next;
        const w = Math.round((c-a)*metadata.width*3);
        const height = Math.round((h-b)*metadata.height*3);
        readout.textContent = '≈ ' + w + ' × ' + height + ' px';
        readout.hidden = false;
        readout.classList.toggle('pdf-inside', b * sheet.clientHeight < 28);
        readout.classList.toggle('pdf-at-end', a > .65);
      }
    }
    function finishDrag(e, cancel) {
      if (!drag || e.pointerId !== drag.id) return;
      const d = drag;
      if (!cancel && d.mode !== 'pan') move(e);
      drag = null;
      if (sheet.hasPointerCapture(e.pointerId)) sheet.releasePointerCapture(e.pointerId);
      readout.hidden = true;
      if (!cancel && d.next && valid(d.next)) {
        const [a,b,c,h] = d.next;
        if ((c-a) * sheet.clientWidth >= 4 && (h-b) * sheet.clientHeight >= 4) {
          commit(d.next);
          return;
        }
      }
      refresh();
      if (!cancel && drawing && d.mode === 'draw') notify('拖动框选要保存的图文区域。');
    }
    function keydown(e) {
      if (e.ctrlKey || e.altKey || e.metaKey || e.target.tagName === 'TEXTAREA') return;
      if (e.key === 'Escape' && (box || drag || drawing)) {
        e.preventDefault();
        clearSelection();
        select.focus({preventScroll:true});
        return;
      }
      if (e.target !== sheet || drag) return;
      const key = e.key;
      if (key === ' ') { space = true; refresh(); }
      else if (key === '+' || key === '=') zoomBy(1);
      else if (key === '-') zoomBy(-1);
      else if (key === '0') zoomTo(100);
      else if (key === 'Enter' && !box) {
        const r = sheet.getBoundingClientRect();
        const x = clamp((viewport.getBoundingClientRect().left+viewport.clientWidth/2-r.left)/r.width,.15,.85);
        const y = clamp(((stickyHeight()+innerHeight)/2-r.top)/r.height,.09,.91);
        commit([x-.15,y-.09,x+.15,y+.09]);
      } else if (box && ['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(key)) {
        const n = e.shiftKey ? 10 : 1;
        commit(shift(box, ((key==='ArrowRight')-(key==='ArrowLeft')) * n / sheet.clientWidth,
          ((key==='ArrowDown')-(key==='ArrowUp')) * n / sheet.clientHeight));
      } else return;
      e.preventDefault();
    }
    on(sheet,'pointerdown',begin);
    on(sheet,'pointermove',move);
    on(sheet,'pointerup',e => finishDrag(e,false));
    on(sheet,'pointercancel',e => finishDrag(e,true));
    on(sheet,'lostpointercapture',e => finishDrag(e,true));
    on(sheet,'dragstart',e => e.preventDefault());
    on(root,'keydown',keydown);
    on(window,'keyup',e => { if (e.key === ' ' && space) { space = false; refresh(); } });
    on(window,'blur',() => {
      if (drag) finishDrag({pointerId:drag.id},true);
      space = false;
      refresh();
    });
    on(sheet,'contextmenu',e => { if (drawing || drag) e.preventDefault(); });
    controller.ready = open();
    return controller.ready;
  }
  window.PDFPage = Object.freeze({mount, unmount, clear:container=>active.get(container)?.dismiss(),
    center:container=>active.get(container)?.center()});
})();
