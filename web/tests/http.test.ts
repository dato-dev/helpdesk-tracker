/**
 * SEC-09 и SEC-07: поведение единой точки выхода в API.
 *
 * Проверяется то, ради чего она существует: токен не хранится вне памяти,
 * истёкший access-токен обновляется прозрачно, а параллельные запросы делают
 * это ровно один раз — иначе второй обмен предъявил бы уже использованный
 * refresh-токен, и сервер закрыл бы сессию как украденную.
 */

import { HttpResponse, http } from 'msw';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError, apiFetch } from '@/lib/http';
import { clearAccessToken, getAccessToken, setAccessToken } from '@/lib/auth-store';

import { API } from './msw/handlers';
import { server } from './msw/server';

const PROBLEM_TYPE = 'application/problem+json';

beforeEach(() => {
  clearAccessToken();
});

afterEach(() => {
  clearAccessToken();
});

describe('apiFetch', () => {
  it('подставляет access-токен из памяти', async () => {
    setAccessToken('token-1');
    let seen: string | null = null;

    server.use(
      http.get(`${API}/api/v1/tickets/`, ({ request }) => {
        seen = request.headers.get('Authorization');
        return HttpResponse.json({ items: [], total: 0, limit: 20, offset: 0 });
      }),
    );

    await apiFetch('/api/v1/tickets/', { method: 'GET' });
    expect(seen).toBe('Bearer token-1');
  });

  it('приводит ответ об ошибке RFC 9457 к ApiError', async () => {
    server.use(
      http.get(`${API}/api/v1/tickets/1`, () =>
        HttpResponse.json(
          {
            type: 'https://helpdesk.example/problems/not-found',
            title: 'Объект не найден',
            status: 404,
            detail: 'Заявка не найдена',
            instance: '/api/v1/tickets/1',
          },
          { status: 404, headers: { 'Content-Type': PROBLEM_TYPE } },
        ),
      ),
    );

    const error = await apiFetch('/api/v1/tickets/1', { method: 'GET' }).catch(
      (reason: unknown) => reason,
    );

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(404);
    expect((error as ApiError).message).toBe('Заявка не найдена');
  });

  it('обновляет сессию по 401 и повторяет запрос', async () => {
    setAccessToken('expired-token');
    let attempts = 0;

    server.use(
      http.post(`${API}/api/v1/auth/refresh`, () =>
        HttpResponse.json({
          access_token: 'fresh-token',
          refresh_token: 'не-используется-браузером',
          token_type: 'bearer',
          expires_in: 900,
        }),
      ),
      http.get(`${API}/api/v1/tickets/`, ({ request }) => {
        attempts += 1;
        if (request.headers.get('Authorization') !== 'Bearer fresh-token') {
          return new HttpResponse(null, { status: 401 });
        }
        return HttpResponse.json({ items: [], total: 0, limit: 20, offset: 0 });
      }),
    );

    await apiFetch('/api/v1/tickets/', { method: 'GET' });

    expect(attempts).toBe(2);
    expect(getAccessToken()).toBe('fresh-token');
  });

  it('обновляет сессию один раз на пачку параллельных запросов (SEC-07)', async () => {
    setAccessToken('expired-token');
    let refreshCalls = 0;

    server.use(
      http.post(`${API}/api/v1/auth/refresh`, () => {
        refreshCalls += 1;
        return HttpResponse.json({
          access_token: 'fresh-token',
          refresh_token: 'не-используется-браузером',
          token_type: 'bearer',
          expires_in: 900,
        });
      }),
      http.get(`${API}/api/v1/tickets/`, ({ request }) =>
        request.headers.get('Authorization') === 'Bearer fresh-token'
          ? HttpResponse.json({ items: [], total: 0, limit: 20, offset: 0 })
          : new HttpResponse(null, { status: 401 }),
      ),
    );

    await Promise.all([
      apiFetch('/api/v1/tickets/', { method: 'GET' }),
      apiFetch('/api/v1/tickets/', { method: 'GET' }),
      apiFetch('/api/v1/tickets/', { method: 'GET' }),
    ]);

    expect(refreshCalls).toBe(1);
  });

  it('не пытается обновить сессию на самом входе', async () => {
    let refreshCalls = 0;

    server.use(
      http.post(`${API}/api/v1/auth/refresh`, () => {
        refreshCalls += 1;
        return new HttpResponse(null, { status: 401 });
      }),
      http.post(`${API}/api/v1/auth/login`, () =>
        HttpResponse.json(
          {
            type: 'https://helpdesk.example/problems/unauthenticated',
            title: 'Требуется аутентификация',
            status: 401,
            detail: 'Неверный email или пароль',
            instance: '/api/v1/auth/login',
          },
          { status: 401, headers: { 'Content-Type': PROBLEM_TYPE } },
        ),
      ),
    );

    await expect(
      apiFetch('/api/v1/auth/login', { method: 'POST', body: '{}' }),
    ).rejects.toBeInstanceOf(ApiError);
    expect(refreshCalls).toBe(0);
  });

  it('забывает токен, если обновление не удалось', async () => {
    setAccessToken('expired-token');

    server.use(
      http.post(`${API}/api/v1/auth/refresh`, () => new HttpResponse(null, { status: 401 })),
      http.get(`${API}/api/v1/tickets/`, () => new HttpResponse(null, { status: 401 })),
    );

    await expect(apiFetch('/api/v1/tickets/', { method: 'GET' })).rejects.toBeInstanceOf(ApiError);
    expect(getAccessToken()).toBeNull();
  });

  it('возвращает undefined на 204 без тела', async () => {
    server.use(http.delete(`${API}/api/v1/comments/1`, () => new HttpResponse(null, { status: 204 })));
    await expect(apiFetch('/api/v1/comments/1', { method: 'DELETE' })).resolves.toBeUndefined();
  });
});

describe('хранилище токена', () => {
  it('не пишет токен в хранилища браузера (SEC-09)', () => {
    // Подставляем хранилища слежения: тест должен упасть, если появится
    // «удобное» сохранение токена, чтобы переживать перезагрузку страницы.
    const writes: string[] = [];
    const spy = {
      getItem: () => null,
      setItem: (key: string, value: string) => {
        writes.push(`${key}=${value}`);
      },
      removeItem: () => undefined,
      key: () => null,
      clear: () => undefined,
      length: 0,
    };
    vi.stubGlobal('localStorage', spy);
    vi.stubGlobal('sessionStorage', spy);

    try {
      setAccessToken('secret-token');
      expect(getAccessToken()).toBe('secret-token');
      expect(writes).toHaveLength(0);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('теряет токен при перезагрузке: он живёт только в памяти', () => {
    setAccessToken('secret-token');
    clearAccessToken();
    expect(getAccessToken()).toBeNull();
  });
});
