import { useTranslation } from 'react-i18next';

import { useListPriorities } from '@/api/generated';
import { ErrorState, LoadingState } from '@/components/states';
import { Badge } from '@/components/ui/badge';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { priorityVariant } from '@/features/tickets/reference';

/**
 * Приоритеты — единственный справочник только для чтения: API не даёт их
 * менять, состав задаётся data-миграцией. Показать его всё равно нужно: без
 * него непонятно, что означают приоритеты в заявках.
 */
export function PrioritiesTab() {
  const { t } = useTranslation();
  const query = useListPriorities();

  if (query.isPending) {
    return <LoadingState />;
  }
  if (query.isError) {
    return (
      <ErrorState
        error={query.error}
        onRetry={() => {
          void query.refetch();
        }}
      />
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground">{t('admin.readOnlyReference')}</p>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="w-16">№</TableHead>
            <TableHead>{t('admin.code')}</TableHead>
            <TableHead className="w-32">{t('admin.weight')}</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {query.data.map((priority) => (
            <TableRow key={priority.id}>
              <TableCell className="tabular-nums text-muted-foreground">{priority.id}</TableCell>
              <TableCell>
                <Badge variant={priorityVariant(priority.weight)}>{priority.code}</Badge>
              </TableCell>
              <TableCell className="tabular-nums">{priority.weight}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
