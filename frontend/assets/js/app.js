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
  get:  (id) => apiFetch(`/api/v1/tickets/${id}`),
  create: (payload) => apiFetch('/api/v1/tickets/', { method: 'POST', body: JSON.stringify(payload) }),
  changeStatus: (id, {status_id, actor_id}) =>
    apiFetch(`/api/v1/tickets/${id}/status`, { method:'PATCH', body: JSON.stringify({ status_id, actor_id }) }),
};

const Statuses = {
  list: () => apiFetch('/api/v1/statuses/'),
  create: (payload) => apiFetch('/api/v1/statuses/', { method:'POST', body: JSON.stringify(payload) }),
  update: (id, payload) => apiFetch(`/api/v1/statuses/${id}`, { method:'PUT', body: JSON.stringify(payload) }),
  remove: (id) => apiFetch(`/api/v1/statuses/${id}`, { method:'DELETE' }),
};

const Comments = {
  list: (ticketId) => apiFetch(`/api/v1/tickets/${ticketId}/comments`),
  add:  (ticketId, payload) => apiFetch(`/api/v1/tickets/${ticketId}/comments`, { method:'POST', body: JSON.stringify(payload) }),
  remove: (commentId) => apiFetch(`/api/v1/comments/${commentId}`, { method:'DELETE' }),
};

const Notifications = {
  list: (status=null) => apiFetch(status ? `/api/v1/notifications?status=${encodeURIComponent(status)}` : '/api/v1/notifications'),
};

const UserRoles = {
  list: (userId) => apiFetch(`/api/v1/users/${userId}/roles`),
  add:  (userId, role_id) => apiFetch(`/api/v1/users/${userId}/roles`, { method:'POST', body: JSON.stringify({ role_id }) }),
  remove:(userId, role_id) => apiFetch(`/api/v1/users/${userId}/roles/${role_id}`, { method:'DELETE' }),
};

// === UI helpers ===
function qs(sel) { return document.querySelector(sel); }
function setText(id, val) { const el = document.getElementById(id); if (el) el.textContent = val; }
function formatDate(iso) { try { return new Date(iso).toLocaleString(); } catch { return iso; } }
function badgeForStatusId(status_id) {
  const map = {
    1: ['new','secondary'],
    2: ['in_progress','primary'],
    3: ['pending','warning'],
    4: ['resolved','success'],
    5: ['closed','dark'],
    6: ['blocked','danger'], // не теряем blocked
  };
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

// === Pages ===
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
  const form = qs('#new-ticket-form');
  if (!form) return;

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    try {
      const fd = new FormData(form);
      const me = storage.profile;
      if (!me?.id) { alert('Требуется авторизация. Зайдите в систему.'); window.location.href='/login.html'; return; }

      const priorityRaw = fd.get('priority_id');
      const priorityId = priorityRaw ? Number(priorityRaw) : NaN;
      if (!Number.isInteger(priorityId) || priorityId < 1 || priorityId > 4) {
        alert('Выберите приоритет (low/medium/high/critical).');
        return;
      }

      const payload = {
        subject: fd.get('subject'),
        body: fd.get('body'),
        requester_id: me.id,
        priority_id: priorityId,
        category_id: fd.get('category_id') ? Number(fd.get('category_id')) : null,
        sla_policy_id: fd.get('sla_policy_id') ? Number(fd.get('sla_policy_id')) : null,
      };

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

  const me = storage.profile || null;

  const setTicketUI = (t) => {
    setText('tv-id', `#${t.id}`);
    setText('tv-subject', t.subject);
    qs('#tv-status').innerHTML = badgeForStatusId(t.status_id);
    setText('tv-priority', labelForPriorityId(t.priority_id));
    setText('tv-created', formatDate(t.created_at));
    qs('#tv-body').textContent = t.body;
    setText('tv-requester', t.requester_id);
    setText('tv-category', t.category_id ?? '—');
    setText('tv-sla', t.sla_policy_id ?? '—');
  };

  const renderComments = (items) => {
    const list = qs('#comments-list');
    if (!list) return;
    if (!items.length) { list.innerHTML = `<div class="list-group-item text-muted">Комментариев пока нет</div>`; return; }
    list.innerHTML = items.map(c => `
      <div class="list-group-item">
        <div class="d-flex justify-content-between align-items-start">
          <div>
            <div class="small text-muted">${formatDate(c.created_at)} • ${c.is_internal ? 'внутренний' : 'публичный'}</div>
            <div class="mt-1">${(c.body ?? '').replace(/</g,'&lt;').replace(/>/g,'&gt;')}</div>
          </div>
          ${me && me.id === c.author_id ? `<button class="btn btn-sm btn-outline-danger" data-action="del-comment" data-id="${c.id}">Удалить</button>` : ''}
        </div>
      </div>`).join('');
  };

  const renderHistory = (items) => {
    const list = qs('#history-list');
    if (!list) return;
    if (!items.length) { list.innerHTML = `<div class="list-group-item text-muted">История пуста</div>`; return; }
    list.innerHTML = items.map(h => `
      <div class="list-group-item small">
        <div><strong>${formatDate(h.created_at)}</strong> — ${h.field}: ${h.old_value ?? '—'} → ${h.new_value ?? '—'}</div>
      </div>`).join('');
  };

  try {
    const t = await Tickets.get(id);
    setTicketUI(t);

    // кнопки статуса
    document.querySelectorAll('[data-action="set-status"]').forEach(btn => {
      btn.addEventListener('click', async () => {
        if (!me?.id) { alert('Нужно войти.'); window.location.href = '/login.html'; return; }
        const statusId = Number(btn.dataset.status);
        try {
          const updated = await Tickets.changeStatus(id, { status_id: statusId, actor_id: me.id });
          setTicketUI(updated);
          const hist = await apiFetch(`/api/v1/tickets/${id}/history`);
          renderHistory(hist);
        } catch (e) { alert('Не удалось сменить статус: ' + e.message); }
      });
    });

    // комментарии
    const comments = await Comments.list(id);
    renderComments(comments);
    qs('#comments-list')?.addEventListener('click', async (ev) => {
      const el = ev.target.closest('[data-action="del-comment"]'); if (!el) return;
      if (!confirm('Удалить комментарий?')) return;
      await Comments.remove(el.dataset.id);
      renderComments(await Comments.list(id));
    });
    qs('#comment-form')?.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (!me?.id) { alert('Нужно войти.'); window.location.href = '/login.html'; return; }
      const fd = new FormData(ev.currentTarget);
      const body = String(fd.get('body') || '').trim();
      const is_internal = !!fd.get('is_internal');
      if (!body) { alert('Введите текст'); return; }
      await Comments.add(id, { author_id: me.id, body, is_internal });
      ev.currentTarget.reset();
      renderComments(await Comments.list(id));
    });

    // история
    const hist = await apiFetch(`/api/v1/tickets/${id}/history`);
    renderHistory(hist);

  } catch (e) {
    console.error(e);
  }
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

