// Шаг 1. Регистрация учётных записей стенда.
// Повторный запуск безопасен: уже существующая запись даёт 409, и это не ошибка.
import http from "k6/http";
import { check } from "k6";
import {
  API, PASSWORD, ADMIN_EMAIL, AGENTS, REQUESTERS, JSON_HEADERS, agentEmail, requesterEmail,
} from "./common.js";

export const options = { vus: 1, iterations: 1 };

function register(email, fullName) {
  const res = http.post(
    `${API}/auth/register`,
    JSON.stringify({ email, full_name: fullName, password: PASSWORD }),
    { headers: JSON_HEADERS },
  );
  check(res, { "зарегистрирован или уже был": (r) => r.status === 201 || r.status === 409 });
}

export default function () {
  register(ADMIN_EMAIL, "Администратор стенда");
  for (let i = 1; i <= AGENTS; i++) register(agentEmail(i), `Специалист ${i}`);
  for (let i = 1; i <= REQUESTERS; i++) register(requesterEmail(i), `Сотрудник ${i}`);
}
