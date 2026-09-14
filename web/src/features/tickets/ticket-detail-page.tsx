/** Карточка заявки: свойства, лента событий, смена статуса, переписка. */

import { useQueryClient } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Send, Trash2 } from 'lucide-react';
import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  getListTicketCommentsQueryKey,
  getListTicketHistoryQueryKey,
  getGetTicketQueryKey,
  useAddTicketComment,
  useChangeTicketStatus,
  useDeleteComment,
  useDeleteTicket,
  useGetTicket,
  useGetTicketTriage,
  useListTicketComments,
  useListTicketHistory,
  useListUsers,
} from '@/api/generated';
import type { CommentOut } from '@/api/model';
import { PageHeader } from '@/components/page-header';
import { ErrorState, LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Label } from '@/components/ui/label';
import { Markup } from '@/components/ui/markup';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Separator } from '@/components/ui/separator';
import { Textarea } from '@/components/ui/textarea';
import { useSession } from '@/features/auth/session';
import { TicketAssistant } from '@/features/tickets/components/ticket-assistant';
import { TicketBadges } from '@/features/tickets/components/ticket-badges';
import { TicketLinks } from '@/features/tickets/components/ticket-links';
import { TicketRating } from '@/features/tickets/components/ticket-rating';
import { TicketTimeline } from '@/features/tickets/components/ticket-timeline';
import { TicketTriage } from '@/features/tickets/components/ticket-triage';
import { canTransition, useReference } from '@/features/tickets/reference';
import { formatDateTime } from '@/lib/format';

const USER_PAGE_SIZE = 200;

