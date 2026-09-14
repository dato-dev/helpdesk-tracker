/**
 * Аналитика: сводка за период, сотрудники, категории, динамика, оценки (M15).
 *
 * Показатели считает СУБД, экран их только показывает
 * ([ADR-0018](../../../docs/adr/0018-analytics-and-csat.md)). Единицы измерения
 * подписаны у каждой цифры: величина без единицы хуже отсутствующей — «4,2» не
 * говорит, часы это, дни или проценты.
 *
 * Раздел доступен сотруднику: отчёт считается по всем заявкам организации.
 */

import { Download } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { useGetAnalyticsReport, useListRatings } from '@/api/generated';
import type { DayOut } from '@/api/model';
import { PageHeader } from '@/components/page-header';
import { EmptyState, ErrorState, LoadingState } from '@/components/states';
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { formatDateTime } from '@/lib/format';
import { apiDownload } from '@/lib/http';

const PERIODS = [7, 30, 90, 365] as const;

/** Прочерк вместо пустого места: пустая ячейка читается как «забыли посчитать». */
const DASH = '—';

function hours(value: number | null | undefined): string {
  return value === null || value === undefined ? DASH : value.toLocaleString('ru-RU');
}

function percent(value: number): string {
  return `${Math.round(value * 100).toString()}%`;
}

