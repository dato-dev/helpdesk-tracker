/**
 * Подключения к трекерам задач (M12).
 *
 * Раздел закрыт ролью `admin` — как и весь экран администрирования. Клиент лишь
 * не показывает лишнего: разрешение выдаёт сервер, и подделка роли во вкладке
 * ничего не открывает (FE-05).
 *
 * Проверка соединения — не украшение: в ответе приходит учётная запись, от
 * имени которой мы ходим в трекер, и по ней отбрасывается эхо собственных
 * действий. Пока она не выполнена, защита от петли работает вполсилы, поэтому
 * непроверенное подключение показывается предупреждением.
 */

import { useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Copy, Pencil, Plug, Plus, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  checkTracker,
  createTracker,
  deleteTracker,
  getListTrackersQueryKey,
  updateTracker,
  useListTrackers,
} from '@/api/generated';
import type { TrackerIn, TrackerOut, TrackerUpdate } from '@/api/model';
import { EmptyState, ErrorState, LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { TrackerDialog } from '@/features/admin/components/tracker-dialog';

/** Адрес, который администратор прописывает на стороне трекера. */
function webhookUrl(code: string): string {
  return `${window.location.origin}/api/v1/integrations/trackers/${code}`;
}

export function TrackersTab() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();

  const query = useListTrackers();
  const [editing, setEditing] = useState<TrackerOut | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<number | null>(null);

  const refresh = () => queryClient.invalidateQueries({ queryKey: getListTrackersQueryKey() });

  const submit = async (payload: TrackerIn | TrackerUpdate) => {
    try {
      if (editing) {
        await updateTracker(editing.id, payload);
      } else {
        await createTracker(payload as TrackerIn);
      }
      await refresh();
      setOpen(false);
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

  /** Обратиться к трекеру и запомнить, кем он нас видит. */
  const check = async (tracker: TrackerOut) => {
    setBusy(tracker.id);
    try {
      const report = await checkTracker(tracker.id);
      notify(t('trackers.check'), {
        description: t('trackers.checkDone', {
          login: report.login || report.account_id,
          project: report.project,
        }),
      });
      await refresh();
    } catch (error) {
      notifyError(error, t('trackers.checkFailed'));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (tracker: TrackerOut) => {
    try {
      await deleteTracker(tracker.id);
      await refresh();
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

  const copy = async (code: string) => {
    try {
      await navigator.clipboard.writeText(webhookUrl(code));
      notify(t('trackers.urlCopied'));
    } catch {
      // Буфер обмена доступен не везде (нет разрешения, не защищённое
      // соединение). Показываем адрес, чтобы его можно было выделить руками.
      notify(t('trackers.webhookUrl'), { description: webhookUrl(code) });
    }
  };

  if (query.isPending) {
    return <LoadingState />;
  }
  if (query.isError) {
    return (
      <ErrorState
        error={query.error}
        onRetry={() => {
          void query.refetch();
        }}
      />
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-start justify-between gap-4">
        <p className="max-w-2xl text-sm text-muted-foreground">{t('trackers.intro')}</p>
        <Button
          onClick={() => {
            setEditing(null);
            setOpen(true);
          }}
        >
          <Plus aria-hidden />
          {t('admin.add')}
        </Button>
      </div>

      {query.data.length === 0 ? (
        <EmptyState title={t('trackers.empty')} description={t('trackers.emptyHint')} />
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t('trackers.name')}</TableHead>
              <TableHead className="w-28">{t('trackers.kind')}</TableHead>
              <TableHead>{t('trackers.project')}</TableHead>
              <TableHead className="w-56">{t('trackers.account')}</TableHead>
              <TableHead className="w-44" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.data.map((tracker) => (
              <TableRow key={tracker.id}>
                <TableCell>
                  <div className="flex flex-col">
                    <span className="font-medium">{tracker.name}</span>
                    <span className="text-xs text-muted-foreground">{tracker.code}</span>
                  </div>
                </TableCell>
                <TableCell>
                  <div className="flex items-center gap-2">
                    <Badge variant="outline">{tracker.kind}</Badge>
                    {!tracker.is_active && (
                      <Badge variant="secondary">{t('trackers.disabled')}</Badge>
                    )}
                  </div>
                </TableCell>
                <TableCell className="max-w-xs truncate text-sm text-muted-foreground">
                  {tracker.project}
                </TableCell>
                <TableCell className="text-sm">
                  {tracker.account_id ? (
                    <span className="font-mono text-xs">{tracker.account_id}</span>
                  ) : (
                    <span className="flex items-center gap-1 text-xs text-muted-foreground">
                      <AlertTriangle className="size-3.5 text-amber-500" aria-hidden />
                      {t('trackers.unchecked')}
                    </span>
                  )}
                  {!tracker.has_webhook_secret && (
                    <span className="mt-1 flex items-center gap-1 text-xs text-muted-foreground">
                      <AlertTriangle className="size-3.5 text-amber-500" aria-hidden />
                      {t('trackers.noSecret')}
                    </span>
                  )}
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('trackers.copyUrl')}
                    title={t('trackers.copyUrl')}
                    onClick={() => {
                      void copy(tracker.code);
                    }}
                  >
                    <Copy aria-hidden />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={busy === tracker.id}
                    aria-label={t('trackers.check')}
                    title={t('trackers.check')}
                    onClick={() => {
                      void check(tracker);
                    }}
                  >
                    <Plug aria-hidden />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('admin.editing')}
                    onClick={() => {
                      setEditing(tracker);
                      setOpen(true);
                    }}
                  >
                    <Pencil aria-hidden />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('trackers.remove')}
                    onClick={() => {
                      void remove(tracker);
                    }}
                  >
                    <Trash2 aria-hidden />
                  </Button>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}

      <TrackerDialog
        open={open}
        editing={editing}
        onOpenChange={setOpen}
        onSubmit={submit}
      />
    </div>
  );
}