export function TicketDetailPage({ ticketId }: { ticketId: number }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();
  const { user, isStaff, isAdmin } = useSession();
  const reference = useReference();

  const ticketQuery = useGetTicket(ticketId);
  const commentsQuery = useListTicketComments(ticketId);
  const historyQuery = useListTicketHistory(ticketId);

  // Имена авторов: комментарии и журнал содержат только идентификаторы, а
  // список пользователей доступен лишь сотрудникам (SEC-01).
  const usersQuery = useListUsers({ limit: USER_PAGE_SIZE }, { query: { enabled: isStaff } });

  // Тот же запрос, что рисует карточку разбора: TanStack Query отдаёт обоим
  // один ответ. Отсюда же известно, настроена ли генеративная модель, — ради
  // двух кнопок отдельный запрос на каждой карточке заводить незачем.
  const triageQuery = useGetTicketTriage(ticketId, { query: { enabled: isStaff } });

  const addComment = useAddTicketComment();
  const changeStatus = useChangeTicketStatus();
  const removeComment = useDeleteComment();
  const removeTicket = useDeleteTicket();

  const [body, setBody] = useState('');
  const [isInternal, setInternal] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const nameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of usersQuery.data?.items ?? []) {
      map.set(item.id, item.full_name);
    }
    const ticket = ticketQuery.data;
    if (ticket?.requester) {
      map.set(ticket.requester.id, ticket.requester.full_name);
    }
    if (ticket?.assignee) {
      map.set(ticket.assignee.id, ticket.assignee.full_name);
    }
    if (user) {
      map.set(user.id, user.full_name);
    }
    return map;
  }, [usersQuery.data, ticketQuery.data, user]);

  const invalidateTicket = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: getGetTicketQueryKey(ticketId) }),
      queryClient.invalidateQueries({ queryKey: getListTicketCommentsQueryKey(ticketId) }),
      queryClient.invalidateQueries({ queryKey: getListTicketHistoryQueryKey(ticketId) }),
      queryClient.invalidateQueries({ queryKey: ['/api/v1/tickets/'] }),
    ]);
  };

  if (ticketQuery.isPending) {
    return <LoadingState />;
  }

  if (ticketQuery.isError) {
    return (
      <ErrorState
        error={ticketQuery.error}
        onRetry={() => {
          void ticketQuery.refetch();
        }}
      />
    );
  }

  const ticket = ticketQuery.data;
  const currentStatusCode = ticket.status?.code;

  const submitComment = async () => {
    if (!body.trim()) {
      return;
    }
    try {
      await addComment.mutateAsync({
        ticketId,
        data: { body: body.trim(), is_internal: isInternal },
      });
      setBody('');
      setInternal(false);
      await invalidateTicket();
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

  const submitStatus = async (statusId: number) => {
    try {
      await changeStatus.mutateAsync({ ticketId, data: { status_id: statusId } });
      notify(t('tickets.statusChanged'), { variant: 'success' });
      await invalidateTicket();
    } catch (error) {
      notifyError(error, t('tickets.transitionForbidden'));
    }
  };

  const canDeleteComment = (comment: CommentOut): boolean =>
    isAdmin || comment.author_id === user?.id;

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title={ticket.subject}
        description={t('tickets.number', { id: String(ticket.id) })}
        actions={
          isStaff ? (
            <Button
              variant="outline"
              onClick={() => {
                setConfirmDelete(true);
              }}
            >
              <Trash2 aria-hidden />
              {t('tickets.delete')}
            </Button>
          ) : undefined
        }
      />

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="flex flex-col gap-6">
          <Card>
            <CardHeader>
              <CardTitle>{t('tickets.body')}</CardTitle>
            </CardHeader>
            <CardContent>
              <Markup value={ticket.body} />
            </CardContent>
          </Card>

          <TicketLinks ticketId={ticket.id} canLink={isStaff} />

          <Card>
            <CardHeader>
              <CardTitle>{t('timeline.title')}</CardTitle>
            </CardHeader>
            <CardContent className="flex flex-col gap-4">
              {commentsQuery.isPending || historyQuery.isPending ? (
                <LoadingState />
              ) : (
                <TicketTimeline
                  comments={commentsQuery.data ?? []}
                  history={historyQuery.data ?? []}
                  statusById={reference.statusById}
                  nameById={nameById}
                  canDeleteComment={canDeleteComment}
                  onDeleteComment={(commentId) => {
                    void (async () => {
                      try {
                        await removeComment.mutateAsync({ commentId });
                        notify(t('comments.deleted'));
                        await invalidateTicket();
                      } catch (error) {
                        notifyError(error, t('common.somethingWrong'));
                      }
                    })();
                  }}
                />
              )}

              <Separator />

              <div className="flex flex-col gap-2">
                <Label htmlFor="comment-body">{t('comments.title')}</Label>
                <Textarea
                  id="comment-body"
                  rows={4}
                  placeholder={t('comments.placeholder')}
                  value={body}
                  onChange={(event) => {
                    setBody(event.target.value);
                  }}
                />
                {/*
                  * Помощь модели — рядом с полем ответа, куда и попадает
                  * черновик. Правит и отправляет его сотрудник: система
                  * заявителю ничего не пишет.
                  */}
                {/*
            * Оценка (M15): ставит её заявитель на своей завершённой заявке,
            * сотрудник видит уже поставленную — это отзыв о его работе.
            */}
          <TicketRating
            ticketId={ticket.id}
            isFinished={currentStatusCode === 'resolved' || currentStatusCode === 'closed'}
            canRate={ticket.requester_id === user?.id}
          />

          {isStaff && triageQuery.data?.assistant_available && (
                  <TicketAssistant
                    ticketId={ticket.id}
                    hasConversation={(commentsQuery.data ?? []).length > 0}
                    onDraft={setBody}
                  />
                )}

                <div className="flex flex-wrap items-center gap-3">
                  {isStaff && (
                    <div className="flex items-center gap-2">
                      <Checkbox
                        id="comment-internal"
                        checked={isInternal}
                        onCheckedChange={(checked) => {
                          setInternal(checked === true);
                        }}
                      />
                      <Label htmlFor="comment-internal" className="text-sm font-normal">
                        {t('comments.internal')}
                      </Label>
                      <span className="text-xs text-muted-foreground">
                        {t('comments.internalHint')}
                      </span>
                    </div>
                  )}
                  <Button
                    className="ml-auto"
                    disabled={!body.trim() || addComment.isPending}
                    onClick={() => {
                      void submitComment();
                    }}
                  >
                    <Send aria-hidden />
                    {t('comments.send')}
                  </Button>
                </div>
              </div>
            </CardContent>
          </Card>
        </div>

        <aside className="flex flex-col gap-4">
          <Card>
            <CardHeader>
              <CardTitle>{t('tickets.status')}</CardTitle>
            </CardHeader>
            <CardContent className="flex flex-col gap-4">
              <TicketBadges ticket={ticket} />

              {isStaff && (
                <Select
                  value={String(ticket.status_id)}
                  onValueChange={(value) => {
                    void submitStatus(Number(value));
                  }}
                >
                  <SelectTrigger aria-label={t('tickets.status')}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {reference.statuses.map((status) => (
                      <SelectItem
                        key={status.id}
                        value={String(status.id)}
                        // Недопустимые переходы отключены, а не скрыты: так
                        // видно текущий статус и то, что список полон.
                        disabled={
                          status.id !== ticket.status_id &&
                          !canTransition(currentStatusCode, status.code)
                        }
                      >
                        {status.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
            </CardContent>
          </Card>

          {/*
            * Подсказки классификатора — сотруднику: заявителю они ничего не
            * дают, а перечень похожих закрытых заявок показал бы ему чужие
            * обращения. Сервер отвечает ему 403, поэтому запроса он и не шлёт.
            */}
          {isStaff && <TicketTriage ticketId={ticket.id} categoryId={ticket.category_id} />}

          <Card>
            <CardHeader>
              <CardTitle>{t('tickets.title')}</CardTitle>
            </CardHeader>
            <CardContent>
              <dl className="flex flex-col gap-3 text-sm">
                <Property label={t('tickets.requester')} value={ticket.requester?.full_name} />
                <Property label={t('tickets.assignee')} value={ticket.assignee?.full_name} />
                <Property
                  label={t('tickets.category')}
                  value={ticket.category?.name ?? t('tickets.noCategory')}
                />
                <Property
                  label={t('tickets.sla')}
                  value={ticket.sla_policy?.name ?? t('tickets.noSla')}
                />
                <Property
                  label={t('tickets.firstResponseDueAt')}
                  value={formatDateTime(ticket.first_response_due_at)}
                />
                <Property label={t('tickets.dueAt')} value={formatDateTime(ticket.due_at)} />
                <Property label={t('tickets.created')} value={formatDateTime(ticket.created_at)} />
                <Property label={t('tickets.updated')} value={formatDateTime(ticket.updated_at)} />
              </dl>
            </CardContent>
          </Card>
        </aside>
      </div>

      <Dialog open={confirmDelete} onOpenChange={setConfirmDelete}>
        <DialogContent closeLabel={t('common.close')}>
          <DialogHeader>
            <DialogTitle>{t('tickets.delete')}</DialogTitle>
            <DialogDescription>{t('tickets.deleteConfirm', { id: String(ticket.id) })}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="ghost"
              onClick={() => {
                setConfirmDelete(false);
              }}
            >
              {t('common.cancel')}
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                void (async () => {
                  try {
                    await removeTicket.mutateAsync({ ticketId });
                    notify(t('tickets.deletedToast'));
                    await queryClient.invalidateQueries({ queryKey: ['/api/v1/tickets/'] });
                    await navigate({ to: '/tickets' });
                  } catch (error) {
                    notifyError(error, t('common.somethingWrong'));
                  }
                })();
              }}
            >
              {t('common.confirm')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function Property({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <div className="flex items-start justify-between gap-3">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="text-right font-medium">{value ?? '—'}</dd>
    </div>
  );
}
