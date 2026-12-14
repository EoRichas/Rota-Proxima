const state = {
  user: null,
  page: null,
  pevs: [],
  drivers: [],
  users: [],
  commercials: [],
  routes: [],
  requests: [],
  requestSelection: [],
  settings: null,
  routePreview: null,
  plannerSelection: new Set(),
  plannerPriorities: {},
  plannerServiceTypes: {},
  plannerExactTimes: {},
  routeListTimer: null,
  presenceTimer: null,
  userListTimer: null,
};

const $ = (s, root=document) => root.querySelector(s);
const $$ = (s, root=document) => [...root.querySelectorAll(s)];
const esc = (v='') => String(v).replace(/[&<>'"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
const fmtKm = m => `${((Number(m)||0)/1000).toFixed((Number(m)||0) >= 10000 ? 0 : 1).replace('.', ',')} km`;
const fmtDuration = sec => {
  sec = Math.round(Number(sec)||0);
  const h = Math.floor(sec/3600), min = Math.round((sec%3600)/60);
  if (!h) return `${min} min`;
  return `${h}h ${String(min).padStart(2,'0')}min`;
};
const fmtDate = s => s ? new Date(`${s}T12:00:00`).toLocaleDateString('pt-BR') : '—';
const fmtDateTime = s => s ? new Date(s).toLocaleString('pt-BR', {dateStyle:'short', timeStyle:'short'}) : '—';
const localHHMM = () => { const d=new Date(); return `${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}`; };
const digits = s => String(s||'').replace(/\D/g,'');
const phoneHref = s => { const n=digits(s); return `tel:${String(s).trim().startsWith('+')||/^55[0-9]{10,11}$/.test(n)?'+':''}${n}`; };
const whatsHref = s => { const number=digits(s); return `https://wa.me/${[10,11].includes(number.length)?`55${number}`:number}`; };
const statusLabel = {draft:'Rascunho',released:'Liberada',in_progress:'Em andamento',finished:'Finalizada',cancelled:'Cancelada'};
const priorityLabel = {urgent:'Urgente',high:'Alta',normal:'Normal',low:'Baixa'};
const serviceTypeLabel = {collection:'Coleta',delivery:'Entrega'};
const roleLabel = {admin:'Administrador',commercial_manager:'Gerente Comercial',commercial:'Comercial',driver:'Motorista',production:'Produção',quality:'Qualidade'};
const requestStatusLabel = {pending:'Pendente',scheduled:'Em rota',in_service:'Em atendimento',completed:'Concluída',not_completed:'Não realizada',cancelled:'Cancelada'};
const apiCache = new Map();
const apiPending = new Map();
const apiCacheTtl = path => path.startsWith('/api/pevs') ? 30000 : path==='/api/drivers' ? 30000 : path==='/api/settings' ? 30000 : path==='/api/users' ? 15000 : 0;
const DEVICE_ID_KEY = 'rota_proxima_device_id_v1';
const EXPECTED_USER_KEY = 'rota_proxima_expected_user_v1';

function localValue(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(key) || '';
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch (_) {}
  return value || '';
}

function createDeviceId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = new Uint8Array(20);
  globalThis.crypto?.getRandomValues?.(bytes);
  return [...bytes].map(value => value.toString(16).padStart(2, '0')).join('') || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

const DEVICE_ID = (() => {
  const existing = localValue(DEVICE_ID_KEY);
  if (/^[a-zA-Z0-9_-]{16,128}$/.test(existing)) return existing;
  const generated = createDeviceId();
  localValue(DEVICE_ID_KEY, generated);
  return generated;
})();

function toast(msg, type='') {
  const el = $('#toast');
  el.textContent = msg; el.className = `toast ${type}`;
  clearTimeout(toast.t); toast.t = setTimeout(() => el.classList.add('hidden'), 3200);
}

function showAuthScreen(needsSetup=false, message='') {
  $('#appShell').classList.add('hidden');
  $('#authScreen').classList.remove('hidden');
  $('#setupForm').classList.toggle('hidden', !needsSetup);
  $('#loginForm').classList.toggle('hidden', needsSetup);
  const status=$('#authStatus');
  status.textContent=message;
  status.classList.toggle('hidden', !message);
}

async function api(path, opts={}) {
  const method=(opts.method||'GET').toUpperCase();
  const {timeoutMs:configuredTimeout, ...requestOpts}=opts;
  const ttl=method==='GET'?apiCacheTtl(path):0;
  const cached=ttl?apiCache.get(path):null;
  if(cached && Date.now()-cached.at<ttl) return cached.data;
  const pendingKey=method==='GET'?path:null;
  if(pendingKey && apiPending.has(pendingKey)) return apiPending.get(pendingKey);
  const run=(async()=>{
    const controller=new AbortController();
    const timeoutMs=configuredTimeout??(method==='GET'?45000:120000);
    const timer=requestOpts.signal?null:setTimeout(()=>controller.abort(),timeoutMs);
    const config = {
      credentials:'same-origin',
      ...requestOpts,
      headers:{'X-Rota-Device-ID':DEVICE_ID,...(requestOpts.headers||{})},
      signal:requestOpts.signal||controller.signal,
    };
    if (requestOpts.body && typeof requestOpts.body !== 'string') {
      config.headers['Content-Type'] = 'application/json';
      config.body = JSON.stringify(requestOpts.body);
    }
    try {
      const res = await fetch(path, config);
      let data = {};
      try { data = await res.json(); } catch {}
      if (!res.ok) {
        const error=new Error(data.error || `Erro ${res.status}`);
        error.status=res.status;
        throw error;
      }
      if(ttl) apiCache.set(path,{at:Date.now(),data});
      if(method!=='GET') apiCache.clear();
      return data;
    } catch (error) {
      if(error?.name==='AbortError') throw new Error('O servidor demorou para responder. Tente novamente.');
      throw error;
    } finally {
      if(timer)clearTimeout(timer);
    }
  })();
  if(pendingKey) apiPending.set(pendingKey,run);
  try{return await run;}finally{if(pendingKey) apiPending.delete(pendingKey);}
}

function responseFilename(response, fallbackName) {
  const disposition=response.headers.get('Content-Disposition')||'';
  const encoded=disposition.match(/filename\*=UTF-8''([^;]+)/i);
  if(encoded?.[1]){
    try{return decodeURIComponent(encoded[1].trim());}catch(_){}
  }
  const plain=disposition.match(/filename="?([^";]+)"?/i);
  return plain?.[1]?.trim()||fallbackName;
}

async function downloadAuthenticated(path, fallbackName) {
  const controller=new AbortController();
  const timer=setTimeout(()=>controller.abort(),120000);
  try{
    const response=await fetch(path,{credentials:'same-origin',headers:{'X-Rota-Device-ID':DEVICE_ID},signal:controller.signal});
    if(!response.ok){
      let message=`Erro ${response.status}`;
      try{message=(await response.json()).error||message;}catch(_){}
      const error=new Error(message);error.status=response.status;throw error;
    }
    const blob=await response.blob();
    const url=URL.createObjectURL(blob);
    const anchor=document.createElement('a');
    anchor.href=url;anchor.download=responseFilename(response,fallbackName);
    document.body.appendChild(anchor);anchor.click();anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }catch(error){
    if(error?.name==='AbortError')throw new Error('O relatório demorou para ser gerado. Tente novamente.');
    throw error;
  }finally{clearTimeout(timer);}
}

function modal(html) {
  $('#modalContent').innerHTML = html;
  const dlg = $('#modal');
  dlg.showModal();
  $$('.modal-close', dlg).forEach(b => b.onclick = () => dlg.close());
  return dlg;
}

function openPasswordModal(required=false) {
  const mandatory=!!required;
  const close=mandatory?'': '<button type="button" class="icon-btn modal-close" aria-label="Fechar">×</button>';
  const cancel=mandatory?'': '<button type="button" class="btn ghost modal-close">Cancelar</button>';
  const dlg=modal(`<form id="passwordForm" class="modal-box"><div class="modal-head"><div><span class="eyebrow">Segurança</span><h2>${mandatory?'Definir nova senha':'Alterar minha senha'}</h2><p class="muted">${mandatory?'Sua senha provisória precisa ser substituída para continuar.':'Informe a senha atual e escolha uma nova senha.'}</p></div>${close}</div><div class="form-grid"><label class="field span-2"><span>Senha atual</span><input name="current_password" type="password" autocomplete="current-password" required></label><label class="field"><span>Nova senha</span><input name="new_password" type="password" autocomplete="new-password" minlength="8" required></label><label class="field"><span>Confirmar nova senha</span><input name="confirm_password" type="password" autocomplete="new-password" minlength="8" required></label></div><div class="info" style="margin-top:14px">A nova senha deve ter pelo menos 8 caracteres.</div><div class="form-actions">${cancel}<button id="savePassword" class="btn primary">Salvar nova senha</button></div></form>`);
  const preventCancel=event=>event.preventDefault();
  if(mandatory)dlg.addEventListener('cancel',preventCancel);
  $('#passwordForm').onsubmit=async event=>{
    event.preventDefault();
    const values=Object.fromEntries(new FormData(event.target));
    if(values.new_password!==values.confirm_password)return toast('A confirmação da nova senha não confere.','error');
    if(values.current_password===values.new_password)return toast('A nova senha precisa ser diferente da senha atual.','error');
    const button=$('#savePassword');
    try{
      button.disabled=true;
      await api('/api/change-password',{method:'POST',body:{current_password:values.current_password,new_password:values.new_password}});
      state.user.must_change_password=false;
      if(mandatory)dlg.removeEventListener('cancel',preventCancel);
      dlg.close();toast('Senha alterada com sucesso.','success');
      if(state.page==='users')await renderUsers();
    }catch(error){button.disabled=false;toast(error.message,'error');}
  };
  return dlg;
}

function sendPresenceHeartbeat() {
  if(!state.user||document.visibilityState==='hidden')return Promise.resolve();
  return api('/api/presence',{timeoutMs:12000}).catch(()=>{});
}

function startPresenceHeartbeat() {
  if(state.presenceTimer)clearInterval(state.presenceTimer);
  sendPresenceHeartbeat();
  state.presenceTimer=setInterval(sendPresenceHeartbeat,30000);
}

async function getPosition(required=false) {
  try {
    return await new Promise((resolve, reject) => {
      if (!navigator.geolocation) return reject(new Error('GPS não disponível neste dispositivo.'));
      navigator.geolocation.getCurrentPosition(
        p => resolve({lat:p.coords.latitude, lng:p.coords.longitude, accuracy:p.coords.accuracy}),
        e => reject(new Error(e.message || 'Não foi possível obter a localização.')),
        {enableHighAccuracy:true, timeout:12000, maximumAge:30000}
      );
    });
  } catch (e) {
    if (required) throw e;
    toast('GPS indisponível neste acesso. O horário será registrado sem coordenadas.', 'error');
    return {lat:null, lng:null, accuracy:null};
  }
}

const loginButton = $('#loginForm button[type="submit"]');
const retrySession = $('#retrySession');

async function checkSession() {
  // Um 526 impede a conexão com a origem. Em timeouts, o token pode
  // já ter sido consumido e não deve ser reenviado automaticamente.
  const delays = [1000, 3000];
  for (let attempt=0; ; attempt++) {
    try {
      const me = await api('/api/me');
      if (me?.user !== null && !me?.user?.id) throw new Error('Resposta de sessão inválida.');
      return me.user;
    } catch (error) {
      if (error.status !== 526 || attempt >= delays.length) throw error;
      showAuthScreen(false,'Reconectando ao servidor…');
      await new Promise(resolve=>setTimeout(resolve,delays[attempt]));
    }
  }
}

async function boot() {
  retrySession.classList.add('hidden');
  loginButton.disabled=true;
  showAuthScreen(false,'Conectando ao servidor…');
  try {
    const user = await checkSession();
    if (user) {
      const expectedUser = localValue(EXPECTED_USER_KEY);
      if (expectedUser && expectedUser !== String(user.id)) {
        await api('/api/logout', {method:'POST'}).catch(()=>{});
        localValue(EXPECTED_USER_KEY, null);
        showAuthScreen(false,'Esta sessão não pertence a este aparelho. Entre novamente.');
        return;
      }
      localValue(EXPECTED_USER_KEY, String(user.id));
      return enterApp(user);
    }
    // Só uma resposta válida, sem sessão, permite verificar o primeiro acesso.
    const setup = await api('/api/setup-status');
    showAuthScreen(setup?.needs_setup === true);
  } catch {
    showAuthScreen(false,'Não foi possível confirmar o acesso. Tente reconectar em instantes.');
    retrySession.classList.remove('hidden');
  } finally {
    loginButton.disabled=false;
  }
}
retrySession.addEventListener('click',boot);

$('#setupForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    await api('/api/setup', {method:'POST', body:{name:$('#setupName').value, username:$('#setupUsername').value, password:$('#setupPassword').value}});
    toast('Administrador criado. Faça login.', 'success');
    $('#setupForm').classList.add('hidden'); $('#loginForm').classList.remove('hidden');
    $('#loginUsername').value = $('#setupUsername').value;
  } catch (err) { toast(err.message, 'error'); }
});

$('#loginForm').addEventListener('submit', async e => {
  e.preventDefault();
  if (loginButton.disabled) return;
  loginButton.disabled=true;
  retrySession.classList.add('hidden');
  try {
    const data = await api('/api/login', {method:'POST', body:{username:$('#loginUsername').value, password:$('#loginPassword').value}});
    localValue(EXPECTED_USER_KEY, String(data.user.id));
    $('#authStatus').classList.add('hidden');
    enterApp(data.user);
  } catch (err) {
    showAuthScreen(false,err.message);
    if (!err.status || err.status >= 500) retrySession.classList.remove('hidden');
  } finally {
    loginButton.disabled=false;
  }
});

$('#logoutBtn').onclick = async () => {
  if(state.presenceTimer){clearInterval(state.presenceTimer);state.presenceTimer=null;}
  await api('/api/logout', {method:'POST'}).catch(()=>{});
  localValue(EXPECTED_USER_KEY, null);
  location.reload();
};
$('#menuBtn').onclick = () => $('#sidebar').classList.toggle('open');