export function AnalyticsPage() {
  const { t } = useTranslation();
  const [days, setDays] = useState<number>(30);

  const report = useGetAnalyticsReport({ days });
  const ratings = useListRatings({ days });

  if (report.isPending) {
    return <LoadingState />;
  }
  if (report.isError) {
    return (
      <ErrorState
        error={report.error}
        onRetry={() => {
          void report.refetch();
        }}
      />
    );
  }

  const { summary, agents = [], categories = [], dynamics = [] } = report.data;

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title={t('analytics.title')}
        description={t('analytics.intro')}
        actions={
          <Select
            value={String(days)}
            onValueChange={(value) => {
              setDays(Number(value));
            }}
          >
            <SelectTrigger className="w-44" aria-label={t('analytics.period')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {PERIODS.map((value) => (
                <SelectItem key={value} value={String(value)}>
                  {t('analytics.days', { count: value })}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        }
      />

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Metric label={t('analytics.created')} value={summary.created.toString()} />
        <Metric label={t('analytics.resolved')} value={summary.resolved.toString()} />
        <Metric
          label={t('analytics.avgFirstResponse')}
          value={hours(summary.avg_first_response_hours)}
          unit={t('analytics.hours')}
          hint={t('analytics.calendarTime')}
        />
        <Metric
          label={t('analytics.avgResolution')}
          value={hours(summary.avg_resolution_hours)}
          unit={t('analytics.hours')}
          hint={t('analytics.calendarTime')}
        />
        <Metric
          label={t('analytics.breached')}
          value={percent(summary.breached_share)}
          hint={t('analytics.breachedHint', { count: summary.breached })}
        />
      </div>

      <Section
        title={t('analytics.agents')}
        report="agents"
        days={days}
        empty={agents.length === 0}
      >
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t('analytics.agent')}</TableHead>
              <TableHead className="w-28">{t('analytics.assigned')}</TableHead>
              <TableHead className="w-28">{t('analytics.resolved')}</TableHead>
              <TableHead className="w-40">{t('analytics.avgResolution')}</TableHead>
              <TableHead className="w-32">{t('analytics.rating')}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {agents.map((row) => (
              <TableRow key={row.user_id}>
                <TableCell className="font-medium">{row.full_name}</TableCell>
                <TableCell className="tabular-nums">{row.assigned}</TableCell>
                <TableCell className="tabular-nums">{row.resolved}</TableCell>
                <TableCell className="tabular-nums">{hours(row.avg_resolution_hours)}</TableCell>
                <TableCell className="tabular-nums">
                  {/* Оценка без числа оценок вводит в заблуждение: пятёрка по
                      одному отзыву и пятёрка по сорока — разные утверждения. */}
                  {row.avg_rating === null || row.avg_rating === undefined
                    ? DASH
                    : t('analytics.ratingOf', {
                        score: row.avg_rating.toLocaleString('ru-RU'),
                        count: row.ratings,
                      })}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Section>

      <Section
        title={t('analytics.categories')}
        report="categories"
        days={days}
        empty={categories.length === 0}
      >
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t('tickets.category')}</TableHead>
              <TableHead className="w-28">{t('analytics.total')}</TableHead>
              <TableHead className="w-40">{t('analytics.withBreach')}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {categories.map((row) => (
              <TableRow key={row.category_id ?? 'none'}>
                <TableCell>{row.name || t('tickets.noCategory')}</TableCell>
                <TableCell className="tabular-nums">{row.total}</TableCell>
                <TableCell className="tabular-nums">{row.breached}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Section>

      <Section
        title={t('analytics.dynamics')}
        report="dynamics"
        days={days}
        empty={dynamics.length === 0}
      >
        <Dynamics rows={dynamics} />
      </Section>

      <Card>
        <CardHeader>
          <CardTitle>{t('analytics.ratings')}</CardTitle>
        </CardHeader>
        <CardContent>
          {(ratings.data ?? []).length === 0 ? (
            <EmptyState
              title={t('analytics.noRatings')}
              description={t('analytics.noRatingsHint')}
            />
          ) : (
            <ul className="flex flex-col gap-2">
              {(ratings.data ?? []).map((item) => (
                <li
                  key={item.ticket_id}
                  className="flex flex-wrap items-center gap-2 rounded-md border border-border p-3"
                >
                  <Badge variant={item.score >= 4 ? 'success' : 'warning'}>{item.score} / 5</Badge>
                  <span className="font-medium">{item.subject}</span>
                  <span className="text-xs text-muted-foreground">
                    {item.agent ?? t('tickets.noCategory')} · {formatDateTime(item.created_at)}
                  </span>
                  {item.comment && <p className="w-full text-sm">{item.comment}</p>}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function Metric({
  label,
  value,
  unit,
  hint,
}: {
  label: string;
  value: string;
  unit?: string;
  hint?: string;
}) {
  return (
    <Card>
      <CardContent className="flex flex-col gap-1 pt-5">
        <span className="text-sm text-muted-foreground">{label}</span>
        <span className="text-2xl font-semibold tabular-nums">
          {value}
          {unit && <span className="ml-1 text-base font-normal text-muted-foreground">{unit}</span>}
        </span>
        {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
      </CardContent>
    </Card>
  );
}

function Section({
  title,
  report,
  days,
  empty,
  children,
}: {
  title: string;
  report: string;
  days: number;
  empty: boolean;
  children: React.ReactNode;
}) {
  const { t } = useTranslation();
  const { notifyError } = useToast();

  const download = async () => {
    try {
      /*
       * Через тот же путь, что и остальные запросы: access-токен живёт в
       * памяти, и обычная ссылка ушла бы без заголовка авторизации (SEC-09).
       */
      await apiDownload(
        `/api/v1/analytics/export/${report}?days=${String(days)}`,
        `${report}.csv`,
      );
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between gap-3">
        <CardTitle>{title}</CardTitle>
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            void download();
          }}
        >
          <Download aria-hidden />
          {t('analytics.export')}
        </Button>
      </CardHeader>
      <CardContent>
        {empty ? <EmptyState title={t('analytics.noData')} /> : children}
      </CardContent>
    </Card>
  );
}

function Dynamics({ rows }: { rows: DayOut[] }) {
  const { t } = useTranslation();
  // Масштаб по самому высокому столбцу: график без него либо не помещается,
  // либо вырождается в полоску.
  const peak = Math.max(...rows.map((row) => Math.max(row.created, row.resolved)), 1);

  return (
    <div className="flex h-40 items-end gap-1 overflow-x-auto">
      {rows.map((row) => (
        <div key={row.day} className="flex min-w-6 flex-1 flex-col items-center gap-1">
          <div className="flex h-32 w-full items-end justify-center gap-0.5">
            <span
              className="w-2 rounded-t bg-primary"
              style={{ height: `${String((row.created / peak) * 100)}%` }}
              title={t('analytics.created')}
            />
            <span
              className="w-2 rounded-t bg-success"
              style={{ height: `${String((row.resolved / peak) * 100)}%` }}
              title={t('analytics.resolved')}
            />
          </div>
          <span className="text-[10px] text-muted-foreground">{row.day.slice(5)}</span>
        </div>
      ))}
    </div>
  );
}
