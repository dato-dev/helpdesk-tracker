import { defineConfig } from 'orval';

/**
 * Генерация клиента API из схемы OpenAPI.
 *
 * Схема (`openapi.json`) выгружается из приложения командой
 * `uv run helpdesk export-openapi web/openapi.json` и лежит в репозитории.
 * CI сверяет её с бэкендом и перегенерирует клиент: если ответ эндпоинта
 * изменился, а фронтенд не поправлен, сборка падает на этапе типизации — это и
 * есть критерий готовности M7.
 *
 * Файлы в `src/api/` руками не правятся.
 */
export default defineConfig({
  helpdesk: {
    input: {
      target: './openapi.json',
    },
    output: {
      target: './src/api/generated.ts',
      schemas: './src/api/model',
      client: 'react-query',
      httpClient: 'fetch',
      mode: 'single',
      clean: true,
      prettier: false,
      override: {
        // Единая точка, через которую проходит каждый запрос: подстановка
        // access-токена, обновление по refresh-cookie и разбор problem+json.
        mutator: {
          path: './src/lib/http.ts',
          name: 'apiFetch',
        },
        query: {
          useQuery: true,
          signal: true,
        },
        fetch: {
          // Возвращать только полезную нагрузку. Иначе orval отдаёт объединение
          // «успех | ошибка», и каждое место вызова обязано разбирать статус
          // вручную — вместо того чтобы ошибку бросал мутатор, а TanStack Query
          // переводил запрос в состояние ошибки.
          includeHttpResponseReturnType: false,
        },
      },
    },
  },
});
