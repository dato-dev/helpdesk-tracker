/** Общая обвязка для тестов компонентов. */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  RouterProvider,
} from '@tanstack/react-router';
import { render, type RenderResult } from '@testing-library/react';
import type { ReactNode } from 'react';
import { I18nextProvider } from 'react-i18next';

import { ToastProvider } from '@/components/toast-provider';
import { SessionProvider } from '@/features/auth/session';
import { i18next } from '@/lib/i18n';

/**
 * Отрисовать компонент внутри провайдеров приложения.
 *
 * Маршрутизатор нужен даже там, где маршруты не проверяются: компоненты
 * пользуются `Link` и `useNavigate`. История — в памяти, чтобы тест не зависел
 * от адресной строки.
 */
export function renderWithProviders(ui: ReactNode, { path = '/' } = {}): RenderResult {
  const queryClient = new QueryClient({
    defaultOptions: {
      // Повторы превратили бы проверку ошибки в ожидание таймаутов.
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });

  const rootRoute = createRootRoute();
  const indexRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: '/',
    component: () => <>{ui}</>,
  });
  const ticketRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: '/tickets/$ticketId',
    component: () => <>{ui}</>,
  });

  // Маршруты статей нужны подсказкам и списку базы знаний: `Link` требует
  // существующего назначения, иначе роутер отказывается его построить.
  const knowledgeRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: '/knowledge/$articleId',
    component: () => <>{ui}</>,
  });
  const knowledgeEditRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: '/knowledge/$articleId/edit',
    component: () => <>{ui}</>,
  });

  const router = createRouter({
    routeTree: rootRoute.addChildren([
      indexRoute,
      ticketRoute,
      knowledgeRoute,
      knowledgeEditRoute,
    ]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });

  return render(
    <I18nextProvider i18n={i18next}>
      <QueryClientProvider client={queryClient}>
        <ToastProvider>
          <SessionProvider>
            <RouterProvider router={router} />
          </SessionProvider>
        </ToastProvider>
      </QueryClientProvider>
    </I18nextProvider>,
  );
}
