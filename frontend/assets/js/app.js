// === Config ===
const API_BASE = localStorage.getItem("api_base") || "http://localhost:8000"

// === Storage ===
const storage = {
  get token() {
    return localStorage.getItem("access_token")
  },
  set token(v) {
    localStorage.setItem("access_token", v)
  },
  get profile() {
    try {
      return JSON.parse(localStorage.getItem("profile"))
    } catch {
      return null
    }
  },
  set profile(v) {
    localStorage.setItem("profile", JSON.stringify(v))
  },
  get roles() {
    try {
      return JSON.parse(localStorage.getItem("user_roles")) || []
    } catch {
      return []
    }
  },
  set roles(v) {
    localStorage.setItem("user_roles", JSON.stringify(v))
  },
  clear() {
    localStorage.removeItem("access_token")
    localStorage.removeItem("profile")
    localStorage.removeItem("user_roles")
  },
}

// === HTTP ===
async function apiFetch(path, opts = {}) {
  const url = path.startsWith("http") ? path : `${API_BASE}${path}`
  const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {})
  if (storage.token) headers["Authorization"] = `Bearer ${storage.token}`
  const res = await fetch(url, Object.assign({}, opts, { headers }))
  const isJson = res.headers.get("content-type")?.includes("application/json")
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`
    try {
      if (isJson) {
        const j = await res.json()
        if (j?.detail) msg += `: ${JSON.stringify(j.detail)}`
      }
    } catch {}
    throw new Error(msg)
  }
  if (res.status === 204) return null
  return isJson ? res.json() : res.text()
}

// === API ===
const Auth = {
  async login(email, password) {
    const data = await apiFetch("/api/v1/auth/login", { method: "POST", body: JSON.stringify({ email, password }) })
    storage.token = data.access_token
    try {
      const users = await Users.list()
      const me = users.find((u) => u.email.toLowerCase() === email.toLowerCase())
      if (me) {
        storage.profile = me
        try {
          const userRoles = await UserRoles.list(me.id)
          storage.roles = userRoles
        } catch (e) {
          console.warn("cannot fetch user roles:", e.message)
          storage.roles = []
        }
      }
    } catch (e) {
      console.warn("cannot fetch users after login:", e.message)
    }
    return data
  },
  logout() {
    storage.clear()
  },
}

const Users = {
  list: () => apiFetch("/api/v1/users/"),
  create: (payload) => apiFetch("/api/v1/users/", { method: "POST", body: JSON.stringify(payload) }),
}

const Tickets = {
  list: () => apiFetch("/api/v1/tickets/"),
  get: (id) => apiFetch(`/api/v1/tickets/${id}`),
  create: (payload) => apiFetch("/api/v1/tickets/", { method: "POST", body: JSON.stringify(payload) }),
  changeStatus: (id, { status_id, actor_id }) =>
    apiFetch(`/api/v1/tickets/${id}/status`, { method: "PATCH", body: JSON.stringify({ status_id, actor_id }) }),
}

const Statuses = {
  list: () => apiFetch("/api/v1/statuses/"),
  create: (payload) => apiFetch("/api/v1/statuses/", { method: "POST", body: JSON.stringify(payload) }),
  update: (id, payload) => apiFetch(`/api/v1/statuses/${id}`, { method: "PUT", body: JSON.stringify(payload) }),
  remove: (id) => apiFetch(`/api/v1/statuses/${id}`, { method: "DELETE" }),
}

const Comments = {
  list: (ticketId) => apiFetch(`/api/v1/tickets/${ticketId}/comments`),
  add: (ticketId, payload) =>
    apiFetch(`/api/v1/tickets/${ticketId}/comments`, { method: "POST", body: JSON.stringify(payload) }),
  remove: (commentId) => apiFetch(`/api/v1/comments/${commentId}`, { method: "DELETE" }),
}

const Notifications = {
  list: (status = null) =>
    apiFetch(status ? `/api/v1/notifications?status=${encodeURIComponent(status)}` : "/api/v1/notifications"),
}

const UserRoles = {
  list: (userId) => apiFetch(`/api/v1/users/${userId}/roles`),
  add: (userId, role_id) =>
    apiFetch(`/api/v1/users/${userId}/roles`, { method: "POST", body: JSON.stringify({ role_id }) }),
  remove: (userId, role_id) => apiFetch(`/api/v1/users/${userId}/roles/${role_id}`, { method: "DELETE" }),
}

// === UI helpers ===
function qs(sel) {
  return document.querySelector(sel)
}
function setText(id, val) {
  const el = document.getElementById(id)
  if (el) el.textContent = val
}
function formatDate(iso) {
  try {
    return new Date(iso).toLocaleString()
  } catch {
    return iso
  }
}
function badgeForStatusId(status_id) {
  const map = {
    1: ["new", "secondary"],
    2: ["in_progress", "primary"],
    3: ["pending", "warning"],
    4: ["resolved", "success"],
    5: ["closed", "dark"],
    6: ["blocked", "danger"], // не теряем blocked
  }
  const pair = map[status_id] || ["unknown", "secondary"]
  return `<span class="badge bg-${pair[1]} text-uppercase">${pair[0]}</span>`
}
function labelForPriorityId(id) {
  const map = { 1: "low", 2: "medium", 3: "high", 4: "critical" }
  return map[id] || `#${id}`
}

