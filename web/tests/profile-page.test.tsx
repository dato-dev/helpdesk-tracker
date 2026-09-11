/**
 * Профиль: привязка чатов (M13).
 *
 * Проверяется то, за что отвечает интерфейс: показать состояние привязки,
 * выдать код с понятной инструкцией и снять привязку. Сама привязка происходит
 * в мессенджере, и сюда её результат приходит уже готовым.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { ProfilePage } from '@/features/profile/profile-page';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const LINK = {
  channel: 'telegram',
  external_id: '918273645',
  display_name: 'Иван Иванов',
  created_at: '2026-09-01T10:00:00Z',
};

function channels(items: unknown[]) {
  return http.get(`${API}/api/v1/auth/channels`, () => HttpResponse.json(items));
}

describe('Профиль', () => {
  it('показывает непривязанные чаты', async () => {
    server.use(channels([]));
    renderWithProviders(<ProfilePage />);

    await waitFor(() => {
      expect(screen.getAllByText('Не привязан')).toHaveLength(2);
    });
    expect(screen.getAllByRole('button', { name: 'Привязать' })).toHaveLength(2);
  });

  it('показывает привязанный чат и предлагает его снять', async () => {
    server.use(channels([LINK]));
    renderWithProviders(<ProfilePage />);

    expect(await screen.findByText(/Иван Иванов/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Отвязать' })).toBeInTheDocument();
  });

  it('выдаёт код и объясняет, что с ним делать', async () => {
    server.use(
      channels([]),
      http.post(`${API}/api/v1/auth/channels/telegram/code`, () =>
        HttpResponse.json({ code: 'K7M2XQ9B', expires_in: 600 }),
      ),
    );
    renderWithProviders(<ProfilePage />);

    const [link] = await screen.findAllByRole('button', { name: 'Привязать' });
    await userEvent.click(link!);

    expect(await screen.findByText('K7M2XQ9B')).toBeInTheDocument();
    // Одного кода мало: без команды и срока его не применить.
    expect(screen.getByText(/\/link КОД/)).toBeInTheDocument();
    expect(screen.getByText(/10 мин/)).toBeInTheDocument();
  });

  it('перечитывает список после снятия привязки', async () => {
    let linked = true;
    server.use(
      http.get(`${API}/api/v1/auth/channels`, () => HttpResponse.json(linked ? [LINK] : [])),
      http.delete(`${API}/api/v1/auth/channels/telegram`, () => {
        linked = false;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderWithProviders(<ProfilePage />);

    await userEvent.click(await screen.findByRole('button', { name: 'Отвязать' }));

    await waitFor(() => {
      expect(screen.getAllByText('Не привязан')).toHaveLength(2);
    });
  });

  it('сообщает об отказе сервера, а не показывает пустой код', async () => {
    server.use(
      channels([]),
      http.post(`${API}/api/v1/auth/channels/telegram/code`, () =>
        HttpResponse.json(
          { title: 'Слишком много запросов', status: 429, detail: 'Попробуйте позже' },
          { status: 429, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    renderWithProviders(<ProfilePage />);

    const [link] = await screen.findAllByRole('button', { name: 'Привязать' });
    await userEvent.click(link!);

    expect(await screen.findByText('Попробуйте позже')).toBeInTheDocument();
  });
});