function enterApp(user) {
  state.user = user;
  startPresenceHeartbeat();
  $('#authScreen').classList.add('hidden'); $('#appShell').classList.remove('hidden');
  $('#sidebarRole').textContent = roleLabel[user.role] || user.role;
  $('#currentUserCard').innerHTML = `<strong>${esc(user.name)}</strong><span>@${esc(user.username)}</span><button id="myPasswordBtn" class="btn ghost small" style="margin-top:8px">Minha senha</button>`;
  $('#myPasswordBtn').onclick = () => openPasswordModal(false);
  if (user.must_change_password) setTimeout(() => openPasswordModal(true), 80);
  $('#mobileUserInitial').textContent = user.name.slice(0,1).toUpperCase();
  renderNav();
  const initial = user.role === 'quality' ? 'history' : user.role === 'driver' ? 'driver' : user.role === 'production' ? 'production' : user.role === 'commercial' ? 'requests' : 'dashboard';
  go(initial);
}

function renderNav() {
  let items=[];
  if (state.user.role === 'driver') items=[['driver','Minha rota'],['history','Histórico']];
  else if (state.user.role === 'quality') items=[['history','Histórico de rotas'],['reports','Relatório operacional']];
  else if (state.user.role === 'production') items=[['production','Pesagens']];
  else if (state.user.role === 'commercial') items=[['requests','Solicitações'],['agenda','Agenda'],['pevs','PEVs / Locais'],['reports','Meu relatório']];
  else if (state.user.role === 'commercial_manager') items=[['dashboard','Dashboard'],['routes','Rotas'],['requests','Solicitações'],['reports','Relatório operacional'],['pevs','PEVs / Locais']];
  else items=[['dashboard','Dashboard'],['requests','Solicitações'],['planner','Planejar rota'],['pevs','PEVs / Locais'],['routes','Rotas'],['users','Usuários'],['reports','Relatório operacional'],['settings','Configurações']];
  $('#nav').innerHTML = items.map(([id,label]) => `<button data-page="${id}">${label}</button>`).join('');
  $$('#nav button').forEach(b => b.onclick = () => { $('#sidebar').classList.remove('open'); go(b.dataset.page); });
}

async function go(page) {
  if (state.user?.role === 'quality' && !['history','reports'].includes(page)) page = 'history';
  if (state.routeListTimer) { clearInterval(state.routeListTimer); state.routeListTimer = null; }
  if (state.userListTimer) { clearInterval(state.userListTimer); state.userListTimer = null; }
  state.page = page;
  $$('#nav button').forEach(b => b.classList.toggle('active', b.dataset.page === page));
  $('#page').innerHTML = `<div class="empty">Carregando...</div>`;
  try {
    if (page === 'dashboard') return await renderDashboard();
    if (page === 'planner') return await renderPlanner();
    if (page === 'pevs') return await renderPevs();
    if (page === 'requests') return await renderRequests();
    if (page === 'agenda') return await renderAgenda();
    if (page === 'routes') return await renderRoutes();
    if (page === 'users') return await renderUsers();
    if (page === 'reports') return await renderCollectionReport();
    if (page === 'settings') return await renderSettings();
    if (page === 'driver') return await renderDriverHome();
    if (page === 'production') return await renderProduction();
    if (page === 'history') return await renderHistory();
    throw new Error('Tela não encontrada.');
  } catch (e) {
    if(e?.status===401){
      state.user=null;
      apiCache.clear();
      localValue(EXPECTED_USER_KEY,null);
      showAuthScreen(false,'Sua sessão expirou ou não pertence a este aparelho. Entre novamente.');
      return;
    }
    $('#page').innerHTML = `<div class="warning page-load-error"><strong>Não foi possível carregar esta tela.</strong><span>${esc(e.message||'Erro inesperado.')}</span><button id="retryPage" class="btn secondary">Tentar novamente</button></div>`;
    $('#retryPage').onclick=()=>go(page);
  }
}

async function loadCore() {
  const tasks = [api('/api/pevs'), api('/api/drivers'), api('/api/routes')];
  const [p,d,r] = await Promise.all(tasks);
  state.pevs = p.items; state.drivers = d.items; state.routes = r.items;
}

async function renderDashboard() {
  const summary=await api('/api/dashboard');
  const todayRoutes=summary.routes||[];
  state.routes=todayRoutes;
  const counts=summary.route_counts||{draft:0,released:0,in_progress:0,finished:0,cancelled:0};
  const pendingRequests=Number(summary.pending_requests||0);
  const pendingInfo=summary;
  const admin = state.user.role === 'admin';
  $('#page').innerHTML = `
    <div class="page-head"><div><span class="eyebrow">Operação</span><h1>Dashboard</h1><p class="muted">Acompanhamento de solicitações comerciais e rotas de hoje.</p></div><div class="page-head-actions"><button id="viewRequestsBtn" class="btn secondary">Solicitações (${pendingRequests})</button>${admin?'<button id="newRouteBtn" class="btn primary">+ Nova rota</button>':''}</div></div>
    <div class="grid stats">
      <div class="card stat-card"><span>Solicitações pendentes</span><strong>${pendingRequests}</strong></div>
      <div class="card stat-card"><span>PEVs sem localização confirmada</span><strong>${pendingInfo.unconfirmed_locations}</strong></div>
      <div class="card stat-card"><span>Rotas em andamento</span><strong>${counts.in_progress}</strong></div>
      <div class="card stat-card"><span>Rotas finalizadas hoje</span><strong>${counts.finished}</strong></div>
    </div>
    <div class="card" style="margin-top:16px"><h2>Central de pendências</h2><div class="grid stats"><div class="stat-card"><span>Solicitações aguardando planejamento</span><strong>${pendingInfo.pending_requests}</strong></div><div class="stat-card"><span>PEVs sem coordenada confirmada</span><strong>${pendingInfo.unconfirmed_locations}</strong></div><div class="stat-card"><span>Rotas com alerta de horário</span><strong>${pendingInfo.routes_at_risk}</strong></div><div class="stat-card"><span>Coletas não realizadas hoje</span><strong>${pendingInfo.not_completed_today}</strong></div></div></div>
    <div class="card" style="margin-top:16px"><h2>Rotas de hoje</h2>${routeListHtml(todayRoutes)}</div>`;
  if ($('#newRouteBtn')) $('#newRouteBtn').onclick = () => go('planner');
  $('#viewRequestsBtn').onclick = () => go('requests');
  bindRouteOpeners();
}

function routeListHtml(routes) {
  if (!routes.length) return `<div class="empty">Nenhuma rota encontrada.</div>`;
  return `<div class="list">${routes.map(r => {
    const canDelete = state.user?.role === 'admin';
    return `<div class="list-item">
    <div class="list-item-main"><strong>${esc(r.name)}</strong><span>${fmtDate(r.route_date)} • ${esc(r.driver_name)} • ${r.completed_stops}/${r.total_stops} paradas</span></div>
    <div class="actions"><span class="badge ${r.status}">${statusLabel[r.status]||r.status}</span><button class="btn ghost small open-route" data-id="${r.id}">Abrir</button>${canDelete?`<button class="btn danger small delete-route" data-id="${r.id}" data-name="${esc(r.name)}">Excluir</button>`:''}</div>
  </div>`;
  }).join('')}</div>`;
}
function bindRouteOpeners() {
  $$('.open-route').forEach(b => b.onclick = () => openRoute(Number(b.dataset.id)));
  $$('.delete-route').forEach(b => b.onclick = async () => {
    const id = Number(b.dataset.id);
    if (!confirm(`Excluir DEFINITIVAMENTE a rota "${b.dataset.name}"?\n\nO Administrador possui permissão total. A rota e suas paradas serão apagadas. Esta ação não pode ser desfeita.`)) return;
    const reason=prompt('Informe o motivo da exclusão:','')?.trim(); if(!reason)return;
    try {
      await api(`/api/routes/${id}`, {method:'DELETE',body:{reason}});
      toast('Rota excluída.','success');
      go(state.page);
    } catch (e) { toast(e.message,'error'); }
  });
}

async function renderPevs() {
  state.pevs = (await api('/api/pevs')).items;
  const canCreate = ['admin','commercial','commercial_manager'].includes(state.user.role);
  $('#page').innerHTML = `
    <div class="page-head"><div><span class="eyebrow">Cadastros</span><h1>PEVs / Locais</h1><p class="muted">Dados permanentes de endereço, responsável e localização.</p></div>${canCreate?`<div class="page-head-actions"><button id="addPev" class="btn primary">+ Novo PEV</button>${state.user.role==='admin'?'<button id="geocodeMissingPevs" class="btn secondary">Atualizar coordenadas</button><button id="pevTrash" class="btn secondary">Lixeira</button>':''}</div>`:''}</div>
    <div class="card"><div class="toolbar"><input id="pevSearch" class="search" placeholder="Pesquisar nome, bairro, cidade ou responsável"><select id="pevFilter"><option value="all">Todos</option><option value="favorite">Favoritos</option></select></div><div id="pevList"></div></div>`;
  if ($('#addPev')) $('#addPev').onclick = () => openPevModal();
  if ($('#geocodeMissingPevs')) $('#geocodeMissingPevs').onclick = async () => {
    const btn=$('#geocodeMissingPevs');if(!confirm('Atualizar automaticamente as coordenadas e tentar confirmar as PEVs que ainda estão sem localização confirmada?'))return;
    const old=btn.textContent;btn.disabled=true;btn.textContent='Localizando...';
    try{const r=await api('/api/pevs/geocode-missing',{method:'POST',body:{}});const f=(r.failed||[]).length;toast(`${(r.updated||[]).length} PEV(s) atualizada(s)${f?` • ${f} não localizada(s)`:''}.`,f?'error':'success');await renderPevs();}catch(e){toast(e.message,'error')}finally{if(document.body.contains(btn)){btn.disabled=false;btn.textContent=old;}}
  };
  if ($('#pevTrash')) $('#pevTrash').onclick = openPevTrash;
  $('#pevSearch').oninput = drawPevList; $('#pevFilter').onchange = drawPevList;
  drawPevList();
}

function drawPevList() {
  const q = ($('#pevSearch')?.value||'').toLowerCase();
  const fav = $('#pevFilter')?.value === 'favorite';
  const items = state.pevs.filter(p => (!fav || p.favorite) && `${p.name} ${p.district} ${p.city} ${p.contact_name} ${p.commercial_owner_name||''}`.toLowerCase().includes(q));
  $('#pevList').innerHTML = items.length ? `<div class="list">${items.map(p=>`
    <div class="list-item">
      <div class="list-item-main"><strong>${p.favorite?'<span class="favorite">★</span> ':''}${esc(p.name)}</strong><span>${esc(p.street)}, ${esc(p.number||'s/n')} • ${esc(p.city)}/${esc(p.state)}</span><span>${p.contact_name ? `Responsável: ${esc(p.contact_name)}${p.phone?` • ${esc(p.phone)}`:''}` : 'Responsável não informado'}</span><span>Comercial: ${p.commercial_owner_name?esc(p.commercial_owner_name):'<b>Não definido</b>'}</span></div>
      <div class="actions">${!p.location_confirmed?'<span class="badge high">Localização não confirmada</span>':''}${state.user.role==='admin'&&!p.location_confirmed&&p.lat!=null&&p.lng!=null?`<button class="btn secondary small confirm-location" data-id="${p.id}">Confirmar localização</button>`:''}${state.user.role==='commercial'?`<button class="btn secondary small request-pev" data-id="${p.id}">Solicitar</button>`:''}${['admin','commercial'].includes(state.user.role)?`<button class="btn ghost small edit-pev" data-id="${p.id}">Editar</button><button class="btn danger small delete-pev" data-id="${p.id}" data-name="${esc(p.name)}">Excluir</button>`:''}</div>
    </div>`).join('')}</div>` : `<div class="empty">Nenhum PEV encontrado.</div>`;
  $$('.edit-pev').forEach(b => b.onclick = () => openPevModal(state.pevs.find(p => p.id === Number(b.dataset.id))));
  $$('.request-pev').forEach(b => b.onclick = () => openRequestModal(state.pevs.find(p => p.id === Number(b.dataset.id))));
  $$('.confirm-location').forEach(b=>b.onclick=async()=>{if(!confirm('Confirmar manualmente que a localização desta PEV está correta?'))return;try{await api(`/api/pevs/${b.dataset.id}/confirm-location`,{method:'POST',body:{}});toast('Localização confirmada.','success');renderPevs();}catch(e){toast(e.message,'error')}});
  $$('.delete-pev').forEach(b => b.onclick = async () => {
    const name=b.dataset.name||'este PEV';
    if(!confirm(`Excluir ${name}?\n\nEle será enviado para a lixeira. Rotas e solicitações antigas continuarão preservadas.`)) return;
    const reason=prompt('Informe o motivo da exclusão:','')?.trim(); if(!reason)return;
    try {
      await api(`/api/pevs/${b.dataset.id}`, {method:'DELETE',body:{reason}});
      toast('PEV excluído. O histórico foi preservado.','success');
      await renderPevs();
    } catch(err){ toast(err.message,'error'); }
  });
}

async function openPevTrash(){
  try{
    const items=(await api('/api/pevs?trash=1')).items;
    const dlg=modal(`<div class="modal-box"><div class="modal-head"><div><span class="eyebrow">Cadastros</span><h2>Lixeira de PEVs</h2><p class="muted">PEVs excluídos podem ser restaurados sem perder o histórico.</p></div><button class="icon-btn modal-close">×</button></div>${items.length?`<div class="list">${items.map(p=>`<div class="list-item"><div class="list-item-main"><strong>${esc(p.name)}</strong><span>${esc(p.street)}, ${esc(p.number||'s/n')} • ${esc(p.city)}/${esc(p.state)}</span><span>Excluído em ${fmtDateTime(p.deleted_at)}</span></div><button class="btn success small restore-pev" data-id="${p.id}">Restaurar</button></div>`).join('')}</div>`:'<div class="empty">A lixeira está vazia.</div>'}<div class="form-actions"><button class="btn ghost modal-close">Fechar</button></div></div>`);
    $$('.restore-pev').forEach(b=>b.onclick=async()=>{try{await api(`/api/pevs/${b.dataset.id}/restore`,{method:'POST',body:{}});toast('PEV restaurado.','success');dlg.close();renderPevs();}catch(e){toast(e.message,'error')}});
  }catch(e){toast(e.message,'error')}
}

