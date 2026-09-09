import { plainTextToMarkup, sanitizeMarkup } from '@/lib/sanitize';
import { cn } from '@/lib/utils';

interface MarkupProps {
  /** Исходный текст. Обычный текст по умолчанию, HTML — при `html`. */
  value: string;
  html?: boolean;
  className?: string;
}

/**
 * Единственное место в приложении, где разметка попадает в DOM минуя JSX.
 *
 * Правило ESLint запрещает `dangerouslySetInnerHTML` везде; исключение сделано
 * здесь и только здесь, потому что значение уже прошло через DOMPurify
 * (`src/lib/sanitize.ts`). Держать одну такую точку — единственный способ
 * проверять её на ревью: до M7 экранирование стояло в одном месте из
 * девятнадцати (FE-02).
 */
export function Markup({ value, html = false, className }: MarkupProps) {
  const safe = html ? sanitizeMarkup(value) : plainTextToMarkup(value);
  return (
    <div
      className={cn('whitespace-pre-wrap break-words text-sm leading-relaxed', className)}
      // eslint-disable-next-line no-restricted-syntax -- значение очищено DOMPurify выше
      dangerouslySetInnerHTML={{ __html: safe }}
    />
  );
}
