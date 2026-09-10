/**
 * Возврат от внешнего провайдера.
 *
 * Провайдер приводит пользователя сюда с кодом авторизации в адресной строке.
 * Код немедленно меняется на сессию системы, а адрес заменяется — иначе он
 * остался бы в истории браузера и в заголовке Referer при следующем переходе.
 */

import { useNavigate, useSearch } from '@tanstack/react-router';
import { LifeBuoy } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { Button } from '@/components/ui/button';
import { useSession } from '@/features/auth/session';
import { formatApiError } from '@/lib/errors';

export function SsoCallbackPage() {
  const { t } = useTranslation();
  const { signInWithSso } = useSession();
  const navigate = useNavigate();
  const search = useSearch({ from: '/auth/callback' });
  const [error, setError] = useState<string | null>(null);
  // Обмен одноразовый: повторная отправка того же кода закончится отказом,
  // поэтому эффект не должен срабатывать дважды в строгом режиме React.
  const started = useRef(false);

  useEffect(() => {
    if (started.current) {
      return;
    }
    started.current = true;

    const { code, state, error: providerError } = search;

    if (providerError) {
      setError(t('auth.ssoProviderRefused'));
      return;
    }
    if (!code || !state) {
      setError(t('auth.ssoMissingCode'));
      return;
    }

    void (async () => {
      try {
        await signInWithSso(code, state);
        await navigate({ to: '/', replace: true });
      } catch (cause) {
        setError(formatApiError(cause, t('common.somethingWrong')));
      }
    })();
  }, [navigate, search, signInWithSso, t]);

  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-4 px-4 text-center">
      <div className="flex items-center gap-2 text-primary">
        <LifeBuoy className="size-5" aria-hidden />
        <span className="font-semibold">{t('app.name')}</span>
      </div>

      {error ? (
        <>
          <p role="alert" className="max-w-sm text-sm text-destructive">
            {error}
          </p>
          <Button asChild variant="outline">
            <a href="/login">{t('auth.ssoBackToLogin')}</a>
          </Button>
        </>
      ) : (
        <p className="text-sm text-muted-foreground">{t('auth.ssoCompleting')}</p>
      )}
    </div>
  );
}