async function openPevModal(pev=null) {
  const p = pev || {address_mode:'cep',whatsapp:true,favorite:false};
  const canAssignCommercial=['admin','commercial_manager'].includes(state.user.role);
  if(canAssignCommercial){try{state.commercials=(await api('/api/commercials')).items||[];}catch(e){state.commercials=[];}}
  const ownerField=canAssignCommercial?`<label class="field span-2"><span>Comercial responsável ${!pev&&state.commercials.length?'*':''}</span><select name="commercial_owner_id" ${!pev&&state.commercials.length?'required':''}><option value="">${state.commercials.length?'Selecione o Comercial':'Nenhum usuário Comercial cadastrado'}</option>${state.commercials.map(c=>`<option value="${esc(c.id)}" ${String(p.commercial_owner_id||'')===String(c.id)?'selected':''}>${esc(c.name)}</option>`).join('')}</select><small class="muted">O Administrador e o Gerente Comercial podem definir o responsável no cadastro.${!state.commercials.length?' Cadastre primeiro um usuário com perfil Comercial.':''}</small></label>`:`<div class="span-2 info"><b>Comercial responsável:</b> ${esc(p.commercial_owner_name||state.user.name)}${pev?'':' • será vinculado automaticamente ao salvar'}</div>`;
  modal(`<form id="pevForm" class="modal-box">
    <div class="modal-head"><div><span class="eyebrow">${pev?'Editar':'Novo'} cadastro</span><h2>${pev?'Editar PEV':'Cadastrar PEV'}</h2></div><button type="button" class="icon-btn modal-close">×</button></div>
    <div class="form-grid">
      <label class="field span-2"><span>Nome do PEV / local *</span><input name="name" value="${esc(p.name||'')}" required placeholder="Ex.: Residencial Plaza Mazon"></label>
      ${ownerField}
      <div class="span-2"><span class="field-label">Forma de preenchimento</span><div class="mode-toggle"><label><input type="radio" name="address_mode" value="cep" ${p.address_mode!=='manual'?'checked':''}> Buscar por CEP</label><label><input type="radio" name="address_mode" value="manual" ${p.address_mode==='manual'?'checked':''}> Endereço manual</label></div></div>
      <label class="field" id="cepWrap"><span>CEP</span><div class="input-action"><input name="cep" inputmode="numeric" value="${esc(p.cep||'')}" placeholder="00000-000"><button id="lookupCep" type="button" class="btn secondary">Buscar</button></div></label>
      <label class="field"><span>Número</span><input name="number" value="${esc(p.number||'')}" placeholder="600"></label>
      <label class="field span-2"><span>Logradouro *</span><input name="street" value="${esc(p.street||'')}" required></label>
      <label class="field"><span>Bairro</span><input name="district" value="${esc(p.district||'')}"></label>
      <label class="field"><span>Complemento</span><input name="complement" value="${esc(p.complement||'')}"></label>
      <label class="field"><span>Cidade *</span><input name="city" value="${esc(p.city||'')}" required></label>
      <label class="field"><span>UF *</span><input name="state" maxlength="2" value="${esc(p.state||'')}" required></label>
      <div class="span-2"><hr><h3>Responsável pelo local</h3></div>
      <label class="field"><span>Nome do responsável</span><input name="contact_name" value="${esc(p.contact_name||'')}" placeholder="Osmir Torres"></label>
      <label class="field"><span>Cargo / função</span><input name="contact_role" value="${esc(p.contact_role||'')}" placeholder="Síndico"></label>
      <label class="field"><span>Telefone</span><input name="phone" value="${esc(p.phone||'')}" placeholder="(15) 99999-9999"></label>
      <label class="field"><span>Contato tem WhatsApp?</span><select name="whatsapp"><option value="1" ${p.whatsapp?'selected':''}>Sim</option><option value="0" ${!p.whatsapp?'selected':''}>Não</option></select></label>
      <div class="span-2"><hr><h3>Organização</h3></div>
      ${state.user.role==='admin'&&!p.requires_pickup_address?`<label class="field"><span>Tambor instalado no local</span><select name="drum_installed"><option value="0" ${!p.drum_installed?'selected':''}>Não — próximo atendimento: Entrega</option><option value="1" ${p.drum_installed?'selected':''}>Sim — próximo atendimento: Coleta</option></select></label>`:''}<label class="field"><span>Favorito</span><select name="favorite"><option value="1" ${p.favorite?'selected':''}>Sim</option><option value="0" ${!p.favorite?'selected':''}>Não</option></select></label>
      <div class="span-2"><hr><h3>Localização confirmada (opcional)</h3><p class="muted">Útil para área rural, condomínio grande ou cidade com CEP genérico. Se preenchida, a rota usa estas coordenadas acima do endereço.</p></div>
      <label class="field"><span>Latitude</span><input name="lat" inputmode="decimal" value="${p.lat??''}" placeholder="-23.500000"></label>
      <label class="field"><span>Longitude</span><input name="lng" inputmode="decimal" value="${p.lng??''}" placeholder="-47.450000"></label>
      <button id="useCurrentPevPos" type="button" class="btn secondary span-2">Usar minha localização atual neste PEV</button>
    </div>
    <div class="form-actions"><button type="button" class="btn ghost modal-close">Cancelar</button><button class="btn primary" type="submit">Salvar PEV</button></div>
  </form>`);
  const form = $('#pevForm');
  function clearStaleCoords(){
    // Se o endereço mudar, coordenadas antigas não podem continuar sendo usadas
    // silenciosamente para otimização da rota. O usuário pode informar/confirmar
    // uma nova coordenada depois da alteração.
    form.lat.value=''; form.lng.value='';
  }
  ['cep','number','street','district','city','state'].forEach(name=>{
    const el=form.elements[name]; if(el) el.addEventListener('input',clearStaleCoords);
  });
  function modeChanged(){ $('#cepWrap').classList.toggle('hidden', form.address_mode.value === 'manual'); }
  $$('input[name=address_mode]', form).forEach(x=>x.onchange=modeChanged); modeChanged();
  $('#lookupCep').onclick = async () => {
    try { const d=await api(`/api/cep/${digits(form.cep.value)}`); clearStaleCoords(); form.cep.value=d.cep; form.street.value=d.street; form.district.value=d.district; form.city.value=d.city; form.state.value=d.state; toast('CEP localizado.','success'); }
    catch(e){toast(e.message,'error');}
  };
  $('#useCurrentPevPos').onclick = async () => { try { const pos=await getPosition(true); form.lat.value=pos.lat.toFixed(7); form.lng.value=pos.lng.toFixed(7); toast(`Coordenada salva com precisão aproximada de ${Math.round(pos.accuracy)} m.`,'success'); } catch(e){toast(e.message,'error');} };
  form.onsubmit = async e => {
    e.preventDefault();
    const fd=new FormData(form); const body=Object.fromEntries(fd.entries());
    body.whatsapp=body.whatsapp==='1'; body.favorite=body.favorite==='1';
    if('drum_installed' in body)body.drum_installed=body.drum_installed==='1';
    body.lat=body.lat||null; body.lng=body.lng||null;
    try { const r=await api(pev?`/api/pevs/${pev.id}`:'/api/pevs',{method:pev?'PUT':'POST',body}); $('#modal').close(); toast(r.geocode?.confirmed?'PEV salvo e localização confirmada automaticamente.':'PEV salvo.','success'); renderPevs(); } catch(err){toast(err.message,'error');}
  };
}
async function renderRequests(){
  [state.requests,state.pevs]=await Promise.all([api('/api/requests').then(x=>x.items),api('/api/pevs').then(x=>x.items)]);
  const admin=state.user.role==='admin';
  const commercial=state.user.role==='commercial';
  const manager=state.user.role==='commercial_manager';
  const pending=state.requests.filter(r=>r.status==='pending').length;
  const waiting=state.requests.filter(r=>r.status==='pending').length;
  $('#page').innerHTML=`<div class="page-head"><div><span class="eyebrow">Comercial</span><h1>Solicitações de agendamento</h1><p class="muted">O Comercial cria as solicitações. O Administrador usa as solicitações no planejamento das rotas. Comercial e Gerente Comercial podem excluir solicitações ainda não vinculadas a uma rota.</p></div><div class="page-head-actions">${commercial?'<button id="newRequest" class="btn primary">+ Nova solicitação</button>':''}${admin?'<button id="planSelectedRequests" class="btn success">Planejar selecionadas</button>':''}</div></div>
    <div class="grid stats" style="margin-bottom:16px"><div class="card stat-card"><span>Pendentes</span><strong>${pending}</strong></div><div class="card stat-card"><span>Aguardando rota</span><strong>${waiting}</strong></div><div class="card stat-card"><span>Em rota</span><strong>${state.requests.filter(r=>r.status==='scheduled').length}</strong></div><div class="card stat-card"><span>Concluídas</span><strong>${state.requests.filter(r=>r.status==='completed').length}</strong></div></div>
    <div class="card"><div class="toolbar"><input id="requestSearch" class="search" placeholder="Pesquisar PEV, comercial ou cidade"><select id="requestFilter"><option value="active">Ativas</option><option value="pending">Pendentes</option><option value="scheduled">Em rota</option><option value="completed">Concluídas</option><option value="all">Todas</option></select></div><div id="requestList"></div></div>`;
  if(commercial)$('#newRequest').onclick=()=>openRequestModal();
  $('#requestSearch').oninput=drawRequestList; $('#requestFilter').onchange=drawRequestList;
  if(admin)$('#planSelectedRequests').onclick=planSelectedRequests;
  drawRequestList();
}

function drawRequestList(){
  const admin=state.user.role==='admin';
  const commercial=state.user.role==='commercial';
  const manager=state.user.role==='commercial_manager';
  const q=($('#requestSearch')?.value||'').toLowerCase(); const filter=$('#requestFilter')?.value||'active';
  const items=state.requests.filter(r=>{
    const match=`${r.pev_name} ${r.requested_by_name} ${r.city} ${r.notes||''}`.toLowerCase().includes(q);
    const statusOk=filter==='all'||(filter==='active'&&['pending','scheduled','in_service'].includes(r.status))||r.status===filter;
    return match&&statusOk;
  });
  $('#requestList').innerHTML=items.length?`<div class="list">${items.map(r=>`<div class="list-item request-item">
    ${admin&&r.status==='pending'?`<input class="request-select" type="checkbox" value="${r.id}" aria-label="Selecionar ${esc(r.pev_name)}">`:''}
    <div class="list-item-main"><strong>${esc(r.pev_name)}</strong><span>${fmtDate(r.requested_date)}${r.exact_time?` • ⏰ ${esc(r.exact_time)}`:(r.window_start||r.window_end?` • ${esc(r.window_start||'—')}–${esc(r.window_end||'—')}`:'')} • ${esc(r.city)}/${esc(r.state)}</span>${r.pickup_address?`<span>Coleta: ${esc(r.street)}, ${esc(r.number)} · CEP ${esc(r.cep)}</span>`:''}<span>Solicitado por: ${esc(r.requested_by_name)}${r.notes?` • ${esc(r.notes)}`:''}</span></div>
    <div class="actions"><span class="badge ${r.status}">${requestStatusLabel[r.status]||r.status}</span><span class="badge ${r.priority}">${priorityLabel[r.priority]}</span>${(admin||((manager||commercial)&&!r.route_id&&r.status==='pending'))?`<button class="btn danger small delete-request" data-id="${r.id}">Excluir</button>`:''}</div>
  </div>`).join('')}</div>`:'<div class="empty">Nenhuma solicitação encontrada.</div>';
  $$('.delete-request').forEach(b=>b.onclick=async()=>{if(!confirm('Excluir definitivamente esta solicitação?\n\nO Administrador pode excluir mesmo quando ela já fez parte da operação. Esta ação não pode ser desfeita.'))return;try{await api(`/api/requests/${b.dataset.id}`,{method:'DELETE',body:{}});toast('Solicitação excluída.','success');renderRequests();}catch(e){toast(e.message,'error');}});
}

function planSelectedRequests(){
  if(state.user.role!=='admin') return;
  const ids=$$('.request-select:checked').map(x=>Number(x.value)); if(!ids.length)return toast('Selecione pelo menos uma solicitação.','error');
  const reqs=state.requests.filter(r=>ids.includes(r.id));
  if(reqs.some(r=>!r.pickup_address&&state.pevs.find(p=>p.id===r.pev_id)?.requires_pickup_address))
    return toast('A solicitação antiga da Meta não tem endereço. Peça ao Comercial uma nova solicitação.','error');
  state.requestSelection=reqs;
  go('planner');
}

