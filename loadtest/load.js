// Шаг 3. Нагрузочный тест.
//
// Три фазы идут одна за другой:
//   1. workload — рабочий день: 40 заявителей и 10 специалистов с паузами на чтение;
//   2. capacity — проверка требования «не менее 100 запросов в секунду» постоянным
//      потоком запросов на чтение без пауз;
//   3. stress  — поток растёт до 400 запросов в секунду, чтобы найти предел стенда.
// Пороги (thresholds) — это нефункциональные требования из главы 1, таблица 1.6.
import http from "k6/http";
import { check, sleep } from "k6";
import {
  API, ADMIN_EMAIL, AGENTS, REQUESTERS, SUBJECTS, BODIES,
  agentEmail, requesterEmail, auth, login, pick,
} from "./common.js";

const HOLD = __ENV.HOLD || "5m";

// PHASES=capacity,stress — запустить только часть фаз (например, для замера
// пропускной способности при разном числе реплик). По умолчанию — все три.
const PHASES = (__ENV.PHASES || "workload,capacity,stress").split(",");
const pickPhases = (all) =>
  Object.fromEntries(Object.entries(all).filter(([, s]) => PHASES.includes(s.tags.phase)));

export const options = {
  setupTimeout: "5m",
  // При нескольких репликах имя сервиса разрешается в несколько адресов: обходим их по кругу.
  dns: { ttl: "1s", select: "roundRobin", policy: "preferIPv4" },
  scenarios: pickPhases({
    requesters: {
      executor: "ramping-vus",
      exec: "requester",
      stages: [
        { duration: "1m", target: REQUESTERS },
        { duration: HOLD, target: REQUESTERS },
        { duration: "30s", target: 0 },
      ],
      tags: { phase: "workload" },
    },
    agents: {
      executor: "ramping-vus",
      exec: "agent",
      stages: [
        { duration: "1m", target: AGENTS },
        { duration: HOLD, target: AGENTS },
        { duration: "30s", target: 0 },
      ],
      tags: { phase: "workload" },
    },
    capacity: {
      executor: "constant-arrival-rate",
      exec: "readOnly",
      rate: 100,
      timeUnit: "1s",
      duration: "2m",
      preAllocatedVUs: 50,
      maxVUs: 300,
      startTime: __ENV.CAPACITY_START || "7m",
      tags: { phase: "capacity" },
    },
    stress: {
      executor: "ramping-arrival-rate",
      exec: "readOnly",
      startRate: Number(__ENV.STRESS_FROM || 100),
      timeUnit: "1s",
      preAllocatedVUs: 100,
      maxVUs: 600,
      // Линейный рост потока от STRESS_FROM до STRESS_TO за три минуты.
      stages: [{ duration: "3m", target: Number(__ENV.STRESS_TO || 400) }],
      startTime: __ENV.STRESS_START || "9m15s",
      tags: { phase: "stress" },
    },
  }),
  thresholds: {
    // НФТ: 95-й перцентиль чтения не более 300 мс при 50 одновременных пользователях.
    "http_req_duration{phase:workload,type:read}": ["p(95)<300"],
    "http_req_duration{phase:workload,type:write}": ["p(95)<500"],
    // НФТ: не менее 100 запросов в секунду без нарушения требования ко времени отклика.
    "http_req_duration{phase:capacity}": ["p(95)<300"],
    "dropped_iterations{phase:capacity}": ["count<100"],
    "http_req_failed{phase:workload}": ["rate<0.01"],
    "http_req_failed{phase:capacity}": ["rate<0.01"],
  },
  summaryTrendStats: ["avg", "min", "med", "p(90)", "p(95)", "p(99)", "max"],
};

// Вход выполняется один раз до начала нагрузки: Argon2 намеренно медленный, и
// сотни входов посреди теста мерили бы хэширование паролей, а не работу с заявками.
export function setup() {
  const requesters = [];
  for (let i = 1; i <= REQUESTERS; i++) requesters.push(login(requesterEmail(i)));
  const agents = [];
  for (let i = 1; i <= AGENTS; i++) agents.push(login(agentEmail(i)));
  agents.push(login(ADMIN_EMAIL));
  const page = http.get(`${API}/tickets/?limit=200`, auth(agents[0])).json();
  const ids = page.items.map((t) => t.id);
  const statuses = http.get(`${API}/statuses/`, auth(agents[0])).json();
  const statusId = (code) => statuses.find((s) => s.code === code).id;
  console.log(`в базе заявок: ${page.total}`);
  return {
    requesters, agents, ids, total: page.total,
    inProgress: statusId("in_progress"),
  };
}

function get(url, token, name) {
  const res = http.get(url, auth(token, { tags: { name, type: "read" } }));
  check(res, { [`${name}: 200`]: (r) => r.status === 200 });
  return res;
}

