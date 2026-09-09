import { AlertTriangle, Inbox, Loader2, ShieldAlert } from 'lucide-react';
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { Button } from '@/components/ui/button';
import { formatApiError } from '@/lib/errors';
import { cn } from '@/lib/utils';

/**
 * Единообразные состояния загрузки, ошибки и пустого списка.
 *
 * До M7 каждая страница обрабатывала их по-своему или не обрабатывала вовсе
 * (FE-03), поэтому здесь они собраны в одном месте.
 */

export function LoadingState({ className }: { className?: string }) {
  const { t } = useTranslation();
  return (
    <div
      className={cn('flex items-center justify-center gap-2 p-8 text-muted-foreground', className)}
      role="status"
    >
      <Loader2 className="size-4 animate-spin" aria-hidden />
      <span className="text-sm">{t('common.loading')}</span>
    </div>
  );
}

export function ErrorState({
  error,
  onRetry,
  className,
}: {
  error: unknown;
  onRetry?: () => void;
  className?: string;
}) {
  const { t } = useTranslation();
  const detail = formatApiError(error, t('common.somethingWrong'));

  return (
    <div
      className={cn('flex flex-col items-center gap-3 rounded-lg border border-destructive/30 bg-destructive/5 p-8 text-center', className)}
      role="alert"
    >
      <AlertTriangle className="size-6 text-destructive" aria-hidden />
      <div>
        <p className="font-medium">{t('common.error')}</p>
        <p className="text-sm text-muted-foreground">{detail}</p>
      </div>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          {t('common.retry')}
        </Button>
      )}
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
  className,
}: {
  title: string;
  description?: string;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn('flex flex-col items-center gap-3 rounded-lg border border-dashed border-border p-10 text-center', className)}
    >
      <Inbox className="size-6 text-muted-foreground" aria-hidden />
      <div>
        <p className="font-medium">{title}</p>
        {description && <p className="text-sm text-muted-foreground">{description}</p>}
      </div>
      {action}
    </div>
  );
}

export function ForbiddenState() {
  const { t } = useTranslation();
  return (
    <div className="flex flex-col items-center gap-3 p-12 text-center" role="alert">
      <ShieldAlert className="size-7 text-muted-foreground" aria-hidden />
      <div>
        <p className="text-lg font-medium">{t('common.forbidden')}</p>
        <p className="text-sm text-muted-foreground">{t('common.forbiddenHint')}</p>
      </div>
    </div>
  );
}
