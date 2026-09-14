/**
 * Черновик ответа и сводка переписки в карточке заявки (M14).
 *
 * Главное, что проверяется: черновик попадает в поле ответа, а не в переписку.
 * Отправляет его сотрудник — система заявителю не пишет ничего, что бы модель
 * ни вернула.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { HttpResponse, http } from 'msw';
import { describe, expect, it, vi } from 'vitest';

import { TicketAssistant } from '@/features/tickets/components/ticket-assistant';

import { API } from './msw/handlers';
import { server } from './msw/server';
import { renderWithProviders } from './utils';

const TICKET = 42;

function answers(path: 'draft' | 'summary', text: string) {
  return http.post(`${API}/api/v1/tickets/${TICKET}/${path}`, () =>
    HttpResponse.json({ text, model: 'fake-model-1', based_on: [] }),
  );
}

function refuses(path: 'draft' | 'summary', detail: string) {
  return http.post(`${API}/api/v1/tickets/${TICKET}/${path}`, () =>
    HttpResponse.json(
      { type: 'about:blank', title: 'Нарушено правило', status: 422, detail },
      { status: 422, headers: { 'Content-Type': 'application/problem+json' } },
    ),
  );
}

const HISTORY = http.get(`${API}/api/v1/tickets/${TICKET}/history`, () => HttpResponse.json([]));

describe('Помощь модели в карточке заявки', () => {
  it('кладёт черновик в поле ответа, а не в переписку', async () => {
    server.use(answers('draft', 'Перезапустите службу печати'), HISTORY);
    const onDraft = vi.fn();
    renderWithProviders(
      <TicketAssistant ticketId={TICKET} hasConversation onDraft={onDraft} />,
    );

    await userEvent.click(await screen.findByRole('button', { name: /Черновик ответа/ }));

    await waitFor(() => {
      expect(onDraft).toHaveBeenCalledWith('Перезапустите службу печати');
    });
  });

  it('показывает сводку в диалоге', async () => {
    server.use(answers('summary', 'Проблема с печатью, ждут замены картриджа'), HISTORY);
    renderWithProviders(
      <TicketAssistant ticketId={TICKET} hasConversation onDraft={vi.fn()} />,
    );

    await userEvent.click(await screen.findByRole('button', { name: /Сводка переписки/ }));

    expect(await screen.findByText(/ждут замены картриджа/)).toBeInTheDocument();
    // Рядом со сводкой стоит предупреждение: модель может ошибаться, и текст
    // никем не проверен.
    expect(screen.getByText(/модель может ошибаться/i)).toBeInTheDocument();
  });

  it('не предлагает сводить пустую переписку', async () => {
    // Описание сотрудник читает и так, а обращение ради его пересказа —
    // потраченные деньги.
    server.use(HISTORY);
    renderWithProviders(
      <TicketAssistant ticketId={TICKET} hasConversation={false} onDraft={vi.fn()} />,
    );

    expect(await screen.findByRole('button', { name: /Сводка переписки/ })).toBeDisabled();
  });

  it('показывает текст отказа сервера', async () => {
    // Ненастроенная модель, исчерпанный лимит и недоступный поставщик
    // объясняются ответом по RFC 9457 — своих формулировок у экрана нет.
    server.use(refuses('draft', 'Генеративная модель не настроена'), HISTORY);
    const onDraft = vi.fn();
    renderWithProviders(
      <TicketAssistant ticketId={TICKET} hasConversation onDraft={onDraft} />,
    );

    await userEvent.click(await screen.findByRole('button', { name: /Черновик ответа/ }));

    expect(await screen.findByText(/не настроена/)).toBeInTheDocument();
    expect(onDraft).not.toHaveBeenCalled();
  });
});
