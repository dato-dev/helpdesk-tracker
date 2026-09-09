/**
 * Канбан-доска: колонка на статус, перетаскивание меняет статус заявки.
 *
 * Колонка запрашивается отдельным запросом с фильтром по статусу, а не режется
 * из общего списка: список постраничный, и «все заявки» пришлось бы выгружать
 * целиком, чтобы разложить их по колонкам (ARCH-08).
 */

import {
  DndContext,
  DragOverlay,
  PointerSensor,
  useDraggable,
  useDroppable,
  useSensor,
  useSensors,
  type DragEndEvent,
  type DragStartEvent,
} from '@dnd-kit/core';
import { useQueries, useQueryClient } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { getListTicketsQueryOptions, useChangeTicketStatus } from '@/api/generated';
import type { StatusOut, TicketOut } from '@/api/model';
import { PageHeader } from '@/components/page-header';
import { LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Badge } from '@/components/ui/badge';
import { Card } from '@/components/ui/card';
import { TicketBadges } from '@/features/tickets/components/ticket-badges';
import { canTransition, useReference } from '@/features/tickets/reference';
import { cn } from '@/lib/utils';

/** Сколько заявок показывать в колонке. Доска — не замена списку с фильтрами. */
const COLUMN_LIMIT = 50;
const DRAG_ACTIVATION_DISTANCE_PX = 6;

export function BoardPage() {
  const { t } = useTranslation();
  const reference = useReference();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();
  const changeStatus = useChangeTicketStatus();

  const [dragged, setDragged] = useState<TicketOut | null>(null);

  const sensors = useSensors(
    useSensor(PointerSensor, {
      // Небольшой порог: без него обычный щелчок по карточке считается
      // перетаскиванием и ссылка не открывается.
      activationConstraint: { distance: DRAG_ACTIVATION_DISTANCE_PX },
    }),
  );

  const columns = useQueries({
    queries: reference.statuses.map((status) =>
      getListTicketsQueryOptions({ status_id: status.id, limit: COLUMN_LIMIT }),
    ),
  });

  if (reference.isLoading) {
    return <LoadingState />;
  }

  const ticketsOf = (index: number): TicketOut[] => columns[index]?.data?.items ?? [];

  const findTicket = (ticketId: number): TicketOut | null => {
    for (const column of columns) {
      const found = column.data?.items.find((item) => item.id === ticketId);
      if (found) {
        return found;
      }
    }
    return null;
  };

  const onDragStart = (event: DragStartEvent) => {
    setDragged(findTicket(Number(event.active.id)));
  };

  const onDragEnd = (event: DragEndEvent) => {
    setDragged(null);
    const { active, over } = event;
    if (!over) {
      return;
    }

    const ticket = findTicket(Number(active.id));
    const target = reference.statusById.get(Number(over.id));
    if (!ticket || !target || ticket.status_id === target.id) {
      return;
    }

    // Проверка перед запросом: сервер всё равно отвергнет недопустимый переход
    // (`app/domain/tickets.py`), но показывать пользователю ошибку там, где её
    // можно было предвидеть, незачем.
    if (!canTransition(ticket.status?.code, target.code)) {
      notify(t('board.dropForbidden'), { variant: 'destructive' });
      return;
    }

    void (async () => {
      try {
        await changeStatus.mutateAsync({ ticketId: ticket.id, data: { status_id: target.id } });
        await queryClient.invalidateQueries({ queryKey: ['/api/v1/tickets/'] });
      } catch (error) {
        notifyError(error, t('tickets.transitionForbidden'));
      }
    })();
  };

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title={t('board.title')} description={t('board.hint')} />

      <DndContext sensors={sensors} onDragStart={onDragStart} onDragEnd={onDragEnd}>
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-5">
          {reference.statuses.map((status, index) => (
            <BoardColumn
              key={status.id}
              status={status}
              tickets={ticketsOf(index)}
              total={columns[index]?.data?.total ?? 0}
              isLoading={columns[index]?.isPending ?? false}
              draggedFrom={dragged?.status?.code}
            />
          ))}
        </div>

        <DragOverlay>
          {dragged ? <TicketCard ticket={dragged} isOverlay /> : null}
        </DragOverlay>
      </DndContext>
    </div>
  );
}

function BoardColumn({
  status,
  tickets,
  total,
  isLoading,
  draggedFrom,
}: {
  status: StatusOut;
  tickets: TicketOut[];
  total: number;
  isLoading: boolean;
  draggedFrom: string | undefined;
}) {
  const { t } = useTranslation();
  const { isOver, setNodeRef } = useDroppable({ id: status.id });

  // Пока карточку тащат, колонки-невозможные-цели приглушаются: правило
  // переходов становится видимым, а не выясняется по ошибке после броска.
  const isBlocked = draggedFrom !== undefined && !canTransition(draggedFrom, status.code);

  return (
    <section
      ref={setNodeRef}
      aria-label={status.name}
      className={cn(
        'flex min-h-40 flex-col gap-2 rounded-xl border border-border bg-muted/40 p-3 transition-colors',
        isOver && !isBlocked && 'border-primary bg-primary/5',
        isBlocked && 'opacity-40',
      )}
    >
      <header className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold">{status.name}</h2>
        <Badge variant="secondary">{total}</Badge>
      </header>

      {isLoading ? (
        <LoadingState className="p-4" />
      ) : (
        <div className="flex flex-col gap-2">
          {tickets.map((ticket) => (
            <TicketCard key={ticket.id} ticket={ticket} />
          ))}
          {total > tickets.length && (
            <p className="px-1 text-xs text-muted-foreground">
              {t('board.limitNote', { count: COLUMN_LIMIT })}
            </p>
          )}
        </div>
      )}
    </section>
  );
}

function TicketCard({ ticket, isOverlay = false }: { ticket: TicketOut; isOverlay?: boolean }) {
  const { attributes, listeners, setNodeRef, isDragging } = useDraggable({ id: ticket.id });

  return (
    <Card
      ref={isOverlay ? undefined : setNodeRef}
      className={cn(
        'cursor-grab select-none p-3 shadow-xs active:cursor-grabbing',
        isDragging && 'opacity-40',
        isOverlay && 'rotate-1 shadow-lg',
      )}
      {...(isOverlay ? {} : attributes)}
      {...(isOverlay ? {} : listeners)}
    >
      <Link
        to="/tickets/$ticketId"
        params={{ ticketId: String(ticket.id) }}
        className="text-sm font-medium hover:text-primary hover:underline"
        // Ссылка не должна перехватывать начало перетаскивания.
        draggable={false}
      >
        {ticket.subject}
      </Link>
      <p className="mt-1 text-xs text-muted-foreground">#{ticket.id}</p>
      <div className="mt-2">
        <TicketBadges ticket={ticket} />
      </div>
    </Card>
  );
}
