import { type ClassValue, clsx } from 'clsx';
import { twMerge } from 'tailwind-merge';

/**
 * Собрать список классов, разрешая конфликты Tailwind.
 *
 * Без `twMerge` пара «`p-2` из компонента, `p-4` из места вызова» зависела бы
 * от порядка правил в собранном CSS, а не от порядка аргументов.
 */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}
