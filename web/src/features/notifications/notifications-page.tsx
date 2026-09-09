/** Очередь уведомлений: что система собирается отправить и чем это кончилось. */

import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { useListNotifications } from '@/api/generated';
import { NotificationStatus } from '@/api/model';
import { PageHeader } from '@/components/page-header';
import { EmptyState, ErrorState, LoadingState } from '@/components/states';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Field, fieldAria } from '@/components/ui/field';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { formatDateTime } from '@/lib/format';

const PAGE_SIZE = 25;
const ANY = 'any';

function statusVariant(status: NotificationStatus): 'secondary' | 'success' | 'destructive' {
  switch (status) {
    case NotificationStatus.sent:
      return 'success';
    case NotificationStatus.error:
      return 'destructive';
    default:
      return 'secondary';
  }
}

export function NotificationsPage() {
  const { t } = useTranslation();
  const [status, setStatus] = useState<string>(ANY);
  const [page, setPage] = useState(0);

  const query = useListNotifications({
    limit: PAGE_SIZE,
    offset: page * PAGE_SIZE,
    ...(status === ANY ? {} : { status_filter: status }),
  });

  const pages = Math.max(1, Math.ceil((query.data?.total ?? 0) / PAGE_SIZE));

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title={t('notifications.title')} />

      <Field id="notification-status" label={t('notifications.status')} className="w-56">
        <Select
          value={status}
          onValueChange={(value) => {
            setStatus(value);
            setPage(0);
          }}
        >
          <SelectTrigger {...fieldAria('notification-status')}>
            <SelectValue placeholder={t('notifications.anyStatus')} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ANY}>{t('notifications.anyStatus')}</SelectItem>
            {Object.values(NotificationStatus).map((value) => (
              <SelectItem key={value} value={value}>
                {value}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </Field>

      {query.isPending ? (
        <LoadingState />
      ) : query.isError ? (
        <ErrorState
          error={query.error}
          onRetry={() => {
            void query.refetch();
          }}
        />
      ) : query.data.items.length === 0 ? (
        <EmptyState title={t('notifications.empty')} />
      ) : (
        <>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-20">№</TableHead>
                <TableHead className="w-28">{t('notifications.channel')}</TableHead>
                <TableHead className="w-28">{t('notifications.status')}</TableHead>
                <TableHead>{t('notifications.payload')}</TableHead>
                <TableHead className="w-44">{t('notifications.created')}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {query.data.items.map((item) => (
                <TableRow key={item.id}>
                  <TableCell className="tabular-nums text-muted-foreground">{item.id}</TableCell>
                  <TableCell>
                    <Badge variant="outline">{item.channel}</Badge>
                  </TableCell>
                  <TableCell>
                    <Badge variant={statusVariant(item.status)}>{item.status}</Badge>
                  </TableCell>
                  <TableCell className="max-w-md">
                    <span className="block truncate">{item.payload}</span>
                    {item.error && (
                      <span className="block truncate text-xs text-destructive">{item.error}</span>
                    )}
                  </TableCell>
                  <TableCell className="text-sm text-muted-foreground">
                    {formatDateTime(item.created_at)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>

          {pages > 1 && (
            <nav className="flex items-center justify-between">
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
