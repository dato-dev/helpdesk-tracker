/**
 * Экран аналитики и оценка заявителя (M15).
 *
 * Показатели считает СУБД, поэтому здесь проверяется не арифметика, а то, как
 * цифры показаны: с единицами измерения, с прочерком вместо пустоты и с числом
 * оценок рядом со средней.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { AnalyticsPage } from '@/features/analytics/analytics-page';
import { TicketRating } from '@/features/tickets/components/ticket-rating';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const TICKET = 42;

const REPORT = {
  since: '2026-08-14T10:00:00Z',
  until: '2026-09-13T10:00:00Z',
  days: 30,
  summary: {
    created: 20,
    resolved: 18,
    avg_first_response_hours: 1.5,
    avg_resolution_hours: 6.25,
    breached: 3,
    breached_share: 0.15,
  },
  agents: [
    {
      user_id: 'a1',
      full_name: 'Дежурный по печати',
      assigned: 12,
      resolved: 10,
      avg_resolution_hours: 5.5,
      avg_rating: 4.5,
      ratings: 4,
    },
    {
      user_id: 'a2',
      full_name: 'Новичок',
      assigned: 2,
      resolved: 0,
      avg_resolution_hours: null,
      avg_rating: null,
      ratings: 0,
    },
  ],
  categories: [{ category_id: null, name: '', total: 5, breached: 1 }],
  dynamics: [{ day: '2026-09-12', created: 3, resolved: 2 }],
  statuses: [{ code: 'new', total: 2 }],
  priorities: [{ code: 'high', total: 1 }],
};

function endpoints(report: object = REPORT, ratings: object[] = []) {
  return [
    http.get(`${API}/api/v1/analytics/report`, () => HttpResponse.json(report)),
    http.get(`${API}/api/v1/analytics/ratings`, () => HttpResponse.json(ratings)),
  ];
}

describe('Аналитика', () => {
  it('показывает сводку с единицами измерения', async () => {
    // Величина без единицы хуже отсутствующей: «6,25» не говорит, часы это или
    // дни.
    server.use(...endpoints());
    renderWithProviders(<AnalyticsPage />);

    expect(await screen.findByText('6,25')).toBeInTheDocument();
    expect(screen.getAllByText('ч').length).toBeGreaterThan(0);
    expect(screen.getAllByText(/календарное время/).length).toBeGreaterThan(0);
    expect(screen.getByText('15%')).toBeInTheDocument();
  });

  it('ставит прочерк там, где считать не по чему', async () => {
    // Пустое среднее — это «не по чему считать», а не мгновенный ответ, и
    // пустая ячейка читалась бы как «забыли посчитать».
    server.use(...endpoints());
    renderWithProviders(<AnalyticsPage />);

    await screen.findByText('Новичок');
    const row = screen.getByText('Новичок').closest('tr');

    expect(row).not.toBeNull();
    expect(row?.textContent).toContain('—');
  });

  it('показывает оценку вместе с числом отзывов', async () => {
    // Пятёрка по одному отзыву и пятёрка по сорока — разные утверждения.
    server.use(...endpoints());
    renderWithProviders(<AnalyticsPage />);

    expect(await screen.findByText('4,5 (4)')).toBeInTheDocument();
  });

  it('называет заявки без категории', async () => {
    server.use(...endpoints());
    renderWithProviders(<AnalyticsPage />);

    expect(await screen.findByText('Без категории')).toBeInTheDocument();
  });

  it('объясняет пустой период', async () => {
    server.use(
      ...endpoints({
        ...REPORT,
        summary: { ...REPORT.summary, created: 0, resolved: 0 },
        agents: [],
        categories: [],
        dynamics: [],
      }),
    );
    renderWithProviders(<AnalyticsPage />);

    expect((await screen.findAllByText('За период данных нет')).length).toBeGreaterThan(0);
  });
});

describe('Оценка заявителя', () => {
  it('принимает оценку на завершённой заявке', async () => {
    let sent: Record<string, unknown> | null = null;
    server.use(
      http.get(`${API}/api/v1/analytics/tickets/${TICKET}/rating`, () => HttpResponse.json(null)),
      http.post(`${API}/api/v1/analytics/tickets/${TICKET}/rating`, async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(
          { ticket_id: TICKET, score: 5, comment: null, created_at: '2026-09-13T10:00:00Z' },
          { status: 201 },
        );
      }),
    );
    renderWithProviders(<TicketRating ticketId={TICKET} isFinished canRate />);

    await userEvent.click(await screen.findByRole('button', { name: 'Оценка 5 из 5' }));
    await userEvent.click(screen.getByRole('button', { name: 'Отправить оценку' }));

    await waitFor(() => {
      expect(sent).toMatchObject({ score: 5 });
    });
  });

  it('не предлагает оценить заявку в работе', async () => {
    // Оценивать незаконченное нечего, а пустая карточка занимает место.
    server.use(
      http.get(`${API}/api/v1/analytics/tickets/${TICKET}/rating`, () => HttpResponse.json(null)),
    );
    renderWithProviders(<TicketRating ticketId={TICKET} isFinished={false} canRate />);

    await waitFor(() => {
      expect(screen.queryByText('Оцените работу')).not.toBeInTheDocument();
    });
  });

  it('показывает сотруднику уже поставленную оценку', async () => {
    // Это отзыв о его работе; поставить свою он не может — сервер отвечает
    // «не найдена».
    server.use(
      http.get(`${API}/api/v1/analytics/tickets/${TICKET}/rating`, () =>
        HttpResponse.json({
          ticket_id: TICKET,
          score: 4,
          comment: 'Помогли быстро',
          created_at: '2026-09-13T10:00:00Z',
        }),
      ),
    );
    renderWithProviders(<TicketRating ticketId={TICKET} isFinished canRate={false} />);

    expect(await screen.findByText('Помогли быстро')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Отправить оценку' })).not.toBeInTheDocument();
  });

  it('не показывает форму тому, кто не автор заявки', async () => {
    // Оценивает тот, для кого работу выполняли: сотрудник, поставивший оценку
    // сам себе, сделал бы показатель бессмысленным.
    server.use(
      http.get(`${API}/api/v1/analytics/tickets/${TICKET}/rating`, () => HttpResponse.json(null)),
    );
    renderWithProviders(<TicketRating ticketId={TICKET} isFinished canRate={false} />);

    await waitFor(() => {
      expect(screen.queryByText('Оцените работу')).not.toBeInTheDocument();
    });
  });
});
