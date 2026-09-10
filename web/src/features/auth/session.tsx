/**
 * Сессия пользователя.
 *
 * Access-токен живёт в памяти (`lib/auth-store`), refresh — в httpOnly-cookie,
 * поэтому при загрузке страницы приложение не знает, вошёл пользователь или
 * нет. Оно просто спрашивает `/auth/me`: если access-токена нет, `apiFetch`
 * сам попробует обменять cookie и повторить запрос. Успех означает открытую
 * сессию, 401 — что входить придётся заново.
 */

import { useQueryClient } from '@tanstack/react-query';
import { createContext, use, useCallback, useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';

import {
  completeSsoLogin,
  getCurrentUser,
  login as loginRequest,
  logout as logoutRequest,
} from '@/api/generated';
import type { MeOut } from '@/api/model';
import { clearAccessToken, setAccessToken } from '@/lib/auth-store';

export const ROLE_ADMIN = 'admin';
export const ROLE_AGENT = 'agent';
export const ROLE_USER = 'user';

/** Роли, которым доступны чужие заявки. Повторяет `STAFF_ROLES` бэкенда. */
const STAFF_ROLES = [ROLE_ADMIN, ROLE_AGENT];

type SessionStatus = 'checking' | 'authenticated' | 'anonymous';

interface SessionContextValue {
  status: SessionStatus;
  user: MeOut | null;
  /**
   * Роли пользователя. Определяют, какие пункты меню показывать, — но не
   * доступ: решение принимает сервер, клиентская проверка лишь избавляет от
   * заведомо провальных экранов (FE-05).
   */
  roles: readonly string[];
  isStaff: boolean;
  isAdmin: boolean;
  signIn: (email: string, password: string) => Promise<void>;
  /**
   * Завершение входа через внешнего провайдера: код авторизации меняется на
   * сессию системы. Токены провайдера сюда не попадают — приложение работает
   * только со своими.
   */
  signInWithSso: (code: string, state: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const SessionContext = createContext<SessionContextValue | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<SessionStatus>('checking');
  const [user, setUser] = useState<MeOut | null>(null);

  const loadProfile = useCallback(async () => {
    const profile = await getCurrentUser();
    setUser(profile);
    setStatus('authenticated');
  }, []);

  useEffect(() => {
    let cancelled = false;

    void (async () => {
      try {
        const profile = await getCurrentUser();
        if (!cancelled) {
          setUser(profile);
          setStatus('authenticated');
        }
      } catch {
        if (!cancelled) {
          setUser(null);
          setStatus('anonymous');
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  const signIn = useCallback(
    async (email: string, password: string) => {
      const tokens = await loginRequest({ email, password });
      // Из ответа берётся только access-токен. refresh_token в теле тоже есть —
      // он нужен клиентам без cookie (CLI, тесты), — но браузерный клиент его
      // намеренно игнорирует: в браузере действует cookie (SEC-09).
      setAccessToken(tokens.access_token);
      await loadProfile();
    },
    [loadProfile],
  );

  const signInWithSso = useCallback(
    async (code: string, state: string) => {
      const tokens = await completeSsoLogin({ code, state });
      setAccessToken(tokens.access_token);
      await loadProfile();
    },
    [loadProfile],
  );

  const signOut = useCallback(async () => {
    let endSessionUrl: string | null = null;
    try {
      endSessionUrl = (await logoutRequest()).end_session_url ?? null;
    } finally {
      // Локальное состояние очищается в любом случае: если сервер недоступен,
      // держать пользователя в интерфейсе с мёртвой сессией бессмысленно.
      clearAccessToken();
      setUser(null);
      setStatus('anonymous');
      queryClient.clear();
    }

    // Сессия у провайдера остаётся открытой после закрытия нашей: без перехода
    // по этому адресу нажатие «Войти» немедленно вернёт пользователя обратно,
    // не спросив ничего.
    if (endSessionUrl) {
      window.location.assign(endSessionUrl);
    }
  }, [queryClient]);

  const value = useMemo<SessionContextValue>(() => {
    const roles = user?.roles ?? [];
    return {
      status,
      user,
      roles,
      isStaff: roles.some((role) => STAFF_ROLES.includes(role)),
      isAdmin: roles.includes(ROLE_ADMIN),
      signIn,
      signInWithSso,
      signOut,
    };
  }, [status, user, signIn, signInWithSso, signOut]);

  return <SessionContext value={value}>{children}</SessionContext>;
}

export function useSession(): SessionContextValue {
  const value = use(SessionContext);
  if (!value) {
    throw new Error('useSession использован вне SessionProvider');
  }
  return value;
}
