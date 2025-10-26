// === Config ===
const API_BASE = localStorage.getItem('api_base') || 'http://localhost:8000';

// === Storage ===
const storage = {
  get token() { return localStorage.getItem('access_token'); },
  set token(v) { localStorage.setItem('access_token', v); },
  get profile() { try { return JSON.parse(localStorage.getItem('profile')); } catch { return null; } },
  set profile(v) { localStorage.setItem('profile', JSON.stringify(v)); },
  clear() { localStorage.removeItem('access_token'); localStorage.removeItem('profile'); }
};

// === HTTP ===
async function apiFetch(path, opts = {}) {
  const url = path.startsWith('http') ? path : `${API_BASE}${path}`;
  const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
  if (storage.token) headers['Authorization'] = `Bearer ${storage.token}`;
  const res = await fetch(url, Object.assign({}, opts, { headers }));
  const isJson = res.headers.get('content-type')?.includes('application/json');
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { if (isJson) { const j = await res.json(); if (j?.detail) msg += `: ${JSON.stringify(j.detail)}`; } } catch {}
    throw new Error(msg);
  }
  if (res.status === 204) return null;
  return isJson ? res.json() : res.text();
}

// === API ===
const Auth = {
  async login(email, password) {
    const data = await apiFetch('/api/v1/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) });
    storage.token = data.access_token;
    try {
      const users = await Users.list();
      const me = users.find(u => u.email.toLowerCase() === email.toLowerCase());
      if (me) storage.profile = me;
    } catch (e) { console.warn('cannot fetch users after login:', e.message); }
    return data;
  },
  logout() { storage.clear(); }
};

const Users = {
  list: () => apiFetch('/api/v1/users/'),
  create: (payload) => apiFetch('/api/v1/users/', { method: 'POST', body: JSON.stringify(payload) }),
};

const Tickets = {
  list: () => apiFetch('/api/v1/tickets/'),
  get: (id) => apiFetch(`/api/v1/tickets/${id}`),
  create: (payload) => apiFetch('/api/v1/tickets/', { method: 'POST', body: JSON.stringify(payload) }),
};

function qs(sel) { return document.querySelector(sel); }
function setText(id, val) { const el = document.getElementById(id); if (el) el.textContent = val; }
function formatDate(iso) { try { return new Date(iso).toLocaleString(); } catch { return iso; } }
function badgeForStatusId(status_id) {
  const map = { 1: ['new','secondary'], 2: ['in_progress','primary'], 3: ['pending','warning'], 4: ['resolved','success'], 5: ['closed','dark'] };
  const pair = map[status_id] || ['unknown','secondary'];
  return `<span class="badge bg-${pair[1]} text-uppercase">${pair[0]}</span>`;
}
function labelForPriorityId(id) {
  const map = { 1:'low', 2:'medium', 3:'high', 4:'critical' };
  return map[id] || `#${id}`;
}

function renderNavbarAuth() {
  const navRight = qs('#nav-right');
  if (!navRight) return;
  const prof = storage.profile;
  if (storage.token && prof) {
    navRight.innerHTML = `
      <span class="me-2 text-muted">Привет, ${prof.full_name}</span>
      <button id="btn-logout" class="btn btn-outline-secondary btn-sm">Выйти</button>
    `;
    qs('#btn-logout')?.addEventListener('click', () => {
      storage.clear();
      window.location.href = '/login.html';
    });
  } else {
    navRight.innerHTML = `
      <a class="btn btn-outline-primary me-2" href="/login.html">Войти</a>
      <a class="btn btn-primary" href="/register.html">Регистрация</a>
    `;
  }
}

async function initIndex() {
  renderNavbarAuth();
  try {
    const items = await Tickets.list();
    setText('stat-total', items.length);
    setText('stat-new', items.filter(t => t.status_id === 1).length);
    setText('stat-inprogress', items.filter(t => t.status_id === 2).length);
    setText('stat-overdue', 0);
    const tbody = qs('#recent-tickets');
    if (tbody) {
      tbody.innerHTML = items.slice(0, 5).map(t => `
        <tr>
          <td class="text-muted">#${t.id}</td>
          <td><a href="/ticket_view.html?id=${t.id}" class="link-offset-1">${t.subject}</a></td>
          <td>${badgeForStatusId(t.status_id)}</td>
          <td class="text-capitalize">${labelForPriorityId(t.priority_id)}</td>
          <td class="text-nowrap">${formatDate(t.created_at)}</td>
        </tr>`).join('');
    }
  } catch (e) { console.error(e); }
}

async function initTickets() {
  renderNavbarAuth();
  const tbody = qs('#tickets-body');
  const qInput = qs('input[name="q"]');
  const render = (list) => {
    tbody.innerHTML = list.map(t => `
      <tr>
        <td class="text-muted">#${t.id}</td>
        <td><a href="/ticket_view.html?id=${t.id}">${t.subject}</a></td>
        <td>${badgeForStatusId(t.status_id)}</td>
        <td class="text-capitalize">${labelForPriorityId(t.priority_id)}</td>
        <td class="text-nowrap">${formatDate(t.created_at)}</td>
      </tr>`).join('');
  };
  try {
    let items = await Tickets.list();
    render(items);
    qs('#filter-form')?.addEventListener('submit', (ev) => {
      ev.preventDefault();
      const qv = (qInput?.value || '').toLowerCase();
      const filtered = items.filter(t => t.subject.toLowerCase().includes(qv) || t.body.toLowerCase().includes(qv));
      render(filtered);
    });
  } catch (e) { console.error(e); }
}

async function initTicketNew() {
  renderNavbarAuth();

  const form = document.querySelector('#new-ticket-form');
  if (!form) { console.warn('new-ticket-form not found'); return; }

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    try {
      const fd = new FormData(form);

      // 1) достаём профиль (requester_id)
      const me = storage.profile;
      if (!me || !me.id) {
        alert('Требуется авторизация. Выполните вход.');
        window.location.href = '/login.html';
        return;
      }

      // 2) читаем и валидируем приоритет
      const priorityRaw = fd.get('priority_id');
      const priorityId = priorityRaw ? Number(priorityRaw) : NaN;
      if (!Number.isInteger(priorityId) || priorityId < 1 || priorityId > 4) {
        alert('Выберите приоритет (low/medium/high/critical).');
        return;
      }

      // 3) формируем payload
      const payload = {
        subject: fd.get('subject'),
        body: fd.get('body'),
        requester_id: me.id,
        priority_id: priorityId,
        category_id: fd.get('category_id') ? Number(fd.get('category_id')) : null,
        sla_policy_id: fd.get('sla_policy_id') ? Number(fd.get('sla_policy_id')) : null,
      };

      console.log('POST /tickets payload', payload);
      const t = await Tickets.create(payload);
      window.location.href = `/ticket_view.html?id=${t.id}`;
    } catch (e) {
      console.error('ticket create error', e);
      alert('Ошибка создания тикета: ' + e.message);
    }
  });
}

