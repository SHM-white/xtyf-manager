(function () {
  'use strict';

  const byId = id => document.getElementById(id);
  const box = byId('personalPayment');
  const form = byId('personalPaymentForm');
  const owner = byId('personalPaymentOwner');
  const reason = byId('personalPaymentReason');
  const choices = byId('personalPaymentChoices');
  const save = byId('personalPaymentSave');
  const revoke = byId('personalPaymentRevoke');
  const refresh = byId('personalPaymentReload');
  const suggest = byId('personalPaymentSuggest');
  const proposal = byId('paymentSuggestion');
  const apply = byId('paymentApply');
  const feedback = byId('personalPaymentError');
  const actions = {confirm:'确认个人报销', correct:'更正报销登记', backfill:'历史报销补录', revoke:'撤销报销登记'};
  const formatCents = cents => Money.format(cents / 100n + '.' + String(cents % 100n).padStart(2, '0'));
  let active;

  async function request(url, options) {
    const response = await BusinessUI.fetch(url, options);
    const body = await response.json();
    if (!response.ok || (body.code != null && body.code !== 0)) {
      throw Object.assign(new Error(body.msg || '无法完成请求'), {conflict:body.conflict, current:body.current});
    }
    return body;
  }

  function actionButtons(record) {
    if (record.record_type !== '出') return '';
    const button = (operation, label) => '<button type="button" class="btn btn-outline-primary btn-sm mt-1" '+
      'data-payment-record="'+record.id+'" data-payment-operation="'+operation+'">'+label+'</button>';
    if (record.invoice_selection && record.review_status === '待审核') return '';
    if (record.invoice_selection && !record.personal_paid_at) return '<div>'+button('confirm','登记报销')+'</div>';
    if (record.review_status === '待审核') return record.self_funded ? '<div>'+button('confirm','核对发票')+'</div>' : '';
    if (record.personal_paid_at) return '<div>'+button('correct','更正或撤销')+'</div>';
    if (!record.self_funded) return '<div>'+button('backfill','历史补录')+'</div>';
    return '<div class="d-flex flex-wrap gap-1">'+button('confirm','登记报销')+button('backfill','历史补录')+'</div>';
  }

  function updateSelected() {
    if (!active?.record) return;
    const selected = checked();
    const cents = selected.reduce((total, item) => total + BigInt(item.dataset.cents), 0n);
    const target = BigInt(active.record.amount_cents);
    const diff = cents - target;
    byId('personalPaymentTotal').textContent = '已选 '+selected.length+' 张 · ¥'+formatCents(cents)
      + (diff ? (diff > 0n ? ' · 超出 ¥' : ' · 还差 ¥')+formatCents(diff > 0n ? diff : -diff) : ' · 金额相符')
      + (selected.length > 100 ? ' · 最多选 100 张' : '');
    save.disabled = active.saving || !active.generation || active.record.review_status === '待审核'
      || cents !== target || selected.length > 100;
  }

  function checked() {
    return [...choices.querySelectorAll('input:checked')];
  }

  function changes(before, after) {
    const fields = {amount_cents:'金额',date:'日期',vendor:'供应商',invoice_number:'票号',status:'项目报销状态'};
    const changed = Object.keys(fields).filter(key=>before[key]!==after[key]).map(key=>fields[key]);
    return changed.length ? changed.join('、')+'已变化' : '原件已变化，请先在发票中心刷新 PDF 金额';
  }

  async function loadChoices(session, recommend=false) {
    if (!session.record) return;
    const member = session.record.applicant_id || owner.value;
    // Keep the original selection even if a reload fails or another read overtakes it.
    if (session.member !== member) session.keep = null;
    else if (session.generation) session.keep = new Map(checked().map(input=>[input.value, input.dataset.revision]));
    session.member = member;
    const requestId = ++session.query;
    proposal.hidden = true;
    suggest.disabled = true;
    session.generation = null;
    choices.replaceChildren();
    feedback.textContent = '';
    updateSelected();
    if (!member) {
      choices.textContent = '请选择申请人后查找发票';
      return;
    }
    choices.textContent = '正在查找发票…';
    try {
      const data = await request(session.path+'/personal-invoices?'+new URLSearchParams({applicant_id:member, recommend:recommend?'1':'0'}));
      if (active !== session || session.query !== requestId) return;
      if (data.version !== session.record.version) {
        revoke.disabled = true;
        throw new Error('资金记录已更新，请关闭后重新打开');
      }
      session.generation = data.generation;
      const missing = new Set(session.keep?.keys());
      const previous = session.rows;
      session.rows = new Map(data.data.map(row=>[row.id,row]));
      const fixed = session.record.invoice_selection && session.operation === 'confirm';
      suggest.disabled = !data.data.length;
      choices.replaceChildren();
      if (!data.data.length) choices.textContent = '暂无可用发票';
      for (const invoice of data.data) {
        if (fixed && !invoice.selected) continue;
        const line = document.createElement('div');
        line.className = 'd-flex align-items-center gap-2 py-1';
        const label = document.createElement('label');
        label.className = 'd-flex align-items-center gap-2 flex-grow-1';
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.className = 'form-check-input mt-0';
        checkbox.value = invoice.id;
        checkbox.dataset.revision = invoice.revision || '';
        const same = session.keep?.get(invoice.id) === invoice.revision;
        if (same) missing.delete(invoice.id);
        checkbox.checked = fixed || !session.keep ? invoice.selected : same;
        checkbox.disabled = fixed;
        checkbox.dataset.cents = invoice.amount_cents;
        label.append(checkbox, ['¥'+formatCents(BigInt(invoice.amount_cents)), invoice.date,
          invoice.vendor, invoice.invoice_number || invoice.filename].filter(Boolean).join(' · '));
        const preview = document.createElement('a');
        preview.href = '/invoices/file/'+invoice.id.split('/').map(encodeURIComponent).join('/');
        preview.target = '_blank';
        preview.rel = 'noopener';
        preview.className = 'text-nowrap';
        preview.textContent = '查看原件';
        line.append(label, preview);
        choices.append(line);
      }
      if (missing.size) {
        feedback.textContent = [...missing].map(id=>{
          const before = previous.get(id), after = session.rows.get(id);
          return (before.invoice_number || before.filename)+' '+(after ? changes(before,after) : '已不可选');
        }).join('，')+'。其余勾选已保留，请重新核对。';
      }
      if (recommend) {
        session.suggestion = new Set(data.recommendation);
        const rows = data.data.filter(row=>session.suggestion.has(row.id));
        const total = rows.reduce((sum,row)=>sum+BigInt(row.amount_cents),0n);
        const exact = total === BigInt(session.record.amount_cents);
        byId('paymentSuggestionText').textContent = !rows.length ? '没有可推荐的发票' :
          (exact ? '金额相符' : '未找到正好匹配的组合，仍需补足')+' · '+rows.length+' 张 · ¥'+formatCents(total);
        apply.hidden = !rows.length;
        proposal.hidden = false;
      }
      updateSelected();
    } catch (error) {
      if (active !== session || session.query !== requestId) return;
      session.generation = null;
      choices.textContent = '';
      updateSelected();
      feedback.textContent = error.message;
    }
  }

  function historyText(state) {
    const person = state.applicant_id ? state.applicant+' #'+state.applicant_id : state.applicant || '未绑定申请人';
    if (!state.paid_at) return person+' · 未个人报销';
    const invoices = state.invoices.map(invoice => (invoice.label || '原关联发票')+' ¥'+Money.format(invoice.amount));
    return [person, '已个人报销', ...invoices].join(' · ');
  }

  async function open(button) {
    const operation = button.dataset.paymentOperation;
    const session = {operation, path:API+'/'+button.dataset.paymentRecord, query:0};
    active = session;
    form.reset();
    choices.inert = apply.disabled = false;
    proposal.hidden = suggest.hidden = true;
    save.disabled = revoke.disabled = refresh.disabled = true;
    save.hidden = false;
    revoke.hidden = operation !== 'correct';
    byId('personalPaymentHistory').hidden = true;
    byId('personalPaymentHistory').open = false;
    byId('personalPaymentEvents').replaceChildren();
    byId('personalPaymentOwnerField').hidden = true;
    byId('personalPaymentReasonField').hidden = operation === 'confirm';
    reason.required = operation !== 'confirm';
    byId('personalPaymentTitle').textContent = actions[operation];
    save.textContent = operation === 'confirm' ? '确认已付款' : '保存';
    byId('personalPaymentRecord').textContent = '正在读取支出记录…';
    byId('personalPaymentTotal').textContent = '';
    feedback.textContent = '';
    choices.replaceChildren();
    bootstrap.Modal.getOrCreateInstance(box).show(button);
    try {
      const result = await request(session.path);
      if (active !== session) return;
      const record = session.record = result.data;
      suggest.hidden = operation !== 'backfill' || !!record.invoice_selection;
      byId('personalPaymentRecord').textContent = '记录 #'+record.id+' · '+record.applicant+' · ¥'+Money.format(record.amount);
      if (record.review_status === '待审核') {
        save.hidden = true;
        byId('personalPaymentRecord').append(' · 审核通过后可登记付款');
      }
      revoke.disabled = false;
      refresh.disabled = false;
      const tasks = [request(session.path+'/personal-reimbursement/history').then(result => {
        if (active !== session || !result.data.length) return;
        const events = byId('personalPaymentEvents');
        for (const event of result.data) {
          const entry = document.createElement('li');
          const details = document.createElement('details');
          const title = document.createElement('summary');
          title.textContent = event.occurred_at+' · '+event.actor_name+' · '+actions[event.operation];
          const body = document.createElement('p');
          body.className = 'mb-1';
          body.textContent = [event.reason, '操作前  '+historyText(event.before), '操作后  '+historyText(event.after)].filter(Boolean).join(' / ');
          details.append(title, body);
          entry.append(details);
          events.append(entry);
        }
        byId('personalPaymentHistory').hidden = false;
      })];
      if (!record.applicant_id) {
        tasks.push(request('/invoices/api/owners').then(result => {
          if (active !== session) return;
          const applicant = (record.applicant || '').trim();
          const matches = result.members.filter(member => applicant && member.name === applicant);
          owner.replaceChildren(new Option('请选择成员', ''), ...result.members.map(member =>
            new Option(member.name+' · '+member.username+' (#'+member.id+')', String(member.id))));
          owner.value = matches.length === 1 ? String(matches[0].id) : '';
          byId('personalPaymentOwnerField').hidden = false;
        }));
      }
      await Promise.all(tasks);
      if (active === session) await loadChoices(session);
    } catch (error) {
      if (active === session) feedback.textContent = error.message;
    }
  }

  async function submit(operation) {
    const session = active;
    if (!session?.record || session.saving) return;
    if (operation === 'revoke') {
      if (!reason.reportValidity() || !confirm('撤销这笔报销登记并释放关联发票？')) return;
    } else if (save.disabled) return;

    session.saving = true;
    suggest.disabled = apply.disabled = true;
    choices.inert = true;
    save.disabled = revoke.disabled = refresh.disabled = true;
    owner.disabled = true;
    feedback.textContent = '';
    try {
      const selected = checked();
      const result = await request(session.path+'/personal-reimbursement', {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({
          operation, version:session.record.version, generation:session.generation,
          invoice_ids:selected.map(input => input.value),
          invoice_revisions:Object.fromEntries(selected.map(input=>[input.value,input.dataset.revision])),
          applicant_id:session.record.applicant_id || owner.value, reason:reason.value
        })
      });
      fundsToast(result.msg, result.ledger_sync === 'failed' ? 'error' : 'success');
      session.saving = false;
      bootstrap.Modal.getInstance(box).hide();
      const refreshCatalog = byId('refreshPersonalInvoices');
      if (personalCatalog && refreshCatalog) await refreshPersonalInvoices(refreshCatalog);
      else await reload();
      loadStats();
    } catch (error) {
      if (active === session) {
        feedback.textContent = error.message;
        if (error.conflict) {
          const before = session.rows.get(error.conflict);
          if (before && error.current) feedback.textContent = '发票 '+(before.invoice_number || before.filename)
            +' 的'+changes(before,error.current)+'，请重新查找并核对。';
          const input = checked().find(box=>box.value===error.conflict);
          input?.closest('label')?.classList.add('text-danger');
          input?.scrollIntoView({block:'nearest'});
        }
      }
    } finally {
      session.saving = false;
      if (active === session) {
        choices.inert = false;
        suggest.disabled = apply.disabled = false;
        revoke.disabled = refresh.disabled = owner.disabled = false;
        updateSelected();
      }
    }
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-payment-record]');
    if (button) open(button);
  });
  box.addEventListener('hidden.bs.modal', () => { active = null; owner.disabled = false; });
  box.addEventListener('hide.bs.modal', event => {
    if (active?.saving) event.preventDefault();
  });
  choices.addEventListener('change', updateSelected);
  owner.addEventListener('change', () => { if (active) loadChoices(active); });
  refresh.addEventListener('click', () => { if (active) loadChoices(active); });
  suggest.addEventListener('click', () => { if (active) loadChoices(active, true); });
  apply.addEventListener('click', () => {
    if (!active?.suggestion || active.saving) return;
    for (const input of choices.querySelectorAll('input')) input.checked = active.suggestion.has(input.value);
    proposal.hidden = true;
    updateSelected();
  });
  revoke.addEventListener('click', () => submit('revoke'));
  form.addEventListener('submit', event => { event.preventDefault(); if (active) submit(active.operation); });
  window.FundsReimbursement = {actions:actionButtons};
})();