function hasRole(roleId) {
  const roles = storage.roles
  return roles.some((r) => r.role_id === roleId)
}

function isAdmin() {
  return hasRole(1)
}

function isAgent() {
  return hasRole(2)
}

function isRegularUser() {
  return hasRole(3) && !isAdmin() && !isAgent()
}

function renderNavbarAuth() {
  const navRight = qs("#nav-right")
  if (!navRight) return

  const prof = storage.profile
  if (storage.token && prof) {
    navRight.innerHTML = `
      <span class="me-2 text-muted">Привет, ${prof.full_name}</span>
      <button id="btn-logout" class="btn btn-outline-secondary btn-sm">Выйти</button>
    `
    qs("#btn-logout")?.addEventListener("click", () => {
      storage.clear()
      window.location.href = "/login.html"
    })

    applyRoleBasedNavigation()
  } else {
    navRight.innerHTML = `
      <a class="btn btn-outline-primary me-2" href="/login.html">Войти</a>
      <a class="btn btn-primary" href="/register.html">Регистрация</a>
    `
  }
}

function applyRoleBasedNavigation() {
  const navItems = document.querySelectorAll(".navbar-nav .nav-item")

  navItems.forEach((item) => {
    const link = item.querySelector(".nav-link")
    if (!link) return

    const href = link.getAttribute("href")

    // Regular users (role_id: 3) can only see Tickets and New Ticket
    if (isRegularUser()) {
      if (href === "/tickets.html" || href === "/ticket_new.html") {
        item.style.display = ""
      } else {
        item.style.display = "none"
      }
    }
    // Agents (role_id: 2) can see everything except user roles management
    else if (isAgent() && !isAdmin()) {
      if (href === "/user_roles.html") {
        item.style.display = "none"
      } else {
        item.style.display = ""
      }
    }
    // Admins (role_id: 1) can see everything
    else if (isAdmin()) {
      item.style.display = ""
    }
    // If no roles assigned, show only tickets and new ticket
    else {
      if (href === "/tickets.html" || href === "/ticket_new.html") {
        item.style.display = ""
      } else {
        item.style.display = "none"
      }
    }
  })
}

