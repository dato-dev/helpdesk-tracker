/**
 * Вкладка рабочих календарей (M15).
 *
 * Проверяется то, за что отвечает экран: что уходит на сервер при сохранении
 * расписания и как показываются исключения. Сама арифметика сроков живёт на
 * бэкенде и проверяется там.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { CalendarsTab } from '@/features/admin/components/calendars-tab';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const WEEKDAYS = [
  { weekday: 0, starts_at: '09:00:00', ends_at: '18:00:00' },
  { weekday: 1, starts_at: '09:00:00', ends_at: '18:00:00' },
];

const CALENDAR = {
  id: 1,
  name: 'Рабочие будни',
  timezone: 'Europe/Moscow',
  created_at: '2026-09-01T10:00:00Z',
  workdays: WEEKDAYS,
  holidays: [
    { day: '2026-01-01', name: 'Новый год', is_working: false, starts_at: null, ends_at: null },
    {
      day: '2026-01-10',
      name: 'Перенос',
      is_working: true,
      starts_at: '10:00:00',
      ends_at: '16:00:00',
    },
  ],
};

function listing(items: object[]) {
  return http.get(`${API}/api/v1/calendars/`, () => HttpResponse.json(items));
}

describe('Рабочие календари', () => {
  it('показывает расписание календаря', async () => {
    server.use(listing([CALENDAR]));
    renderWithProviders(<CalendarsTab />);

    expect(await screen.findByText('Рабочие будни')).toBeInTheDocument();
    expect(screen.getByText('Europe/Moscow')).toBeInTheDocument();
    expect(screen.getByText('Пн 09:00–18:00')).toBeInTheDocument();
  });

  it('объясняет пустой справочник', async () => {
    // Пустой справочник означает круглосуточный отсчёт — это надо сказать, а не
    // показать пустую таблицу.
    server.use(listing([]));
    renderWithProviders(<CalendarsTab />);

    expect(await screen.findByText('Календарей нет')).toBeInTheDocument();
    expect(screen.getByText(/круглосуточно/)).toBeInTheDocument();
  });

  it('отправляет только отмеченные дни', async () => {
    // Снятая галочка означает выходной: день просто не попадает в расписание.
    let sent: Record<string, unknown> | null = null;
    server.use(
      listing([]),
      http.post(`${API}/api/v1/calendars/`, async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(CALENDAR, { status: 201 });
      }),
    );
    renderWithProviders(<CalendarsTab />);

    await userEvent.click(await screen.findByRole('button', { name: /Добавить/ }));
    await userEvent.type(screen.getByLabelText('Название'), 'Смена');
    // По умолчанию отмечены пять будних дней; снимаем пятницу.
    await userEvent.click(screen.getByLabelText('Пт'));
    await userEvent.click(screen.getByRole('button', { name: 'Сохранить' }));

    await waitFor(() => {
      expect(sent).toMatchObject({ name: 'Смена', timezone: 'Europe/Moscow' });
    });
    const workdays = (sent as unknown as { workdays: { weekday: number }[] }).workdays;
    expect(workdays.map((item) => item.weekday)).toEqual([0, 1, 2, 3]);
  });

  it('отличает перенос от праздника', async () => {
    // В России суббота бывает рабочей, и справочником одних лишь выходных это
    // не выражается.
    server.use(listing([CALENDAR]));
    renderWithProviders(<CalendarsTab />);

    await userEvent.click(await screen.findByRole('button', { name: /Праздники и переносы/ }));

    expect(await screen.findByText('Новый год')).toBeInTheDocument();
    expect(screen.getByText('Перенос')).toBeInTheDocument();
    // Метка «Рабочий день» стоит ровно одна — у переноса.
    expect(screen.getAllByText('Рабочий день')).toHaveLength(1);
  });

  it('показывает текст сервера, когда зона не опознана', async () => {
    server.use(
      listing([]),
      http.post(`${API}/api/v1/calendars/`, () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: 'Нарушено правило',
            status: 422,
            detail: 'Неизвестный часовой пояс: Europe/Москва',
          },
          { status: 422, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    renderWithProviders(<CalendarsTab />);

    await userEvent.click(await screen.findByRole('button', { name: /Добавить/ }));
    await userEvent.type(screen.getByLabelText('Название'), 'Смена');
    await userEvent.click(screen.getByRole('button', { name: 'Сохранить' }));

    expect(await screen.findByText(/Неизвестный часовой пояс/)).toBeInTheDocument();
  });
});
