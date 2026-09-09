/**
 * Справочники заявок: статусы, приоритеты, категории, политики SLA.
 *
 * Читаются почти на каждом экране и меняются раз в месяц, поэтому лежат в кэше
 * TanStack Query долго. На бэкенде они кэшируются в Valkey (ARCH-06) — здесь
 * второй уровень того же решения, чтобы переход между экранами не порождал
 * четыре запроса каждый раз.
 */

import { useMemo } from 'react';

import {
  useListCategories,
  useListPriorities,
  useListSlaPolicies,
  useListStatuses,
} from '@/api/generated';
import type { CategoryOut, PriorityOut, SLAOut, StatusOut } from '@/api/model';
import { referenceQueryOptions } from '@/lib/query-client';

/**
 * Коды статусов. Повторяют `app/domain/tickets.py::TicketStatusCode`:
 * числовые идентификаторы зависят от порядка строк в справочнике и на разных
 * стендах различаются, поэтому интерфейс опирается на коды.
 */
export const STATUS_CODES = ['new', 'in_progress', 'pending', 'resolved', 'closed'] as const;
export type StatusCode = (typeof STATUS_CODES)[number];

/**
 * Допустимые переходы статусов. Копия таблицы из `app/domain/tickets.py`.
 *
 * Дублирование намеренное и одностороннее: сервер остаётся единственным, кто
 * принимает решение, а клиент лишь не предлагает заведомо отвергаемое действие
 * — иначе доска показывала бы колонки, в которые карточку не перетащить.
 */
const TRANSITIONS: Record<StatusCode, readonly StatusCode[]> = {
  new: ['in_progress', 'closed'],
  in_progress: ['pending', 'resolved', 'closed'],
  pending: ['in_progress', 'resolved', 'closed'],
  resolved: ['closed', 'in_progress'],
  closed: ['in_progress'],
};

export function canTransition(from: string | undefined, to: string | undefined): boolean {
  if (!from || !to || from === to) {
    return false;
  }
  const allowed = TRANSITIONS[from as StatusCode] as readonly string[] | undefined;
  return allowed?.includes(to) ?? false;
}

export interface ReferenceData {
  statuses: StatusOut[];
  priorities: PriorityOut[];
  categories: CategoryOut[];
  slaPolicies: SLAOut[];
  statusById: Map<number, StatusOut>;
  priorityById: Map<number, PriorityOut>;
  categoryById: Map<number, CategoryOut>;
  slaById: Map<number, SLAOut>;
  isLoading: boolean;
}

function indexById<T extends { id: number }>(items: T[]): Map<number, T> {
  return new Map(items.map((item) => [item.id, item]));
}

/** Все справочники разом, вместе с индексами для подстановки названий. */
export function useReference(): ReferenceData {
  const statuses = useListStatuses({ query: referenceQueryOptions });
  const priorities = useListPriorities({ query: referenceQueryOptions });
  const categories = useListCategories({ query: referenceQueryOptions });
  const slaPolicies = useListSlaPolicies({ query: referenceQueryOptions });

  return useMemo(() => {
    const statusItems = statuses.data ?? [];
    const priorityItems = priorities.data ?? [];
    const categoryItems = categories.data ?? [];
    const slaItems = slaPolicies.data ?? [];

    return {
      statuses: statusItems,
      priorities: priorityItems,
      categories: categoryItems,
      slaPolicies: slaItems,
      statusById: indexById(statusItems),
      priorityById: indexById(priorityItems),
      categoryById: indexById(categoryItems),
      slaById: indexById(slaItems),
      isLoading:
        statuses.isLoading || priorities.isLoading || categories.isLoading || slaPolicies.isLoading,
    };
  }, [statuses, priorities, categories, slaPolicies]);
}

/** Оформление бейджа статуса: цвет несёт тот же смысл, что и подпись. */
export function statusVariant(code: string | undefined): 'default' | 'secondary' | 'success' | 'warning' {
  switch (code) {
    case 'resolved':
    case 'closed':
      return 'success';
    case 'pending':
      return 'warning';
    case 'in_progress':
      return 'default';
    default:
      return 'secondary';
  }
}

/** Оформление бейджа приоритета по весу из справочника. */
export function priorityVariant(weight: number | undefined): 'secondary' | 'warning' | 'destructive' {
  const HIGH = 70;
  const MEDIUM = 40;
  if (weight === undefined) {
    return 'secondary';
  }
  if (weight >= HIGH) {
    return 'destructive';
  }
  return weight >= MEDIUM ? 'warning' : 'secondary';
}
