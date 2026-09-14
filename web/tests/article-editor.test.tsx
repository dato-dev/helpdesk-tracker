/**
 * Редактор статьи базы знаний (M14).
 *
 * Проверяется главное правило экрана: сохранение несёт номер версии, который
 * редактор видел при открытии. Без него двое, открывшие статью одновременно,
 * молча затирают работу друг друга, и заметить это некому.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { ArticleEditorPage } from '@/features/knowledge/article-editor-page';
import { KnowledgePage } from '@/features/knowledge/knowledge-page';

import { AGENT, API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const ARTICLE = {
  id: 7,
  slug: 'nastroyka-printera',
  title: 'Настройка сетевого принтера',
  body: 'Откройте «Параметры».',
  category_id: null,
  visibility: 'public',
  state: 'published',
  version: 4,
  published_at: '2026-09-01T10:00:00Z',
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-02T10:00:00Z',
};

const REFERENCE = http.get(`${API}/api/v1/categories/`, () => HttpResponse.json([]));

describe('Редактор статьи', () => {
  it('отправляет версию, которую видел редактор', async () => {
    let sent: Record<string, unknown> | null = null;
    server.use(
      REFERENCE,
      http.get(`${API}/api/v1/knowledge/${ARTICLE.id}`, () => HttpResponse.json(ARTICLE)),
      http.patch(`${API}/api/v1/knowledge/${ARTICLE.id}`, async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...ARTICLE, version: 5 });
      }),
    );
    renderWithProviders(<ArticleEditorPage articleId={ARTICLE.id} />);

    const title = await screen.findByLabelText('Заголовок');
    await userEvent.type(title, ' и МФУ');
    await userEvent.click(screen.getByRole('button', { name: 'Сохранить' }));

    await waitFor(() => {
      expect(sent).toMatchObject({ version: 4, title: 'Настройка сетевого принтера и МФУ' });
    });
  });

  it('показывает текст сервера, когда статью успели изменить', async () => {
    // Конфликт версий объясняет сервер и называет актуальный номер: свои
    // формулировки здесь были бы беднее ответа по RFC 9457.
    server.use(
      REFERENCE,
      http.get(`${API}/api/v1/knowledge/${ARTICLE.id}`, () => HttpResponse.json(ARTICLE)),
      http.patch(`${API}/api/v1/knowledge/${ARTICLE.id}`, () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: 'Conflict',
            status: 409,
            detail: 'Статью изменили: у вас версия 4, актуальна 5',
          },
          { status: 409, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    renderWithProviders(<ArticleEditorPage articleId={ARTICLE.id} />);

    await userEvent.type(await screen.findByLabelText('Заголовок'), '!');
    await userEvent.click(screen.getByRole('button', { name: 'Сохранить' }));

    expect(await screen.findByText(/актуальна 5/)).toBeInTheDocument();
  });

  it('создаёт статью черновиком, если не сказано иное', async () => {
    // Опубликовать написанное наполовину проще, чем отозвать опубликованное.
    let sent: Record<string, unknown> | null = null;
    server.use(
      REFERENCE,
      http.post(`${API}/api/v1/knowledge/`, async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...ARTICLE, id: 9, version: 1 });
      }),
    );
    renderWithProviders(<ArticleEditorPage />);

    await userEvent.type(await screen.findByLabelText('Заголовок'), 'Как сбросить пароль');
    await userEvent.type(screen.getByLabelText('Текст статьи'), 'Нажмите «Забыли пароль».');
    await userEvent.click(screen.getByRole('button', { name: 'Сохранить' }));

    await waitFor(() => {
      expect(sent).toMatchObject({ state: 'draft', visibility: 'public' });
    });
  });
});

describe('Кто может писать статьи', () => {
  it('заявителю кнопка не показывается', async () => {
    // Доступ всё равно проверяет сервер: экран лишь не предлагает того, что
    // всё равно не сохранится (FE-05).
    server.use(
      http.get(`${API}/api/v1/auth/me`, () => HttpResponse.json({ ...AGENT, roles: ['user'] })),
      http.get(`${API}/api/v1/knowledge/`, () =>
        HttpResponse.json({ items: [], total: 0, limit: 20, offset: 0 }),
      ),
    );
    renderWithProviders(<KnowledgePage />);

    expect(await screen.findByLabelText(/Что случилось/)).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Написать статью/ })).not.toBeInTheDocument();
  });

  it('сотруднику кнопка видна', async () => {
    server.use(
      http.get(`${API}/api/v1/knowledge/`, () =>
        HttpResponse.json({ items: [], total: 0, limit: 20, offset: 0 }),
      ),
    );
    renderWithProviders(<KnowledgePage />);

    expect(await screen.findByRole('link', { name: /Написать статью/ })).toBeInTheDocument();
  });
});
