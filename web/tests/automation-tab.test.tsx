/**
 * Конструктор правил автоматизации (M15).
 *
 * Проверяется то, за что отвечает экран: что уходит на сервер, что показывает
 * «сухой прогон» и что форма не предлагает пару «поле — оператор», которую
 * сервер всё равно отвергнет.
 */

import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it } from 'vitest';

import { AutomationTab } from '@/features/admin/components/automation-tab';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const RULE = {
  id: 1,
  name: 'Критичные — дежурному',
  trigger: 'created',
  is_active: true,
  position: 0,
  created_at: '2026-09-01T10:00:00Z',
  updated_at: '2026-09-01T10:00:00Z',
  conditions: [{ field: 'priority_id', operator: 'eq', value: '4' }],
  actions: [{ kind: 'notify', value: 'team' }],
};

function listing(items: object[]) {
  return http.get(`${API}/api/v1/automation/`, () => HttpResponse.json(items));
}

describe('Правила автоматизации', () => {
  it('показывает правило и его состав', async () => {
    server.use(listing([RULE]));
    renderWithProviders(<AutomationTab />);

    expect(await screen.findByText('Критичные — дежурному')).toBeInTheDocument();
    expect(screen.getByText('Заявка создана')).toBeInTheDocument();
    expect(screen.getByText(/условий: 1, действий: 1/)).toBeInTheDocument();
  });

  it('отмечает отключённое правило', async () => {
    // Отключение — способ остановить правило, не потеряв журнал применений,
    // и по списку должно быть видно, что оно не работает.
    server.use(listing([{ ...RULE, is_active: false }]));
    renderWithProviders(<AutomationTab />);

    expect(await screen.findByText('Отключено')).toBeInTheDocument();
  });

  it('объясняет пустой список', async () => {
    server.use(listing([]));
    renderWithProviders(<AutomationTab />);

    expect(await screen.findByText('Правил нет')).toBeInTheDocument();
  });

  it('отправляет правило целиком', async () => {
    let sent: Record<string, unknown> | null = null;
    server.use(
      listing([]),
      http.post(`${API}/api/v1/automation/`, async ({ request }) => {
        sent = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(RULE, { status: 201 });
      }),
    );
    renderWithProviders(<AutomationTab />);

    await userEvent.click(await screen.findByRole('button', { name: /Добавить$/ }));
    await userEvent.type(screen.getByLabelText('Название'), 'Новое правило');
    await userEvent.type(screen.getByLabelText('Значение'), '4');
    await userEvent.click(screen.getByRole('button', { name: 'Сохранить' }));

    await waitFor(() => {
      expect(sent).toMatchObject({
        name: 'Новое правило',
        trigger: 'created',
        actions: [{ kind: 'set_priority', value: '4' }],
      });
    });
  });

  it('показывает результат сухого прогона', async () => {
    // Смысл прогона — увидеть до включения, что именно изменится.
    server.use(
      listing([]),
      http.post(`${API}/api/v1/automation/preview`, () =>
        HttpResponse.json([
          {
            ticket_id: 7,
            subject: 'Не печатает принтер',
            changes: [{ field: 'priority_id', old_value: '1', new_value: '4' }],
          },
          { ticket_id: 8, subject: 'Уже критичная', changes: [] },
        ]),
      ),
    );
    renderWithProviders(<AutomationTab />);

    await userEvent.click(await screen.findByRole('button', { name: /Добавить$/ }));
    await userEvent.click(screen.getByRole('button', { name: /Сухой прогон/ }));

    expect(await screen.findByText(/Попало заявок: 2/)).toBeInTheDocument();
    expect(screen.getByText('priority_id: 1 → 4')).toBeInTheDocument();
    // Заявка, уже стоящая в нужном состоянии, отмечена отдельно: правило
    // совпало, но менять нечего.
    expect(screen.getByText('Уже в нужном состоянии')).toBeInTheDocument();
  });

  it('не предлагает оператор, не подходящий полю', async () => {
    // «Приоритет содержит 3» не сработало бы никогда, и понять почему было бы
    // негде. Сервер такую пару отвергает; форма её не показывает.
    server.use(listing([]));
    renderWithProviders(<AutomationTab />);

    await userEvent.click(await screen.findByRole('button', { name: /Добавить$/ }));
    await userEvent.click(screen.getByRole('button', { name: /Добавить условие/ }));

    // У статуса «содержит» есть.
    await userEvent.click(screen.getByRole('combobox', { name: 'Сравнение' }));
    expect(within(screen.getByRole('listbox')).getByText('содержит')).toBeInTheDocument();
    await userEvent.keyboard('{Escape}');

    // У приоритета — нет: сравнивать номер по вхождению бессмысленно.
    await userEvent.click(screen.getByRole('combobox', { name: 'Поле' }));
    await userEvent.click(within(screen.getByRole('listbox')).getByText('Приоритет'));
    await userEvent.click(screen.getByRole('combobox', { name: 'Сравнение' }));

    const options = within(screen.getByRole('listbox'));
    expect(options.getByText('равно')).toBeInTheDocument();
    expect(options.queryByText('содержит')).not.toBeInTheDocument();
  });
});
