/**
 * Правила «группа каталога → роль системы».
 *
 * Преобразования вынесены из компонента: он тогда экспортирует только
 * компонент, и горячая перезагрузка продолжает работать.
 */

/** Роли, на которые можно отобразить группу. Повторяет справочник бэкенда. */
export const ASSIGNABLE_ROLES = ['admin', 'agent', 'user'] as const;

export interface RoleRule {
  /**
   * Ключ строки в списке. Позиция для этого не годится: название группы
   * меняется прямо во время ввода, и поле теряло бы фокус на каждом символе.
   */
  id: string;
  group: string;
  role: string;
}

function newId(): string {
  return globalThis.crypto.randomUUID();
}

export function emptyRule(): RoleRule {
  return { id: newId(), group: '', role: 'agent' };
}

export function toRules(pairs: RoleRule[]): Record<string, string> {
  return Object.fromEntries(
    pairs
      .filter((pair) => pair.group.trim().length > 0)
      .map((pair) => [pair.group.trim(), pair.role]),
  );
}

export function fromRules(rules: Record<string, string>): RoleRule[] {
  return Object.entries(rules).map(([group, role]) => ({ id: newId(), group, role }));
}
