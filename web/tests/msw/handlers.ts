import { HttpResponse, http } from 'msw';

import type { MeOut, PageTicketOut, PriorityOut, StatusOut, TicketOut } from '@/api/model';

/** Ответы API по умолчанию. Отдельный тест переопределяет нужный обработчик. */

/** Тот же адрес, что и `VITE_API_BASE_URL` в конфигурации тестов. */
export const API = 'http://localhost:3000';

export const STATUSES: StatusOut[] = [
  { id: 1, code: 'new', name: 'Новый' },
  { id: 2, code: 'in_progress', name: 'В работе' },
  { id: 3, code: 'pending', name: 'Ожидает ответа' },
  { id: 4, code: 'resolved', name: 'Решён' },
  { id: 5, code: 'closed', name: 'Закрыт' },
];

export const PRIORITIES: PriorityOut[] = [
  { id: 1, code: 'low', weight: 10 },
  { id: 2, code: 'high', weight: 80 },
];

export const AGENT: MeOut = {
  id: '11111111-1111-1111-1111-111111111111',
  email: 'agent@example.com',
  full_name: 'Сотрудник Поддержки',
  is_active: true,
  roles: ['agent'],
};

export function makeTicket(overrides: Partial<TicketOut> = {}): TicketOut {
  return {
    id: 1,
    subject: 'Не печатает принтер',
    body: 'Он просто не печатает',
    status_id: 1,
    priority_id: 1,
    category_id: null,
    sla_policy_id: null,
    team_id: null,
    requester_id: AGENT.id,
    assignee_id: null,
    first_response_due_at: null,
    due_at: null,
    first_responded_at: null,
    first_response_breached_at: null,
    resolution_breached_at: null,
    created_at: '2026-01-01T10:00:00Z',
    updated_at: '2026-01-01T10:00:00Z',
    status: STATUSES[0],
    priority: PRIORITIES[0],
    category: null,
    sla_policy: null,
    team: null,
    requester: {
      id: AGENT.id,
      email: AGENT.email,
      full_name: AGENT.full_name,
      is_active: true,
    },
    assignee: null,
    ...overrides,
  };
}

export function makePage(items: TicketOut[]): PageTicketOut {
  return { items, total: items.length, limit: 20, offset: 0 };
}

export const handlers = [
  http.get(`${API}/api/v1/auth/me`, () => HttpResponse.json(AGENT)),
  // По умолчанию внешних провайдеров нет: экран входа тогда выглядит как
  // прежде, и остальные тесты про SSO ничего не знают.
  http.get(`${API}/api/v1/auth/sso/providers`, () => HttpResponse.json([])),
  http.get(`${API}/api/v1/statuses/`, () => HttpResponse.json(STATUSES)),
  http.get(`${API}/api/v1/priorities/`, () => HttpResponse.json(PRIORITIES)),
  http.get(`${API}/api/v1/categories/`, () => HttpResponse.json([])),
  http.get(`${API}/api/v1/sla-policies/`, () => HttpResponse.json([])),
  http.get(`${API}/api/v1/tickets/`, () => HttpResponse.json(makePage([makeTicket()]))),
];
