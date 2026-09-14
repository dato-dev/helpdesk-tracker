/**
 * Задачи трекера, связанные с заявкой (M12).
 *
 * Кнопка отвечает «поставлено в очередь», а не «создано»: задачу заводит
 * фоновый воркер, и до тех пор связь существует в состоянии `pending`.
 * Показывать это обязательно — иначе сотрудник, не увидев ссылки сразу, нажмёт
 * ещё раз.
 *
 * Список видят все, кому видна сама заявка; заводить задачу может только
 * сотрудник: решать, что обращение пора отдать разработчикам, — его работа.
 */

import { useQueryClient } from '@tanstack/react-query';
import { CircleDot, ExternalLink, GitMerge, Loader2, Plus } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  getListTicketLinksQueryKey,
  linkTicket,
  useListTicketLinks,
  useListTrackers,
} from '@/api/generated';
import { LinkState } from '@/api/model';
import type { LinkOut } from '@/api/model';
import { EmptyState, LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { formatDateTime } from '@/lib/format';

type Variant = 'default' | 'secondary' | 'outline' | 'success';

function stateVariant(state: LinkState): Variant {
  switch (state) {
    case LinkState.merged:
    case LinkState.closed:
      return 'success';
    case LinkState.open:
      return 'default';
    default:
      return 'secondary';
  }
}

function StateIcon({ state }: { state: LinkState }) {
  if (state === LinkState.pending) {
    return <Loader2 className="size-4 animate-spin text-muted-foreground" aria-hidden />;
  }
  if (state === LinkState.merged) {
    return <GitMerge className="size-4 text-muted-foreground" aria-hidden />;
  }
  return <CircleDot className="size-4 text-muted-foreground" aria-hidden />;
}

interface Props {
  ticketId: number;
  /** Заводить задачи может только сотрудник; заявитель список только видит. */
  canLink: boolean;
}

export function TicketLinks({ ticketId, canLink }: Props) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();

  const linksQuery = useListTicketLinks(ticketId);
  // Список трекеров доступен только администратору, поэтому заявителю он не
  // запрашивается вовсе: иначе каждая карточка заявки давала бы 403 в консоли.
  const trackersQuery = useListTrackers({ query: { enabled: canLink } });

  const [selected, setSelected] = useState<string>('');
  const [saving, setSaving] = useState(false);

  const available = (trackersQuery.data ?? []).filter((tracker) => tracker.is_active);

  // Единственный трекер выбран заранее: список из одного пункта — лишний шаг
  // там, где выбирать не из чего. Явный выбор перекрывает умолчание.
  const only = available.length === 1 ? String(available[0]?.id) : '';
  const effective = selected || only;

  const create = async () => {
    if (!effective) {
      return;
    }
    setSaving(true);
    try {
      await linkTicket(ticketId, { connection_id: Number(effective) });
      notify(t('links.queued'), { description: t('links.queuedHint') });
      await queryClient.invalidateQueries({
        queryKey: getListTicketLinksQueryKey(ticketId),
      });
      setSelected('');
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    } finally {
      setSaving(false);
    }
  };

  const links: LinkOut[] = linksQuery.data ?? [];

  // Блок не показывается вовсе, когда и связей нет, и завести их некому: пустая
  // карточка у заявителя только занимает место.
  if (!canLink && links.length === 0) {
    return null;
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t('links.title')}</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {linksQuery.isPending ? (
          <LoadingState />
        ) : links.length === 0 ? (
          <EmptyState title={t('links.empty')} description={t('links.emptyHint')} />
        ) : (
          <ul className="flex flex-col gap-2">
            {links.map((link) => (
              <li
                key={link.id}
                className="flex flex-wrap items-center gap-3 rounded-md border border-border p-3"
              >
                <StateIcon state={link.state} />
                <div className="min-w-40 flex-1">
                  <span className="block text-sm font-medium">
                    {link.title ?? t('links.pendingTitle')}
                  </span>
                  <span className="block text-xs text-muted-foreground">
                    {link.tracker_name}
                    {link.external_id ? ` · #${link.external_id}` : ''}
                    {link.last_synced_at ? ` · ${formatDateTime(link.last_synced_at)}` : ''}
                  </span>
                </div>
                <Badge variant={stateVariant(link.state)}>{t(`links.state.${link.state}`)}</Badge>
                {link.url && (
                  <Button asChild variant="outline" size="sm">
                    <a href={link.url} target="_blank" rel="noreferrer noopener">
                      <ExternalLink aria-hidden />
                      {t('links.open')}
                    </a>
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}

        {canLink && available.length > 0 && (
          <div className="flex flex-wrap items-end gap-2">
            <Select value={effective} onValueChange={setSelected}>
              <SelectTrigger className="w-64" aria-label={t('links.tracker')}>
                <SelectValue placeholder={t('links.tracker')} />
              </SelectTrigger>
              <SelectContent>
                {available.map((tracker) => (
                  <SelectItem key={tracker.id} value={String(tracker.id)}>
                    {tracker.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button
              disabled={!effective || saving}
              onClick={() => {
                void create();
              }}
            >
              <Plus aria-hidden />
              {t('links.create')}
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
