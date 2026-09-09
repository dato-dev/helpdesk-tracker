/**
 * Дашборд: сводка по заявкам.
 *
 * Отдельного эндпоинта агрегации нет, поэтому счётчики берутся из `total`
 * списочных запросов с `limit=1`: сервер возвращает общее число записей под
 * фильтр (ARCH-08), и выгружать сами заявки ради подсчёта не приходится.
 */

import { useQueries } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import { AlarmClock, Inbox, Loader2, Ticket } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { getListTicketsQueryOptions, useListTickets } from '@/api/generated';
import { PageHeader } from '@/components/page-header';
import { EmptyState, LoadingState } from '@/components/states';
import { Badge } from '@/components/ui/badge';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { TicketBadges } from '@/features/tickets/components/ticket-badges';
import { useReference } from '@/features/tickets/reference';
import { formatDateTime, isOverdue } from '@/lib/format';

const COUNT_ONLY = { limit: 1 } as const;
const RECENT_LIMIT = 8;

export function DashboardPage() {
  const { t } = useTranslation();
  const reference = useReference();

  const totals = useQueries({
    queries: reference.statuses.map((status) =>
      getListTicketsQueryOptions({ ...COUNT_ONLY, status_id: status.id }),
    ),
  });

  const allTickets = useListTickets(COUNT_ONLY);
  const recent = useListTickets({ limit: RECENT_LIMIT });

  const countOf = (code: string): number => {
    const index = reference.statuses.findIndex((status) => status.code === code);
    return index === -1 ? 0 : (totals[index]?.data?.total ?? 0);
  };

  const overdueCount = (recent.data?.items ?? []).filter((ticket) => isOverdue(ticket.due_at)).length;

  if (reference.isLoading) {
    return <LoadingState />;
  }

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title={t('dashboard.title')} description={t('dashboard.subtitle')} />

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          icon={Ticket}
          label={t('dashboard.total')}
          value={allTickets.data?.total ?? 0}
        />
        <StatCard icon={Inbox} label={t('dashboard.unassigned')} value={countOf('new')} />
        <StatCard icon={Loader2} label={t('dashboard.open')} value={countOf('in_progress')} />
        <StatCard icon={AlarmClock} label={t('dashboard.overdue')} value={overdueCount} />
      </div>

      <Card>
        <CardHeader>
          <CardTitle>{t('dashboard.byStatus')}</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-wrap gap-2">
          {reference.statuses.map((status, index) => (
            <Link
              key={status.id}
              to="/tickets"
              className="rounded-lg border border-border px-3 py-2 text-sm transition-colors hover:bg-accent"
            >
              <span className="mr-2">{status.name}</span>
              <Badge variant="secondary">{totals[index]?.data?.total ?? 0}</Badge>
            </Link>
          ))}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t('dashboard.recent')}</CardTitle>
        </CardHeader>
        <CardContent>
          {recent.isPending ? (
            <LoadingState />
          ) : (recent.data?.items.length ?? 0) === 0 ? (
            <EmptyState title={t('tickets.empty')} />
          ) : (
            <ul className="flex flex-col divide-y divide-border">
              {recent.data?.items.map((ticket) => (
                <li key={ticket.id} className="flex flex-wrap items-center gap-3 py-3">
                  <Link
                    to="/tickets/$ticketId"
                    params={{ ticketId: String(ticket.id) }}
                    className="min-w-0 flex-1 truncate font-medium hover:text-primary hover:underline"
                  >
                    {ticket.subject}
                  </Link>
                  <TicketBadges ticket={ticket} />
                  <span className="text-xs text-muted-foreground">
                    {formatDateTime(ticket.updated_at)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function StatCard({
  icon: Icon,
  label,
  value,
}: {
  icon: typeof Ticket;
  label: string;
  value: number;
}) {
  return (
    <Card>
      <CardContent className="flex items-center gap-3 p-5">
        <span className="flex size-10 items-center justify-center rounded-lg bg-primary/10 text-primary">
          <Icon className="size-5" aria-hidden />
        </span>
        <span>
          <span className="block text-2xl font-semibold tabular-nums">{value}</span>
          <span className="block text-xs text-muted-foreground">{label}</span>
        </span>
      </CardContent>
    </Card>
  );
}