function think() {
  sleep(1 + Math.random() * 2);
}

// Заявитель: смотрит свои заявки, открывает одну, иногда пишет новую или отвечает.
export function requester(data) {
  const token = data.requesters[(__VU - 1) % data.requesters.length];
  const list = get(`${API}/tickets/?limit=20`, token, "GET /tickets");
  think();
  const own = list.status === 200 ? list.json("items") : [];
  if (own.length > 0) {
    const t = pick(own);
    get(`${API}/tickets/${t.id}`, token, "GET /tickets/{id}");
    get(`${API}/tickets/${t.id}/comments`, token, "GET /tickets/{id}/comments");
    think();
    if (Math.random() < 0.15) {
      const res = http.post(
        `${API}/tickets/${t.id}/comments`,
        JSON.stringify({ body: "Уточнение: проблема повторилась после обеда." }),
        auth(token, { tags: { name: "POST /tickets/{id}/comments", type: "write" } }),
      );
      check(res, { "комментарий добавлен": (r) => r.status === 201 });
    }
  }
  if (Math.random() < 0.2) {
    const res = http.post(
      `${API}/tickets/`,
      JSON.stringify({ subject: pick(SUBJECTS), body: pick(BODIES), priority_id: 2 }),
      auth(token, { tags: { name: "POST /tickets", type: "write" } }),
    );
    check(res, { "заявка создана": (r) => r.status === 201 });
  }
  think();
}

// Специалист: очередь с фильтрами и поиском, карточка, переписка, смена статуса.
export function agent(data) {
  const token = data.agents[(__VU - 1) % data.agents.length];
  const words = ["принтер", "1С", "VPN", "почта", "пароль", "портал"];
  get(`${API}/tickets/?limit=50&status_id=1`, token, "GET /tickets?status");
  think();
  get(`${API}/tickets/?limit=50&q=${encodeURIComponent(pick(words))}`, token, "GET /tickets?q");
  think();
  const id = pick(data.ids);
  get(`${API}/tickets/${id}`, token, "GET /tickets/{id}");
  get(`${API}/tickets/${id}/comments`, token, "GET /tickets/{id}/comments");
  think();
  const r = Math.random();
  if (r < 0.3) {
    const res = http.post(
      `${API}/tickets/${id}/comments`,
      JSON.stringify({ body: "Принято в работу, проверяю.", is_internal: Math.random() < 0.5 }),
      auth(token, { tags: { name: "POST /tickets/{id}/comments", type: "write" } }),
    );
    check(res, { "комментарий добавлен": (x) => x.status === 201 });
  } else if (r < 0.4) {
    // Переход может быть недопустим для текущего статуса заявки — 409 здесь ожидаем.
    const res = http.patch(
      `${API}/tickets/${id}/status`,
      JSON.stringify({ status_id: data.inProgress }),
      auth(token, {
        tags: { name: "PATCH /tickets/{id}/status", type: "write" },
        responseCallback: http.expectedStatuses(200, 409),
      }),
    );
    check(res, { "статус обработан": (x) => x.status === 200 || x.status === 409 });
  }
  think();
}

// Поток чтения без пауз: список очереди, поиск и карточка в равных долях.
export function readOnly(data) {
  const token = data.agents[(__VU - 1) % data.agents.length];
  const r = Math.random();
  if (r < 0.34) get(`${API}/tickets/?limit=50`, token, "GET /tickets");
  else if (r < 0.67) get(`${API}/tickets/?limit=50&q=VPN`, token, "GET /tickets?q");
  else get(`${API}/tickets/${pick(data.ids)}`, token, "GET /tickets/{id}");
}

export function handleSummary(data) {
  const out = __ENV.RESULTS_DIR || "loadtest/results";
  return {
    [`${out}/summary.json`]: JSON.stringify(data, null, 2),
    stdout: textSummary(data),
  };
}

function textSummary(data) {
  const m = data.metrics;
  const line = (k) => {
    const v = m[k];
    if (!v || !v.values) return `${k}: —`;
    const x = v.values;
    const ok = v.thresholds ? Object.values(v.thresholds).every((t) => t.ok) : null;
    const fmt = (n) => (n === undefined ? "—" : n.toFixed(1));
    if (x["p(95)"] !== undefined) {
      return `${k}: p50=${fmt(x.med)} p95=${fmt(x["p(95)"])} p99=${fmt(x["p(99)"])} max=${fmt(x.max)} мс ${ok === null ? "" : ok ? "[OK]" : "[FAIL]"}`;
    }
    return `${k}: ${JSON.stringify(x)} ${ok === null ? "" : ok ? "[OK]" : "[FAIL]"}`;
  };
  return Object.keys(m).filter((k) => k.includes("{") || k === "http_reqs" || k === "http_req_failed")
    .map(line).join("\n") + "\n";
}
