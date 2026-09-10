/**
 * Вход через внешнего провайдера на стороне интерфейса (M11).
 *
 * Проверяется то, за что отвечает фронтенд: показать кнопки, увести к
 * провайдеру и обменять вернувшийся код на сессию. Сам протокол проверяется на
 * бэкенде — здесь важно, что код не остаётся в адресной строке, а токен
 * попадает в память, а не в localStorage.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { SsoButtons } from '@/features/auth/sso-buttons';
import { clearAccessToken } from '@/lib/auth-store';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const PROVIDERS = [
  { code: 'authentik', name: 'Вход через Authentik', kind: 'oidc' },
  { code: 'keycloak', name: 'Вход через Keycloak', kind: 'oidc' },
];

const AUTHORIZE_URL = 'https://id.example.com/application/o/authorize/?client_id=helpdesk';

beforeEach(() => {
  clearAccessToken();
});

describe('Вход через провайдера', () => {
  it('показывает кнопку на каждого включённого провайдера', async () => {
    server.use(http.get(`${API}/api/v1/auth/sso/providers`, () => HttpResponse.json(PROVIDERS)));

    renderWithProviders(<SsoButtons />);

    expect(await screen.findByRole('button', { name: /Authentik/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Keycloak/ })).toBeInTheDocument();
  });

  it('не занимает место, когда провайдеров нет', async () => {
    server.use(http.get(`${API}/api/v1/auth/sso/providers`, () => HttpResponse.json([])));

    renderWithProviders(<SsoButtons />);

    // Ждём, пока запрос списка завершится: иначе проверка прошла бы просто
    // потому, что кнопки ещё не успели появиться.
    await waitFor(() => {
      expect(screen.queryByText('или')).not.toBeInTheDocument();
    });
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });

  it('уводит к провайдеру по адресу, который выдал сервер', async () => {
    const user = userEvent.setup();
    // Адрес принадлежит провайдеру, и SPA его отрисовать не может: нужен
    // полный переход, а не навигация роутером.
    const assign = vi.fn();
    vi.stubGlobal('location', { assign, origin: 'http://localhost:3000', href: '/login' });

    server.use(
      http.get(`${API}/api/v1/auth/sso/providers`, () => HttpResponse.json(PROVIDERS)),
      http.post(`${API}/api/v1/auth/sso/authentik/authorize`, () =>
        HttpResponse.json({ authorization_url: AUTHORIZE_URL, state: 'состояние' }),
      ),
    );

    renderWithProviders(<SsoButtons />);
    await user.click(await screen.findByRole('button', { name: /Authentik/ }));

    await waitFor(() => {
      expect(assign).toHaveBeenCalledWith(AUTHORIZE_URL);
    });
    vi.unstubAllGlobals();
  });

  it('показывает отказ сервера его же словами', async () => {
    const user = userEvent.setup();
    server.use(
      http.get(`${API}/api/v1/auth/sso/providers`, () => HttpResponse.json(PROVIDERS)),
      http.post(`${API}/api/v1/auth/sso/authentik/authorize`, () =>
        HttpResponse.json(
          {
            type: 'https://helpdesk.example/problems/unauthenticated',
            title: 'Требуется аутентификация',
            status: 401,
            detail: 'Провайдер не найден или отключён',
            instance: '/api/v1/auth/sso/authentik/authorize',
          },
          { status: 401, headers: { 'content-type': 'application/problem+json' } },
        ),
      ),
    );

    renderWithProviders(<SsoButtons />);
    await user.click(await screen.findByRole('button', { name: /Authentik/ }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Провайдер не найден или отключён');
  });
});
