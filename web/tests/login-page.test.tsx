/**
 * Вход в систему: access-токен остаётся в памяти, ошибка показывается текстом
 * сервера (SEC-06, SEC-09).
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { beforeEach, describe, expect, it } from 'vitest';

import { LoginPage } from '@/features/auth/login-page';
import { clearAccessToken, getAccessToken } from '@/lib/auth-store';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const PASSWORD = 'правильный-длинный-пароль';

beforeEach(() => {
  clearAccessToken();
});

describe('Экран входа', () => {
  it('сохраняет выданный access-токен в памяти', async () => {
    const user = userEvent.setup();
    server.use(
      http.post(`${API}/api/v1/auth/login`, () =>
        HttpResponse.json({
          access_token: 'issued-token',
          refresh_token: 'ignored-by-browser',
          token_type: 'bearer',
          expires_in: 900,
        }),
      ),
    );

    renderWithProviders(<LoginPage />);

    await user.type(await screen.findByLabelText('Email'), 'agent@example.com');
    await user.type(screen.getByLabelText('Пароль'), PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Войти' }));

    await waitFor(() => {
      expect(getAccessToken()).toBe('issued-token');
    });
  });

  it('показывает формулировку сервера, не раскрывающую существование записи', async () => {
    const user = userEvent.setup();
    server.use(
      http.post(`${API}/api/v1/auth/login`, () =>
        HttpResponse.json(
          {
            type: 'https://helpdesk.example/problems/unauthenticated',
            title: 'Требуется аутентификация',
            status: 401,
            detail: 'Неверный email или пароль',
            instance: '/api/v1/auth/login',
          },
          { status: 401, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );

    renderWithProviders(<LoginPage />);

    await user.type(await screen.findByLabelText('Email'), 'nobody@example.com');
    await user.type(screen.getByLabelText('Пароль'), PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Войти' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Неверный email или пароль');
    expect(getAccessToken()).toBeNull();
  });

  it('не отправляет запрос при некорректном email', async () => {
    const user = userEvent.setup();
    let calls = 0;
    server.use(
      http.post(`${API}/api/v1/auth/login`, () => {
        calls += 1;
        return new HttpResponse(null, { status: 500 });
      }),
    );

    renderWithProviders(<LoginPage />);

    await user.type(await screen.findByLabelText('Email'), 'не-почта');
    await user.type(screen.getByLabelText('Пароль'), PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Войти' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Введите корректный email');
    expect(calls).toBe(0);
  });
});
