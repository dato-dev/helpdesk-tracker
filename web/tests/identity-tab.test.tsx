/**
 * Настройка источников входа в админ-панели (M11).
 *
 * Проверяется то, за что отвечает интерфейс: показать оба типа источников,
 * развести формы по протоколам и не подставлять секреты в поля при
 * редактировании — сервер их не возвращает, и пустое поле означает «оставить
 * прежний».
 */

import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { IdentityTab } from '@/features/admin/components/identity-tab';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const OIDC = {
  id: 1,
  code: 'authentik',
  name: 'Вход через Authentik',
  kind: 'oidc',
  is_active: true,
  group_claim: 'groups',
  role_rules: { 'helpdesk-agents': 'agent' },
  default_role: 'user',
  sync_roles: true,
  allow_jit: true,
  allow_link_by_email: true,
  email_domains: null,
  linked_accounts: 3,
  created_at: '2026-01-01T10:00:00Z',
  updated_at: '2026-01-01T10:00:00Z',
  oidc: {
    issuer: 'https://id.example.com/application/o/helpdesk/',
    discovery_url: null,
    client_id: 'helpdesk',
    scopes: 'openid profile email',
  },
  ldap: null,
};

const LDAP = {
  ...OIDC,
  id: 2,
  code: 'corp-ldap',
  name: 'Корпоративный каталог',
  kind: 'ldap',
  linked_accounts: 12,
  oidc: null,
  ldap: {
    server_uri: 'ldaps://dc.example.com:636',
    tls_mode: 'ldaps',
    verify_certificate: true,
    connect_timeout_seconds: 10,
    bind_dn: 'cn=helpdesk,ou=service,dc=example,dc=com',
    user_base_dn: 'ou=people,dc=example,dc=com',
    user_filter: '(&(objectClass=person)(|(uid={login})(mail={login})))',
    uid_attribute: 'entryUUID',
    email_attribute: 'mail',
    name_attribute: 'cn',
    group_attribute: 'memberOf',
    group_base_dn: 'ou=groups,dc=example,dc=com',
    group_filter: '(&(objectClass=groupOfNames)(member={dn}))',
    sync_enabled: true,
    last_sync_at: null,
  },
};

function listing(items: unknown[]) {
  return http.get(`${API}/api/v1/identity-providers/`, () =>
    HttpResponse.json({ items, total: items.length, limit: 100, offset: 0 }),
  );
}

describe('Источники входа', () => {
  it('показывает оба типа источников и число связанных записей', async () => {
    server.use(listing([OIDC, LDAP]));

    renderWithProviders(<IdentityTab />);

    const oidcRow = (await screen.findByText('Вход через Authentik')).closest('tr');
    const ldapRow = screen.getByText('Корпоративный каталог').closest('tr');

    expect(within(oidcRow!).getByText('OIDC')).toBeInTheDocument();
    expect(within(oidcRow!).getByText('3')).toBeInTheDocument();
    expect(within(ldapRow!).getByText('LDAP')).toBeInTheDocument();
    expect(within(ldapRow!).getByText('ldaps://dc.example.com:636')).toBeInTheDocument();
  });

  it('сообщает, что источников нет, вместо пустой таблицы', async () => {
    server.use(listing([]));

    renderWithProviders(<IdentityTab />);

    expect(await screen.findByText('Источники не настроены')).toBeInTheDocument();
  });

  it('предлагает синхронизацию только каталогу', async () => {
    server.use(listing([OIDC, LDAP]));

    renderWithProviders(<IdentityTab />);
    await screen.findByText('Вход через Authentik');

    const oidcRow = screen.getByText('Вход через Authentik').closest('tr');
    const ldapRow = screen.getByText('Корпоративный каталог').closest('tr');

    // У OIDC синхронизировать нечего: провайдер не отдаёт список пользователей.
    expect(within(oidcRow!).queryByRole('button', { name: 'Синхронизировать' })).toBeNull();
    expect(within(ldapRow!).getByRole('button', { name: 'Синхронизировать' })).toBeInTheDocument();
  });

  it('не подставляет секрет в форму при редактировании', async () => {
    const user = userEvent.setup();
    server.use(listing([OIDC]));

    renderWithProviders(<IdentityTab />);
    await screen.findByText('Вход через Authentik');
    await user.click(screen.getByRole('button', { name: 'Изменение записи' }));

    const secret = await screen.findByLabelText('Секрет клиента');
    expect(secret).toHaveValue('');
    expect(
      screen.getByText('Оставьте пустым, чтобы не менять: обратно секрет не выдаётся'),
    ).toBeInTheDocument();
  });

  it('показывает поля каталога при редактировании LDAP', async () => {
    const user = userEvent.setup();
    server.use(listing([LDAP]));

    renderWithProviders(<IdentityTab />);
    await screen.findByText('Корпоративный каталог');
    await user.click(screen.getByRole('button', { name: 'Изменение записи' }));

    expect(await screen.findByLabelText('Адрес сервера')).toHaveValue(
      'ldaps://dc.example.com:636',
    );
    expect(screen.getByLabelText('Фильтр поиска')).toHaveValue(
      '(&(objectClass=person)(|(uid={login})(mail={login})))',
    );
    // Пароль служебной записи сервер не возвращает.
    expect(screen.getByLabelText('Пароль служебной записи')).toHaveValue('');
    // Полей OIDC в форме каталога быть не должно.
    expect(screen.queryByLabelText('Издатель (iss)')).toBeNull();
  });

  it('показывает отказ сервера его же словами', async () => {
    const user = userEvent.setup();
    server.use(
      listing([LDAP]),
      http.post(`${API}/api/v1/identity-providers/2/sync`, () =>
        HttpResponse.json(
          {
            type: 'https://helpdesk.example/problems/rule-violation',
            title: 'Нарушено правило предметной области',
            status: 422,
            detail: 'Каталог недоступен: сбой соединения',
            instance: '/api/v1/identity-providers/2/sync',
          },
          { status: 422, headers: { 'content-type': 'application/problem+json' } },
        ),
      ),
    );

    renderWithProviders(<IdentityTab />);
    await screen.findByText('Корпоративный каталог');
    await user.click(screen.getByRole('button', { name: 'Синхронизировать' }));

    await waitFor(() => {
      expect(screen.getByText('Каталог недоступен: сбой соединения')).toBeInTheDocument();
    });
  });
});
