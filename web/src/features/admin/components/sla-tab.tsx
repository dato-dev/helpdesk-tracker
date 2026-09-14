import { useQueryClient } from '@tanstack/react-query';
import { Pencil, Plus, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  getListSlaPoliciesQueryKey,
  useCreateSlaPolicy,
  useDeleteSlaPolicy,
  useListCalendars,
  useListSlaPolicies,
  useUpdateSlaPolicy,
} from '@/api/generated';
import type { SLAOut } from '@/api/model';
import { EmptyState, ErrorState, LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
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

const NAME_MIN_LENGTH = 2;
const DEFAULT_FIRST_RESPONSE = 60;
const DEFAULT_RESOLUTION = 1440;

/** Политика без календаря считает норматив круглосуточно — как до M15. */
const ROUND_THE_CLOCK = 'none';

export function SlaTab() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notifyError } = useToast();

  const query = useListSlaPolicies();
  // Календарь задаёт, что считать рабочим часом: норматив «4 рабочих часа» без
  // него не имеет смысла (ADR-0016).
  const calendars = useListCalendars();
  const create = useCreateSlaPolicy();
  const update = useUpdateSlaPolicy();
  const remove = useDeleteSlaPolicy();

  const [editing, setEditing] = useState<SLAOut | null>(null);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [firstResponse, setFirstResponse] = useState(DEFAULT_FIRST_RESPONSE);
  const [resolution, setResolution] = useState(DEFAULT_RESOLUTION);
  const [calendarId, setCalendarId] = useState<string>(ROUND_THE_CLOCK);

  const openDialog = (policy: SLAOut | null) => {
    setEditing(policy);
    setName(policy?.name ?? '');
    setFirstResponse(policy?.first_response_mins ?? DEFAULT_FIRST_RESPONSE);
    setResolution(policy?.resolution_mins ?? DEFAULT_RESOLUTION);
    setCalendarId(policy?.calendar_id ? String(policy.calendar_id) : ROUND_THE_CLOCK);
    setOpen(true);
  };

  const submit = async () => {
    const data = {
      name: name.trim(),
      first_response_mins: firstResponse,
      resolution_mins: resolution,
      calendar_id: calendarId === ROUND_THE_CLOCK ? null : Number(calendarId),
    };
    try {
      if (editing) {
        await update.mutateAsync({ slaId: editing.id, data });
      } else {
        await create.mutateAsync({ data });
      }
      await queryClient.invalidateQueries({ queryKey: getListSlaPoliciesQueryKey() });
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

      {query.data.length === 0 ? (
        <EmptyState title={t('admin.sla')} />
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-16">№</TableHead>
              <TableHead>{t('admin.name')}</TableHead>
              <TableHead className="w-40">{t('admin.firstResponse')}</TableHead>
              <TableHead className="w-40">{t('admin.resolution')}</TableHead>
              <TableHead className="w-32" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.data.map((policy) => (
              <TableRow key={policy.id}>
                <TableCell className="tabular-nums text-muted-foreground">{policy.id}</TableCell>
                <TableCell className="font-medium">{policy.name}</TableCell>
                <TableCell className="tabular-nums">{policy.first_response_mins}</TableCell>
                <TableCell className="tabular-nums">{policy.resolution_mins}</TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('admin.editing')}
                    onClick={() => {
                      openDialog(policy);
                    }}
                  >
                    <Pencil aria-hidden />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('admin.deactivate')}
                    onClick={() => {
                      void (async () => {
                        try {
                          await remove.mutateAsync({ slaId: policy.id });
                          await queryClient.invalidateQueries({
                            queryKey: getListSlaPoliciesQueryKey(),
                          });
                        } catch (error) {
                          notifyError(error, t('common.somethingWrong'));
                        }
                      })();
                    }}
                  >
                    <Trash2 aria-hidden />
                  </Button>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent closeLabel={t('common.close')}>
          <DialogHeader>
            <DialogTitle>{editing ? t('admin.editing') : t('admin.creating')}</DialogTitle>
          </DialogHeader>

          <Field id="sla-name" label={t('admin.name')}>
            <Input
              {...fieldAria('sla-name')}
              value={name}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          </Field>

          <div className="grid grid-cols-2 gap-4">
            <Field id="sla-first" label={t('admin.firstResponse')}>
              <Input
                {...fieldAria('sla-first')}
                type="number"
                min={1}
                value={firstResponse}
                onChange={(event) => {
                  setFirstResponse(Number(event.target.value));
                }}
              />
            </Field>
            <Field id="sla-resolution" label={t('admin.resolution')}>
              <Input
                {...fieldAria('sla-resolution')}
                type="number"
                min={1}
                value={resolution}
                onChange={(event) => {
                  setResolution(Number(event.target.value));
                }}
              />
            </Field>
          </div>

          <Field
            id="sla-calendar"
            label={t('admin.calendar')}
            hint={t('admin.calendarHint')}
          >
            <Select value={calendarId} onValueChange={setCalendarId}>
              <SelectTrigger id="sla-calendar" aria-label={t('admin.calendar')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ROUND_THE_CLOCK}>{t('admin.roundTheClock')}</SelectItem>
                {(calendars.data ?? []).map((calendar) => (
                  <SelectItem key={calendar.id} value={String(calendar.id)}>
                    {calendar.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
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
              disabled={
                name.trim().length < NAME_MIN_LENGTH || firstResponse < 1 || resolution < 1
              }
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