// === Pages ===
async function initIndex() {
  renderNavbarAuth()

  let allTickets = []
  let filteredTickets = []

  // Chart instances
  let priorityChart = null
  let statusChart = null
  let activityChart = null

  const dateRangeSelector = qs("#date-range")

  // Filter tickets by date range
  function filterByDateRange(tickets, range) {
    const now = new Date()
    const cutoff = new Date()

    switch (range) {
      case "today":
        cutoff.setHours(0, 0, 0, 0)
        break
      case "week":
        cutoff.setDate(now.getDate() - 7)
        break
      case "month":
        cutoff.setMonth(now.getMonth() - 1)
        break
      case "all":
      default:
        return tickets
    }

    return tickets.filter((t) => new Date(t.created_at) >= cutoff)
  }

  // Create priority distribution chart
  function createPriorityChart(tickets) {
    const ctx = document.getElementById("priorityChart")
    if (!ctx) return

    const priorityCounts = { 1: 0, 2: 0, 3: 0, 4: 0 }
    tickets.forEach((t) => {
      if (priorityCounts[t.priority_id] !== undefined) {
        priorityCounts[t.priority_id]++
      }
    })

    if (priorityChart) priorityChart.destroy()

    priorityChart = new window.Chart(ctx, {
      type: "doughnut",
      data: {
        labels: ["Low", "Medium", "High", "Critical"],
        datasets: [
          {
            data: [priorityCounts[1], priorityCounts[2], priorityCounts[3], priorityCounts[4]],
            backgroundColor: ["#10b981", "#3b82f6", "#f59e0b", "#ef4444"],
            borderWidth: 2,
            borderColor: "#fff",
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: true,
        plugins: {
          legend: { position: "bottom" },
        },
      },
    })
  }

  // Create status distribution chart
  function createStatusChart(tickets) {
    const ctx = document.getElementById("statusChart")
    if (!ctx) return

    const statusCounts = {}
    const statusLabels = {
      1: "Новые",
      2: "В работе",
      3: "Ожидание",
      4: "Решено",
      5: "Закрыто",
      6: "Заблокировано",
    }

    tickets.forEach((t) => {
      statusCounts[t.status_id] = (statusCounts[t.status_id] || 0) + 1
    })

    const labels = Object.keys(statusCounts).map((id) => statusLabels[id] || `Status ${id}`)
    const data = Object.values(statusCounts)
    const colors = ["#64748b", "#3b82f6", "#f59e0b", "#10b981", "#1f2937", "#ef4444"]

    if (statusChart) statusChart.destroy()

    statusChart = new window.Chart(ctx, {
      type: "pie",
      data: {
        labels,
        datasets: [
          {
            data,
            backgroundColor: colors.slice(0, data.length),
            borderWidth: 2,
            borderColor: "#fff",
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: true,
        plugins: {
          legend: { position: "bottom" },
        },
      },
    })
  }

  // Create activity timeline chart
  function createActivityChart(tickets) {
    const ctx = document.getElementById("activityChart")
    if (!ctx) return

    // Get last 7 days
    const days = []
    const counts = []

    for (let i = 6; i >= 0; i--) {
      const date = new Date()
      date.setDate(date.getDate() - i)
      date.setHours(0, 0, 0, 0)

      const nextDay = new Date(date)
      nextDay.setDate(nextDay.getDate() + 1)

      const dayLabel = date.toLocaleDateString("ru-RU", { weekday: "short", day: "numeric", month: "short" })
      const count = tickets.filter((t) => {
        const created = new Date(t.created_at)
        return created >= date && created < nextDay
      }).length

      days.push(dayLabel)
      counts.push(count)
    }

    if (activityChart) activityChart.destroy()

    activityChart = new window.Chart(ctx, {
      type: "line",
      data: {
        labels: days,
        datasets: [
          {
            label: "Создано тикетов",
            data: counts,
            borderColor: "#3b82f6",
            backgroundColor: "rgba(59, 130, 246, 0.1)",
            borderWidth: 3,
            fill: true,
            tension: 0.4,
            pointRadius: 5,
            pointHoverRadius: 7,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: true,
        plugins: {
          legend: { display: false },
        },
        scales: {
          y: {
            beginAtZero: true,
            ticks: { stepSize: 1 },
          },
        },
      },
    })
  }

  // Calculate and display metrics
  function updateMetrics(tickets) {
    // Average resolution time (for resolved tickets)
    const resolvedTickets = tickets.filter((t) => t.status_id === 4 || t.status_id === 5)

    if (resolvedTickets.length > 0) {
      let totalHours = 0
      resolvedTickets.forEach((t) => {
        const created = new Date(t.created_at)
        const now = new Date()
        const hours = (now - created) / (1000 * 60 * 60)
        totalHours += hours
      })
      const avgHours = Math.round(totalHours / resolvedTickets.length)
      setText("avg-resolution-time", avgHours)
    } else {
      setText("avg-resolution-time", "—")
    }

    // Resolved count
    setText("resolved-count", resolvedTickets.length)

    // Resolution rate
    const rate = tickets.length > 0 ? Math.round((resolvedTickets.length / tickets.length) * 100) : 0
    setText("resolution-rate", `${rate}%`)
  }

  // Display top categories
  function updateTopCategories(tickets) {
    const container = qs("#top-categories")
    if (!container) return

    const categoryCounts = {}
    tickets.forEach((t) => {
      if (t.category_id) {
        categoryCounts[t.category_id] = (categoryCounts[t.category_id] || 0) + 1
      }
    })

    const sorted = Object.entries(categoryCounts)
      .sort((a, b) => b[1] - a[1])
      .slice(0, 5)

    if (sorted.length === 0) {
      container.innerHTML = '<div class="text-muted text-center py-3">Нет данных о категориях</div>'
      return
    }

    container.innerHTML = sorted
      .map(
        ([catId, count]) => `
      <div class="list-group-item d-flex justify-content-between align-items-center">
        <span>Категория #${catId}</span>
        <span class="badge bg-primary rounded-pill">${count}</span>
      </div>
    `,
      )
      .join("")
  }

  // Display top requesters
  function updateTopRequesters(tickets) {
    const container = qs("#top-requesters")
    if (!container) return

    const requesterCounts = {}
    tickets.forEach((t) => {
      if (t.requester_id) {
        requesterCounts[t.requester_id] = (requesterCounts[t.requester_id] || 0) + 1
      }
    })

    const sorted = Object.entries(requesterCounts)
      .sort((a, b) => b[1] - a[1])
      .slice(0, 5)

    if (sorted.length === 0) {
      container.innerHTML = '<div class="text-muted text-center py-3">Нет данных</div>'
      return
    }

    container.innerHTML = sorted
      .map(
        ([userId, count]) => `
      <div class="list-group-item d-flex justify-content-between align-items-center">
        <span>Пользователь #${userId}</span>
        <span class="badge bg-secondary rounded-pill">${count}</span>
      </div>
    `,
      )
      .join("")
  }

  // Update all dashboard components
  function updateDashboard() {
    const range = dateRangeSelector?.value || "month"
    filteredTickets = filterByDateRange(allTickets, range)

    // Update basic stats
    setText("stat-total", filteredTickets.length)
    setText("stat-new", filteredTickets.filter((t) => t.status_id === 1).length)
    setText("stat-inprogress", filteredTickets.filter((t) => t.status_id === 2).length)
    setText("stat-overdue", 0)

    // Update charts
    createPriorityChart(filteredTickets)
    createStatusChart(filteredTickets)
    createActivityChart(filteredTickets)

    // Update metrics
    updateMetrics(filteredTickets)

    // Update top lists
    updateTopCategories(filteredTickets)
    updateTopRequesters(filteredTickets)

    // Update recent tickets table
    const tbody = qs("#recent-tickets")
    if (tbody) {
      tbody.innerHTML = filteredTickets
        .slice(0, 10)
        .map(
          (t) => `
        <tr>
          <td class="text-muted">#${t.id}</td>
          <td><a href="/ticket_view.html?id=${t.id}" class="link-offset-1">${t.subject}</a></td>
          <td>${badgeForStatusId(t.status_id)}</td>
          <td class="text-capitalize">${labelForPriorityId(t.priority_id)}</td>
          <td class="text-nowrap">${formatDate(t.created_at)}</td>
        </tr>`,
        )
        .join("")
    }
  }

  // Load data and initialize dashboard
  try {
    allTickets = await Tickets.list()
    updateDashboard()

    // Add event listener for date range changes
    dateRangeSelector?.addEventListener("change", updateDashboard)
  } catch (e) {
    console.error("Dashboard init error:", e)
  }
}

async function initTickets() {
  renderNavbarAuth()
  const tbody = qs("#tickets-body")
  const qInput = qs('input[name="q"]')
  const render = (list) => {
    tbody.innerHTML = list
      .map(
        (t) => `
      <tr>
        <td class="text-muted">#${t.id}</td>
        <td><a href="/ticket_view.html?id=${t.id}">${t.subject}</a></td>
        <td>${badgeForStatusId(t.status_id)}</td>
        <td class="text-capitalize">${labelForPriorityId(t.priority_id)}</td>
        <td class="text-nowrap">${formatDate(t.created_at)}</td>
      </tr>`,
      )
      .join("")
  }
  try {
    const items = await Tickets.list()
    render(items)
    qs("#filter-form")?.addEventListener("submit", (ev) => {
      ev.preventDefault()
      const qv = (qInput?.value || "").toLowerCase()
      const filtered = items.filter((t) => t.subject.toLowerCase().includes(qv) || t.body.toLowerCase().includes(qv))
      render(filtered)
    })
  } catch (e) {
    console.error(e)
  }
}

async function initTicketNew() {
  renderNavbarAuth()
  const form = qs("#new-ticket-form")
  if (!form) return

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault()
    try {
      const fd = new FormData(form)
      const me = storage.profile
      if (!me?.id) {
        alert("Требуется авторизация. Зайдите в систему.")
        window.location.href = "/login.html"
        return
      }

      const priorityRaw = fd.get("priority_id")
      const priorityId = priorityRaw ? Number(priorityRaw) : Number.NaN
      if (!Number.isInteger(priorityId) || priorityId < 1 || priorityId > 4) {
        alert("Выберите приоритет (low/medium/high/critical).")
        return
      }

      const payload = {
        subject: fd.get("subject"),
        body: fd.get("body"),
        requester_id: me.id,
        priority_id: priorityId,
        category_id: fd.get("category_id") ? Number(fd.get("category_id")) : null,
        sla_policy_id: fd.get("sla_policy_id") ? Number(fd.get("sla_policy_id")) : null,
      }

      const t = await Tickets.create(payload)
      window.location.href = `/ticket_view.html?id=${t.id}`
    } catch (e) {
      console.error("ticket create error", e)
      alert("Ошибка создания тикета: " + e.message)
    }
  })
}

async function initTicketView() {
  renderNavbarAuth()

  const params = new URLSearchParams(window.location.search)
  const id = params.get("id")
  if (!id) return

  const me = storage.profile || null

  const setTicketUI = (t) => {
    setText("tv-id", `#${t.id}`)
    setText("tv-subject", t.subject)
    qs("#tv-status").innerHTML = badgeForStatusId(t.status_id)
    setText("tv-priority", labelForPriorityId(t.priority_id))
    setText("tv-created", formatDate(t.created_at))
    qs("#tv-body").textContent = t.body
    setText("tv-requester", t.requester_id)
    setText("tv-category", t.category_id ?? "—")
    setText("tv-sla", t.sla_policy_id ?? "—")
  }

  const renderComments = (items) => {
    const list = qs("#comments-list")
    if (!list) return
    if (!items.length) {
      list.innerHTML = `<div class="list-group-item text-muted">Комментариев пока нет</div>`
      return
    }
    list.innerHTML = items
      .map(
        (c) => `
      <div class="list-group-item">
        <div class="d-flex justify-content-between align-items-start">
          <div>
            <div class="small text-muted">${formatDate(c.created_at)} • ${c.is_internal ? "внутренний" : "публичный"}</div>
            <div class="mt-1">${(c.body ?? "").replace(/</g, "&lt;").replace(/>/g, "&gt;")}</div>
          </div>
          ${me && me.id === c.author_id ? `<button class="btn btn-sm btn-outline-danger" data-action="del-comment" data-id="${c.id}">Удалить</button>` : ""}
        </div>
      </div>`,
      )
      .join("")
  }

  const renderHistory = (items) => {
    const list = qs("#history-list")
    if (!list) return
    if (!items.length) {
      list.innerHTML = `<div class="list-group-item text-muted">История пуста</div>`
      return
    }
    list.innerHTML = items
      .map(
        (h) => `
      <div class="list-group-item small">
        <div><strong>${formatDate(h.created_at)}</strong> — ${h.field}: ${h.old_value ?? "—"} → ${h.new_value ?? "—"}</div>
      </div>`,
      )
      .join("")
  }

  try {
    const t = await Tickets.get(id)
    setTicketUI(t)

    // кнопки статуса
    document.querySelectorAll('[data-action="set-status"]').forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!me?.id) {
          alert("Нужно войти.")
          window.location.href = "/login.html"
          return
        }
        const statusId = Number(btn.dataset.status)
        try {
          const updated = await Tickets.changeStatus(id, { status_id: statusId, actor_id: me.id })
          setTicketUI(updated)
          const hist = await apiFetch(`/api/v1/tickets/${id}/history`)
          renderHistory(hist)
        } catch (e) {
          alert("Не удалось сменить статус: " + e.message)
        }
      })
    })

    // комментарии
    const comments = await Comments.list(id)
    renderComments(comments)
    qs("#comments-list")?.addEventListener("click", async (ev) => {
      const el = ev.target.closest('[data-action="del-comment"]')
      if (!el) return
      if (!confirm("Удалить комментарий?")) return
      await Comments.remove(el.dataset.id)
      renderComments(await Comments.list(id))
    })
    qs("#comment-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault()
      if (!me?.id) {
        alert("Нужно войти.")
        window.location.href = "/login.html"
        return
      }
      const fd = new FormData(ev.currentTarget)
      const body = String(fd.get("body") || "").trim()
      const is_internal = !!fd.get("is_internal")
      if (!body) {
        alert("Введите текст")
        return
      }
      await Comments.add(id, { author_id: me.id, body, is_internal })
      ev.currentTarget.reset()
      renderComments(await Comments.list(id))
    })

    // история
    const hist = await apiFetch(`/api/v1/tickets/${id}/history`)
    renderHistory(hist)
  } catch (e) {
    console.error(e)
  }
}