function openRequestModal(pev=null){
  if(state.user.role!=='commercial') return toast('Somente o Comercial pode criar solicitações.','error');
  const today=new Date().toISOString().slice(0,10);
  modal(`<form id="requestForm" class="modal-box"><div class="modal-head"><div><span class="eyebrow">Agendamento</span><h2>Nova solicitação</h2></div><button type="button" class="icon-btn modal-close">×</button></div><div class="form-grid">
    <label class="field span-2"><span>PEV / Local *</span><select name="pev_id" required><option value="">Selecione</option>${state.pevs.map(p=>`<option value="${p.id}" ${pev&&pev.id===p.id?'selected':''}>${esc(p.name)} — ${esc(p.city)}/${esc(p.state)}</option>`).join('')}</select></label>
    <fieldset id="pickupFields" class="pickup-fields span-2" hidden disabled>
      <legend>Onde será a coleta?</legend>
      <p>Informe o endereço desta solicitação. O cadastro da PEV continua igual.</p>
      <div class="pickup-history-host"></div>
      <div class="pickup-inputs">
        <label class="field"><span>CEP *</span><input name="pickup_cep" inputmode="numeric" maxlength="9" pattern="[0-9]{5}-?[0-9]{3}" placeholder="00000-000" required></label>
        <label class="field"><span>Rua *</span><input name="pickup_street" maxlength="160" placeholder="Nome da rua" required></label>
        <label class="field"><span>Número *</span><input name="pickup_number" maxlength="20" placeholder="Nº ou s/n" required></label>
      </div>
      <small class="pickup-postal-status" role="status"></small>
      <div class="pickup-contacts">
        <label class="field"><span>Responsável no local</span><input name="pickup_contact_name" maxlength="100" placeholder="Nome do responsável"></label>
        <label class="field"><span>Telefone do responsável</span><input name="pickup_phone" type="tel" maxlength="24" placeholder="(DDD) 00000-0000"></label>
      </div>
      <label class="pickup-whatsapp"><input name="pickup_whatsapp" type="checkbox" value="1" disabled> Este número tem WhatsApp</label>
    </fieldset>
    <label class="field"><span>Data solicitada *</span><input type="date" name="requested_date" value="${today}" required></label><label class="field"><span>Prioridade</span><select name="priority">${priorityOptions('normal')}</select></label>
    <label class="field span-2"><span>Horário específico para esta coleta</span><input type="time" name="exact_time"><small class="muted">Opcional e válido somente para esta solicitação.</small></label>
    <label class="field"><span>Período inicial</span><input type="time" name="window_start"></label><label class="field"><span>Período final</span><input type="time" name="window_end"></label>
    <div class="info span-2">Se houver horário específico, ele terá prioridade sobre a janela normal para organizar a rota daquele dia.</div>
    <label class="field span-2"><span>Observações para o agendamento</span><textarea name="notes" placeholder="Ex.: cliente pediu coleta pela manhã, ligar antes de ir..."></textarea></label>
    <label class="field span-2"><span>Observação interna</span><textarea name="internal_notes" placeholder="Informação interna, não exibida ao motorista"></textarea></label>
  </div><div class="form-actions"><button type="button" class="btn ghost modal-close">Cancelar</button><button class="btn primary">Enviar solicitação</button></div></form>`);
  setupPickupRequest($('#requestForm'),state.pevs);
  $('#requestForm').onsubmit=async e=>{e.preventDefault();const form=e.target;try{await api('/api/requests',{method:'POST',body:Object.fromEntries(new FormData(form))});form.reset();$('#modal').close();toast('Solicitação enviada. Os dados temporários foram limpos.','success');go('requests');}catch(err){toast(err.message,'error');}};
}



function priorityOptions(selected='normal') { return Object.entries(priorityLabel).map(([v,l])=>`<option value="${v}" ${selected===v?'selected':''}>${l}</option>`).join(''); }

function normalizeServiceType(value) {
  return String(value||'').trim().toLowerCase()==='delivery'?'delivery':'collection';
}

function plannerStopPevId(stop) {
  if(stop?.request_id && (stop.pev||stop).pickup_address) return -Number(stop.request_id);
  return Number((stop?.pev||stop)?.id??stop?.pev_id??0);
}

function setPlannerServiceType(pevId,value) {
  const id=Number(pevId);
  const serviceType=normalizeServiceType(value);
  state.plannerServiceTypes[id]=serviceType;
  const previewStop=state.routePreview?.stops?.find(stop=>plannerStopPevId(stop)===id);
  if(previewStop)previewStop.service_type=serviceType;
  return serviceType;
}

function plannerServiceTypeForStop(stop) {
  const id=plannerStopPevId(stop);
  return normalizeServiceType(state.plannerServiceTypes?.[id]??stop?.service_type);
}

async function renderPlanner() {
  if(state.user.role!=='admin') return go(state.user.role==='commercial_manager'?'dashboard':'requests');
  await Promise.all([api('/api/pevs').then(x=>state.pevs=x.items), api('/api/drivers').then(x=>state.drivers=x.items)]);
  state.routePreview = null;
  const selectedRequests=state.requestSelection||[];
  // A pickup belongs to the request. Negative local keys keep two pickups at one PEV independent.
  const requestByPev=Object.fromEntries(selectedRequests.map(r=>[r.pickup_address?-r.id:r.pev_id,r]));
  const preselectedIds=Object.keys(requestByPev).map(Number);
  const plannerRows=state.pevs.flatMap(p=>{
    const pickups=selectedRequests.filter(r=>r.pev_id===p.id && r.pickup_address);
    const rows=pickups.map(r=>({...p,...r.pickup_address,id:-r.id}));
    if(!p.requires_pickup_address && (!pickups.length || requestByPev[p.id])) rows.push(p);
    return rows;
  });
  const today = selectedRequests.length ? selectedRequests.map(r=>r.requested_date).sort()[0] : new Date().toISOString().slice(0,10);
  $('#page').innerHTML = `
    <div class="page-head"><div><span class="eyebrow">Planejamento</span><h1>Nova rota</h1><p class="muted">Selecione os PEVs, otimize, revise e só depois libere ao motorista.</p></div></div>
    <div class="route-builder">
      <div class="card">
        <div class="form-grid">
          <label class="field"><span>Data</span><input id="routeDate" type="date" value="${today}"></label>
          <label class="field"><span>Motorista</span><select id="routeDriver"><option value="">Selecione</option>${state.drivers.map(d=>`<option value="${d.id}">${esc(d.name)}</option>`).join('')}</select></label>
          <label class="field"><span>Saída prevista</span><input id="routeStartTime" type="time" value="08:00"></label><label class="field"><span>Minutos por atendimento</span><input id="routeServiceMinutes" type="number" min="0" max="120" value="10"></label><label class="field span-2"><span>Nome da rota</span><input id="routeName" value="Rota ${new Date().toLocaleDateString('pt-BR')}"></label>
        </div>
        ${selectedRequests.length?`<div class="info" style="margin-top:14px">${selectedRequests.length} solicitação(ões) comercial(is) carregada(s) para esta rota.</div>`:''}
        <div id="selectedPevs" class="selected-pevs" aria-label="PEVs selecionados"></div><div class="toolbar"><input id="selectSearch" class="search" placeholder="Pesquisar PEV"><button id="selectFavorites" class="btn ghost small">Somente favoritos</button><span id="selectedPevCount" class="muted" style="margin-left:auto;font-weight:700">0 PEVs selecionados</span></div>
        <div id="pevSelector" class="pev-selector"></div>
      </div>
      <div class="card sticky-card">
        <div class="modal-head"><div><span class="eyebrow">Sequência</span><h2>Prévia da rota</h2></div></div>
        <div id="routePreview"><div class="empty">Selecione os PEVs e clique em otimizar.</div></div>
        <div class="form-actions"><button id="bestOptimize" class="btn primary">Calcular rota pelas ruas</button></div>
      </div>
    </div>`;
  let favOnly=false;
  state.plannerSelection = new Set(preselectedIds);
  state.plannerPriorities = {};
  state.plannerServiceTypes = {};
  state.plannerExactTimes = {};
  plannerRows.forEach(p=>{
    const rq=requestByPev[p.id];
    state.plannerPriorities[p.id]=rq?.priority||p.default_priority||'normal';
    state.plannerServiceTypes[p.id]=(p.requires_pickup_address||p.drum_installed)?'collection':'delivery';
    state.plannerExactTimes[p.id]=rq?.exact_time||'';
  });
  function updateSelectedCount(){
    const n=state.plannerSelection.size;
    const el=$('#selectedPevCount');
    if(el) el.textContent=`${n} ${n===1?'PEV selecionado':'PEVs selecionados'}`;
  }
  function drawSelector(){
    const q=$('#selectSearch').value.toLowerCase();
    const selected=plannerRows.filter(p=>state.plannerSelection.has(p.id));
    const items=plannerRows.filter(p=>!state.plannerSelection.has(p.id)&&(!favOnly||p.favorite)&&`${p.name} ${p.city} ${p.district}`.toLowerCase().includes(q));
    const row=p=>`<div class="pev-check"><input type="checkbox" data-id="${p.id}" ${state.plannerSelection.has(p.id)?'checked':''}><div class="pev-check-main"><div class="name">${p.favorite?'★ ':''}${esc(p.name)}</div><div class="addr">${esc(p.street)}, ${esc(p.number||'s/n')} • ${esc(p.city)}/${esc(p.state)}</div></div><label class="planner-control"><span>Atendimento</span><select class="pev-service-type" data-id="${p.id}" ${p.requires_pickup_address?'disabled':''}><option value="collection" ${state.plannerServiceTypes[p.id]==='collection'?'selected':''}>Coleta</option>${p.requires_pickup_address?'':`<option value="delivery" ${state.plannerServiceTypes[p.id]==='delivery'?'selected':''}>Entrega</option>`}</select></label><label class="planner-control"><span>Horário</span><input class="pev-exact-time" data-id="${p.id}" type="time" value="${esc(state.plannerExactTimes[p.id]||'')}"></label><label class="planner-control"><span>Prioridade</span><select class="pev-priority" data-id="${p.id}">${priorityOptions(state.plannerPriorities[p.id]||requestByPev[p.id]?.priority||p.default_priority)}</select></label></div>`;
    $('#selectedPevs').innerHTML=selected.length?`<div class="selected-pevs-heading">Selecionados <span>${selected.length}</span></div>${selected.map(row).join('')}`:'';
    $('#pevSelector').innerHTML=items.map(row).join('')||'<div class="empty">Nenhum outro PEV neste filtro.</div>';
    $$('.pev-check input[type=checkbox]').forEach(x=>x.onchange=()=>{
      const id=Number(x.dataset.id);
      if(x.checked) state.plannerSelection.add(id); else state.plannerSelection.delete(id);
      state.routePreview=null;
      $('#routePreview').innerHTML='<div class="empty">Seleção alterada. Calcule novamente a rota.</div>';
      drawSelector();
    });
    $$('.pev-priority').forEach(x=>x.onchange=()=>{state.plannerPriorities[Number(x.dataset.id)]=x.value;state.routePreview=null;$('#routePreview').innerHTML='<div class="empty">Prioridade alterada. Calcule novamente.</div>';});
    $$('.pev-service-type').forEach(x=>x.onchange=()=>{setPlannerServiceType(x.dataset.id,x.value);if(state.routePreview)drawRoutePreview();});
    $$('.pev-exact-time').forEach(x=>x.onchange=()=>{state.plannerExactTimes[Number(x.dataset.id)]=x.value;state.routePreview=null;$('#routePreview').innerHTML='<div class="empty">Horário alterado. Calcule novamente.</div>';});
    updateSelectedCount();
  }
  drawSelector();
  $('#selectSearch').oninput=drawSelector;
  $('#selectFavorites').onclick=()=>{favOnly=!favOnly; $('#selectFavorites').textContent=favOnly?'Mostrar todos':'Somente favoritos'; drawSelector();};
  $('#bestOptimize').onclick=()=>optimizePlanner('best');
}

async function optimizePlanner(mode) {
  const selected=[...(state.plannerSelection||new Set())];
  if(!selected.length)return toast('Selecione pelo menos um PEV.','error');
  const stops=selected.map(key=>{
    const rq=(state.requestSelection||[]).find(r=>(r.pickup_address?-r.id:r.pev_id)===key);
    return {pev_id:rq?.pev_id??key,request_id:rq?.id||null,priority:state.plannerPriorities[key]||'normal',
      service_type:normalizeServiceType(state.plannerServiceTypes[key]),window_start:rq?.window_start||'',
      window_end:rq?.window_end||'',exact_time:state.plannerExactTimes[key]||rq?.exact_time||''};
  });
  $('#routePreview').innerHTML='<div class="empty">Calculando sequência...</div>';
  try {
    const data=await api('/api/optimize',{method:'POST',body:{pev_ids:stops.map(s=>s.pev_id),stops,mode,start_time:$('#routeStartTime').value,service_minutes:Number($('#routeServiceMinutes').value)}});
    state.routePreview=data; drawRoutePreview();
  } catch(e){$('#routePreview').innerHTML=`<div class="warning">${esc(e.message)}</div>`;}
}

function drawRoutePreview(){
  const d=state.routePreview; if(!d)return;
  $('#routePreview').innerHTML=`
    <div class="summary-strip"><div class="summary-box"><span>Distância</span><strong>${fmtKm(d.total_distance_m)}</strong></div><div class="summary-box"><span>Deslocamento</span><strong>${fmtDuration(d.total_duration_s)}</strong></div><div class="summary-box"><span>Paradas</span><strong>${d.stops.length}</strong></div></div>
    <div class="route-preview">${d.stops.map(s=>`<div class="route-stop"><div class="stop-number">${s.sequence}</div><div><strong>${esc((s.pev||s).name)}</strong><div class="stop-meta">${(s.pev||s).pickup_address?`${esc((s.pev||s).street)}, ${esc((s.pev||s).number)}<br>`:''}${fmtKm(s.distance_m)} • ${fmtDuration(s.duration_s)} • ${esc((s.pev||s).city)}/${esc((s.pev||s).state)}<br><strong>${esc(serviceTypeLabel[s.service_type||'collection'])}</strong>${s.exact_time?` • Horário: ${esc(s.exact_time)}`:''}</div></div><span class="badge ${s.priority}">${priorityLabel[s.priority]}</span></div>`).join('')}</div>
    ${d.schedule_warnings?.length?`<div class="warning">${d.schedule_warnings.map(esc).join('<br>')}</div>`:''}
    <div class="info">${d.unconfirmed_pevs?.length?`Confirme a entrada dos locais sem coordenada validada: ${d.unconfirmed_pevs.map(esc).join(', ')}.`:'Sequência calculada pelas ruas. O motorista pode ajustar as paradas pendentes durante a execução.'}</div>
    <div class="form-actions"><button id="saveDraft" class="btn primary">Criar rota</button></div>`;
  $('#saveDraft').onclick=saveDraft;
}