async function initTicketView() {
  renderNavbarAuth();
  const params = new URLSearchParams(window.location.search);
  const id = params.get('id');
  if (!id) return;
  try {
    const t = await Tickets.get(id);
    setText('tv-id', `#${t.id}`);
    setText('tv-subject', t.subject);
    qs('#tv-status').innerHTML = badgeForStatusId(t.status_id);
    setText('tv-priority', labelForPriorityId(t.priority_id));
    setText('tv-created', formatDate(t.created_at));
    qs('#tv-body').textContent = t.body;
    setText('tv-requester', t.requester_id);
    setText('tv-category', t.category_id ?? '—');
    setText('tv-sla', t.sla_policy_id ?? '—');
  } catch (e) { console.error(e); }
}

async function initLogin() {
  renderNavbarAuth();
  const form = qs('#login-form');
  form?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const email = qs('input[name="email"]').value.trim();
    const password = qs('input[name="password"]').value;
    try {
      await Auth.login(email, password);
      window.location.href = '/index.html';
    } catch (e) {
      alert('Не удалось войти: ' + e.message);
    }
  });
}

async function initRegister() {
  renderNavbarAuth();
  const form = qs('#register-form');
  form?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const full_name = qs('input[name="full_name"]').value.trim();
    const email = qs('input[name="email"]').value.trim();
    const password = qs('input[name="password"]').value;
    try {
      const u = await Users.create({ full_name, email, password });
      storage.profile = u;
      await Auth.login(email, password);
      window.location.href = '/index.html';
    } catch (e) {
      alert('Не удалось зарегистрировать: ' + e.message);
    }
  });
}

// Router
window.addEventListener('DOMContentLoaded', () => {
  const page = document.body.dataset.page;
  if (page === 'index') initIndex();
  if (page === 'tickets') initTickets();
  if (page === 'ticket_new') initTicketNew();
  if (page === 'ticket_view') initTicketView();
  if (page === 'login') initLogin();
  if (page === 'register') initRegister();
});