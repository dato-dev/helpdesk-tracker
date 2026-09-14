/**
 * Задачи трекера в карточке заявки (M12).
 *
 * Главное, что должен показать интерфейс: задача ещё не создана, она в
 * очереди. Без этого сотрудник, не увидев ссылки сразу, нажмёт кнопку второй
 * раз — и в трекере появится вторая задача об одном и том же.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { TicketLinks } from '@/features/tickets/components/ticket-links';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const TICKET = 42;

const TRACKER = {
  id: 1,
  code: 'backend-github',
  name: 'Бэкенд на GitHub',
  kind: 'github',
  is_active: true,
  base_url: 'https://api.github.com',
  project: 'team/backend',
  has_webhook_secret: true,
  account_id: 'helpdesk[bot]',
  comments_internal: true,
  sync_status: true,
  github: { app_id: '1', installation_id: '2' },
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-01T10:00:00Z',
};

const LINK = {
  id: 10,
  connection_id: 1,
  tracker_name: 'Бэкенд на GitHub',
  kind: 'issue',
  state: 'open',
  external_id: '17',
  url: 'https://github.com/team/backend/issues/17',
  title: 'HD-42 Не печатает принтер',
  last_synced_at: '2026-09-02T10:00:00Z',
  created_at: '2026-09-01T10:00:00Z',
};

function endpoints(links: unknown[], trackers: unknown[] = [TRACKER]) {
  return [
    http.get(`${API}/api/v1/trackers/links/${TICKET}`, () => HttpResponse.json(links)),
    http.get(`${API}/api/v1/trackers/`, () => HttpResponse.json(trackers)),
  ];
}

describe('Задачи трекера в заявке', () => {
  it('показывает связанную задачу со ссылкой', async () => {
    server.use(...endpoints([LINK]));
    renderWithProviders(<TicketLinks ticketId={TICKET} canLink />);

    expect(await screen.findByText('HD-42 Не печатает принтер')).toBeInTheDocument();
    expect(screen.getByText('Открыта')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Открыть/ })).toHaveAttribute(
      'href',
      LINK.url,
    );
  });

  it('показывает, что задача ещё создаётся', async () => {
    const pending = { ...LINK, state: 'pending', external_id: null, url: null, title: null };
    server.use(...endpoints([pending]));
    renderWithProviders(<TicketLinks ticketId={TICKET} canLink />);

    expect(await screen.findByText('Задача создаётся…')).toBeInTheDocument();
    expect(screen.getByText('В очереди')).toBeInTheDocument();
    // Ссылки ещё нет — и показывать нечего.
    expect(screen.queryByRole('link', { name: /Открыть/ })).not.toBeInTheDocument();
  });

  it('сообщает, что задача поставлена в очередь, а не создана', async () => {
    server.use(
      ...endpoints([]),
      http.post(`${API}/api/v1/trackers/links/${TICKET}`, () =>
        HttpResponse.json({ ...LINK, state: 'pending' }, { status: 202 }),
      ),
    );
    renderWithProviders(<TicketLinks ticketId={TICKET} canLink />);

    await userEvent.click(await screen.findByRole('button', { name: /Завести задачу/ }));

    expect(await screen.findByText('Задача поставлена в очередь')).toBeInTheDocument();
  });

  it('показывает текст сервера, когда задача уже создаётся', async () => {
    server.use(
      ...endpoints([]),
      http.post(`${API}/api/v1/trackers/links/${TICKET}`, () =>
        HttpResponse.json(
          { title: 'Конфликт', status: 409, detail: 'Задача по этой заявке уже создаётся' },
          { status: 409, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    renderWithProviders(<TicketLinks ticketId={TICKET} canLink />);

    await userEvent.click(await screen.findByRole('button', { name: /Завести задачу/ }));

    expect(await screen.findByText('Задача по этой заявке уже создаётся')).toBeInTheDocument();
  });

  it('не предлагает заводить задачу заявителю', async () => {
    server.use(...endpoints([LINK]));
    renderWithProviders(<TicketLinks ticketId={TICKET} canLink={false} />);

    expect(await screen.findByText('HD-42 Не печатает принтер')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Завести задачу/ })).not.toBeInTheDocument();
  });

  it('не показывает пустой блок заявителю', async () => {
    server.use(...endpoints([]));
    const { container } = renderWithProviders(<TicketLinks ticketId={TICKET} canLink={false} />);

    // Карточка «задач нет» без возможности их завести только занимает место.
    await waitFor(() => {
      expect(container.querySelector('[data-slot="card"]')).toBeNull();
    });
  });

  it('не предлагает отключённый трекер', async () => {
    server.use(...endpoints([], [{ ...TRACKER, is_active: false }]));
    renderWithProviders(<TicketLinks ticketId={TICKET} canLink />);

    expect(await screen.findByText('Задач нет')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Завести задачу/ })).not.toBeInTheDocument();
  });
});
