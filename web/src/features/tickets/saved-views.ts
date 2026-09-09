/**
 * Сохранённые представления списка заявок.
 *
 * Набор фильтров, которому пользователь дал имя. Хранится в `localStorage`:
 * это настройка интерфейса конкретного человека на конкретной машине, серверу
 * она не нужна. Запрет на `localStorage` в проекте касается токенов (SEC-09).
 */

import { useCallback, useSyncExternalStore } from 'react';

const STORAGE_KEY = 'helpdesk.savedViews';

export interface TicketFilters {
  q?: string;
  status_id?: number;
  priority_id?: number;
}

export interface SavedView {
  id: string;
  name: string;
  filters: TicketFilters;
}

const listeners = new Set<() => void>();
let cache: SavedView[] | null = null;

function isSavedView(value: unknown): value is SavedView {
  if (typeof value !== 'object' || value === null) {
    return false;
  }
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate.id === 'string' &&
    typeof candidate.name === 'string' &&
    typeof candidate.filters === 'object' &&
    candidate.filters !== null
  );
}

function read(): SavedView[] {
  if (cache) {
    return cache;
  }
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    cache = Array.isArray(parsed) ? parsed.filter(isSavedView) : [];
  } catch {
    // Испорченное или недоступное хранилище не должно ронять список заявок.
    cache = [];
  }
  return cache;
}

function write(views: SavedView[]): void {
  cache = views;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(views));
  } catch {
    // Представление не переживёт перезагрузку — на работу это не влияет.
  }
  for (const listener of listeners) {
    listener();
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export interface SavedViewsApi {
  views: SavedView[];
  save: (name: string, filters: TicketFilters) => void;
  remove: (id: string) => void;
}

export function useSavedViews(): SavedViewsApi {
  const views = useSyncExternalStore(subscribe, read, () => []);

  const save = useCallback((name: string, filters: TicketFilters) => {
    const view: SavedView = { id: crypto.randomUUID(), name, filters };
    write([...read(), view]);
  }, []);

  const remove = useCallback((id: string) => {
    write(read().filter((view) => view.id !== id));
  }, []);

  return { views, save, remove };
}
