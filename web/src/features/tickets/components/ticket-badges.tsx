import { AlarmClock } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import type { TicketOut } from '@/api/model';
import { Badge } from '@/components/ui/badge';
import { priorityVariant, statusVariant } from '@/features/tickets/reference';
import { isOverdue } from '@/lib/format';

/**
 * Бейджи статуса, приоритета и просрочки.
 *
 * Данные берутся из вложенных объектов заявки: с M4 API отдаёт `status` и
 * `priority` целиком, поэтому подтягивать справочники ради названий больше не
 * нужно (DATA-06).
 */
export function TicketBadges({ ticket }: { ticket: TicketOut }) {
  const { t } = useTranslation();
  const overdue = isOverdue(ticket.due_at);

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Badge variant={statusVariant(ticket.status?.code)}>{ticket.status?.name ?? '—'}</Badge>
      <Badge variant={priorityVariant(ticket.priority?.weight)}>
        {ticket.priority?.code ?? '—'}
      </Badge>
      {overdue && (
        <Badge variant="destructive">
          <AlarmClock className="size-3" aria-hidden />
          {t('tickets.overdue')}
        </Badge>
      )}
    </div>
  );
}
