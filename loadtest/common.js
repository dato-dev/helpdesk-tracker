// Общие настройки и вспомогательные функции нагрузочных сценариев.
import http from "k6/http";
import { check, fail } from "k6";

export const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
export const API = `${BASE_URL}/api/v1`;

// Тестовые учётные записи существуют только на стенде нагрузки.
// Пароль задаётся переменной окружения, чтобы не хранить его в коде.
export const PASSWORD = __ENV.LOADTEST_PASSWORD || "loadtest-Passw0rd-stand";
export const ADMIN_EMAIL = "loadtest-admin@example.com";
export const AGENTS = Number(__ENV.AGENTS || 10);
export const REQUESTERS = Number(__ENV.REQUESTERS || 40);

export const agentEmail = (i) => `loadtest-agent-${i}@example.com`;
export const requesterEmail = (i) => `loadtest-user-${i}@example.com`;

export const JSON_HEADERS = { "Content-Type": "application/json" };

export function auth(token, extra = {}) {
  return { headers: { Authorization: `Bearer ${token}`, ...JSON_HEADERS }, ...extra };
}

export function login(email) {
  const res = http.post(
    `${API}/auth/login`,
    JSON.stringify({ email, password: PASSWORD }),
    { headers: JSON_HEADERS, tags: { name: "POST /auth/login" } },
  );
  if (!check(res, { "вход выполнен": (r) => r.status === 200 })) {
    fail(`вход ${email} не удался: ${res.status} ${res.body}`);
  }
  return res.json("access_token");
}

export function pick(arr) {
  return arr[Math.floor(Math.random() * arr.length)];
}

// Темы и тексты, похожие на реальные обращения: поиск по ним работает как в жизни.
export const SUBJECTS = [
  "Не печатает принтер на третьем этаже",
  "Не открывается 1С после обновления",
  "Запрос доступа к папке «Договоры»",
  "Не приходит почта в Outlook",
  "Сломалась мышь, нужна замена",
  "VPN не подключается из дома",
  "Медленно работает CRM",
  "Нужна установка программы для сканирования",
  "Ошибка 502 на корпоративном портале",
  "Сброс пароля учётной записи",
  "Не работает телефон на рабочем месте",
  "Нет доступа к общему календарю",
];

export const BODIES = [
  "Проблема воспроизводится с утра, перезагрузка не помогла.",
  "Прошу помочь как можно скорее, стоит работа отдела.",
  "Ошибка появилась после вчерашнего обновления системы.",
  "Подробности могу рассказать по телефону, внутренний номер в профиле.",
];
