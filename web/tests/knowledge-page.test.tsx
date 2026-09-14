/**
 * База знаний: список, поиск и правила видимости действий (M14).
 *
 * Читать может любой вошедший — в этом и смысл раздела. Писать может
 * сотрудник: статья это ответ от имени службы.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { ArticlePage } from '@/features/knowledge/article-page';
import { KnowledgePage } from '@/features/knowledge/knowledge-page';

import { AGENT, API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const PRINTER = {
  id: 7,
  slug: 'nastroyka-printera',
  title: 'Настройка сетевого принтера',
  snippet: 'Откройте «Параметры» → «Принтеры».',
  category_id: null,
  visibility: 'public',
  state: 'published',
  updated_at: '2026-09-01T10:00:00Z',
};

const DRAFT = { ...PRINTER, id: 8, title: 'Черновик про почту', state: 'draft' };

const ARTICLE = {
  id: 7,
  slug: 'nastroyka-printera',
  title: 'Настройка сетевого принтера',
  body: 'Откройте «Параметры» → «Принтеры» → «Добавить принтер».',
  category_id: null,
  visibility: 'public',
  state: 'published',
  version: 2,
  published_at: '2026-09-01T10:00:00Z',
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-02T10:00:00Z',
};

const VERSIONS = [
  {
    version: 2,
    title: 'Настройка сетевого принтера',
    body: 'Откройте «Параметры».',
    author_id: AGENT.id,
    created_at: '2026-09-02T10:00:00Z',
  },
  {
    version: 1,
    title: 'Принтер',
    body: 'Первая редакция',
    author_id: AGENT.id,
    created_at: '2026-09-01T10:00:00Z',
  },
];

function listing(items: unknown[]) {
  return http.get(`${API}/api/v1/knowledge/`, () =>
    HttpResponse.json({ items, total: items.length, limit: 20, offset: 0 }),
  );
}

describe('База знаний', () => {
  it('показывает список статей без запроса', async () => {
    server.use(listing([PRINTER]));
    renderWithProviders(<KnowledgePage />);

    expect(await screen.findByText('Настройка сетевого принтера')).toBeInTheDocument();
  });

  it('отмечает черновик, но не помечает обычную статью', async () => {
    // Метка на каждой статье приучает не читать метки вовсе. Отмечается только
    // то, что меняет смысл прочитанного.
    server.use(listing([PRINTER, DRAFT]));
    renderWithProviders(<KnowledgePage />);

    expect(await screen.findByText('Черновик про почту')).toBeInTheDocument();
    expect(screen.getByText('Черновик')).toBeInTheDocument();
    expect(screen.queryByText('Опубликована')).not.toBeInTheDocument();
  });

  it('ищет по введённому тексту', async () => {
    let asked: string | null = null;
    server.use(
      listing([]),
      http.get(`${API}/api/v1/knowledge/search`, ({ request }) => {
        asked = new URL(request.url).searchParams.get('q');
        return HttpResponse.json([PRINTER]);
      }),
    );
    renderWithProviders(<KnowledgePage />);

    await userEvent.type(await screen.findByLabelText(/Что случилось/), 'не печатает');

    expect(await screen.findByText('Настройка сетевого принтера')).toBeInTheDocument();
    expect(asked).toBe('не печатает');
  });

  it('объясняет пустую выдачу', async () => {
    server.use(
      listing([]),
      http.get(`${API}/api/v1/knowledge/search`, () => HttpResponse.json([])),
    );
    renderWithProviders(<KnowledgePage />);

    await userEvent.type(await screen.findByLabelText(/Что случилось/), 'молоко');

    expect(await screen.findByText('Ничего не нашлось')).toBeInTheDocument();
  });
});

describe('Статья базы знаний', () => {
  function article(versions: unknown[] = VERSIONS) {
    return [
      http.get(`${API}/api/v1/knowledge/${ARTICLE.id}`, () => HttpResponse.json(ARTICLE)),
      http.get(`${API}/api/v1/knowledge/${ARTICLE.id}/versions`, () => HttpResponse.json(versions)),
      http.get(`${API}/api/v1/categories/`, () => HttpResponse.json([])),
    ];
  }

  it('показывает текст статьи', async () => {
    server.use(...article());
    renderWithProviders(<ArticlePage articleId={ARTICLE.id} />);

    expect(await screen.findByText(/Добавить принтер/)).toBeInTheDocument();
  });

  it('возвращает прежнюю версию', async () => {
    // Прежний текст копируется вперёд, а не откатывается: история
    // append-only, и промежуточная правка остаётся видна.
    let restored: string | null = null;
    server.use(
      ...article(),
      http.post(`${API}/api/v1/knowledge/${ARTICLE.id}/versions/1/restore`, () => {
        restored = '1';
        return HttpResponse.json({ ...ARTICLE, version: 3 });
      }),
    );
    renderWithProviders(<ArticlePage articleId={ARTICLE.id} />);

    await userEvent.click(await screen.findByRole('button', { name: /История правок/ }));
    await userEvent.click(await screen.findByRole('button', { name: /Вернуть/ }));

    await waitFor(() => {
      expect(restored).toBe('1');
    });
  });

  it('не предлагает вернуть текущую версию', async () => {
    server.use(...article());
    renderWithProviders(<ArticlePage articleId={ARTICLE.id} />);

    await userEvent.click(await screen.findByRole('button', { name: /История правок/ }));

    // Версий две, кнопка возврата одна: у текущей её быть не должно.
    expect(await screen.findAllByRole('button', { name: /Вернуть/ })).toHaveLength(1);
  });
});
