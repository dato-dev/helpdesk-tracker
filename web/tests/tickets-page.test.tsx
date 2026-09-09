/**
 * FE-01, FE-02, FE-03 на уровне экрана.
 *
 * Список заявок — то место, где хранимый XSS срабатывал у каждого агента:
 * тема заявки подставлялась в innerHTML без экранирования. Здесь проверяется,
 * что заявка с такой темой отображается текстом.
 */

import { screen, waitFor } from '@testing-library/react';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { TicketsPage } from '@/features/tickets/tickets-page';
import { setAccessToken } from '@/lib/auth-store';

import { API, makePage, makeTicket } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const XSS_SUBJECT = '<img src=x onerror=alert(1)>Срочно почините';

describe('Список заявок', () => {
  it('показывает заявки из API', async () => {
    setAccessToken('test-token');
    renderWithProviders(<TicketsPage />);

    expect(await screen.findByText('Не печатает принтер')).toBeInTheDocument();
    expect(screen.getByText('Новый')).toBeInTheDocument();
  });

  it('не исполняет разметку из темы заявки (FE-02)', async () => {
    setAccessToken('test-token');
    server.use(
      http.get(`${API}/api/v1/tickets/`, () =>
        HttpResponse.json(makePage([makeTicket({ subject: XSS_SUBJECT })])),
      ),
    );

    const { container } = renderWithProviders(<TicketsPage />);

    // Тема видна целиком как текст, а тега <img> в документе не появилось.
    expect(await screen.findByText(XSS_SUBJECT)).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
  });

  it('сообщает о пустой выборке, а не показывает пустой экран', async () => {
    setAccessToken('test-token');
    server.use(http.get(`${API}/api/v1/tickets/`, () => HttpResponse.json(makePage([]))));

    renderWithProviders(<TicketsPage />);
    expect(await screen.findByText('Заявок нет')).toBeInTheDocument();
  });

  it('показывает ошибку API её собственным текстом (RFC 9457)', async () => {
    setAccessToken('test-token');
    server.use(
      http.get(`${API}/api/v1/tickets/`, () =>
        HttpResponse.json(
          {
            type: 'https://helpdesk.example/problems/forbidden',
            title: 'Недостаточно прав',
            status: 403,
            detail: 'Недостаточно прав',
            instance: '/api/v1/tickets/',
          },
          { status: 403, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );

    renderWithProviders(<TicketsPage />);

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Недостаточно прав');
    });
  });
});