async function initStatuses() {
  renderNavbarAuth();
  const tbody = qs('#statuses-body');
  const form = qs('#status-form');

  const render = (items) => {
    tbody.innerHTML = items.map(s => `
      <tr>
        <td>${s.id}</td><td>${s.code}</td><td>${s.name}</td>
        <td class="text-end">
          <button class="btn btn-sm btn-outline-primary" data-edit="${s.id}">Изм.</button>
          <button class="btn btn-sm btn-outline-danger ms-1" data-del="${s.id}">Удалить</button>
        </td>
      </tr>`).join('');
  };

  let data = await Statuses.list(); render(data);

  form?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const fd = new FormData(form);
    const code = String(fd.get('code')||'').trim();
    const name = String(fd.get('name')||'').trim();
    if (!code || !name) return alert('Заполните поля');
    await Statuses.create({ code, name });
    form.reset();
    data = await Statuses.list(); render(data);
  });

  tbody?.addEventListener('click', async (ev) => {
    const del = ev.target.closest('[data-del]'); const edit = ev.target.closest('[data-edit]');
    if (del) {
      if (!confirm('Удалить статус?')) return;
      await Statuses.remove(del.dataset.del);
      data = await Statuses.list(); render(data);
    }
    if (edit) {
      const id = edit.dataset.edit;
      const s = data.find(x => String(x.id) === String(id)); if (!s) return;
      const name = prompt('Новое имя:', s.name); if (!name) return;
      await Statuses.update(id, { code: s.code, name });
      data = await Statuses.list(); render(data);
    }
  });
}

async function initNotifications() {
  renderNavbarAuth();
  const sel = qs('#nf-status');
  const tbody = qs('#nf-body');

  async function load() {
    const status = sel?.value || '';
    const items = await Notifications.list(status || null);
    tbody.innerHTML = items.map(n => `
      <tr>
        <td>${n.id}</td>
        <td>${n.ticket_id ?? '—'}</td>
        <td>${n.channel}</td>
        <td><code class="small">${(n.payload||'').slice(0,120)}</code></td>
        <td>${n.status}</td>
        <td>${n.error ?? '—'}</td>
        <td class="text-nowrap">${formatDate(n.created_at)}</td>
      </tr>`).join('');
  }
  sel?.addEventListener('change', load);
  load();
}

async function initUserRoles() {
  renderNavbarAuth();
  const usersSel = qs('#ur-user'); const rolesSel = qs('#ur-role');
  const tbody = qs('#ur-body'); const addBtn = qs('#ur-add');

  const users = await Users.list();
  usersSel.innerHTML = users.map(u => `<option value="${u.id}">${u.full_name} — ${u.email}</option>`).join('');

  async function loadRoles() {
    const uid = usersSel.value;
    const list = await UserRoles.list(uid);
    tbody.innerHTML = list.map(r => `
      <tr>
        <td>${uid}</td><td>${r.role_id}</td>
        <td class="text-end"><button class="btn btn-sm btn-outline-danger" data-del="${r.role_id}">Удалить</button></td>
      </tr>`).join('');
  }

  usersSel.addEventListener('change', loadRoles);
  addBtn?.addEventListener('click', async () => {
    const uid = usersSel.value; const rid = Number(rolesSel.value);
    await UserRoles.add(uid, rid); await loadRoles();
  });
  tbody?.addEventListener('click', async (ev) => {
    const del = ev.target.closest('[data-del]'); if (!del) return;
    await UserRoles.remove(usersSel.value, del.dataset.del); await loadRoles();
  });

  loadRoles();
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
  if (page === 'statuses') initStatuses();
  if (page === 'notifications') initNotifications();
  if (page === 'user_roles') initUserRoles();
});
