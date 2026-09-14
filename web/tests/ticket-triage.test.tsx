/**
 * Разбор заявки классификатором в карточке (M14).
 *
 * Главное, что обязан показать интерфейс, — основание предложения. Сотрудник
 * решает сам, и «система так считает» без списка похожих заявок ему для этого
 * не хватит.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { TicketTriage } from '@/features/tickets/components/ticket-triage';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const TICKET = 42;
const INCIDENT = 1;

const CATEGORIES = [{ id: INCIDENT, name: 'Инцидент', team_id: null }];

const NEIGHBOUR = {
  id: 17,
  subject: 'Не печатает принтер в 302',
  status_id: 5,
  category_id: INCIDENT,
  created_at: '2026-08-01T10:00:00Z',
  distance: 0.07,
};

const SUGGESTION = {
  category: { value: INCIDENT, confidence: 0.74, support: 3, total: 5 },
  priority: null,
  neighbours: [NEIGHBOUR],
};

function endpoints(triage: object, duplicates: object[] = []) {
  return [
    http.get(`${API}/api/v1/categories/`, () => HttpResponse.json(CATEGORIES)),
    http.get(`${API}/api/v1/tickets/${TICKET}/triage`, () => HttpResponse.json(triage)),
    http.get(`${API}/api/v1/tickets/${TICKET}/duplicates`, () => HttpResponse.json(duplicates)),
  ];
}

describe('Разбор заявки классификатором', () => {
  it('показывает предложение вместе с основанием', async () => {
    server.use(...endpoints(SUGGESTION));
    renderWithProviders(<TicketTriage ticketId={TICKET} categoryId={null} />);

    expect(await screen.findByText('Инцидент')).toBeInTheDocument();
    // Число согласных соседей важнее самой уверенности: «3 из 5» объясняет
    // решение, «0.74» — нет.
    expect(screen.getByText(/3 из 5/)).toBeInTheDocument();
    expect(screen.getByText('Не печатает принтер в 302')).toBeInTheDocument();
  });

  it('применяет предложение правкой заявки', async () => {
    // Применяет человек и от своего имени: согласие сотрудника и решение
    // системы — разные события, и в журнале они выглядят по-разному.
    let sent: unknown = null;
    server.use(
      ...endpoints(SUGGESTION),
      http.patch(`${API}/api/v1/tickets/${TICKET}`, async ({ request }) => {
        sent = await request.json();
        return HttpResponse.json({ id: TICKET });
      }),
    );
    renderWithProviders(<TicketTriage ticketId={TICKET} categoryId={null} />);

    await userEvent.click(await screen.findByRole('button', { name: /Принять/ }));

    await waitFor(() => {
      expect(sent).toEqual({ category_id: INCIDENT });
    });
  });

  it('не предлагает применить уже проставленную категорию', async () => {
    server.use(...endpoints(SUGGESTION));
    renderWithProviders(<TicketTriage ticketId={TICKET} categoryId={INCIDENT} />);

    expect(await screen.findByText('Инцидент')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Принять/ })).not.toBeInTheDocument();
  });

  it('честно говорит, что уверенного предложения нет', async () => {
    // Отказ — штатный исход, а не ошибка: ниже порога решение принимает
    // человек, и молчание надо объяснить, а не спрятать.
    server.use(...endpoints({ category: null, priority: null, neighbours: [NEIGHBOUR] }));
    renderWithProviders(<TicketTriage ticketId={TICKET} categoryId={null} />);

    expect(await screen.findByText(/Уверенного предложения нет/)).toBeInTheDocument();
    expect(screen.getByText('Не печатает принтер в 302')).toBeInTheDocument();
  });

  it('не занимает место, когда показывать нечего', async () => {
    // Так выглядит заявка, вектор которой ещё не посчитан, и стенд без модели.
    server.use(...endpoints({ category: null, priority: null, neighbours: [] }));
    renderWithProviders(<TicketTriage ticketId={TICKET} categoryId={null} />);

    await waitFor(() => {
      expect(screen.queryByText('Разбор системой')).not.toBeInTheDocument();
    });
  });
});
