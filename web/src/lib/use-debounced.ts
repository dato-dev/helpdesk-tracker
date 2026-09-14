import { useEffect, useState } from 'react';

/**
 * Значение, отстающее от исходного на заданную паузу.
 *
 * Нужен там, где за каждым изменением поля стоит запрос: подсказки по базе
 * знаний и поиск дубликатов вызываются на ввод, а вектор запроса считает
 * внешняя модель. Без паузы фраза из десяти букв означала бы десять обращений
 * к ней, из которых девять никому не нужны.
 *
 * Пауза сбрасывается на каждое изменение: запрос уходит, когда человек
 * перестал печатать, а не по расписанию.
 */
export function useDebounced<T>(value: T, delayMs: number): T {
  const [delayed, setDelayed] = useState(value);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDelayed(value);
    }, delayMs);
    return () => {
      clearTimeout(timer);
    };
  }, [value, delayMs]);

  return delayed;
}
