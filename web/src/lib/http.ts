/**
 * Единственная точка выхода в API.
 *
 * Через неё проходит каждый сгенерированный вызов (см. `orval.config.ts`,
 * `override.mutator`). Здесь решаются три задачи, которые иначе расползлись бы
 * по экранам: подстановка access-токена, прозрачное обновление сессии по
 * истечении токена и приведение ошибки к типу, понятному TanStack Query.
 */

import type { ProblemDetail } from '@/api/model';
import { apiPath } from '@/lib/api-paths';
import { clearAccessToken, getAccessToken, setAccessToken } from '@/lib/auth-store';

/**
 * Базовый URL API. Берётся из переменной сборки, а не из `localStorage`:
 * прежний фронтенд по умолчанию обращался к `http://localhost:8000`, то есть
 * развёрнутое на сервере приложение стучалось в машину пользователя (FE-03).
 */
const API_BASE = import.meta.env.VITE_API_BASE_URL ?? '';

const REFRESH_URL = apiPath('/api/v1/auth/refresh');

/** Пути, на которых обновлять сессию бессмысленно: они её и выдают. */
const SESSION_ENDPOINTS = [
  apiPath('/api/v1/auth/login'),
  apiPath('/api/v1/auth/register'),
  REFRESH_URL,
];

const HTTP_UNAUTHORIZED = 401;
const HTTP_NO_CONTENT = 204;

/**
 * Ошибка API в формате RFC 9457.
 *
 * Бэкенд отвечает `application/problem+json` на любую ошибку, поэтому у
 * интерфейса всегда есть человекочитаемый `detail`, а не «Ошибка 500».
 */
export class ApiError extends Error {
  readonly status: number;
  readonly problem: ProblemDetail | null;
  /** Ошибки полей: расширение RFC 9457, которое бэкенд добавляет к 422. */
  readonly fieldErrors: readonly ValidationIssue[];

  constructor(status: number, problem: ProblemDetail | null, fieldErrors: ValidationIssue[] = []) {
    super(problem?.detail ?? `Запрос завершился с кодом ${status}`);
    this.name = 'ApiError';
    this.status = status;
    this.problem = problem;
    this.fieldErrors = fieldErrors;
  }
}

/** Одна запись из расширения `errors` ответа 422. */
export interface ValidationIssue {
  loc: (string | number)[];
  msg: string;
  type: string;
}

interface ProblemBody extends ProblemDetail {
  errors?: ValidationIssue[];
}

function isProblemBody(value: unknown): value is ProblemBody {
  return typeof value === 'object' && value !== null && 'title' in value && 'status' in value;
}

/**
 * Обновление сессии, общее для всех параллельных запросов.
 *
 * Без этого десяток запросов, одновременно получивших 401, отправили бы десяток
 * обменов подряд. Второй из них предъявил бы уже обменянный refresh-токен, а
 * бэкенд считает это признаком кражи и закрывает сессию целиком (SEC-07) — то
 * есть пользователя выкидывало бы именно в момент штатного обновления.
 */
let refreshInFlight: Promise<boolean> | null = null;

async function refreshSession(): Promise<boolean> {
  // Запрос идёт мимо `apiFetch`: иначе его собственный 401 запустил бы
  // обновление ещё раз, и так по кругу.
  const response = await fetch(`${API_BASE}${REFRESH_URL}`, {
    method: 'POST',
    // Тело не передаётся: refresh-токен лежит в httpOnly-cookie, и скрипт его
    // не знает. Именно это и есть смысл SEC-09.
    credentials: 'include',
    headers: { Accept: 'application/json' },
  });

  if (!response.ok) {
    return false;
  }

  const body: unknown = await response.json();
  if (typeof body !== 'object' || body === null || !('access_token' in body)) {
    return false;
  }

  const { access_token: token } = body;
  if (typeof token !== 'string') {
    return false;
  }

  setAccessToken(token);
  return true;
}

function refreshOnce(): Promise<boolean> {
  refreshInFlight ??= refreshSession()
    .catch(() => false)
    .finally(() => {
      refreshInFlight = null;
    });
  return refreshInFlight;
}

function withAuth(options: RequestInit): RequestInit {
  const headers = new Headers(options.headers);
  headers.set('Accept', 'application/json');

  const token = getAccessToken();
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }

  if (options.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  return {
    ...options,
    headers,
    // Cookie сессии уезжает только на /api/v1/auth, но включать её приходится
    // здесь: обновление токена идёт тем же путём.
    credentials: 'include',
  };
}

async function toResult<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const problem = isProblemBody(body) ? body : null;
    throw new ApiError(response.status, problem, problem?.errors ?? []);
  }

  // 204 отдают удаление и выход: тела нет, и `response.json()` на нём падает.
  if (response.status === HTTP_NO_CONTENT) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

/**
 * Выполнить запрос к API.
 *
 * Мутатор сгенерированного клиента: сигнатура задана orval и меняться не должна.
 */
async function send(url: string, options: RequestInit): Promise<Response> {
  const response = await fetch(`${API_BASE}${url}`, withAuth(options));

  const isSessionEndpoint = SESSION_ENDPOINTS.some((path) => url.startsWith(path));
  if (response.status !== HTTP_UNAUTHORIZED || isSessionEndpoint) {
    return response;
  }

  // Access-токен истёк — обновляем сессию и повторяем запрос ровно один раз.
  if (await refreshOnce()) {
    return fetch(`${API_BASE}${url}`, withAuth(options));
  }

  clearAccessToken();
  return response;
}

export async function apiFetch<T>(url: string, options: RequestInit = {}): Promise<T> {
  return toResult<T>(await send(url, options));
}

/**
 * Скачать файл, отданный API.
 *
 * Обычной ссылкой этого не сделать: access-токен живёт в памяти (SEC-09), и
 * переход по `<a href>` ушёл бы без заголовка авторизации. Поэтому файл
 * забирается тем же путём, что и остальные запросы, а в загрузки браузера
 * попадает через временную ссылку на объект.
 */
export async function apiDownload(url: string, filename: string): Promise<void> {
  const response = await send(url, {});
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const problem = isProblemBody(body) ? body : null;
    throw new ApiError(response.status, problem, problem?.errors ?? []);
  }

  const href = URL.createObjectURL(await response.blob());
  try {
    const link = document.createElement('a');
    link.href = href;
    link.download = filename;
    link.click();
  } finally {
    // Объект живёт до перезагрузки страницы, а файл уже у браузера.
    URL.revokeObjectURL(href);
  }
}

/** Признак ошибки API — для сужения типа в обработчиках. */
export function isApiError(error: unknown): error is ApiError {
  return error instanceof ApiError;
}

export { API_BASE };
