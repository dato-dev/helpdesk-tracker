/**
 * Разбор заявки классификатором и похожие открытые заявки (M14).
 *
 * Предложение показывается вместе с основанием — списком закрытых заявок, по
 * которым оно сделано. Без него сотруднику остаётся «система так считает», а
 * этого для решения недостаточно.
 *
 * Кнопка применяет предложение обычной правкой заявки, от имени сотрудника. То,
 * что он согласился с системой, и то, что систему никто не проверял, — разные
 * события, и в журнале они выглядят по-разному.
 *
 * Пустой ответ — обычное состояние, а не ошибка: вектор считается фоном, а на
 * маленьком архиве классификатор молчит.
 */

import { useQueryClient } from '@tanstack/react-query';
import { Check, Sparkles } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import {
  getGetTicketQueryKey,
  getListTicketHistoryQueryKey,
  useGetTicketTriage,
  useListTicketDuplicates,
  useUpdateTicket,
} from '@/api/generated';
import type { ClassSuggestion } from '@/api/model';
import { useToast } from '@/components/toast-provider';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { SimilarTicketRow } from '@/features/tickets/components/ticket-hints';
import { useReference } from '@/features/tickets/reference';

interface Props {
  ticketId: number;
  /** Категория заявки: проставленную предложением не перекрывают. */
  categoryId: number | null;
}

export function TicketTriage({ ticketId, categoryId }: Props) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();
  const reference = useReference();

  const triage = useGetTicketTriage(ticketId);
  const duplicates = useListTicketDuplicates(ticketId);
  const updateTicket = useUpdateTicket();

  const suggestion = triage.data?.category ?? null;
  const neighbours = triage.data?.neighbours ?? [];
  const similar = duplicates.data ?? [];

  const apply = async (value: number) => {
    try {
      await updateTicket.mutateAsync({ ticketId, data: { category_id: value } });
      notify(t('triage.applied'), { variant: 'success' });
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: getGetTicketQueryKey(ticketId) }),
        queryClient.invalidateQueries({ queryKey: getListTicketHistoryQueryKey(ticketId) }),
      ]);
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

  // Нечего показать: ни предложения, ни соседей, ни дублей. Пустая карточка
  // заняла бы место и ничего не сообщила.
  if (suggestion === null && neighbours.length === 0 && similar.length === 0) {
    return null;
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Sparkles className="size-4 text-muted-foreground" aria-hidden />
          {t('triage.title')}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {suggestion === null ? (
          <p className="text-sm text-muted-foreground">{t('triage.unsure')}</p>
        ) : (
          <Suggestion
            suggestion={suggestion}
            name={reference.categoryById.get(suggestion.value)?.name}
            // Совпадающую категорию применять не из чего: она уже стоит.
            canApply={categoryId !== suggestion.value}
            pending={updateTicket.isPending}
            onApply={() => {
              void apply(suggestion.value);
            }}
          />
        )}

        {neighbours.length > 0 && (
          <div className="flex flex-col gap-2">
            <p className="text-xs font-medium text-muted-foreground">{t('triage.grounds')}</p>
            <ul className="flex flex-col gap-2">
              {neighbours.map((ticket) => (
                <li key={ticket.id}>
                  <SimilarTicketRow ticket={ticket} />
                </li>
              ))}
            </ul>
          </div>
        )}

        {similar.length > 0 && (
          <div className="flex flex-col gap-2">
            <p className="text-xs font-medium text-muted-foreground">{t('duplicates.openTitle')}</p>
            <ul className="flex flex-col gap-2">
              {similar.map((ticket) => (
                <li key={ticket.id}>
                  <SimilarTicketRow ticket={ticket} />
                </li>
              ))}
            </ul>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function Suggestion({
  suggestion,
  name,
  canApply,
  pending,
  onApply,
}: {
  suggestion: ClassSuggestion;
  name: string | undefined;
  canApply: boolean;
  pending: boolean;
  onApply: () => void;
}) {
  const { t } = useTranslation();

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm">{t('triage.category')}</span>
        <Badge>{name ?? `#${String(suggestion.value)}`}</Badge>
      </div>
      {/*
       * Показывается число согласных соседей, а не одна лишь уверенность:
       * «3 из 5 похожих заявок» объясняет решение, «0.62» — нет.
       */}
      <p className="text-xs text-muted-foreground">
        {t('triage.support', {
          support: String(suggestion.support),
          total: String(suggestion.total),
          percent: Math.round(suggestion.confidence * 100).toString(),
        })}
      </p>
      {canApply && (
        <Button size="sm" variant="outline" className="self-start" disabled={pending} onClick={onApply}>
          <Check aria-hidden />
          {t('triage.apply')}
        </Button>
      )}
    </div>
  );
}
