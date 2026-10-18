// Шаг 2. Наполнение базы: роли специалистам и архив заявок.
// Запускается после того, как run.sh выдал роль admin учётной записи администратора.
import http from "k6/http";
import { check } from "k6";
import {
  API, ADMIN_EMAIL, AGENTS, REQUESTERS, SUBJECTS, BODIES,
  agentEmail, requesterEmail, auth, login, pick,
} from "./common.js";

const TICKETS = Number(__ENV.SEED_TICKETS || 5000);

export const options = {
  scenarios: {
    roles: { executor: "shared-iterations", vus: 1, iterations: 1, exec: "grantRoles" },
    tickets: {
      executor: "shared-iterations",
      vus: 20,
      iterations: TICKETS,
      maxDuration: "30m",
      exec: "createTicket",
      startTime: "5s",
    },
  },
};

export function grantRoles() {
  const admin = login(ADMIN_EMAIL);
  const roles = http.get(`${API}/roles/`, auth(admin)).json();
  const agentRole = roles.find((r) => r.name === "agent");
  const users = http.get(`${API}/users/?limit=200`, auth(admin)).json("items");
  for (let i = 1; i <= AGENTS; i++) {
    const u = users.find((x) => x.email === agentEmail(i));
    const res = http.post(
      `${API}/users/${u.id}/roles`, JSON.stringify({ role_id: agentRole.id }), auth(admin),
    );
    check(res, { "роль agent выдана": (r) => r.status < 300 || r.status === 409 });
  }
}

const tokens = {};
export function createTicket() {
  const n = ((__VU - 1) % REQUESTERS) + 1;
  if (!tokens[n]) tokens[n] = login(requesterEmail(n));
  const res = http.post(
    `${API}/tickets/`,
    JSON.stringify({
      subject: `${pick(SUBJECTS)} (#${__ITER})`,
      body: pick(BODIES),
      priority_id: 1 + Math.floor(Math.random() * 4),
    }),
    auth(tokens[n]),
  );
  check(res, { "заявка создана": (r) => r.status === 201 });
}
