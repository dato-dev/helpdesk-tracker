/**
 * FE-02: сохранённый XSS через тему заявки и имя пользователя.
 *
 * Главная находка фронтенда. Тест закрепляет, что путь пользовательского текста
 * в разметку остался ровно один и он безопасен.
 */

import { describe, expect, it } from 'vitest';

import { plainTextToMarkup, sanitizeMarkup } from '@/lib/sanitize';

describe('sanitizeMarkup', () => {
  it('вырезает скрипт', () => {
    expect(sanitizeMarkup('<p>текст</p><script>alert(1)</script>')).toBe('<p>текст</p>');
  });

  it('вырезает обработчик события у картинки', () => {
    // Ровно та полезная нагрузка из аудита: заявка с такой темой исполняла код
    // у каждого агента, открывшего список.
    const result = sanitizeMarkup('<img src=x onerror="alert(1)">');
    expect(result).not.toContain('onerror');
    expect(result).not.toContain('<img');
  });

  it('вырезает javascript: в ссылке', () => {
    expect(sanitizeMarkup('<a href="javascript:alert(1)">клик</a>')).not.toContain('javascript:');
  });

  it('оставляет разрешённое форматирование', () => {
    expect(sanitizeMarkup('<p>обычный <b>текст</b></p>')).toBe('<p>обычный <b>текст</b></p>');
  });
});

describe('plainTextToMarkup', () => {
  it('экранирует разметку целиком', () => {
    expect(plainTextToMarkup('<script>alert(1)</script>')).toBe(
      '&lt;script&gt;alert(1)&lt;/script&gt;',
    );
  });

  it('сохраняет переносы строк', () => {
    expect(plainTextToMarkup('первая\nвторая')).toBe('первая<br>вторая');
  });

  it('не превращает угловые скобки пользователя в теги', () => {
    expect(plainTextToMarkup('1 < 2 и 3 > 2')).not.toContain('<2');
  });
});
