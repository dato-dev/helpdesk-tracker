/**
 * Подсказки в форме создания заявки (M14).
 *
 * Смысл подсказок — дать человеку уйти без заявки, поэтому проверяется не
 * только то, что они появляются, но и то, что они ничему не мешают: форма
 * остаётся рабочей, когда модель не настроена и подсказок нет вовсе.
 */

import { screen, waitFor } from '@testing-library/react';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { TicketHints } from '@/features/tickets/components/ticket-hints';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const SUBJECT = 'Не печатает принтер';
const BODY = 'Задания висят в очереди и не уходят';

const ARTICLE = {
  id: 7,
  slug: 'nastroyka-printera',
  title: 'Настройка сетевого принтера',
  snippet: 'Откройте «Параметры» → «Принтеры» → «Добавить принтер».',
  category_id: null,
  visibility: 'public',
  state: 'published',
  updated_at: '2026-09-01T10:00:00Z',
};

const SIMILAR = {
  id: 41,
  subject: 'Принтер в 302 не печатает',
  status_id: 2,
  category_id: null,
  created_at: '2026-09-10T10:00:00Z',
  distance: 0.08,
};

function endpoints({ articles = [], duplicates = [] }: { articles?: unknown[]; duplicates?: unknown[] }) {
  return [
    http.get(`${API}/api/v1/knowledge/suggest`, () => HttpResponse.json(articles)),
    http.post(`${API}/api/v1/tickets/duplicates`, () => HttpResponse.json(duplicates)),
  ];
}

describe('Подсказки при создании заявки', () => {
  it('показывает похожую открытую заявку', async () => {
    server.use(...endpoints({ duplicates: [SIMILAR] }));
    renderWithProviders(<TicketHints subject={SUBJECT} body={BODY} />);

    expect(await screen.findByText('Принтер в 302 не печатает')).toBeInTheDocument();
    expect(screen.getByText(/уже спрашивали/i)).toBeInTheDocument();
  });

  it('ведёт на найденную заявку, а не предлагает объединение', async () => {
    // Объединение — отдельная операция со своей семантикой, и делать её
    // следствием похожести векторов нельзя. Подсказка только показывает.
    server.use(...endpoints({ duplicates: [SIMILAR] }));
    renderWithProviders(<TicketHints subject={SUBJECT} body={BODY} />);

    const link = await screen.findByRole('link', { name: /Принтер в 302/ });

    expect(link).toHaveAttribute('href', '/tickets/41');
    expect(screen.queryByRole('button', { name: /объедин/i })).not.toBeInTheDocument();
  });

  it('показывает статью базы знаний', async () => {
    server.use(...endpoints({ articles: [ARTICLE] }));
    renderWithProviders(<TicketHints subject={SUBJECT} body={BODY} />);

    expect(await screen.findByText('Настройка сетевого принтера')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Настройка сетевого принтера/ })).toHaveAttribute(
      'href',
      '/knowledge/7',
    );
  });

  it('молчит, когда подсказывать нечего', async () => {
    // Ровно то, что происходит без настроенного поставщика эмбеддингов: сервер
    // отвечает пустым списком, и форма выглядит как прежде.
    let answered = 0;
    server.use(
      http.get(`${API}/api/v1/knowledge/suggest`, () => {
        answered += 1;
        return HttpResponse.json([]);
      }),
      http.post(`${API}/api/v1/tickets/duplicates`, () => {
        answered += 1;
        return HttpResponse.json([]);
      }),
    );

    renderWithProviders(<TicketHints subject={SUBJECT} body={BODY} />);

    // Ответы получены — значит проверка не вырождена: подсказок нет именно
    // потому, что сервер ничего не нашёл.
    await waitFor(() => {
      expect(answered).toBe(2);
    });
    expect(screen.queryByText(/уже спрашивали/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Может помочь/i)).not.toBeInTheDocument();
  });

  it('не спрашивает по слишком короткому тексту', async () => {
    // Каждый запрос — обращение к внешней модели. По двум буквам спрашивать не
    // о чем, и лимит поставщика на это тратить незачем.
    let asked = 0;
    server.use(
      http.get(`${API}/api/v1/knowledge/suggest`, () => {
        asked += 1;
        return HttpResponse.json([]);
      }),
      http.post(`${API}/api/v1/tickets/duplicates`, () => {
        asked += 1;
        return HttpResponse.json([]);
      }),
    );

    renderWithProviders(<TicketHints subject="Не" body="" />);
    await new Promise((resolve) => setTimeout(resolve, 800));

    expect(asked).toBe(0);
  });
});