async function initLogin() {
  renderNavbarAuth()
  const form = qs("#login-form")
  form?.addEventListener("submit", async (ev) => {
    ev.preventDefault()
    const email = qs('input[name="email"]').value.trim()
    const password = qs('input[name="password"]').value
    try {
      await Auth.login(email, password)
      window.location.href = "/index.html"
    } catch (e) {
      alert("Не удалось войти: " + e.message)
    }
  })
}

async function initRegister() {
  renderNavbarAuth()
  const form = qs("#register-form")
  form?.addEventListener("submit", async (ev) => {
    ev.preventDefault()
    const full_name = qs('input[name="full_name"]').value.trim()
    const email = qs('input[name="email"]').value.trim()
    const password = qs('input[name="password"]').value
    try {
      const u = await Users.create({ full_name, email, password })
      storage.profile = u
      await Auth.login(email, password)
      window.location.href = "/index.html"
    } catch (e) {
      alert("Не удалось зарегистрировать: " + e.message)
    }
  })
}

async function initStatuses() {
  renderNavbarAuth()
  const tbody = qs("#statuses-body")
  const form = qs("#status-form")

  const render = (items) => {
    tbody.innerHTML = items
      .map(
        (s) => `
      <tr>
        <td>${s.id}</td><td>${s.code}</td><td>${s.name}</td>
        <td class="text-end">
          <button class="btn btn-sm btn-outline-primary" data-edit="${s.id}">Изм.</button>
          <button class="btn btn-sm btn-outline-danger ms-1" data-del="${s.id}">Удалить</button>
        </td>
      </tr>`,
      )
      .join("")
  }

  let data = await Statuses.list()
  render(data)

  form?.addEventListener("submit", async (ev) => {
    ev.preventDefault()
    const fd = new FormData(form)
    const code = String(fd.get("code") || "").trim()
    const name = String(fd.get("name") || "").trim()
    if (!code || !name) return alert("Заполните поля")
    await Statuses.create({ code, name })
    form.reset()
    data = await Statuses.list()
    render(data)
  })

  tbody?.addEventListener("click", async (ev) => {
    const del = ev.target.closest("[data-del]")
    const edit = ev.target.closest("[data-edit]")
    if (del) {
      if (!confirm("Удалить статус?")) return
      await Statuses.remove(del.dataset.del)
      data = await Statuses.list()
      render(data)
    }
    if (edit) {
      const id = edit.dataset.edit
      const s = data.find((x) => String(x.id) === String(id))
      if (!s) return
      const name = prompt("Новое имя:", s.name)
      if (!name) return
      await Statuses.update(id, { code: s.code, name })
      data = await Statuses.list()
      render(data)
    }
  })
}

