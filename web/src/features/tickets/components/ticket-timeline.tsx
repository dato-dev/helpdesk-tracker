/**
 * Лента событий заявки: переписка и журнал изменений в одном хронологическом
 * порядке.
 *
 * Раздельные списки заставляли бы сопоставлять время вручную — «статус сменили
 * до или после этого комментария?» — а именно эта последовательность и нужна
 * при разборе заявки.
 */

import { ArrowRight, MessageSquare, Trash2 } from 'lucide-react';
import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

import type { CommentOut, HistoryOut, StatusOut } from '@/api/model';
import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Markup } from '@/components/ui/markup';
import { formatDateTime, initials } from '@/lib/format';

interface TimelineProps {
  comments: CommentOut[];
  history: HistoryOut[];
  statusById: Map<number, StatusOut>;
  /** Имена авторов по идентификатору: API отдаёт в событиях только id. */
  nameById: Map<string, string>;
  canDeleteComment: (comment: CommentOut) => boolean;
  onDeleteComment: (commentId: number) => void;
}

type TimelineEntry =
  | { kind: 'comment'; at: string; comment: CommentOut }
  | { kind: 'history'; at: string; entry: HistoryOut };

export function TicketTimeline({
  comments,
  history,
  statusById,
  nameById,
  canDeleteComment,
  onDeleteComment,
}: TimelineProps) {
  const { t } = useTranslation();

  const entries = useMemo<TimelineEntry[]>(() => {
    const merged: TimelineEntry[] = [
      ...comments.map((comment) => ({
        kind: 'comment' as const,
        at: comment.created_at,
        comment,
      })),
      // Запись «добавлен комментарий» пропускается: сам комментарий уже в ленте,
      // и дублировать его строкой журнала незачем.
      ...history
        .filter((entry) => entry.field !== 'comment')
        .map((entry) => ({ kind: 'history' as const, at: entry.created_at, entry })),
    ];

    return merged.sort((left, right) => new Date(left.at).getTime() - new Date(right.at).getTime());
  }, [comments, history]);

  if (entries.length === 0) {
    return <p className="py-6 text-center text-sm text-muted-foreground">{t('timeline.empty')}</p>;
  }

  const statusName = (value: string | null): string => {
    if (!value) {
      return t('timeline.unknownValue');
    }
    return statusById.get(Number(value))?.name ?? value;
  };

  return (
    <ol className="flex flex-col gap-4">
      {entries.map((item) =>
        item.kind === 'comment' ? (
          <li key={`comment-${String(item.comment.id)}`} className="flex gap-3">
            <Avatar>
              <AvatarFallback>
                {initials(nameById.get(item.comment.author_id) ?? '?')}
              </AvatarFallback>
            </Avatar>
            <div className="min-w-0 flex-1 rounded-lg border border-border bg-card p-3">
              <div className="mb-1 flex flex-wrap items-center gap-2">
                <span className="text-sm font-medium">
                  {nameById.get(item.comment.author_id) ?? t('timeline.system')}
                </span>
                <span className="text-xs text-muted-foreground">
                  {formatDateTime(item.comment.created_at)}
                </span>
                {item.comment.is_internal && (
                  <Badge variant="warning">{t('comments.internalBadge')}</Badge>
                )}
                {canDeleteComment(item.comment) && (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="ml-auto"
                    aria-label={t('comments.delete')}
                    onClick={() => {
                      onDeleteComment(item.comment.id);
                    }}
                  >
                    <Trash2 aria-hidden />
                  </Button>
                )}
              </div>
              {/* Текст комментария — единственное место, где пользовательский
                  ввод превращается в разметку, и он проходит через DOMPurify. */}
              <Markup value={item.comment.body} />
            </div>
          </li>
        ) : (
          <li
            key={`history-${String(item.entry.id)}`}
            className="flex items-center gap-3 pl-11 text-sm text-muted-foreground"
          >
            <MessageSquare className="size-3.5 shrink-0" aria-hidden />
            <span>
              {item.entry.field === 'status_id' ? (
                <span className="inline-flex items-center gap-1.5">
                  {statusName(item.entry.old_value)}
                  <ArrowRight className="size-3" aria-hidden />
                  {statusName(item.entry.new_value)}
                </span>
              ) : (
                t('timeline.fieldChange', {
                  field: item.entry.field,
                  from: item.entry.old_value ?? t('timeline.unknownValue'),
                  to: item.entry.new_value ?? t('timeline.unknownValue'),
                })
              )}
            </span>
            <span className="text-xs">·</span>
            <span className="text-xs">
              {item.entry.actor_id
                ? (nameById.get(item.entry.actor_id) ?? t('timeline.system'))
                : t('timeline.system')}
            </span>
            <span className="text-xs">{formatDateTime(item.entry.created_at)}</span>
          </li>
        ),
      )}
    </ol>
  );
}
