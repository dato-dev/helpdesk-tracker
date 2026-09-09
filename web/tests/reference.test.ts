/**
 * Модель переходов статусов на клиенте повторяет `app/domain/tickets.py`.
 *
 * Расхождение означало бы, что интерфейс предлагает действие, которое сервер
 * отвергнет, либо прячет допустимое.
 */

import { describe, expect, it } from 'vitest';

import { canTransition } from '@/features/tickets/reference';

describe('canTransition', () => {
  it('пропускает переход новой заявки в работу', () => {
    expect(canTransition('new', 'in_progress')).toBe(true);
  });

  it('не позволяет решить заявку, минуя работу', () => {
    expect(canTransition('new', 'resolved')).toBe(false);
  });

  it('не позволяет вернуть закрытую заявку в новую', () => {
    expect(canTransition('closed', 'new')).toBe(false);
  });

  it('разрешает переоткрыть закрытую заявку', () => {
    expect(canTransition('closed', 'in_progress')).toBe(true);
  });

  it('считает переход в тот же статус недопустимым', () => {
    expect(canTransition('new', 'new')).toBe(false);
  });

  it('не падает на неизвестном статусе', () => {
    expect(canTransition('unknown', 'closed')).toBe(false);
    expect(canTransition(undefined, 'closed')).toBe(false);
  });
});
