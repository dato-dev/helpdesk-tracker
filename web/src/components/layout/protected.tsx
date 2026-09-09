/**
 * Защита маршрутов.
 *
 * Проверка ролей на клиенте — это удобство, а не безопасность: решение
 * принимает сервер, и подделка роли в памяти вкладки не даст доступа ни к
 * одному эндпоинту (FE-05, SEC-01). Смысл проверки здесь в том, чтобы не
 * показывать раздел, который всё равно ответит 403.
 */

import { Navigate } from '@tanstack/react-router';
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { ForbiddenState } from '@/components/states';
import { LoadingState } from '@/components/states';
import { useSession } from '@/features/auth/session';

export function RequireSession({ children }: { children: ReactNode }) {
  const { status } = useSession();
  const { t } = useTranslation();

  if (status === 'checking') {
    // Пока сессия не проверена, показывать нельзя ни содержимое, ни экран
    // входа: и то и другое мигало бы при каждой перезагрузке страницы.
    return (
      <div className="flex min-h-screen items-center justify-center">
        <LoadingState className="p-0" />
        <span className="sr-only">{t('auth.checking')}</span>
      </div>
    );
  }

  if (status === 'anonymous') {
    return <Navigate to="/login" replace />;
  }

  return <>{children}</>;
}

export function RequireRole({
  children,
  allow,
}: {
  children: ReactNode;
  allow: 'staff' | 'admin';
}) {
  const { isStaff, isAdmin } = useSession();
  const permitted = allow === 'admin' ? isAdmin : isStaff;
  return permitted ? <>{children}</> : <ForbiddenState />;
}

/** Экран входа не нужен тому, кто уже вошёл. */
export function RedirectIfAuthenticated({ children }: { children: ReactNode }) {
  const { status } = useSession();

  if (status === 'checking') {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <LoadingState className="p-0" />
      </div>
    );
  }

  return status === 'authenticated' ? <Navigate to="/" replace /> : <>{children}</>;
}
