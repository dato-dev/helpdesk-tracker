/** Список заявок: фильтры, сохранённые представления, постраничная выдача. */

import { Link } from '@tanstack/react-router';
import { BookmarkPlus, Plus, Trash2, X } from 'lucide-react';
import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { useListTickets } from '@/api/generated';
import { PageHeader } from '@/components/page-header';
import { EmptyState, ErrorState, LoadingState } from '@/components/states';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog';
import { Field, fieldAria } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { TicketBadges } from '@/features/tickets/components/ticket-badges';
import { useReference } from '@/features/tickets/reference';
import { useSavedViews, type TicketFilters } from '@/features/tickets/saved-views';
import { formatDateTime } from '@/lib/format';

const PAGE_SIZE = 20;
const ANY = 'any';

export function TicketsPage() {
  const { t } = useTranslation();
  const reference = useReference();
  const savedViews = useSavedViews();

  const [filters, setFilters] = useState<TicketFilters>({});
  const [page, setPage] = useState(0);
  const [viewName, setViewName] = useState('');
  const [saveOpen, setSaveOpen] = useState(false);

  const query = useListTickets({
    limit: PAGE_SIZE,
    offset: page * PAGE_SIZE,
    ...(filters.q ? { q: filters.q } : {}),
    ...(filters.status_id === undefined ? {} : { status_id: filters.status_id }),
    ...(filters.priority_id === undefined ? {} : { priority_id: filters.priority_id }),
  });

  const pages = Math.max(1, Math.ceil((query.data?.total ?? 0) / PAGE_SIZE));
  const hasFilters = Boolean(filters.q ?? filters.status_id ?? filters.priority_id);

  const applyFilters = (next: TicketFilters) => {
    setFilters(next);
    // Смена фильтра сбрасывает страницу: иначе после сужения выборки
    // пользователь оказывается на несуществующей странице и видит пустоту.
    setPage(0);
  };

  const rows = useMemo(() => query.data?.items ?? [], [query.data]);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title={t('tickets.title')}
        description={t('tickets.total', { count: query.data?.total ?? 0 })}
        actions={
          <Button asChild>
            <Link to="/tickets/new">
              <Plus aria-hidden />
              {t('tickets.create')}
            </Link>
          </Button>
        }
      />

      <section aria-label={t('common.filters')} className="flex flex-col gap-3">
        <div className="flex flex-wrap items-end gap-3">
          <Field id="ticket-search" label={t('tickets.search')} className="min-w-56 flex-1">
            <Input
              {...fieldAria('ticket-search')}
              type="search"
              value={filters.q ?? ''}
              onChange={(event) => {
                applyFilters({ ...filters, q: event.target.value || undefined });
              }}
            />
          </Field>

          <Field id="ticket-status" label={t('tickets.status')} className="w-48">
            <Select
              value={filters.status_id === undefined ? ANY : String(filters.status_id)}
              onValueChange={(value) => {
                applyFilters({
                  ...filters,
                  status_id: value === ANY ? undefined : Number(value),
                });
              }}
            >
              <SelectTrigger id="ticket-status" aria-label={t('tickets.status')}>
                <SelectValue placeholder={t('tickets.anyStatus')} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ANY}>{t('tickets.anyStatus')}</SelectItem>
                {reference.statuses.map((status) => (
                  <SelectItem key={status.id} value={String(status.id)}>
                    {status.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          <Field id="ticket-priority" label={t('tickets.priority')} className="w-48">
            <Select
              value={filters.priority_id === undefined ? ANY : String(filters.priority_id)}
              onValueChange={(value) => {
                applyFilters({
                  ...filters,
                  priority_id: value === ANY ? undefined : Number(value),
                });
              }}
            >
              <SelectTrigger id="ticket-priority" aria-label={t('tickets.priority')}>
                <SelectValue placeholder={t('tickets.anyPriority')} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ANY}>{t('tickets.anyPriority')}</SelectItem>
                {reference.priorities.map((priority) => (
                  <SelectItem key={priority.id} value={String(priority.id)}>
                    {priority.code}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          {hasFilters && (
            <Button
              variant="ghost"
              onClick={() => {
                applyFilters({});
              }}
            >
              <X aria-hidden />
              {t('common.reset')}
            </Button>
          )}

          <Dialog open={saveOpen} onOpenChange={setSaveOpen}>
            <DialogTrigger asChild>
              <Button variant="outline" disabled={!hasFilters}>
                <BookmarkPlus aria-hidden />
                {t('views.save')}
              </Button>
            </DialogTrigger>
            <DialogContent closeLabel={t('common.close')}>
              <DialogHeader>
                <DialogTitle>{t('views.saveTitle')}</DialogTitle>
              </DialogHeader>
              <Field id="view-name" label={t('views.name')}>
                <Input
                  {...fieldAria('view-name')}
                  value={viewName}
                  onChange={(event) => {
                    setViewName(event.target.value);
                  }}
                />
              </Field>
              <DialogFooter>
                <Button
                  variant="ghost"
                  onClick={() => {
                    setSaveOpen(false);
                  }}
                >
                  {t('common.cancel')}
                </Button>
                <Button
                  disabled={!viewName.trim()}
                  onClick={() => {
                    savedViews.save(viewName.trim(), filters);
                    setViewName('');
                    setSaveOpen(false);
                  }}
                >
                  {t('common.save')}
                </Button>
              </DialogFooter>
            </DialogContent>
          </Dialog>
        </div>

        {savedViews.views.length > 0 && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-medium text-muted-foreground">{t('views.title')}:</span>
            {savedViews.views.map((view) => (
              <span key={view.id} className="inline-flex items-center">
                <Button
                  variant="secondary"
                  size="sm"
                  className="rounded-r-none"
                  onClick={() => {
                    applyFilters(view.filters);
                  }}
                >
                  {view.name}
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  className="rounded-l-none border-l border-border px-2"
                  aria-label={t('views.remove')}
                  onClick={() => {
                    savedViews.remove(view.id);
                  }}
                >
                  <Trash2 aria-hidden />
                </Button>
              </span>
            ))}
          </div>
        )}
      </section>

      {query.isPending ? (
        <LoadingState />
      ) : query.isError ? (
        <ErrorState
          error={query.error}
          onRetry={() => {
            void query.refetch();
          }}
        />
      ) : rows.length === 0 ? (
        <EmptyState
          title={hasFilters ? t('tickets.emptyFiltered') : t('tickets.empty')}
          action={
            <Button asChild variant="outline">
              <Link to="/tickets/new">{t('tickets.create')}</Link>
            </Button>
          }
        />
      ) : (
        <>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-20">№</TableHead>
                <TableHead>{t('tickets.subject')}</TableHead>
                <TableHead className="w-64">{t('tickets.status')}</TableHead>
                <TableHead className="w-44">{t('tickets.requester')}</TableHead>
                <TableHead className="w-44">{t('tickets.updated')}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((ticket) => (
                <TableRow key={ticket.id}>
                  <TableCell className="text-muted-foreground tabular-nums">{ticket.id}</TableCell>
                  <TableCell>
                    <Link
                      to="/tickets/$ticketId"
                      params={{ ticketId: String(ticket.id) }}
                      className="font-medium text-foreground hover:text-primary hover:underline"
                    >
                      {ticket.subject}
                    </Link>
                    {ticket.category && (
                      <Badge variant="outline" className="ml-2">
                        {ticket.category.name}
                      </Badge>
                    )}
                  </TableCell>
                  <TableCell>
                    <TicketBadges ticket={ticket} />
                  </TableCell>
                  <TableCell className="text-sm text-muted-foreground">
                    {ticket.requester?.full_name ?? '—'}
                  </TableCell>
                  <TableCell className="text-sm text-muted-foreground">
                    {formatDateTime(ticket.updated_at)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>

          {pages > 1 && (
            <nav className="flex items-center justify-between" aria-label={t('common.page', { page: String(page + 1), pages: String(pages) })}>
              <Button
                variant="outline"
                size="sm"
                disabled={page === 0}
                onClick={() => {
                  setPage((current) => Math.max(0, current - 1));
                }}
              >
                {t('common.prev')}
              </Button>
              <span className="text-sm text-muted-foreground">
                {t('common.page', { page: String(page + 1), pages: String(pages) })}
              </span>
              <Button
                variant="outline"
                size="sm"
                disabled={page + 1 >= pages}
                onClick={() => {
                  setPage((current) => current + 1);
                }}
              >
                {t('common.next')}
              </Button>
            </nav>
          )}
        </>
      )}
    </div>
  );
}
