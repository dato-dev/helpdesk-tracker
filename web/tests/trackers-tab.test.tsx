/**
 * Подключения к трекерам задач в админ-панели (M12).
 *
 * Проверяется то, за что отвечает интерфейс: предупредить о непроверенном
 * соединении, не подставлять секреты в поля при редактировании — сервер их не
 * возвращает, и пустое поле означает «оставить прежний».
 */

import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { TrackersTab } from '@/features/admin/components/trackers-tab';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const GITLAB = {
  id: 2,
  code: 'backend-gitlab',
  name: 'Бэкенд на GitLab',
  kind: 'gitlab',
  is_active: true,
  base_url: 'https://gitlab.example.com',
  project: 'team/backend',
  has_webhook_secret: true,
  has_gitlab_token: true,
  account_id: 'project_42_bot',
  comments_internal: true,
  sync_status: true,
  github: null,
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-01T10:00:00Z',
};

const GITHUB = {
  id: 1,
  code: 'backend-github',
  name: 'Бэкенд на GitHub',
  kind: 'github',
  is_active: true,
  base_url: 'https://api.github.com',
  project: 'team/backend',
  has_webhook_secret: true,
  account_id: 'helpdesk-tracker[bot]',
  comments_internal: true,
  sync_status: true,
  github: { app_id: '123456', installation_id: '7890123' },
  has_gitlab_token: false,
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-01T10:00:00Z',
};

function listing(items: unknown[]) {
  return http.get(`${API}/api/v1/trackers/`, () => HttpResponse.json(items));
}

describe('Трекеры задач', () => {
  it('показывает подключение и его проект', async () => {
    server.use(listing([GITHUB]));
    renderWithProviders(<TrackersTab />);

    expect(await screen.findByText('Бэкенд на GitHub')).toBeInTheDocument();
    expect(screen.getByText('team/backend')).toBeInTheDocument();
    expect(screen.getByText('helpdesk-tracker[bot]')).toBeInTheDocument();
  });

  it('предупреждает о непроверенном соединении', async () => {
    server.use(listing([{ ...GITHUB, account_id: null }]));
    renderWithProviders(<TrackersTab />);

    // Без проверки система не знает, как зовут наше приложение, и эхо
    // собственных комментариев вернётся в заявку.
    expect(await screen.findByText('Соединение не проверено')).toBeInTheDocument();
  });

  it('предупреждает об отсутствующем секрете вебхука', async () => {
    server.use(listing([{ ...GITHUB, has_webhook_secret: false }]));
    renderWithProviders(<TrackersTab />);

    expect(await screen.findByText('Секрет вебхука не задан')).toBeInTheDocument();
  });

  it('показывает, кем нас видит трекер, после проверки', async () => {
    server.use(
      listing([GITHUB]),
      http.post(`${API}/api/v1/trackers/1/check`, () =>
        HttpResponse.json({
          account_id: 'helpdesk-tracker[bot]',
          login: 'helpdesk-tracker[bot]',
          project: 'team/backend',
        }),
      ),
    );
    renderWithProviders(<TrackersTab />);

    await userEvent.click(await screen.findByRole('button', { name: 'Проверить соединение' }));

    expect(await screen.findByText(/Работаем как helpdesk-tracker\[bot\]/)).toBeInTheDocument();
  });

  it('сообщает текстом сервера, когда проверка не прошла', async () => {
    server.use(
      listing([GITHUB]),
      http.post(`${API}/api/v1/trackers/1/check`, () =>
        HttpResponse.json(
          { title: 'Ошибка', status: 422, detail: 'GitHub отказал в доступе' },
          { status: 422, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    renderWithProviders(<TrackersTab />);

    await userEvent.click(await screen.findByRole('button', { name: 'Проверить соединение' }));

    expect(await screen.findByText('GitHub отказал в доступе')).toBeInTheDocument();
  });

  it('не подставляет секреты в поля при редактировании', async () => {
    server.use(listing([GITHUB]));
    renderWithProviders(<TrackersTab />);

    await userEvent.click(await screen.findByRole('button', { name: 'Изменение записи' }));

    const dialog = await screen.findByRole('dialog');
    // Идентификаторы приложения известны и подставляются, ключ — нет.
    expect(within(dialog).getByLabelText('App ID')).toHaveValue('123456');
    expect(within(dialog).getByLabelText('Приватный ключ')).toHaveValue('');
    expect(within(dialog).getByLabelText('Секрет вебхука')).toHaveValue('');
  });

  it('не даёт менять вид трекера у существующего подключения', async () => {
    server.use(listing([GITHUB]));
    renderWithProviders(<TrackersTab />);

    await userEvent.click(await screen.findByRole('button', { name: 'Изменение записи' }));

    const dialog = await screen.findByRole('dialog');
    // Вместе с видом поменялись бы все параметры доступа, а связи заявок
    // остались бы указывать в никуда.
    expect(within(dialog).queryByLabelText('Трекер')).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText('Код')).not.toBeInTheDocument();
  });

  it('отправляет изменение без ключа, когда поле оставили пустым', async () => {
    let sent: Record<string, unknown> | null = null;
    server.use(
      listing([GITHUB]),
      http.patch(`${API}/api/v1/trackers/1`, async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(GITHUB);
      }),
    );
    renderWithProviders(<TrackersTab />);

    await userEvent.click(await screen.findByRole('button', { name: 'Изменение записи' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Сохранить' }));

    await waitFor(() => {
      expect(sent).not.toBeNull();
    });
    expect(sent).not.toHaveProperty('webhook_secret');
    expect(sent!.github).toEqual({ app_id: '123456', installation_id: '7890123' });
  });

  it('показывает подключения разных трекеров рядом', async () => {
    server.use(listing([GITHUB, GITLAB]));
    renderWithProviders(<TrackersTab />);

    expect(await screen.findByText('Бэкенд на GitHub')).toBeInTheDocument();
    expect(screen.getByText('Бэкенд на GitLab')).toBeInTheDocument();
    expect(screen.getByText('project_42_bot')).toBeInTheDocument();
  });

  it('показывает поле токена у GitLab и не показывает поля приложения', async () => {
    server.use(listing([GITLAB]));
    renderWithProviders(<TrackersTab />);

    await userEvent.click(await screen.findByRole('button', { name: 'Изменение записи' }));

    const dialog = await screen.findByRole('dialog');
    // Токен наружу не отдаётся, поэтому поле пустое: пусто значит «оставить
    // прежний».
    expect(within(dialog).getByLabelText('Токен проекта')).toHaveValue('');
    expect(within(dialog).queryByLabelText('App ID')).not.toBeInTheDocument();
  });

  it('отправляет изменение GitLab без токена, когда поле оставили пустым', async () => {
    let sent: Record<string, unknown> | null = null;
    server.use(
      listing([GITLAB]),
      http.patch(`${API}/api/v1/trackers/2`, async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(GITLAB);
      }),
    );
    renderWithProviders(<TrackersTab />);

    await userEvent.click(await screen.findByRole('button', { name: 'Изменение записи' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Сохранить' }));

    await waitFor(() => {
      expect(sent).not.toBeNull();
    });
    expect(sent!.gitlab).toEqual({});
    expect(sent).not.toHaveProperty('github');
  });
});
