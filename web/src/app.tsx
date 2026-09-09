import { QueryClientProvider } from '@tanstack/react-query';
import { RouterProvider } from '@tanstack/react-router';
import { useState } from 'react';

import { ThemeProvider } from '@/components/theme-provider';
import { ToastProvider } from '@/components/toast-provider';
import { SessionProvider } from '@/features/auth/session';
import { createQueryClient } from '@/lib/query-client';
import { router } from '@/router';

/**
 * Сборка приложения из провайдеров.
 *
 * Порядок важен: `SessionProvider` обращается к TanStack Query (сбрасывает кэш
 * при выходе), а показывает ошибки через `ToastProvider`.
 */
export function App() {
  // Клиент создаётся один раз на жизнь приложения, но через состояние: в тестах
  // и при горячей перезагрузке модуль переиспользуется, и общий кэш протёк бы
  // из одного теста в другой.
  const [queryClient] = useState(createQueryClient);

  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <ToastProvider>
          <SessionProvider>
            <RouterProvider router={router} />
          </SessionProvider>
        </ToastProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}