async function initNotifications() {
  renderNavbarAuth()
  const sel = qs("#nf-status")
  const tbody = qs("#nf-body")

  async function load() {
    const status = sel?.value || ""
    const items = await Notifications.list(status || null)
    tbody.innerHTML = items
      .map(
        (n) => `
      <tr>
        <td>${n.id}</td>
        <td>${n.ticket_id ?? "—"}</td>
        <td>${n.channel}</td>
        <td><code class="small">${(n.payload || "").slice(0, 120)}</code></td>
        <td>${n.status}</td>
        <td>${n.error ?? "—"}</td>
        <td class="text-nowrap">${formatDate(n.created_at)}</td>
      </tr>`,
      )
      .join("")
  }
  sel?.addEventListener("change", load)
  load()
}

async function initUserRoles() {
  renderNavbarAuth()
  const usersSel = qs("#ur-user")
  const rolesSel = qs("#ur-role")
  const tbody = qs("#ur-body")
  const addBtn = qs("#ur-add")

  const users = await Users.list()
  usersSel.innerHTML = users.map((u) => `<option value="${u.id}">${u.full_name} — ${u.email}</option>`).join("")

  async function loadRoles() {
    const uid = usersSel.value
    const list = await UserRoles.list(uid)
    tbody.innerHTML = list
      .map(
        (r) => `
      <tr>
        <td>${uid}</td><td>${r.role_id}</td>
        <td class="text-end"><button class="btn btn-sm btn-outline-danger" data-del="${r.role_id}">Удалить</button></td>
      </tr>`,
      )
      .join("")
  }

  usersSel.addEventListener("change", loadRoles)
  addBtn?.addEventListener("click", async () => {
    const uid = usersSel.value
    const rid = Number(rolesSel.value)
    await UserRoles.add(uid, rid)
    await loadRoles()
  })
  tbody?.addEventListener("click", async (ev) => {
    const del = ev.target.closest("[data-del]")
    if (!del) return
    await UserRoles.remove(usersSel.value, del.dataset.del)
    await loadRoles()
  })

  loadRoles()
}

// Router
window.addEventListener("DOMContentLoaded", () => {
  const page = document.body.dataset.page
  if (page === "index") initIndex()
  if (page === "tickets") initTickets()
  if (page === "ticket_new") initTicketNew()
  if (page === "ticket_view") initTicketView()
  if (page === "login") initLogin()
  if (page === "register") initRegister()
  if (page === "statuses") initStatuses()
  if (page === "notifications") initNotifications()
  if (page === "user_roles") initUserRoles()
})
