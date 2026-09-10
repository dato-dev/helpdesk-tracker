/**
 * Кнопки входа через внешних провайдеров.
 *
 * Список приходит с сервера, а не зашит в интерфейс: подключение провайдера —
 * операция администратора, и новая кнопка должна появляться без пересборки
 * фронтенда. Пустой список означает, что провайдеров нет, — тогда блок не
 * показывается вовсе и экран входа выглядит как прежде.
 */

import { useQuery } from '@tanstack/react-query';
import { KeyRound } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { getListSsoProvidersQueryOptions, startSsoLogin } from '@/api/generated';
import { Button } from '@/components/ui/button';
import { formatApiError } from '@/lib/errors';

export function SsoButtons() {
  const { t } = useTranslation();
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Ошибка запроса списка намеренно не показывается: провайдеров может не быть
  // вовсе, и сообщение о недоступности SSO на экране входа по паролю только
  // пугало бы. Вход паролем от этого не зависит.
  const { data: providers } = useQuery({
    ...getListSsoProvidersQueryOptions(),
    retry: false,
  });

  if (!providers || providers.length === 0) {
    return null;
  }

  const start = async (code: string) => {
    setPending(code);
    setError(null);
    try {
      const { authorization_url } = await startSsoLogin(code);
      // Полная перезагрузка, а не переход роутером: адрес принадлежит
      // провайдеру, и SPA его отрисовать не может.
      window.location.assign(authorization_url);
    } catch (cause) {
      setError(formatApiError(cause, t('common.somethingWrong')));
      setPending(null);
    }
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-3" aria-hidden>
        <span className="h-px flex-1 bg-border" />
        <span className="text-xs text-muted-foreground">{t('auth.ssoDivider')}</span>
        <span className="h-px flex-1 bg-border" />
      </div>

      {providers.map((provider) => (
        <Button
          key={provider.code}
          type="button"
          variant="outline"
          disabled={pending !== null}
          onClick={() => void start(provider.code)}
        >
          <KeyRound className="size-4" aria-hidden />
          {pending === provider.code ? t('auth.ssoRedirecting') : provider.name}
        </Button>
      ))}

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
