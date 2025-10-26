const API_BASE = localStorage.getItem('api_base') || 'http://localhost:8000';

const storage = {
  get token() { return localStorage.getItem('access_token'); },
  set token(v) { localStorage.setItem('access_token', v); },
  clear() { localStorage.removeItem('access_token'); }
};

async function apiFetch(path, opts = {}) {
  const url = path.startsWith('http') ? path : `${API_BASE}${path}`;
  const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
  if (storage.token) headers['Authorization'] = `Bearer ${storage.token}`;
  const res = await fetch(url, Object.assign({}, opts, { headers }));
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  if (res.status === 204) return null;
  return res.json();
}

const Auth = {
  async login() {
    const data = await apiFetch('/api/v1/auth/login', { method: 'POST', body: '{}' });
    storage.token = data.access_token;
    return data;
  },
  logout() { storage.clear(); }
};

const Tickets = {
  list: () => apiFetch('/api/v1/tickets/'),
  get: (id) => apiFetch(`/api/v1/tickets/${id}`),
  create: (payload) => apiFetch('/api/v1/tickets/', { method: 'POST', body: JSON.stringify(payload) }),
};

function qs(sel) { return document.querySelector(sel); }
function qsa(sel) { return Array.from(document.querySelectorAll(sel)); }
function setText(id, val) { const el = document.getElementById(id); if (el) el.textContent = val; }
function badgeForStatus(status) {
  const map = { new: 'secondary', in_progress: 'primary', pending: 'warning', resolved: 'success', closed: 'dark' };
  const cls = map[status] || 'secondary';
  return `<span class="badge bg-${cls} badge-status">${status}</span>`;
}

function formatDate(iso) {
  try { return new Date(iso).toLocaleString(); } catch { return iso; }
}

async function initIndex() {
  try {
    const items = await Tickets.list();
    const total = items.length;
    const newCount = items.filter(t => t.status === 'new').length;
    setText('stat-new', newCount);
    setText('stat-inprogress', items.filter(t => t.status === 'in_progress').length);
    setText('stat-overdue', 0); // появится после SLA
    const tbody = qs('#recent-tickets');
    if (tbody) {
      tbody.innerHTML = items.slice(0, 5).map(t => `
        <tr>
          <td class="text-muted">#${t.id}</td>
          <td><a href="/ticket_view.html?id=${t.id}" class="link-offset-1">${t.subject}</a></td>
          <td>${badgeForStatus(t.status)}</td>
          <td>${t.priority}</td>
          <td class="text-nowrap">${formatDate(t.created_at)}</td>
        </tr>`).join('');
    }
    setText('stat-total', total);
  } catch (e) {
    console.error(e);
  }
}

async function initTickets() {
  const qInput = qs('input[name="q"]');
  const tbody = qs('#tickets-body');
  const render = (list) => {
    tbody.innerHTML = list.map(t => `
      <tr>
        <td class="text-muted">#${t.id}</td>
        <td><a href="/ticket_view.html?id=${t.id}">${t.subject}</a></td>
        <td>${badgeForStatus(t.status)}</td>
        <td class="text-capitalize">${t.priority}</td>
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
  const form = qs('#new-ticket-form');
  form?.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const fd = new FormData(form);
    const payload = {
      subject: fd.get('subject'),
      body: fd.get('body'),
      priority: fd.get('priority'),
      category: fd.get('category') || null
    };
    try {
      const t = await Tickets.create(payload);
      window.location.href = `/ticket_view.html?id=${t.id}`;
    } catch (e) {
      alert('Ошибка создания тикета: ' + e.message);
    }
  });
}

async function initTicketView() {
  const params = new URLSearchParams(window.location.search);
  const id = params.get('id');
  if (!id) return;
  try {
    const t = await Tickets.get(id);
    setText('tv-id', `#${t.id}`);
    setText('tv-subject', t.subject);
    qs('#tv-status').innerHTML = badgeForStatus(t.status);
    setText('tv-priority', t.priority);
    setText('tv-created', formatDate(t.created_at));
    qs('#tv-body').textContent = t.body;
  } catch (e) { console.error(e); }
}

async function initLogin() {
  const btn = qs('#login-btn');
  btn?.addEventListener('click', async () => {
    try { await Auth.login(); window.location.href = '/index.html'; }
    catch (e) { alert('Не удалось войти: ' + e.message); }
  });
}

// Роутинг по страницам
window.addEventListener('DOMContentLoaded', () => {
  const page = document.body.dataset.page;
  if (page === 'index') initIndex();
  if (page === 'tickets') initTickets();
  if (page === 'ticket_new') initTicketNew();
  if (page === 'ticket_view') initTicketView();
  if (page === 'login') initLogin();
});

const Auth = {
  async login(email, password) {
    const data = await apiFetch('/api/v1/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email, password })
    });
    storage.token = data.access_token;
    return data;
  }
};