async function saveDraft(){
  const driver_id=$('#routeDriver').value; if(!driver_id)return toast('Selecione o motorista.','error');
  const d=state.routePreview;
  const reqs=state.requestSelection||[]; const reqById=Object.fromEntries(reqs.map(r=>[r.id,r]));
  const body={name:$('#routeName').value,route_date:$('#routeDate').value,driver_id,total_distance_m:d.total_distance_m,total_duration_s:d.total_duration_s,stops:d.stops.map(s=>{const p=s.pev||s;const rq=reqById[s.request_id];return {pev_id:p.id,request_id:rq?.id||s.request_id||null,priority:s.priority,service_type:plannerServiceTypeForStop(s),distance_m:s.distance_m,duration_s:s.duration_s,window_start:rq?.window_start||'',window_end:rq?.window_end||'',exact_time:s.exact_time||state.plannerExactTimes?.[p.id]||rq?.exact_time||''};})};
  const button=$('#saveDraft');if(button){button.disabled=true;button.textContent='Criando...';}
  try { const route=await api('/api/routes',{method:'POST',body}); state.requestSelection=[]; toast('Rota salva como rascunho. Solicitações vinculadas à rota.','success'); openRoute(route.id); } catch(e){toast(e.message,'error');} finally {if(button){button.disabled=false;button.textContent='Criar rota';}}
}

async function renderRoutes() {
  state.routes=(await api('/api/routes')).items;
  const admin=state.user.role==='admin';
  $('#page').innerHTML=`<div class="page-head"><div><span class="eyebrow">Operação</span><h1>Rotas</h1><p class="muted">Rascunho → liberada → em andamento → finalizada.</p></div>${admin?'<button id="newRoute" class="btn primary">+ Nova rota</button>':''}</div><div class="card"><div id="routesLiveList">${routeListHtml(state.routes)}</div></div>`;
  if($('#newRoute'))$('#newRoute').onclick=()=>go('planner'); bindRouteOpeners();
  state.routeListTimer=setInterval(async()=>{
    if(state.page!=='routes'){clearInterval(state.routeListTimer);state.routeListTimer=null;return;}
    try{
      const fresh=(await api('/api/routes')).items; state.routes=fresh;
      const host=$('#routesLiveList'); if(host){host.innerHTML=routeListHtml(fresh);bindRouteOpeners();}
    }catch(_){}
  },8000);
}

function routeTimelineHtml(r){
  const events=r.timeline||[];
  const done=r.stops.filter(s=>['completed','failed','skipped'].includes(s.status)).length;
  const current=r.stops.find(s=>['arrived','pending'].includes(s.status));
  const last=events[events.length-1];
  const summary=`<div class="route-live-summary"><div><span>Início</span><strong>${r.started_at?fmtDateTime(r.started_at):'Não iniciada'}</strong></div><div><span>Última atualização</span><strong>${last?.at?fmtDateTime(last.at):'—'}</strong></div><div><span>Parada atual</span><strong>${current?esc(current.pev_name):r.status==='finished'?'Rota finalizada':'—'}</strong></div><div><span>Progresso</span><strong>${done} de ${r.stops.length}</strong></div></div>`;
  const list=events.length?`<div class="execution-timeline">${events.map(e=>`<div class="execution-event ${esc(e.type)}"><div class="execution-time">${e.at?new Date(e.at).toLocaleTimeString('pt-BR',{hour:'2-digit',minute:'2-digit'}):'—'}</div><div class="execution-dot"></div><div class="execution-body"><strong>${esc(e.label)}</strong>${e.reason?`<span>Motivo: ${esc(e.reason)}</span>`:''}${e.note?`<span>Observação: ${esc(e.note)}</span>`:''}${e.arrived_at&&e.at?`<span>Tempo no local: ${Math.max(0,Math.round((new Date(e.at)-new Date(e.arrived_at))/60000))} min</span>`:''}</div></div>`).join('')}</div>`:'<div class="empty">Nenhum evento operacional registrado ainda.</div>';
  return `${summary}${list}`;
}

async function renderUsers(){
  if(state.userListTimer){clearInterval(state.userListTimer);state.userListTimer=null;}
  state.users=(await api('/api/users')).items;
  $('#page').innerHTML=`<div class="page-head"><div><span class="eyebrow">Administração</span><h1>Usuários</h1><p class="muted">Gerencie acessos sem apagar o histórico operacional.</p></div><button id="addUser" class="btn primary">+ Novo usuário</button></div>
  <div class="card"><div class="toolbar"><input id="userSearch" class="search" placeholder="Pesquisar nome ou usuário"><select id="userRoleFilter"><option value="all">Todos os perfis</option><option value="admin">Administrador</option><option value="commercial">Comercial</option><option value="commercial_manager">Gerente Comercial</option><option value="driver">Motorista</option><option value="production">Produção</option><option value="quality">Qualidade</option></select></div><div id="userList"></div></div>`;
  $('#addUser').onclick=openUserModal; $('#userSearch').oninput=drawUsers; $('#userRoleFilter').onchange=drawUsers; drawUsers();
  state.userListTimer=setInterval(async()=>{if(state.page!=='users')return;try{apiCache.delete('/api/users');state.users=(await api('/api/users',{timeoutMs:12000})).items||[];if(state.page==='users')drawUsers();}catch(_){}},20000);
}
function drawUsers(){
  const q=($('#userSearch')?.value||'').toLowerCase(),rf=$('#userRoleFilter')?.value||'all';
  const items=state.users.filter(u=>(rf==='all'||u.role===rf)&&`${u.name} ${u.username}`.toLowerCase().includes(q));
  $('#userList').innerHTML=items.length?`<div class="list">${items.map(u=>`<div class="list-item"><div class="list-item-main"><strong class="user-name-line"><span class="presence-dot ${u.online?'online':'offline'}" role="img" aria-label="${u.online?'Online':'Offline'}" title="${u.online?'Online agora':'Offline'}"></span>${esc(u.name)}</strong><span>@${esc(u.username)} • ${roleLabel[u.role]||u.role}${u.phone?` • ${esc(u.phone)}`:''}</span><span>Último acesso: ${u.last_seen_at?fmtDateTime(u.last_seen_at):'Nunca'}${u.must_change_password?' • troca de senha pendente':''}</span></div><div class="actions"><span class="badge ${u.active?'normal':'cancelled'}">${u.active?'Ativo':'Inativo'}</span><button class="btn ghost small edit-user" data-id="${u.id}">Editar</button><button class="btn secondary small reset-user" data-id="${u.id}">Redefinir senha</button>${u.id!==state.user.id?`<button class="btn ${u.active?'danger':'success'} small toggle-user" data-id="${u.id}" data-active="${u.active?'1':'0'}">${u.active?'Desativar':'Reativar'}</button><button class="btn danger small delete-user" data-id="${u.id}">Excluir</button>`:''}</div></div>`).join('')}</div>`:'<div class="empty">Nenhum usuário encontrado.</div>';
  $$('.edit-user').forEach(b=>b.onclick=()=>openEditUser(state.users.find(x=>x.id===b.dataset.id)));
  $$('.reset-user').forEach(b=>b.onclick=()=>resetUserPassword(b.dataset.id));
  $$('.toggle-user').forEach(b=>b.onclick=async()=>{const active=b.dataset.active==='1';if(!confirm(`${active?'Desativar':'Reativar'} este usuário?`))return;try{await api(`/api/users/${b.dataset.id}`,{method:'PUT',body:{active:!active}});toast(active?'Usuário desativado.':'Usuário reativado.','success');renderUsers();}catch(e){toast(e.message,'error')}});
  $$('.delete-user').forEach(b=>b.onclick=async()=>{if(!confirm('Excluir DEFINITIVAMENTE este usuário?\n\nO histórico operacional será preservado, mas o usuário perderá acesso imediatamente. Esta ação não pode ser desfeita.'))return;try{await api(`/api/users/${b.dataset.id}`,{method:'DELETE'});toast('Usuário excluído.','success');renderUsers();}catch(e){toast(e.message,'error')}});
}
function openUserModal(){
  modal(`<form id="userForm" class="modal-box"><div class="modal-head"><div><span class="eyebrow">Acesso</span><h2>Novo usuário</h2></div><button type="button" class="icon-btn modal-close">×</button></div><div class="form-grid"><label class="field"><span>Nome</span><input name="name" required></label><label class="field"><span>Usuário</span><input name="username" minlength="3" required></label><label class="field"><span>Senha inicial</span><input name="password" type="password" minlength="8" required><small class="muted">No primeiro acesso o usuário deverá trocar a senha.</small></label><label class="field"><span>Telefone</span><input name="phone" placeholder="(15) 99999-9999"></label><label class="field"><span>Perfil</span><select name="role"><option value="commercial">Comercial</option><option value="commercial_manager">Gerente Comercial</option><option value="driver">Motorista</option><option value="production">Produção</option><option value="quality">Qualidade</option><option value="admin">Administrador</option></select></label></div><div class="form-actions"><button type="button" class="btn ghost modal-close">Cancelar</button><button class="btn primary">Criar usuário</button></div></form>`);
  $('#userForm').onsubmit=async e=>{e.preventDefault();try{await api('/api/users',{method:'POST',body:Object.fromEntries(new FormData(e.target))});$('#modal').close();toast('Usuário criado.','success');renderUsers();}catch(err){toast(err.message,'error')}};
}
function openEditUser(u){
  modal(`<form id="editUserForm" class="modal-box"><div class="modal-head"><div><span class="eyebrow">Usuário</span><h2>Editar ${esc(u.name)}</h2></div><button type="button" class="icon-btn modal-close">×</button></div><div class="form-grid"><label class="field"><span>Nome</span><input name="name" value="${esc(u.name)}" required></label><label class="field"><span>Telefone</span><input name="phone" value="${esc(u.phone||'')}"></label><label class="field"><span>Perfil</span><select name="role">${Object.entries(roleLabel).map(([v,l])=>`<option value="${v}" ${u.role===v?'selected':''}>${l}</option>`).join('')}</select></label></div><div class="form-actions"><button type="button" class="btn ghost modal-close">Cancelar</button><button class="btn primary">Salvar</button></div></form>`);
  $('#editUserForm').onsubmit=async e=>{e.preventDefault();try{await api(`/api/users/${u.id}`,{method:'PUT',body:Object.fromEntries(new FormData(e.target))});$('#modal').close();toast('Usuário atualizado.','success');renderUsers();}catch(err){toast(err.message,'error')}};
}
function resetUserPassword(id){
  modal(`<form id="resetPasswordForm" class="modal-box"><div class="modal-head"><div><span class="eyebrow">Segurança</span><h2>Redefinir senha</h2></div><button type="button" class="icon-btn modal-close">×</button></div><label class="field"><span>Nova senha provisória</span><input name="password" type="password" minlength="8" required></label><div class="info" style="margin-top:12px">O usuário será obrigado a trocar esta senha no próximo acesso.</div><div class="form-actions"><button type="button" class="btn ghost modal-close">Cancelar</button><button class="btn primary">Redefinir</button></div></form>`);
  $('#resetPasswordForm').onsubmit=async e=>{e.preventDefault();try{await api(`/api/users/${id}/reset-password`,{method:'POST',body:{password:new FormData(e.target).get('password')}});$('#modal').close();toast('Senha redefinida.','success');renderUsers();}catch(err){toast(err.message,'error')}};
}

