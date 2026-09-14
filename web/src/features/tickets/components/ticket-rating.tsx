/**
 * Оценка работы по заявке — CSAT (M15).
 *
 * Ставит её заявитель на своей решённой заявке: качество работы оценивает тот,
 * для кого её выполняли ([ADR-0018](../../../../docs/adr/0018-analytics-and-csat.md)).
 *
 * Сотруднику карточка показывает уже поставленную оценку — отзыв о его работе, —
 * но поставить свою он не может: сервер отвечает «не найдена», как и на чужую
 * заявку.
 */

import { useQueryClient } from '@tanstack/react-query';
import { Star } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { getGetTicketRatingQueryKey, useGetTicketRating, useRateTicket } from '@/api/generated';
import { useToast } from '@/components/toast-provider';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Label } from '@/components/ui/label';
import { Markup } from '@/components/ui/markup';
import { Textarea } from '@/components/ui/textarea';
import { cn } from '@/lib/utils';

const SCORES = [1, 2, 3, 4, 5] as const;

interface Props {
  ticketId: number;
  /** Оценить можно только завершённую работу. */
  isFinished: boolean;
  /** Ставит оценку автор заявки; остальные её только видят. */
  canRate: boolean;
}

export function TicketRating({ ticketId, isFinished, canRate }: Props) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();

  const query = useGetTicketRating(ticketId);
  const rate = useRateTicket();

  const [score, setScore] = useState<number>(0);
  const [comment, setComment] = useState('');

  const submit = async () => {
    try {
      await rate.mutateAsync({ ticketId, data: { score, comment: comment.trim() || null } });
      await queryClient.invalidateQueries({ queryKey: getGetTicketRatingQueryKey(ticketId) });
      notify(t('rating.sent'), { variant: 'success' });
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

  const existing = query.data;

  // Заявка в работе: оценивать нечего, а пустая карточка только занимает место.
  if (!isFinished && !existing) {
    return null;
  }

  if (existing) {
    return (
      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t('rating.yours')}</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          <Stars value={existing.score} />
          {existing.comment && <Markup value={existing.comment} />}
        </CardContent>
      </Card>
    );
  }

  if (!canRate) {
    return null;
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">{t('rating.title')}</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <p className="text-sm text-muted-foreground">{t('rating.hint')}</p>

        <div className="flex gap-1">
          {SCORES.map((value) => (
            <button
              key={value}
              type="button"
              aria-label={t('rating.score', { score: value })}
              aria-pressed={score === value}
              onClick={() => {
                setScore(value);
              }}
              className="rounded p-1 text-muted-foreground transition-colors hover:text-warning"
            >
              <Star
                className={cn('size-6', value <= score && 'fill-warning text-warning')}
                aria-hidden
              />
            </button>
          ))}
        </div>

        <div className="flex flex-col gap-1.5">
          <Label htmlFor="rating-comment">{t('rating.comment')}</Label>
          <Textarea
            id="rating-comment"
            rows={3}
            value={comment}
            onChange={(event) => {
              setComment(event.target.value);
            }}
          />
        </div>

        <Button
          className="self-start"
          disabled={score === 0 || rate.isPending}
          onClick={() => {
            void submit();
          }}
        >
          {t('rating.send')}
        </Button>
      </CardContent>
    </Card>
  );
}

function Stars({ value }: { value: number }) {
  const { t } = useTranslation();

  return (
    <span className="flex items-center gap-1" aria-label={t('rating.score', { score: value })}>
      {SCORES.map((item) => (
        <Star
          key={item}
          className={cn('size-5 text-muted-foreground', item <= value && 'fill-warning text-warning')}
          aria-hidden
        />
      ))}
    </span>
  );
}
