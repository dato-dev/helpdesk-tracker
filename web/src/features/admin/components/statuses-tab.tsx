import { useQueryClient } from '@tanstack/react-query';
import { Pencil, Plus } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  getListStatusesQueryKey,
  useCreateStatus,
  useListStatuses,
  useUpdateStatus,
} from '@/api/generated';
import type { StatusOut } from '@/api/model';
import { ErrorState, LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Field, fieldAria } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { STATUS_CODES } from '@/features/tickets/reference';

const CODE_MIN_LENGTH = 2;

export function StatusesTab() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notifyError } = useToast();

  const query = useListStatuses();
  const create = useCreateStatus();
  const update = useUpdateStatus();

  const [editing, setEditing] = useState<StatusOut | null>(null);
  const [open, setOpen] = useState(false);
  const [code, setCode] = useState('');
  const [name, setName] = useState('');

  const openDialog = (status: StatusOut | null) => {
    setEditing(status);
    setCode(status?.code ?? '');
    setName(status?.name ?? '');
    setOpen(true);
  };

  const submit = async () => {
    try {
      if (editing) {
        await update.mutateAsync({ statusId: editing.id, data: { code, name } });
      } else {
        await create.mutateAsync({ data: { code, name } });
      }
      await queryClient.invalidateQueries({ queryKey: getListStatusesQueryKey() });
      setOpen(false);
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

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
      <div className="flex justify-end">
        <Button
          onClick={() => {
            openDialog(null);
          }}
        >
          <Plus aria-hidden />
          {t('admin.add')}
        </Button>
      </div>

      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="w-16">№</TableHead>
            <TableHead className="w-48">{t('admin.code')}</TableHead>
            <TableHead>{t('admin.name')}</TableHead>
            <TableHead className="w-20" />
          </TableRow>
        </TableHeader>
        <TableBody>
          {query.data.map((status) => (
            <TableRow key={status.id}>
              <TableCell className="tabular-nums text-muted-foreground">{status.id}</TableCell>
              <TableCell>
                <code className="text-xs">{status.code}</code>
                {/* Коды из модели переходов участвуют в бизнес-правилах:
                    статус с произвольным кодом сервер отвергнет при смене
                    (`app/domain/tickets.py`). */}
                {!(STATUS_CODES as readonly string[]).includes(status.code) && (
                  <Badge variant="warning" className="ml-2">
                    ?
                  </Badge>
                )}
              </TableCell>
              <TableCell className="font-medium">{status.name}</TableCell>
              <TableCell className="text-right">
                <Button
                  variant="ghost"
                  size="sm"
                  aria-label={t('admin.editing')}
                  onClick={() => {
                    openDialog(status);
                  }}
                >
                  <Pencil aria-hidden />
                </Button>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent closeLabel={t('common.close')}>
          <DialogHeader>
            <DialogTitle>{editing ? t('admin.editing') : t('admin.creating')}</DialogTitle>
            <DialogDescription>
              {STATUS_CODES.join(', ')}
            </DialogDescription>
          </DialogHeader>

          <Field id="status-code" label={t('admin.code')}>
            <Input
              {...fieldAria('status-code')}
              value={code}
              onChange={(event) => {
                setCode(event.target.value);
              }}
            />
          </Field>

          <Field id="status-name" label={t('admin.name')}>
            <Input
              {...fieldAria('status-name')}
              value={name}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          </Field>

          <DialogFooter>
            <Button
              variant="ghost"
              onClick={() => {
                setOpen(false);
              }}
            >
              {t('common.cancel')}
            </Button>
            <Button
              disabled={code.trim().length < CODE_MIN_LENGTH || name.trim().length < CODE_MIN_LENGTH}
              onClick={() => {
                void submit();
              }}
            >
              {t('common.save')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
