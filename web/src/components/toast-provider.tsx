/**
 * Всплывающие уведомления об итоге действия.
 *
 * Сообщения об ошибках приходят из `ApiError` и уже содержат человекочитаемый
 * `detail` из ответа RFC 9457 — придумывать формулировки на клиенте не нужно.
 */

import { createContext, use, useCallback, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import {
  Toast,
  ToastClose,
  ToastDescription,
  ToastProvider as ToastPrimitiveProvider,
  ToastTitle,
  ToastViewport,
} from '@/components/ui/toast';
import { formatApiError } from '@/lib/errors';

type ToastVariant = 'default' | 'destructive' | 'success';

interface ToastRecord {
  id: number;
  title: string;
  description?: string;
  variant: ToastVariant;
}

interface ToastContextValue {
  notify: (title: string, options?: { description?: string; variant?: ToastVariant }) => void;
  /** Показать ошибку запроса, вытащив текст из ответа problem+json. */
  notifyError: (error: unknown, fallback: string) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

const AUTO_DISMISS_MS = 6000;

export function ToastProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const [toasts, setToasts] = useState<ToastRecord[]>([]);

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  const notify = useCallback<ToastContextValue['notify']>((title, options) => {
    const record: ToastRecord = {
      id: Date.now() + Math.random(),
      title,
      variant: options?.variant ?? 'default',
      ...(options?.description === undefined ? {} : { description: options.description }),
    };
    setToasts((current) => [...current, record]);
  }, []);

  const notifyError = useCallback<ToastContextValue['notifyError']>(
    (error, fallback) => {
      notify(fallback, {
        variant: 'destructive',
        description: formatApiError(error, fallback),
      });
    },
    [notify],
  );

  const value = useMemo(() => ({ notify, notifyError }), [notify, notifyError]);

  return (
    <ToastContext value={value}>
      <ToastPrimitiveProvider duration={AUTO_DISMISS_MS} swipeDirection="right">
        {children}
        {toasts.map((toast) => (
          <Toast
            key={toast.id}
            variant={toast.variant}
            onOpenChange={(open) => {
              if (!open) {
                dismiss(toast.id);
              }
            }}
          >
            <div className="flex flex-col gap-1">
              <ToastTitle>{toast.title}</ToastTitle>
              {toast.description && <ToastDescription>{toast.description}</ToastDescription>}
            </div>
            <ToastClose label={t('common.close')} />
          </Toast>
        ))}
        <ToastViewport />
      </ToastPrimitiveProvider>
    </ToastContext>
  );
}

export function useToast(): ToastContextValue {
  const value = use(ToastContext);
  if (!value) {
    throw new Error('useToast использован вне ToastProvider');
  }
  return value;
}