async function renderCollectionReport(){
  const now=new Date();const y=now.getFullYear(),m=String(now.getMonth()+1).padStart(2,'0'),d=String(now.getDate()).padStart(2,'0');const today=`${y}-${m}-${d}`,monthStart=`${y}-${m}-01`;
  const management=['admin','commercial_manager','quality'].includes(state.user.role);
  if(state.user.role==='quality'){const context=await api('/api/reports/collections/context');state.commercials=context.commercials;state.pevs=context.pevs;}
  else if(management){try{[state.commercials,state.pevs]=await Promise.all([api('/api/commercials').then(x=>x.items||[]),api('/api/pevs').then(x=>x.items||[])]);}catch(e){state.commercials=[];state.pevs=[];}}
  $('#page').innerHTML=`<div class="page-head"><div><span class="eyebrow">Operação</span><h1>${management?'Relatório operacional':'Meu relatório'}</h1><p class="muted">${management?'Consulte e compare as carteiras comerciais por PEV, período e peso coletado.':'Consulte somente as operações das PEVs vinculadas à sua carteira comercial.'}</p></div><div class="page-head-actions"><button id="exportCollectionsPdf" class="btn primary">Exportar PDF profissional</button><button id="exportCollectionsXlsx" class="btn secondary">Exportar Excel (.xlsx)</button></div></div>
    <div class="card"><div class="toolbar report-toolbar"><label class="field compact"><span>De</span><input id="reportFrom" type="date" value="${monthStart}"></label><label class="field compact"><span>Até</span><input id="reportTo" type="date" value="${today}"></label>${management?`<label class="field compact"><span>Comercial</span><select id="reportCommercial"><option value="all">Todos</option>${state.commercials.map(c=>`<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('')}</select></label>`:''}<label class="field compact"><span>PEV / Condomínio</span><select id="reportPev"><option value="all">Todos</option></select></label><label class="field compact"><span>Tipo</span><select id="reportServiceType"><option value="all">Todos</option><option value="collection">Coleta</option><option value="delivery">Entrega</option></select></label><label class="field compact"><span>Status</span><select id="reportStatus"><option value="all">Todos</option><option value="completed">Realizadas</option><option value="failed">Não realizadas</option><option value="pending">Pendentes</option><option value="arrived">No local</option></select></label><button id="loadCollectionsReport" class="btn primary">Atualizar período</button></div></div>
    <div id="collectionReportContent"></div>`;
  let raw=[];
  const commercialValue=()=>management?($('#reportCommercial')?.value||'all'):String(state.user.id);
  const load=async()=>{try{const from=$('#reportFrom').value,to=$('#reportTo').value;if(!from||!to)return toast('Informe o período.','error');raw=(await api(`/api/reports/collections?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`)).items||[];const pevCurrent=$('#reportPev').value;rebuildOptions(pevCurrent);draw();}catch(e){toast(e.message,'error')}};
  const baseByCommercial=()=>{const commercial=commercialValue();return raw.filter(x=>commercial==='all'||String(x.commercial_owner_id||'')===commercial);};
  const rebuildOptions=(pevCurrent='all')=>{const base=baseByCommercial();const pevs=[...new Map(base.map(x=>[String(x.pev_id),x.pev_name||'PEV'])).entries()].sort((a,b)=>a[1].localeCompare(b[1]));$('#reportPev').innerHTML='<option value="all">Todos</option>'+pevs.map(([id,name])=>`<option value="${esc(id)}">${esc(name)}</option>`).join('');$('#reportPev').value=pevs.some(([id])=>id===pevCurrent)?pevCurrent:'all';};
  const filtered=()=>{const status=$('#reportStatus').value,type=$('#reportServiceType').value,pev=$('#reportPev').value;return baseByCommercial().filter(x=>(status==='all'||x.status===status)&&(type==='all'||(x.service_type||'collection')===type)&&(pev==='all'||String(x.pev_id)===pev));};
  const commercialComparison=(items)=>{if(!management||commercialValue()!=='all')return '';const groups=new Map();state.commercials.forEach(c=>groups.set(String(c.id),{name:c.name,pevs:state.pevs.filter(p=>String(p.commercial_owner_id||'')===String(c.id)).length,visits:0,collections:0,deliveries:0,completed:0,failed:0,weight:0}));items.forEach(x=>{if(!x.commercial_owner_id)return;const k=String(x.commercial_owner_id);if(!groups.has(k))groups.set(k,{name:x.commercial_owner_name||'Comercial',pevs:state.pevs.filter(p=>String(p.commercial_owner_id||'')===k).length,visits:0,collections:0,deliveries:0,completed:0,failed:0,weight:0});const g=groups.get(k);g.visits++;if((x.service_type||'collection')==='collection')g.collections++;else g.deliveries++;if(x.status==='completed')g.completed++;if(x.status==='failed')g.failed++;g.weight+=Number(x.collected_weight_kg||0);});const rows=[...groups.values()].filter(g=>g.pevs||g.visits).sort((a,b)=>a.name.localeCompare(b.name));if(!rows.length)return '<div class="card report-comparison"><h2>Comparativo por Comercial</h2><div class="empty">As PEVs existentes ainda não possuem Comercial responsável definido.</div></div>';return `<div class="card report-comparison"><div class="report-section-head"><div><span class="eyebrow">Gestão comercial</span><h2>Comparativo por Comercial</h2><p class="muted">Comparação das carteiras, considerando também a quantidade total de PEVs vinculadas a cada Comercial.</p></div></div><div class="table-wrap"><table><thead><tr><th>Comercial</th><th>PEVs</th><th>Visitas</th><th>Coletas</th><th>Entregas</th><th>Realizadas</th><th>Não realizadas</th><th>Taxa</th><th>Peso total</th><th>Média visitas / PEV</th></tr></thead><tbody>${rows.map(g=>{const rate=g.visits?Math.round(g.completed/g.visits*1000)/10:0,avg=g.pevs?Math.round(g.visits/g.pevs*100)/100:0;return `<tr><td><strong>${esc(g.name)}</strong></td><td>${g.pevs}</td><td>${g.visits}</td><td>${g.collections}</td><td>${g.deliveries}</td><td>${g.completed}</td><td>${g.failed}</td><td><strong>${String(rate).replace('.',',')}%</strong></td><td>${g.weight.toLocaleString('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:2})} kg</td><td>${String(avg).replace('.',',')}</td></tr>`}).join('')}</tbody></table></div></div>`;};
  const draw=()=>{const items=filtered(),completed=items.filter(x=>x.status==='completed').length,failed=items.filter(x=>x.status==='failed').length,collections=items.filter(x=>(x.service_type||'collection')==='collection').length,deliveries=items.length-collections,totalWeight=items.reduce((a,x)=>a+Number(x.collected_weight_kg||0),0),rate=items.length?Math.round(completed/items.length*1000)/10:0,pev=$('#reportPev').value,selected=items[0];$('#collectionReportContent').innerHTML=`<div class="report-kpis"><div class="report-kpi"><span>Total de visitas</span><strong>${items.length}</strong></div><div class="report-kpi"><span>Coletas</span><strong>${collections}</strong></div><div class="report-kpi"><span>Entregas</span><strong>${deliveries}</strong></div><div class="report-kpi"><span>Realizadas</span><strong>${completed}</strong></div><div class="report-kpi danger"><span>Não realizadas</span><strong>${failed}</strong></div><div class="report-kpi"><span>Taxa de realização</span><strong>${String(rate).replace('.',',')}%</strong></div><div class="report-kpi"><span>Peso coletado</span><strong>${totalWeight.toLocaleString('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:2})} kg</strong></div></div>${commercialComparison(items)}${pev!=='all'?`<div class="selected-pev-report"><div><span class="eyebrow">PEV selecionado</span><h2>${esc(selected?.pev_name||'PEV')}</h2><p>${esc(selected?.city||'')}/${esc(selected?.state||'')}${selected?.commercial_owner_name?` • Comercial: ${esc(selected.commercial_owner_name)}`:''}</p></div><div><span>Total de visitas</span><strong>${items.length}</strong></div><div><span>Total de coletas</span><strong>${collections}</strong></div><div><span>Total de entregas</span><strong>${deliveries}</strong></div><div><span>Peso coletado</span><strong>${totalWeight.toLocaleString('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:2})} kg</strong></div><div><span>Última visita</span><strong>${items.length?fmtDate([...items].sort((a,b)=>String(b.route_date).localeCompare(String(a.route_date)))[0].route_date):'—'}</strong></div></div>`:''}<div class="card"><div class="table-wrap"><table><thead><tr><th>Data</th><th>Tipo</th><th>PEV / Local</th>${management?'<th>Comercial</th>':''}<th>Rota</th><th>Peso</th><th>Status</th><th>Observação</th></tr></thead><tbody>${items.length?items.map(x=>`<tr><td>${fmtDate(x.route_date)}</td><td><span class="badge ${x.service_type==='delivery'?'released':'finished'}">${esc(serviceTypeLabel[x.service_type||'collection'])}</span></td><td><strong>${esc(x.pev_name||'PEV')}</strong><br><span class="muted">${esc(x.city||'')}/${esc(x.state||'')}</span></td>${management?`<td>${esc(x.commercial_owner_name||'Não definido')}</td>`:''}<td>${esc(x.route_name||'Rota')}</td><td>${x.service_type==='collection'&&x.collected_weight_kg?Number(x.collected_weight_kg).toLocaleString('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:2})+' kg':'—'}</td><td><span class="badge ${x.status}">${x.status==='completed'?'Realizada':x.status==='failed'?'Não realizada':x.status==='arrived'?'No local':'Pendente'}</span></td><td>${esc(x.failure_reason||x.driver_note||'—')}</td></tr>`).join(''):`<tr><td colspan="${management?8:7}"><div class="empty">Nenhum registro encontrado para os filtros selecionados.</div></td></tr>`}</tbody></table></div></div>`;};
  const exportReport=async(format,button)=>{const from=$('#reportFrom').value,to=$('#reportTo').value,qs=new URLSearchParams({from,to,status:$('#reportStatus').value,service_type:$('#reportServiceType').value,pev:$('#reportPev').value,commercial:commercialValue()});try{button.disabled=true;await downloadAuthenticated(`/api/reports/collections/${format}?${qs.toString()}`,`relatorio-coletas-entregas-${from}-a-${to}.${format}`);toast(format==='pdf'?'PDF exportado.':'Planilha Excel exportada.','success')}catch(e){toast(e.message,'error')}finally{button.disabled=false;}};
  $('#loadCollectionsReport').onclick=load;['reportStatus','reportServiceType','reportPev'].forEach(id=>$('#'+id).onchange=draw);if($('#reportCommercial'))$('#reportCommercial').onchange=()=>{rebuildOptions();draw();};$('#exportCollectionsPdf').onclick=()=>exportReport('pdf',$('#exportCollectionsPdf'));$('#exportCollectionsXlsx').onclick=()=>exportReport('xlsx',$('#exportCollectionsXlsx'));await load();
}

async function renderSettings(){
  state.settings=await api('/api/settings'); const s=state.settings;
  $('#page').innerHTML=`<div class="page-head"><div><span class="eyebrow">Administração</span><h1>Configurações</h1><p class="muted">Defina a base usada como ponto inicial das rotas.</p></div><div class="page-head-actions"><button id="retryEvidenceSync" class="btn secondary">Reprocessar fotos pendentes</button><button id="backupBtn" class="btn secondary">Exportar backup com fotos</button></div></div><div class="card"><form id="settingsForm" class="form-grid"><label class="field"><span>Nome do sistema / empresa</span><input name="company_name" value="${esc(s.company_name)}"></label><label class="field"><span>Nome da base</span><input name="origin_name" value="${esc(s.origin_name)}"></label><label class="field"><span>CEP</span><div class="input-action"><input name="origin_cep" value="${esc(s.origin_cep)}"><button type="button" id="originCepBtn" class="btn secondary">Buscar</button></div></label><label class="field"><span>Número</span><input name="origin_number" value="${esc(s.origin_number)}"></label><label class="field span-2"><span>Logradouro</span><input name="origin_street" value="${esc(s.origin_street)}" required></label><label class="field"><span>Bairro</span><input name="origin_district" value="${esc(s.origin_district)}"></label><label class="field"><span>Complemento</span><input name="origin_complement" value="${esc(s.origin_complement)}"></label><label class="field"><span>Cidade</span><input name="origin_city" value="${esc(s.origin_city)}" required></label><label class="field"><span>UF</span><input name="origin_state" value="${esc(s.origin_state)}" maxlength="2" required></label><label class="field"><span>Latitude confirmada</span><input name="origin_lat" value="${s.origin_lat??''}"></label><label class="field"><span>Longitude confirmada</span><input name="origin_lng" value="${s.origin_lng??''}"></label><div class="span-2 form-actions"><button class="btn primary">Salvar configurações</button></div></form></div>`;
  const form=$('#settingsForm');
  $('#retryEvidenceSync').onclick=async()=>{const button=$('#retryEvidenceSync');button.disabled=true;try{const r=await api('/api/evidence-sync/retry',{method:'POST',body:{}});toast(!r.configured?'Integração SharePoint não configurada.':`${r.items.filter(x=>x.status==='synced').length} foto(s) sincronizada(s). Pendências restantes serão tentadas novamente.`,'success');}catch(e){toast(e.message,'error');}finally{button.disabled=false;}};
  $('#backupBtn').onclick=()=>downloadOperationalBackup($('#backupBtn')).catch(e=>toast(e.message,'error'));
  $('#originCepBtn').onclick=async()=>{try{const d=await api(`/api/cep/${digits(form.origin_cep.value)}`);form.origin_cep.value=d.cep;form.origin_street.value=d.street;form.origin_district.value=d.district;form.origin_city.value=d.city;form.origin_state.value=d.state;toast('CEP localizado.','success');}catch(e){toast(e.message,'error');}};
  form.onsubmit=async e=>{e.preventDefault();try{await api('/api/settings',{method:'PUT',body:Object.fromEntries(new FormData(form))});toast('Configurações salvas.','success');}catch(err){toast(err.message,'error');}};
}

async function renderDriverHome(){
  state.routes=(await api('/api/routes')).items;
  const active=state.routes.find(r=>r.status==='in_progress') || state.routes.find(r=>r.status==='released');
  if(!active){
    $('#page').innerHTML=`<div class="driver-page"><div class="driver-hero"><span class="eyebrow">Motorista</span><h1>Minha rota</h1><p>Não existe rota liberada para você neste momento.</p></div><div class="empty">Quando o Administrador liberar uma rota, ela aparecerá aqui.</div></div>`;return;
  }
  const r=await api(`/api/routes/${active.id}`); drawDriverRoute(r);
}

function openFailModal(stop,route){
  modal(`<form id="failForm" class="modal-box"><div class="modal-head"><div><span class="eyebrow">Parada ${stop.sequence}</span><h2>Não foi possível realizar</h2></div><button type="button" class="icon-btn modal-close">×</button></div><label class="field"><span>Motivo</span><select name="reason"><option>Local fechado</option><option>Responsável ausente</option><option>Material indisponível</option><option>Endereço incorreto</option><option>Outro</option></select></label><label class="field" style="margin-top:12px"><span>Observação</span><textarea name="note"></textarea></label><div class="form-actions"><button type="button" class="btn ghost modal-close">Cancelar</button><button class="btn danger">Registrar</button></div></form>`);
  $('#failForm').onsubmit=async e=>{e.preventDefault();try{const pos=await getPosition();const body={...Object.fromEntries(new FormData(e.target)),...pos};const updated=await api(`/api/stops/${stop.id}/fail`,{method:'POST',body});$('#modal').close();toast(updated.status==='finished'?'Ocorrência registrada. Rota finalizada automaticamente.':'Ocorrência registrada.','success');drawDriverRoute(updated);}catch(err){toast(err.message,'error');}};
}

function agendaStatus(item) {
  if (item.status === 'completed') return ['finished','Realizada'];
  if (item.status === 'failed' || item.status === 'skipped') return ['failed','Não realizada'];
  if (item.status === 'arrived') return ['in_progress','No local'];
  if (item.route_status === 'draft') return ['draft','Planejada'];
  if (item.route_status === 'in_progress') return ['in_progress','Em rota'];
  return ['released','Agendada'];
}

function agendaListHtml(items, search='', status='all') {
  const query=search.trim().toLocaleLowerCase('pt-BR');
  const filtered=items.filter(item=>{
    const matchesStatus=status==='completed'?item.status==='completed':status==='scheduled'?!['completed','failed','skipped'].includes(item.status):true;
    return matchesStatus && `${item.pev_name} ${item.city} ${item.route_name}`.toLocaleLowerCase('pt-BR').includes(query);
  });
  if (!filtered.length) return '<div class="card empty">Nenhum agendamento encontrado para suas PEVs com os filtros selecionados.</div>';
  const days=new Map();
  for (const item of filtered) {
    if (!days.has(item.route_date)) days.set(item.route_date,[]);
    days.get(item.route_date).push(item);
  }
  return [...days.entries()].sort(([a],[b])=>b.localeCompare(a)).map(([date,visits])=>{
    const weekday=new Intl.DateTimeFormat('pt-BR',{weekday:'long'}).format(new Date(`${date}T12:00:00`));
    return `<section class="card agenda-day"><div class="agenda-day-head"><h2>${fmtDate(date)} <span class="muted">• ${esc(weekday)}</span></h2><span class="muted">${visits.length} ${visits.length===1?'agendamento':'agendamentos'}</span></div><div class="list">${visits.map(item=>{
      const [badge,label]=agendaStatus(item);
      const time=item.exact_time?`Horário previsto: ${String(item.exact_time).slice(0,5)}`:item.window_start&&item.window_end?`Janela: ${String(item.window_start).slice(0,5)} às ${String(item.window_end).slice(0,5)}`:item.window_start?`A partir de ${String(item.window_start).slice(0,5)}`:item.window_end?`Até ${String(item.window_end).slice(0,5)}`:'Horário não definido';
      return `<div class="list-item"><div class="list-item-main"><strong>${esc(item.pev_name)}</strong><span>${esc(serviceTypeLabel[item.service_type]||'Coleta')} • ${esc(time)}</span><span>${esc(item.route_name)}${item.city?` • ${esc(item.city)}/${esc(item.state)}`:''}</span></div><span class="badge ${badge}">${label}</span></div>`;
    }).join('')}</div></section>`;
  }).join('');
}

async function renderAgenda() {
  if (state.user?.role !== 'commercial') throw new Error('Sem permissão para acessar a Agenda.');
  const today=new Date();
  const month=`${today.getFullYear()}-${String(today.getMonth()+1).padStart(2,'0')}`;
  const lastDay=new Date(today.getFullYear(),today.getMonth()+1,0).getDate();
  $('#page').innerHTML=`<div class="page-head"><div><span class="eyebrow">Comercial • ${esc(state.user.name)}</span><h1>Agenda</h1><p class="muted">Datas programadas nas rotas para as PEVs da sua carteira.</p></div></div>
    <div class="card"><form id="agendaFilters" class="agenda-filters"><label class="field compact"><span>De</span><input id="agendaFrom" type="date" value="${month}-01" required></label><label class="field compact"><span>Até</span><input id="agendaTo" type="date" value="${month}-${lastDay}" required></label><label class="field"><span>Situação</span><select id="agendaStatusFilter"><option value="all">Todos</option><option value="scheduled">Agendado</option><option value="completed">Realizado</option></select></label><div class="agenda-search-controls"><label class="field agenda-search"><span>Pesquisar PEV ou rota</span><input id="agendaSearch" type="search" placeholder="Nome da PEV, cidade ou rota"></label><button id="agendaRefresh" class="btn primary" type="submit">Consultar</button></div></form></div>
    <div id="agendaResults" class="agenda-days" aria-live="polite"></div>`;
  const form=$('#agendaFilters'),from=$('#agendaFrom'),to=$('#agendaTo'),search=$('#agendaSearch'),statusFilter=$('#agendaStatusFilter'),button=$('#agendaRefresh'),results=$('#agendaResults');
  let items=[];
  const draw=()=>{results.innerHTML=agendaListHtml(items,search.value,statusFilter.value);};
  const load=async()=>{
    if (button.disabled) return;
    if (!from.value || !to.value || from.value>to.value) {toast('Informe um período válido.','error');return;}
    const qs=new URLSearchParams({from:from.value,to:to.value});
    button.disabled=true;search.disabled=true;statusFilter.disabled=true;from.disabled=true;to.disabled=true;
    results.innerHTML='<div class="card empty">Carregando agendamentos...</div>';
    try {
      items=(await api(`/api/agenda?${qs}`)).items||[];
      if (state.page!=='agenda' || !results.isConnected) return;
      draw();
    } catch (error) {
      if (error?.status===401) throw error;
      items=[];
      if (state.page==='agenda' && results.isConnected) results.innerHTML=`<div class="warning" role="alert">${esc(error.message||'Não foi possível carregar a agenda.')} Clique em Consultar para tentar novamente.</div>`;
    } finally {button.disabled=false;search.disabled=false;statusFilter.disabled=false;from.disabled=false;to.disabled=false;}
  };
  form.onsubmit=async event=>{event.preventDefault();try{await load();}catch(error){if(error?.status===401)await go('agenda');else toast(error.message,'error');}};
  search.oninput=draw;
  statusFilter.onchange=draw;
  await load();
}

async function renderHistory(){
  const routes=(await api('/api/routes')).items.filter(r=>r.status==='finished');
  $('#page').innerHTML=`<div class="page-head"><div><span class="eyebrow">${state.user.role==='quality'?'Qualidade':'Motorista'}</span><h1>Histórico de rotas</h1><p class="muted">Consulta das rotas finalizadas.</p></div></div>${state.user.role==='driver'?`<section class="card"><h2>Meta Reciclagem</h2>${pickupHistoryMarkup()}</section>`:''}<div class="card">${routeListHtml(routes)}</div>`; bindRouteOpeners();
  if(state.user.role==='driver')bindPickupHistory($('.pickup-history'),null);
}


let driverLocationWatch=null;
let lastLocationSent=0;
function startDriverLocationWatch(routeId){
  if(driverLocationWatch!==null || !navigator.geolocation)return;
  driverLocationWatch=navigator.geolocation.watchPosition(async pos=>{
    const now=Date.now(); if(now-lastLocationSent<20000)return; lastLocationSent=now;
    try{await api(`/api/routes/${routeId}/location`,{method:'POST',body:{lat:pos.coords.latitude,lng:pos.coords.longitude,accuracy:pos.coords.accuracy}});}catch(_){ }
  },()=>{}, {enableHighAccuracy:true,maximumAge:10000,timeout:15000});
}
function stopDriverLocationWatch(){if(driverLocationWatch!==null&&navigator.geolocation){navigator.geolocation.clearWatch(driverLocationWatch);driverLocationWatch=null;}}
async function imageFileToDataUrl(file){
  if(!file||!String(file.type||'').startsWith('image/'))throw new Error('Selecione uma imagem válida.');
  const url=URL.createObjectURL(file);
  try{
    const img=await new Promise((resolve,reject)=>{const image=new Image();image.onload=()=>resolve(image);image.onerror=()=>reject(new Error('Não foi possível abrir a imagem.'));image.src=url;});
    const scale=Math.min(1,1600/Math.max(img.width,img.height));
    const canvas=document.createElement('canvas');canvas.width=Math.max(1,Math.round(img.width*scale));canvas.height=Math.max(1,Math.round(img.height*scale));
    canvas.getContext('2d').drawImage(img,0,0,canvas.width,canvas.height);
    for(const quality of [.86,.72,.58]){const result=canvas.toDataURL('image/jpeg',quality);if(result.length<3_500_000)return result;}
    throw new Error('A imagem continua muito grande. Envie uma foto com menor resolução.');
  }finally{URL.revokeObjectURL(url);}
}

function hasStopEvidence(route,stop,evidenceType){
  return (route.evidences||[]).some(e=>Number(e.stop_id)===Number(stop.id)&&e.evidence_type===evidenceType);
}
function pendingWeighingStops(route){
  const weighed=new Set((route.weighings||[]).map(w=>Number(w.stop_id)));
  return (route.stops||[]).filter(s=>s.status==='completed'&&s.service_type==='collection'&&!weighed.has(Number(s.id)));
}
function driverProductionWaitingHtml(route){
  const pending=pendingWeighingStops(route);
  if(!pending.length)return `<div class="card production-waiting"><span class="eyebrow">Etapa final</span><h2>Conferindo encerramento</h2><p class="muted">As paradas já foram concluídas e o sistema está conferindo o fechamento da rota.</p></div>`;
  return `<div class="card production-waiting"><span class="eyebrow">Etapa final</span><h2>Aguardando pesagem da Produção</h2><p class="muted">As coletas foram liberadas para a Produção registrar peso e foto da balança. Você não precisa realizar outra ação nesta rota.</p><div class="production-waiting-count"><strong>${pending.length}</strong><span>${pending.length===1?'coleta aguardando pesagem':'coletas aguardando pesagem'}</span></div></div>`;
}

async function renderProduction(){
  stopDriverLocationWatch();
  const items=(await api('/api/production-weighings')).items||[];
  const groups=[];
  for(const item of items){
    let group=groups.find(x=>Number(x.route_id)===Number(item.route_id));
    if(!group){group={route_id:item.route_id,route_name:item.route_name,route_date:item.route_date,items:[]};groups.push(group);}
    group.items.push(item);
  }
  $('#page').innerHTML=`<div class="page-head"><div><span class="eyebrow">Produção</span><h1>Pesagens finais</h1><p class="muted">Somente coletas de rotas totalmente concluídas pelo motorista. Peso e foto da balança são obrigatórios.</p></div><button id="refreshProduction" class="btn secondary">Atualizar fila</button></div>${groups.length?`<div class="production-queue">${groups.map(group=>`<section class="card production-route-card"><div class="production-route-head"><div><span class="eyebrow">Rota #${group.route_id}</span><h2>${esc(group.route_name)}</h2><p class="muted">${fmtDate(group.route_date)}</p></div><span class="badge pending">${group.items.length} ${group.items.length===1?'pesagem':'pesagens'}</span></div><div class="weighing-list">${group.items.map(item=>`<form class="weighing-form production-weighing-form" data-route="${item.route_id}" data-stop="${item.stop_id}"><div class="production-pev"><strong>${esc(item.pev_name)}</strong><span>${esc([item.street,item.number,item.city,item.state].filter(Boolean).join(' • '))}</span></div><label class="field compact"><span>Peso final (kg) *</span><input name="weight_kg" inputmode="decimal" autocomplete="off" placeholder="Ex.: 82,45" required></label><div class="evidence-box"><strong>Foto da balança *</strong><p class="muted">A foto deve mostrar a pesagem desta coleta.</p><div class="evidence-actions"><label class="btn secondary small">📷 Tirar foto<input class="hidden-file weighing-camera" type="file" accept="image/*" capture="environment"></label><label class="btn ghost small">⬆ Fazer upload<input class="hidden-file weighing-upload" type="file" accept="image/*"></label><span class="weighing-file-name muted" aria-live="polite">Nenhuma foto selecionada</span></div></div><button class="btn success production-save" type="submit">Salvar peso e foto</button></form>`).join('')}</div></section>`).join('')}</div>`:`<div class="empty production-empty"><strong>Nenhuma coleta aguardando pesagem.</strong><span>Uma coleta aparecerá aqui somente depois que o motorista concluir todas as paradas da rota.</span></div>`}`;
  $('#refreshProduction').onclick=()=>renderProduction().catch(e=>toast(e.message,'error'));
  bindProductionWeighingForms();
}

function bindProductionWeighingForms(){
  $$('.production-weighing-form').forEach(form=>{
    let selected=null; const name=form.querySelector('.weighing-file-name');
    form.querySelectorAll('input[type=file]').forEach(inp=>inp.onchange=()=>{selected=inp.files?.[0]||null;if(name)name.textContent=selected?selected.name:'Nenhuma foto selecionada';});
    form.onsubmit=async e=>{e.preventDefault();const button=form.querySelector('.production-save');try{if(!selected)throw new Error('A foto da balança é obrigatória.');const weight=String(new FormData(form).get('weight_kg')||'').replace(',','.');if(!weight||Number(weight)<=0)throw new Error('Informe um peso válido.');button.disabled=true;button.textContent='Salvando...';const image_data=await imageFileToDataUrl(selected);const result=await api(`/api/routes/${form.dataset.route}/weighings`,{method:'POST',body:{stop_id:Number(form.dataset.stop),weight_kg:weight,image_data}});toast(result.finished?'Última pesagem salva. Rota finalizada automaticamente.':'Peso e foto salvos.','success');await renderProduction();}catch(err){button.disabled=false;button.textContent='Salvar peso e foto';toast(err.message,'error')}};
  });
}
function driverContactHtml(stop,compact=false){
  const name=String(stop.contact_name||'').trim(),role=String(stop.contact_role||'').trim();
  const phone=String(stop.phone||'').trim(),number=digits(phone),hasPhone=number.length>=8&&number.length<=15;
  const whatsapp=stop.whatsapp===true&&number.length>=10&&number.length<=15;
  return `<div class="driver-contact${compact?' driver-contact-compact':''}"><div class="driver-contact-name"><strong>Responsável:</strong> ${name?esc(name):'Não informado'}${role?` <span class="muted">• ${esc(role)}</span>`:''}</div>${hasPhone?`<div class="driver-contact-actions"><a class="driver-contact-phone" href="${phoneHref(phone)}" aria-label="Ligar para o responsável: ${esc(phone)}">${esc(phone)}</a>${whatsapp?`<a class="btn success small driver-contact-whatsapp" href="${whatsHref(phone)}" target="_blank" rel="noopener noreferrer">WhatsApp</a>`:''}</div>`:'<span class="muted">Telefone não informado</span>'}</div>`;
}
function driverNextStopHtml(s,route){
  const missing=s.requires_pickup_address&&!s.pickup_address;
  const addr=missing?'Endereço de coleta não registrado. Confirme com o Comercial antes de sair.':`${esc(s.street)}, ${esc(s.number||'s/n')}${s.complement?` - ${esc(s.complement)}`:''}<br>${s.district?`${esc(s.district)} • `:''}${esc(s.city)}/${esc(s.state)}`;
  const evidenceBox=(type,label,description)=>{const done=hasStopEvidence(route,s,type);return `<div class="evidence-box ${done?'evidence-ok':''}"><strong>${label} *</strong><p class="muted">${description}</p>${done?'<div class="success-note">✓ Evidência registrada</div>':`<div class="evidence-actions"><label class="btn secondary">📷 Tirar foto<input class="hidden-file stop-evidence-input" data-evidence-type="${type}" type="file" accept="image/*" capture="environment"></label><label class="btn ghost">⬆ Fazer upload<input class="hidden-file stop-evidence-input" data-evidence-type="${type}" type="file" accept="image/*"></label></div><div class="evidence-uploading muted" data-evidence-status="${type}" aria-live="polite"></div>`}</div>`};
  const hasLocation=hasStopEvidence(route,s,'stop_location'),hasDrum=hasStopEvidence(route,s,'drum'),hasRequiredEvidence=hasLocation&&(s.requires_pickup_address||hasDrum);
  return `<div class="card next-stop"><span class="eyebrow">Próxima parada • ${s.sequence}</span><h2>${esc(s.pev_name)}</h2><div class="next-stop-address">${addr}</div>${s.pickup_address?`<div class="stop-meta">Endereço solicitado · CEP ${esc(s.cep)}<br>Coordenadas aproximadas: ${esc(pickupCoords(s))}</div>`:''}${driverContactHtml(s)}<div class="info"><strong>Tipo de atendimento: ${esc(serviceTypeLabel[s.service_type||'collection'])}</strong></div>${s.exact_time?`<div class="warning"><strong>Horário específico: ${esc(s.exact_time)}</strong></div>`:''}<div class="driver-evidence-grid">${evidenceBox('stop_location','Foto do local','Obrigatória para comprovar o local da parada.')}${s.requires_pickup_address?'':evidenceBox('drum','Foto do tambor','Obrigatória para comprovar o tambor da parada.')}</div><div class="driver-actions"><button id="googleNav" ${missing?'disabled':''} class="btn blue">Google Maps</button><button id="wazeNav" ${missing?'disabled':''} class="btn secondary">Waze</button>${s.status==='pending'?'<button id="arriveStop" class="btn secondary full">Cheguei ao local</button>':''}<button id="completeStop" class="btn success full" ${hasRequiredEvidence?'':'disabled'}>✓ Finalizar parada</button><button id="failStop" class="btn danger" ${hasRequiredEvidence?'':'disabled'}>Não realizada</button><button id="recalcRoute" class="btn ghost">Recalcular restante</button></div></div>`;
}
function drawDriverRoute(r){
  const done=r.stops.filter(s=>['completed','failed','skipped'].includes(s.status)).length,total=r.stops.length,next=r.stops.find(s=>['pending','arrived'].includes(s.status)),pct=total?Math.round(done/total*100):0;
  if(r.status==='in_progress'&&next)startDriverLocationWatch(r.id);else stopDriverLocationWatch();
  $('#page').innerHTML=`<div class="driver-page"><div class="driver-hero"><span class="eyebrow">${statusLabel[r.status]}</span><h1>${esc(r.name)}</h1><p>${fmtDate(r.route_date)} • ${done} de ${total} paradas encerradas</p><div class="driver-progress"><span style="width:${pct}%"></span></div></div>${r.status==='released'?`<div class="card next-stop"><h2>Rota pronta</h2><p class="muted">Ao iniciar, registraremos data, hora e sua localização.</p><button id="startRoute" class="btn success wide">Iniciar rota</button></div>`:''}${r.status==='in_progress'&&next?driverNextStopHtml(next,r):''}${r.status==='in_progress'&&!next?driverProductionWaitingHtml(r):''}${r.status==='finished'?`<div class="card"><h2>Rota finalizada</h2><p class="muted">Encerramento automático concluído${r.finished_at?` • ${fmtDateTime(r.finished_at)}`:''}.</p></div>`:''}<div class="card driver-sequence-card"><h2>Sequência</h2><div class="timeline">${r.stops.map(s=>`<div class="timeline-item"><div class="timeline-dot ${s.status==='completed'?'done':s.status==='failed'?'bad':''}">${s.status==='completed'?'✓':s.status==='failed'?'!':s.sequence}</div><div><strong>${esc(s.pev_name)}</strong><div class="stop-meta">${esc(serviceTypeLabel[s.service_type||'collection'])}${s.collected_weight_kg?` • ${Number(s.collected_weight_kg).toLocaleString('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:2})} kg`:''}</div>${s.requires_pickup_address?`<div class="stop-meta">${s.pickup_address?esc([s.street,s.number,s.city,s.cep].filter(Boolean).join(', ')):'Sem endereço solicitado'}</div>`:''}${driverContactHtml(s,true)}</div><span class="badge ${s.status==='failed'?'failed':s.priority}">${s.status==='completed'?'Feita':s.status==='failed'?'Não feita':priorityLabel[s.priority]}</span></div>`).join('')}</div></div></div>`;
  if($('#startRoute'))$('#startRoute').onclick=async()=>{try{const pos=await getPosition();const updated=await api(`/api/routes/${r.id}/start`,{method:'POST',body:{...pos,local_time:localHHMM()}});toast(updated.schedule_warnings?.length?updated.schedule_warnings[0]:'Rota iniciada e sequência ajustada pelo horário atual.',updated.schedule_warnings?.length?'error':'success');drawDriverRoute(updated);}catch(e){toast(e.message,'error')}};
  const metaStop=r.stops.find(s=>s.requires_pickup_address);
  if(metaStop){
    const card=$('.driver-sequence-card');card.insertAdjacentHTML('beforeend',pickupHistoryMarkup());
    bindPickupHistory(card.querySelector('.pickup-history'),metaStop.pev_id);
  }
  if(next)bindDriverStopActions(r,next);
  installRouteReorder(r,$('#page'),updated=>drawDriverRoute(updated));
}
function bindDriverStopActions(route,next){
  if(!next)return;
  const fullAddress=[`${next.street}${next.number?`, ${next.number}`:''}`,next.district||'',`${next.city} - ${next.state}`,next.cep||'','Brasil'].filter(Boolean).join(', '),address=encodeURIComponent(fullAddress);
  if($('#googleNav'))$('#googleNav').onclick=()=>window.open(`https://www.google.com/maps/dir/?api=1&destination=${next.location_confirmed&&next.lat!=null&&next.lng!=null?`${next.lat},${next.lng}`:address}&travelmode=driving&dir_action=navigate`,'_blank');
  if($('#wazeNav'))$('#wazeNav').onclick=()=>window.open(`https://waze.com/ul?${next.location_confirmed&&next.lat!=null&&next.lng!=null?`ll=${next.lat},${next.lng}`:`q=${address}`}&navigate=yes`,'_blank');
  if($('#arriveStop'))$('#arriveStop').onclick=async()=>{try{const pos=await getPosition();drawDriverRoute(await api(`/api/stops/${next.id}/arrive`,{method:'POST',body:pos}));toast('Chegada registrada.','success')}catch(e){toast(e.message,'error')}};
  const sendEvidence=async(file,evidence_type)=>{const inputs=$$('.stop-evidence-input').filter(input=>input.dataset.evidenceType===evidence_type);try{inputs.forEach(input=>input.disabled=true);const label=document.querySelector(`[data-evidence-status="${evidence_type}"]`);if(label)label.textContent='Enviando foto...';const image_data=await imageFileToDataUrl(file);await api(`/api/stops/${next.id}/evidence`,{method:'POST',body:{image_data,evidence_type}});toast(evidence_type==='stop_location'?'Foto do local registrada.':'Foto do tambor registrada.','success');drawDriverRoute(await api(`/api/routes/${route.id}`));}catch(e){inputs.forEach(input=>input.disabled=false);toast(e.message,'error')}};
  $$('.stop-evidence-input').forEach(input=>input.onchange=()=>input.files?.[0]&&sendEvidence(input.files[0],input.dataset.evidenceType));
  if($('#completeStop'))$('#completeStop').onclick=async()=>{try{const pos=await getPosition();const updated=await api(`/api/stops/${next.id}/complete`,{method:'POST',body:{...pos,note:''}});const hasPendingStops=(updated.stops||[]).some(s=>['pending','arrived'].includes(s.status));toast(updated.status==='finished'?'Parada concluída. Rota finalizada automaticamente.':!hasPendingStops?'Parada concluída. Coletas liberadas para pesagem da Produção.':'Parada concluída.','success');drawDriverRoute(updated);}catch(e){toast(e.message,'error')}};
  if($('#failStop'))$('#failStop').onclick=()=>openFailModal(next,route);
  if($('#recalcRoute'))$('#recalcRoute').onclick=async()=>{try{const pos=await getPosition(true);const updated=await api(`/api/routes/${route.id}/recalculate`,{method:'POST',body:{...pos,local_time:localHHMM()}});drawDriverRoute(updated);toast(updated.schedule_warnings?.length?updated.schedule_warnings[0]:'Paradas restantes recalculadas respeitando os horários específicos.',updated.schedule_warnings?.length?'error':'success')}catch(e){toast(e.message,'error')}};
}
function openAdminResolveModal(stop,route,dlg){
  modal(`<form id="adminResolveForm" class="modal-box"><div class="modal-head"><div><span class="eyebrow">Administrador</span><h2>Resolver pendência</h2><p class="muted">${esc(stop.pev_name)}</p></div><button type="button" class="icon-btn modal-close">×</button></div><label class="field"><span>Resultado</span><select name="resolution"><option value="failed">Não realizada</option><option value="completed">Realizada</option></select></label><label class="field" style="margin-top:12px"><span>Motivo / observação</span><textarea name="note" required></textarea></label><div class="form-actions"><button type="button" class="btn ghost modal-close">Cancelar</button><button class="btn primary">Confirmar</button></div></form>`);
  $('#adminResolveForm').onsubmit=async e=>{e.preventDefault();try{const fd=Object.fromEntries(new FormData(e.target));await api(`/api/stops/${stop.id}/admin-resolve`,{method:'POST',body:{...fd,reason:fd.note}});$('#modal').close();if(dlg?.open)dlg.close();toast('Pendência resolvida pelo Administrador.','success');openRoute(route.id);}catch(err){toast(err.message,'error')}};
}
async function openRoute(id){
  try{const r=await api(`/api/routes/${id}`),canRelease=state.user.role==='admin'&&r.status==='draft',canDelete=state.user.role==='admin',pending=r.stops.filter(s=>['pending','arrived'].includes(s.status)),weight=(r.weighings||[]).reduce((a,w)=>a+Number(w.weight_kg||0),0),loc=r.last_location;
  const dlg=modal(`<div class="modal-box"><div class="modal-head"><div><span class="eyebrow">Rota #${r.id}</span><h2>${esc(r.name)}</h2><p class="muted">${fmtDate(r.route_date)} • ${esc(r.driver_name)}</p></div><button class="icon-btn modal-close">×</button></div><div class="summary-strip"><div class="summary-box"><span>Status</span><strong>${statusLabel[r.status]}</strong></div><div class="summary-box"><span>Paradas</span><strong>${r.stops.filter(s=>['completed','failed','skipped'].includes(s.status)).length}/${r.stops.length}</strong></div><div class="summary-box"><span>Peso coletado</span><strong>${weight.toLocaleString('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:2})} kg</strong></div></div>${loc?`<div class="info"><strong>Última posição do motorista:</strong> ${Number(loc.lat).toFixed(5)}, ${Number(loc.lng).toFixed(5)} • ${fmtDateTime(loc.recorded_at)}${loc.accuracy_m?` • precisão ~${Math.round(loc.accuracy_m)} m`:''}</div>`:''}<div class="route-preview">${r.stops.map(s=>`<div class="route-stop"><div class="stop-number">${s.sequence}</div><div><strong>${esc(s.pev_name)}</strong><div class="stop-meta">${esc(serviceTypeLabel[s.service_type||'collection'])}${s.collected_weight_kg?` • <strong>${Number(s.collected_weight_kg).toLocaleString('pt-BR',{minimumFractionDigits:2,maximumFractionDigits:2})} kg</strong>`:''}</div></div><div class="actions"><span class="badge ${s.status==='failed'?'failed':s.priority}">${s.status==='completed'?'Concluída':s.status==='failed'?'Não realizada':s.status==='arrived'?'No local':'Pendente'}</span>${state.user.role==='admin'&&['pending','arrived'].includes(s.status)&&r.status==='in_progress'?`<button class="btn danger small admin-resolve-stop" data-stop="${s.id}">Resolver pendência</button>`:''}</div></div>`).join('')}</div><div class="card route-monitor-card"><div class="route-monitor-head"><div><span class="eyebrow">Motorista → Administração</span><h3>Acompanhamento da rota</h3></div></div>${routeTimelineHtml(r)}</div><div class="form-actions"><button class="btn ghost modal-close">Fechar</button>${canDelete?'<button id="deleteRoute" class="btn danger">Excluir rota</button>':''}${canRelease?'<button id="releaseRoute" class="btn success">Liberar para motorista</button>':''}</div></div>`);
  installRouteReorder(r,$('#modalContent'),updated=>{dlg.close();openRoute(updated.id);});
  $$('.admin-resolve-stop').forEach(b=>b.onclick=()=>openAdminResolveModal(r.stops.find(s=>Number(s.id)===Number(b.dataset.stop)),r,dlg));
  if(canRelease)$('#releaseRoute').onclick=async()=>{try{await api(`/api/routes/${r.id}/release`,{method:'POST',body:{}});dlg.close();toast('Rota liberada.','success');go('routes')}catch(e){toast(e.message,'error')}};
  if(canDelete)$('#deleteRoute').onclick=async()=>{if(!confirm('Excluir definitivamente esta rota?'))return;const reason=prompt('Motivo da exclusão:')?.trim();if(!reason)return;try{await api(`/api/routes/${r.id}`,{method:'DELETE',body:{reason}});dlg.close();toast('Rota excluída.','success');go('routes')}catch(e){toast(e.message,'error')}};
  }catch(e){toast(e.message,'error')}
}

window.addEventListener('focus',()=>{if(state.user)sendPresenceHeartbeat();});
if ('serviceWorker' in navigator) window.addEventListener('load', () => navigator.serviceWorker.register('/service-worker.js').catch(()=>{}));
boot();
