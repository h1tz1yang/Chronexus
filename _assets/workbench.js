/* Chronexus functional workbench. Existing routes and modules remain unchanged. */
P.dash = async () => {
  el('title').textContent = '临床工作台';
  el('crumb').textContent = 'Chronexus 医脉经纬 · 合成数据研究原型';
  el('v').innerHTML = '<div class="card"><div class="bd"><span class="spinner"></span> 正在整理工作台…</div></div>';
  try {
    const [patients, dashboard, workflow, quality] = await Promise.all([
      api('/api/patients'), api('/api/dashboard'), api('/api/followup/workflow'), api('/api/quality/insight')
    ]);
    const tasks = Array.isArray(workflow.tasks) ? workflow.tasks : [];
    const counts = tasks.reduce((acc, task) => {
      acc[task.status] = (acc[task.status] || 0) + 1;
      return acc;
    }, {});
    const entries = [
      ['patient', '患者管理', '检索档案与连续病程', '01'],
      ['special', '专病管理', '按病种查看合成队列', '02'],
      ['followup', '随访管理', '草案、模拟审核与反馈', '03'],
      ['kgraph', '知识图谱', '查看知识节点与关联', '04'],
      ['ai', '辅助分析', '规则提示与知识问答', '05'],
      ['care', '风险核查', '查看待核对指标与依据', '06'],
      ['research', '科研支持', '队列筛选与描述统计', '07'],
      ['quality', '数据质量', '实时字段缺失与重复检查', '08']
    ];
    const top = Object.entries(dashboard.d_dx || {}).sort((a, b) => b[1] - a[1]).slice(0, 5);
    const max = Math.max(1, ...top.map(item => item[1]));
    const missing = (quality.columns || []).reduce((sum, col) => sum + Number(col.missing || 0), 0);
    const duplicate = (quality.columns || []).reduce((sum, col) => sum + Number(col.dup || 0), 0);
    const patientMap = Object.fromEntries((patients.rows || []).map(patient => [patient.patient_id, patient]));
    const riskScore = patient =>
      (patient.ascvd_tier === '高风险' ? 4 : patient.ascvd_tier === '中风险' ? 2 : 0) +
      (Number(patient.sbp || 0) >= 160 ? 3 : Number(patient.sbp || 0) >= 140 ? 1 : 0) +
      (Number(patient.hba1c || 0) >= 8 ? 2 : 0) + (patient.ldl_met === false ? 1 : 0);
    const priority = (patients.rows || []).filter(patient => riskScore(patient) > 1)
      .sort((a, b) => riskScore(b) - riskScore(a)).slice(0, 5);
    const activeTasks = tasks.filter(task => task.status === 'draft' || task.status === 'approved').slice(0, 5);
    const statusLabel = {draft: '待模拟审核', approved: '已模拟通过', rejected: '已驳回', completed: '已记录反馈'};
    const statusClass = {draft: 'is-warn', approved: 'is-ok', rejected: 'is-bad', completed: 'is-done'};
    const today = new Intl.DateTimeFormat('zh-CN', {month: 'long', day: 'numeric', weekday: 'long'}).format(new Date());
    let recent = [];
    try { recent = JSON.parse(localStorage.getItem('chronexus_recent_patients') || '[]').filter(id => patientMap[id]).slice(0, 4); } catch (_) {}
    const taskRows = activeTasks.length ? activeTasks.map(task => {
      const patient = patientMap[task.patient_id];
      return `<button class="wb-row" data-route="followup"><span><b>${esc(patient ? patient.name : task.patient_id)}</b><small>${esc(task.remind || '随访草案')}</small></span><em class="wb-state ${statusClass[task.status] || ''}">${esc(statusLabel[task.status] || task.status)}</em><i>→</i></button>`;
    }).join('') : '<div class="wb-empty">暂无待处理草案，可前往随访管理生成新任务。</div>';
    const riskRows = priority.length ? priority.map(patient => {
      const flags = [];
      if (patient.ascvd_tier === '高风险') flags.push('ASCVD高风险');
      if (Number(patient.sbp || 0) >= 160) flags.push('收缩压≥160');
      if (Number(patient.hba1c || 0) >= 8) flags.push('HbA1c≥8');
      if (patient.ldl_met === false) flags.push('LDL待核对');
      return `<button class="wb-row wb-patient" data-patient="${esc(patient.patient_id)}"><span><b>${esc(patient.name)}</b><small>${esc((patient.dx || []).slice(0, 2).join('、'))}</small></span><em>${esc(flags.slice(0, 2).join(' · ') || '规则标记')}</em><i>→</i></button>`;
    }).join('') : '<div class="wb-empty">当前合成队列没有符合首页优先规则的记录。</div>';
    const recentHtml = recent.length ? `<div class="wb-recent"><span>最近查看</span>${recent.map(id => `<button data-patient="${esc(id)}">${esc(patientMap[id].name)} · ${esc(id)}</button>`).join('')}</div>` : '';

    el('v').innerHTML = `<div id="workbench">
      <style>
      #workbench{max-width:1440px;margin:auto;font-size:15px;color:var(--text)}#workbench *{box-sizing:border-box}
      #workbench .wb-head{display:flex;justify-content:space-between;align-items:flex-start;gap:18px;margin-bottom:18px}#workbench .wb-head h2{font-size:24px;line-height:1.35;margin:0 0 5px;font-weight:680;letter-spacing:-.02em}#workbench .wb-head p,#workbench p{line-height:1.65;margin:5px 0;color:var(--text2)}
      #workbench .wb-head-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap;justify-content:flex-end}#workbench .wb-date{font-size:13px;color:var(--text3);padding:8px 2px}
      #workbench .wb-command{background:linear-gradient(135deg,var(--panel),var(--brand-soft));border:1px solid var(--line);padding:20px;border-radius:16px;margin-bottom:16px;box-shadow:0 10px 30px rgba(15,35,60,.06)}#workbench .wb-command-grid{display:grid;grid-template-columns:minmax(0,1.05fr) minmax(0,1fr);gap:20px}#workbench .wb-command h3{font-size:16px;margin:0 0 4px}#workbench .wb-command p{font-size:13px;margin:0}
      #workbench .wb-form{display:flex;gap:8px;margin-top:12px}#workbench input{flex:1;min-width:0;font-size:14px;padding:11px 13px;border-radius:9px}#workbench .wb-hint{font-size:12px;color:var(--text3);margin-top:7px}#workbench .wb-suggestions{display:flex;gap:6px;flex-wrap:wrap;margin-top:9px}
      #workbench .wb-suggestions button,#workbench .wb-recent button{border:1px solid var(--line);background:var(--panel);color:var(--text2);border-radius:999px;padding:6px 9px;font-size:12px;cursor:pointer}#workbench .wb-suggestions button:hover,#workbench .wb-recent button:hover{border-color:var(--brand);color:var(--brand)}
      #workbench .wb-answer{margin-top:10px;padding:10px 12px;border-radius:9px;background:var(--panel);border:1px solid var(--line2);font-size:13px}#workbench .wb-answer:empty{display:none}#workbench .wb-recent{display:flex;align-items:center;gap:7px;flex-wrap:wrap;margin-top:10px;font-size:12px;color:var(--text3)}
      #workbench .wb-stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:16px}#workbench .wb-stat{background:var(--panel);border:1px solid var(--line);padding:16px 18px;border-radius:12px;min-height:108px}#workbench .wb-stat .label{font-size:13px;color:var(--text2)}#workbench .wb-stat strong{display:block;font-size:27px;line-height:1.2;margin:7px 0 4px;font-weight:680;font-variant-numeric:tabular-nums}#workbench .wb-stat small{font-size:12px;color:var(--text3)}#workbench .wb-stat .ok{color:var(--ok)}
      #workbench .wb-entries{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:0 0 16px}#workbench .wb-entry{display:grid;grid-template-columns:auto 1fr auto;align-items:center;gap:11px;text-align:left;background:var(--panel);color:var(--text);border:1px solid var(--line);padding:15px;border-radius:11px;cursor:pointer;transition:transform .15s,border-color .15s,box-shadow .15s}#workbench .wb-entry:hover{transform:translateY(-2px);border-color:var(--brand);box-shadow:0 8px 20px rgba(15,35,60,.07)}#workbench .wb-entry b{display:block;font-size:15px;font-weight:620;margin-bottom:3px}#workbench .wb-entry small{display:block;font-size:12px;color:var(--text3);line-height:1.4}#workbench .wb-number{display:grid;place-items:center;width:31px;height:31px;border-radius:9px;background:var(--brand-soft);color:var(--brand);font-size:11px;font-weight:700;font-variant-numeric:tabular-nums}#workbench .wb-arrow{font-style:normal;color:var(--text3)}
      #workbench .wb-section{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,.85fr);gap:14px;margin-bottom:14px}#workbench .wb-card{background:var(--panel);border:1px solid var(--line);border-radius:12px;overflow:hidden}#workbench .wb-card-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:15px 17px;border-bottom:1px solid var(--line2)}#workbench .wb-card-head h3{font-size:15px;margin:0}#workbench .wb-card-head span{font-size:12px;color:var(--text3)}#workbench .wb-card-body{padding:7px 15px 12px}
      #workbench .wb-row{width:100%;display:grid;grid-template-columns:minmax(0,1fr) auto 16px;align-items:center;gap:12px;text-align:left;border:0;border-bottom:1px solid var(--line2);background:transparent;color:var(--text);padding:11px 2px;cursor:pointer}#workbench .wb-row:last-child{border-bottom:0}#workbench .wb-row:hover{color:var(--brand)}#workbench .wb-row b,#workbench .wb-row small{display:block}#workbench .wb-row b{font-size:13.5px;margin-bottom:3px}#workbench .wb-row small{font-size:11.5px;color:var(--text3)}#workbench .wb-row em{font-size:11.5px;font-style:normal;color:var(--text2);text-align:right}#workbench .wb-state{padding:4px 7px;border-radius:999px;background:var(--soft)}#workbench .wb-state.is-warn{color:var(--warn);background:rgba(245,158,11,.1)}#workbench .wb-state.is-ok{color:var(--ok);background:rgba(22,163,74,.1)}#workbench .wb-empty{padding:22px 4px;text-align:center;color:var(--text3);font-size:13px}
      #workbench .wb-chart-row{display:flex;align-items:center;gap:10px;margin:12px 0;font-size:13px}#workbench .wb-chart-row span{width:92px;flex-shrink:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}#workbench .wb-chart-row i{height:7px;display:block;background:linear-gradient(90deg,var(--brand),var(--brand3));border-radius:4px}#workbench .wb-chart-row b{width:36px;text-align:right;font-size:12px;font-variant-numeric:tabular-nums}#workbench .wb-note{font-size:12px;color:var(--text3);margin-top:10px;line-height:1.55}#workbench .wb-boundary{display:flex;align-items:flex-start;gap:9px;border-top:1px solid var(--line2);padding-top:13px;margin-top:3px}#workbench .wb-boundary b{font-size:12px;color:var(--text2);white-space:nowrap}
      #workbench button:focus-visible,#workbench input:focus-visible{outline:2px solid var(--brand);outline-offset:2px}@media(max-width:1180px){#workbench .wb-stats{grid-template-columns:repeat(2,1fr)}#workbench .wb-entries{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:900px){#workbench .wb-command-grid,#workbench .wb-section{grid-template-columns:1fr}}@media(max-width:640px){#workbench .wb-head{flex-direction:column}#workbench .wb-head-actions{justify-content:flex-start}#workbench .wb-head h2{font-size:21px}#workbench .wb-stats,#workbench .wb-entries{grid-template-columns:1fr}#workbench .wb-command{padding:16px}#workbench .wb-form{flex-direction:column}#workbench .wb-row em{display:none}}
      </style>
      <div class="wb-head"><div><h2>从连续病程开始处理今天的任务</h2><p>本地研究演示原型 · 仅含合成数据 · 非临床诊断产品</p></div><div class="wb-head-actions"><span class="wb-date">${esc(today)}</span><button class="btn ghost" id="wbRefresh">刷新</button><button class="btn" data-route="patient">进入患者中心</button></div></div>
      <section class="wb-command" aria-label="快速操作"><div class="wb-command-grid">
        <div><h3>患者直达</h3><p>输入合成患者编号或姓名，直接打开病程摘要。</p><form class="wb-form" id="wbPatientForm"><input id="wbPatient" list="wbPatientOptions" placeholder="输入合成样本编号" autocomplete="off" maxlength="80"><datalist id="wbPatientOptions">${(patients.rows || []).slice(0, 200).map(patient => `<option value="${esc(patient.patient_id)}">${esc(patient.name)}</option>`).join('')}</datalist><button class="btn" type="submit">打开档案</button></form><div class="wb-hint" id="wbPatientHint">Ctrl / ⌘ + K 可快速定位到此处</div>${recentHtml}</div>
        <div><h3>知识核查</h3><p>默认本地检索，启用外部问答会发送问题。请勿输入个人信息。</p><form class="wb-form" id="wbAsk"><input id="wbQuestion" aria-label="知识问题" placeholder="例如：如何理解随访中的血压记录？" required maxlength="1000"><button class="btn" type="submit">查询依据</button></form><div class="wb-suggestions"><button type="button" data-question="什么是 ASCVD 风险？">ASCVD 风险</button><button type="button" data-question="高血压患者随访应记录什么？">高血压随访</button><button type="button" data-question="慢性肾病如何分期？">慢性肾病分期</button></div><div id="wbAnswer" class="wb-answer" aria-live="polite"></div></div>
      </div></section>
      <div class="wb-stats"><div class="wb-stat"><span class="label">合成患者</span><strong>${patients.total.toLocaleString()}</strong><small>当前主数据源，非真实在管人数</small></div><div class="wb-stat"><span class="label">待模拟审核</span><strong>${counts.draft || 0}</strong><small>来自本地随访草案</small></div><div class="wb-stat"><span class="label">已模拟通过</span><strong>${counts.approved || 0}</strong><small>等待记录执行反馈</small></div><div class="wb-stat"><span class="label">数据质量</span><strong class="${missing + duplicate === 0 ? 'ok' : ''}">${missing + duplicate === 0 ? '未见空值' : (missing + duplicate) + ' 项'}</strong><small>最新字段缺失 ${missing}，编号重复 ${duplicate}</small></div></div>
      <nav class="wb-entries" aria-label="核心功能">${entries.map(([route, title, desc, number]) => `<button class="wb-entry" data-route="${route}"><span class="wb-number">${number}</span><span><b>${title}</b><small>${desc}</small></span><i class="wb-arrow">→</i></button>`).join('')}</nav>
      <div class="wb-section"><section class="wb-card"><div class="wb-card-head"><h3>今日待办</h3><span>草案 ${counts.draft || 0} · 已通过 ${counts.approved || 0} · 已反馈 ${counts.completed || 0}</span></div><div class="wb-card-body">${taskRows}</div></section><section class="wb-card"><div class="wb-card-head"><h3>优先核对记录</h3><span>合成队列规则排序</span></div><div class="wb-card-body">${riskRows}<p class="wb-note">仅用于演示工作队列，不是临床风险结论或模型性能证据。</p></div></section></div>
      <div class="wb-section"><section class="wb-card"><div class="wb-card-head"><h3>合成队列病种分布</h3><span>前 5 类诊断标签</span></div><div class="wb-card-body">${top.map(([name, count]) => `<div class="wb-chart-row"><span title="${esc(name)}">${esc(name)}</span><div style="flex:1"><i style="width:${100 * count / max}%"></i></div><b>${count}</b></div>`).join('')}<p class="wb-note">按患者诊断标签计数；一人可包含多个病种，不能相加当作患者总数。</p></div></section><section class="wb-card"><div class="wb-card-head"><h3>规则风险分层</h3><span>公开 PCE 方程演示</span></div><div class="wb-card-body">${donut(Object.entries(dashboard.ascvd_dist || {}))}<p class="wb-note">是合成数据上的演示输出，不是本项目模型效果，也未经中国临床人群校准验证。</p></div></section></div>
      <div class="wb-boundary"><b>当前边界</b><span class="wb-note">本地研究演示原型；单账号模拟审核不等于临床医生审核，医院接口、患者端联调、角色权限与独立模型验证尚待完成。</span></div>
    </div>`;
    const rememberPatient = id => {let ids=[];try{ids=JSON.parse(localStorage.getItem('chronexus_recent_patients')||'[]');}catch(_){}ids=[id,...ids.filter(item=>item!==id)].slice(0,4);try{localStorage.setItem('chronexus_recent_patients',JSON.stringify(ids));}catch(_){}};
    const openPatient = query => {const key=String(query||'').trim().toLowerCase();if(!key)return null;const match=(patients.rows||[]).find(patient=>patient.patient_id.toLowerCase()===key||String(patient.name||'').toLowerCase()===key)||(patients.rows||[]).find(patient=>(patient.patient_id+' '+(patient.name||'')).toLowerCase().includes(key));if(!match)return null;rememberPatient(match.patient_id);detail(match.patient_id);return match;};
    el('wbRefresh').onclick=()=>P.dash();document.querySelectorAll('#workbench [data-route]').forEach(button=>button.onclick=()=>goNav(button.dataset.route));document.querySelectorAll('#workbench [data-patient]').forEach(button=>button.onclick=()=>openPatient(button.dataset.patient));
    el('wbPatientForm').onsubmit=event=>{event.preventDefault();const match=openPatient(el('wbPatient').value);if(!match){const hint=el('wbPatientHint');hint.textContent='未找到匹配的合成患者，请检查编号或姓名。';hint.style.color='var(--bad)';}};
    document.querySelectorAll('#workbench [data-question]').forEach(button=>button.onclick=()=>{el('wbQuestion').value=button.dataset.question;el('wbQuestion').focus();});
    el('wbAsk').onsubmit=async event=>{event.preventDefault();const form=event.currentTarget,button=form.querySelector('button[type="submit"]'),output=el('wbAnswer');button.disabled=true;output.textContent='正在检索本地依据…';try{const answer=await api('/api/ai/ask?q='+encodeURIComponent(el('wbQuestion').value.trim()));output.innerHTML='<p>'+esc(answer.answer||'暂未获得可用回答')+'</p><p class="wb-note">'+esc(answer.ref||'无匹配来源')+' · '+esc(answer.mode||'unknown')+' · 仅供知识查询，非诊疗建议</p>';}catch(error){output.textContent=error.message;}finally{button.disabled=false;}};
    if(window._wbShortcut)document.removeEventListener('keydown',window._wbShortcut);window._wbShortcut=event=>{if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='k'){event.preventDefault();const input=el('wbPatient');if(input){input.focus();input.select();}}};document.addEventListener('keydown',window._wbShortcut);
  } catch (error) {el('v').innerHTML='<div class="card"><div class="bd"><div class="alert a-bad">工作台加载失败：'+esc(error.message)+'</div><button class="btn" onclick="P.dash()" style="margin-top:12px">重新加载</button></div></div>';}
};
P.dash();
