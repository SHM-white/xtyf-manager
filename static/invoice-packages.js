'use strict';

// The server checks the designated account again on every operation, including download.
if (INVOICE_ALL_VIEW) window.InvoicePackages = (() => {
  const el = id => document.getElementById(id);
  const url = '/invoices/api/packages';
  const dialog = el('packageModal'), form = el('packageForm'), list = el('packageList');
  const actions = el('packageActions'), note = el('packageNote');
  let busy = false, serial = 0;
  const selected = () => Object.keys(App.selected).map(id=>App.selectedRows.get(id));
  const total = rows => rows.reduce((value,row)=>value + BigInt(row.amount_cents), 0n);
  const yuan = cents => '¥' + Money.format(cents / 100n + '.' + String(cents % 100n).padStart(2,'0'));
  const count = rows => rows.length+' 张 · '+yuan(total(rows));
  function text(tag, value, cls) {
    const node = document.createElement(tag);
    node.textContent = value;
    if (cls) node.className = cls;
    return node;
  }
  function button(label, fn, cls='invoice-secondary') {
    const node = text('button', label, cls);
    node.type = 'button';
    node.addEventListener('click', fn);
    return node;
  }
  function error(message='') {
    el('packageError').textContent = message;
    el('packageError').hidden = !message;
    if (message) el('packageError').scrollIntoView({block:'nearest'});
  }
  async function read(path, data) {
    const response = await BusinessUI.fetch(path, data ? {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data), timeoutMs:120000
    } : {});
    const body = await response.json();
    if (!response.ok || body.success === false) throw new Error(body.error || '操作失败，请核对打包记录');
    return body;
  }
  function summary() {
    const rows = selected();
    el('packageOpen').disabled = !rows.length;
    el('packageSummary').textContent = rows.length ? '已选 '+count(rows) : '';
  }
  function show(title) {
    serial++;
    el('packageTitle').textContent = title;
    list.replaceChildren();
    actions.replaceChildren();
    form.hidden = true;
    note.textContent = '';
    error();
    openInvoiceDialog('packageModal');
    dialog.querySelector('.modal-content').scrollTop = 0;
    return serial;
  }
  function close() {
    if (busy) return;
    serial++;
    closeInvoiceDialog('packageModal');
  }
  function problem(row) {
    if (row.assignment) return '已分配给 '+row.assignment.project+' · '+row.assignment.recipient;
    if (row.status !== '未报销') return '项目状态为'+row.status;
    if (BigInt(row.amount_cents) <= 0n) return '请先核对金额';
    if (!row.package_revision) return '请刷新清单重新选择';
    return '';
  }
  function line(row, remove) {
    const node = text('div','','package-line');
    const info = text('div','');
    info.append(text('strong',yuan(BigInt(row.amount_cents))+' · '+(row.vendor || '未填写供应商')),
                text('small',[row.date,row.invoice_number || row.filename,row.submitter].filter(Boolean).join(' · ')));
    if (row.id && problem(row)) info.append(text('small',problem(row),'package-warning'));
    node.append(info);
    if (row.id) {
      const preview = text('a','原件');
      preview.href = '/invoices/file/'+row.id.split('/').map(encodeURIComponent).join('/');
      preview.target = '_blank';
      preview.rel = 'noopener';
      node.append(preview);
    }
    if (remove) node.append(button('移除',remove));
    return node;
  }
  function review() {
    const rows = selected();
    if (!rows.length) return close();
    show('打包选中发票');
    note.textContent = '已选 '+count(rows);
    el('packageConfirm').checked = false;
    for (const row of rows) list.append(line(row,()=>{
      toggleOne(row.id,false);
      review();
    }));
    if (rows.length > 100) error('每次最多打包 100 张，请移除多余发票。');
    else if (rows.some(problem)) error('请移除标出的发票后再打包。');
    else form.hidden = false;
  }
  async function recommend() {
    const budget = el('packageBudget').value.trim();
    let target;
    try {
      target = Money.inputCents(budget);
      if (target <= 0n) throw new Error('请输入大于零的预算金额');
    } catch (e) {
      el('packageBudget').focus();
      return showToast(e.message,'error');
    }
    const params = invoiceFilters();
    params.set('package_budget',budget);
    const request = show('按预算配票');
    note.textContent = '正在按筛选条件查找发票…';
    try {
      const {data} = await read('/invoices/api/invoices?'+params);
      if (request !== serial) return;
      if (!data.length) {
        note.textContent = '预算内没有符合条件的未报销发票，请检查筛选条件。';
        return;
      }
      const gap = target-total(data);
      note.textContent = '预算 '+yuan(target)+' · 推荐 '+count(data)+(gap?' · 剩余 '+yuan(gap):' · 金额相符');
      data.forEach(row=>list.append(line(row)));
      actions.append(button(selected().length ? '用推荐组合替换勾选' : '采用推荐组合',()=>{
        App.selected = Object.fromEntries(data.map(row=>[row.id,row.revision]));
        App.selectedRows = new Map(data.map(row=>[row.id,row]));
        InvoiceCorrections.resetBatch();
        updateBatchBar();
        loadInvoices(App.currentPage);
        review();
      },'btn-save'));
    } catch (e) { if (request === serial) { note.textContent=''; error(e.message); } }
  }
  function download(record) {
    error();
    return BusinessUI.download(url+'/'+record.id+'/download',record.download_name,
      message=>dialog.open ? error(message) : showToast(message,'error'));
  }
  async function write(operation) {
    if (busy) return;
    busy = true;
    dialog.setAttribute('aria-busy','true');
    dialog.querySelector('.modal-content').inert = true;
    error();
    try { await operation(); }
    catch (e) { error(e.message); }
    finally {
      busy = false;
      dialog.removeAttribute('aria-busy');
      dialog.querySelector('.modal-content').inert = false;
    }
  }
  function revoke(record, page, container) {
    const reason = document.createElement('input');
    reason.placeholder = '请输入撤销原因';
    reason.setAttribute('aria-label','撤销原因');
    reason.maxLength = 300;
    container.replaceChildren(reason,button('确认撤销',()=>{
      if (!reason.value.trim()) return error('请填写撤销原因');
      write(async ()=>{
        await read(url+'/'+record.id+'/revoke',{reason:reason.value});
        clearSelection();
        await history(page);
      });
    },'invoice-remove'),button('取消',()=>history(page)));
    reason.focus();
  }
  async function history(page=1) {
    const request = show('打包记录');
    note.textContent = '加载中…';
    try {
      const response = await read(url+'?page='+page);
      if (request !== serial) return;
      note.textContent = response.data.length ? '撤销后可重新分配，已下载的文件不会被收回。' : '暂无打包记录';
      for (const record of response.data) {
        const section = text('section','','package-record');
        section.append(text('strong','#'+record.id+' · '+record.project+' · '+record.recipient),
          text('small',record.created_at+' · 经办人 '+record.actor_name));
        const details = document.createElement('details');
        details.append(text('summary',record.invoice_count+' 张 · ¥'+Money.format(record.amount)+' · 查看明细'));
        record.items.forEach(row=>details.append(line(row)));
        section.append(details);
        if (record.revoked_at) {
          section.append(text('small','已撤销 · '+record.revoked_name+' · '+record.revoked_at+' · '+record.reason));
        } else {
          const controls = text('div','','package-buttons');
          controls.append(button('重新下载',()=>download(record)),
                          button('撤销分配',()=>revoke(record,page,controls),'invoice-remove'));
          section.append(controls);
        }
        list.append(section);
      }
      if (page>1) actions.append(button('上一页',()=>history(page-1)));
      if (response.more) actions.append(button('下一页',()=>history(page+1)));
    } catch (e) { if (request === serial) { note.textContent=''; error(e.message); } }
  }
  form.addEventListener('submit',event=>{
    event.preventDefault();
    if (form.hidden) return;
    write(async ()=>{
      const rows = selected();
      const {data} = await read(url,{
        project:el('packageProject').value.trim(), recipient:el('packageRecipient').value.trim(),
        selections:Object.fromEntries(rows.map(row=>[row.id,row.package_revision])),
        confirmed:el('packageConfirm').checked
      });
      form.reset();
      clearSelection();
      show('已登记分配 · #'+data.id);
      note.textContent = data.project+' · '+data.recipient+' · '+count(rows)+'。未收到文件时可从打包记录重新下载。';
      actions.append(button('查看打包记录',()=>history()),button('重新下载',()=>download(data),'btn-save'));
      download(data);
    });
  });
  el('packageOpen').addEventListener('click', review);
  el('packageSuggest').addEventListener('click', recommend);
  el('packageHistory').addEventListener('click',()=>history());
  el('packageClose').addEventListener('click', close);
  dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
  return {summary};
})();
