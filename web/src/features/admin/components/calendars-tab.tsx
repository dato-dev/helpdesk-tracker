/**
 * Рабочие календари: расписание, часовой пояс, праздники и переносы (M15).
 *
 * По календарю считаются сроки SLA: заявка, поступившая в пятницу вечером,
 * начинает расходовать норматив в понедельник утром. Правка расписания меняет
 * сроки только тех заявок, которые появятся после неё, — уже созданные
 * пересчёту не подлежат ([ADR-0016](../../../../docs/adr/0016-working-time-calendar.md)).
 *
 * Редактор задаёт один рабочий интервал на день недели. Модель допускает
 * несколько — так выражается обеденный перерыв, — и такие календари экран
 * показывает корректно, но заводятся они через API.
 */

import { useQueryClient } from '@tanstack/react-query';
import { CalendarDays, Pencil, Plus, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  getListCalendarsQueryKey,
  useAddCalendarHoliday,
  useCreateCalendar,
  useDeleteCalendar,
  useDeleteCalendarHoliday,
  useListCalendars,
  useUpdateCalendar,
} from '@/api/generated';
import type { CalendarOut, WorkdayIn } from '@/api/model';
import { EmptyState, ErrorState, LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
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
import { Label } from '@/components/ui/label';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';

/** Понедельник — 0, как в `date.weekday()` на бэкенде. */
const WEEKDAY_KEYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const;

const DEFAULT_START = '09:00';
const DEFAULT_END = '18:00';
const DEFAULT_TIMEZONE = 'Europe/Moscow';

interface DayForm {
  enabled: boolean;
  start: string;
  end: string;
}

/** Время из API приходит как `09:00:00`, полю ввода нужно `09:00`. */
function short(value: string): string {
  return value.slice(0, 5);
}

function emptyWeek(): DayForm[] {
  return WEEKDAY_KEYS.map((_, index) => ({
    enabled: index < 5,
    start: DEFAULT_START,
    end: DEFAULT_END,
  }));
}

function weekOf(calendar: CalendarOut): DayForm[] {
  return WEEKDAY_KEYS.map((_, index) => {
    const first = (calendar.workdays ?? []).find((item) => item.weekday === index);
    return first
      ? { enabled: true, start: short(first.starts_at), end: short(first.ends_at) }
      : { enabled: false, start: DEFAULT_START, end: DEFAULT_END };
  });
}

export function CalendarsTab() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notifyError } = useToast();

  const query = useListCalendars();
  const create = useCreateCalendar();
  const update = useUpdateCalendar();
  const remove = useDeleteCalendar();
  const addHoliday = useAddCalendarHoliday();
  const removeHoliday = useDeleteCalendarHoliday();

  const [editing, setEditing] = useState<CalendarOut | null>(null);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [timezone, setTimezone] = useState(DEFAULT_TIMEZONE);
  const [week, setWeek] = useState<DayForm[]>(emptyWeek);

  const [holidaysOf, setHolidaysOf] = useState<CalendarOut | null>(null);
  const [holidayDay, setHolidayDay] = useState('');
  const [holidayName, setHolidayName] = useState('');
  const [holidayWorking, setHolidayWorking] = useState(false);

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: getListCalendarsQueryKey() });
  };

  const openDialog = (calendar: CalendarOut | null) => {
    setEditing(calendar);
    setName(calendar?.name ?? '');
    setTimezone(calendar?.timezone ?? DEFAULT_TIMEZONE);
    setWeek(calendar ? weekOf(calendar) : emptyWeek());
    setOpen(true);
  };

  const submit = async () => {
    const workdays: WorkdayIn[] = week
      .map((day, index) => ({ day, index }))
      .filter(({ day }) => day.enabled)
      .map(({ day, index }) => ({
        weekday: index,
        starts_at: `${day.start}:00`,
        ends_at: `${day.end}:00`,
      }));

    const data = { name: name.trim(), timezone: timezone.trim(), workdays };
    try {
      if (editing) {
        await update.mutateAsync({ calendarId: editing.id, data });
      } else {
        await create.mutateAsync({ data });
      }
      await refresh();
      setOpen(false);
    } catch (error) {
      // Текст берёт сервер: он объясняет и неизвестную зону, и пересечение
      // интервалов, и пустое расписание.
      notifyError(error, t('common.somethingWrong'));
    }
  };

  const submitHoliday = async (calendarId: number) => {
    try {
      await addHoliday.mutateAsync({
        calendarId,
        data: {
          day: holidayDay,
          name: holidayName.trim(),
          is_working: holidayWorking,
          // Часы обязательны только у переноса: у выходного их не бывает.
          starts_at: holidayWorking ? `${DEFAULT_START}:00` : null,
          ends_at: holidayWorking ? `${DEFAULT_END}:00` : null,
        },
      });
      setHolidayDay('');
      setHolidayName('');
      setHolidayWorking(false);
      await refresh();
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

  const shown = holidaysOf
    ? (query.data.find((item) => item.id === holidaysOf.id) ?? holidaysOf)
    : null;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">{t('calendars.intro')}</p>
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
        <EmptyState title={t('calendars.empty')} description={t('calendars.emptyHint')} />
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t('admin.name')}</TableHead>
              <TableHead className="w-48">{t('calendars.timezone')}</TableHead>
              <TableHead>{t('calendars.schedule')}</TableHead>
              <TableHead className="w-44" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.data.map((calendar) => (
              <TableRow key={calendar.id}>
                <TableCell className="font-medium">{calendar.name}</TableCell>
                <TableCell className="text-muted-foreground">{calendar.timezone}</TableCell>
                <TableCell className="flex flex-wrap gap-1">
                  {(calendar.workdays ?? []).map((item) => (
                    <Badge key={`${String(item.weekday)}-${item.starts_at}`} variant="outline">
                      {t(`calendars.weekday.${WEEKDAY_KEYS[item.weekday] ?? 'mon'}`)}{' '}
                      {short(item.starts_at)}–{short(item.ends_at)}
                    </Badge>
                  ))}
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('calendars.holidays')}
                    onClick={() => {
                      setHolidaysOf(calendar);
                    }}
                  >
                    <CalendarDays aria-hidden />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('admin.editing')}
                    onClick={() => {
                      openDialog(calendar);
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
                          await remove.mutateAsync({ calendarId: calendar.id });
                          await refresh();
                        } catch (error) {
                          // Календарь, на котором висит политика SLA, база не
                          // отдаст: сервер объяснит это текстом.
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
            <DialogDescription>{t('calendars.editorHint')}</DialogDescription>
          </DialogHeader>

          <Field id="calendar-name" label={t('admin.name')}>
            <Input
              {...fieldAria('calendar-name')}
              value={name}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          </Field>

          <Field
            id="calendar-timezone"
            label={t('calendars.timezone')}
            hint={t('calendars.timezoneHint')}
          >
            <Input
              {...fieldAria('calendar-timezone', undefined, t('calendars.timezoneHint'))}
              value={timezone}
              onChange={(event) => {
                setTimezone(event.target.value);
              }}
            />
          </Field>

          <div className="flex flex-col gap-2">
            {week.map((day, index) => (
              <div key={WEEKDAY_KEYS[index]} className="flex items-center gap-3">
                <Checkbox
                  id={`calendar-day-${String(index)}`}
                  checked={day.enabled}
                  onCheckedChange={(checked) => {
                    setWeek((current) =>
                      current.map((item, position) =>
                        position === index ? { ...item, enabled: checked === true } : item,
                      ),
                    );
                  }}
                />
                <Label htmlFor={`calendar-day-${String(index)}`} className="w-12 font-normal">
                  {t(`calendars.weekday.${WEEKDAY_KEYS[index] ?? 'mon'}`)}
                </Label>
                <Input
                  type="time"
                  className="w-32"
                  aria-label={t('calendars.from')}
                  disabled={!day.enabled}
                  value={day.start}
                  onChange={(event) => {
                    setWeek((current) =>
                      current.map((item, position) =>
                        position === index ? { ...item, start: event.target.value } : item,
                      ),
                    );
                  }}
                />
                <Input
                  type="time"
                  className="w-32"
                  aria-label={t('calendars.to')}
                  disabled={!day.enabled}
                  value={day.end}
                  onChange={(event) => {
                    setWeek((current) =>
                      current.map((item, position) =>
                        position === index ? { ...item, end: event.target.value } : item,
                      ),
                    );
                  }}
                />
              </div>
            ))}
          </div>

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
              disabled={name.trim().length === 0}
              onClick={() => {
                void submit();
              }}
            >
              {t('common.save')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={shown !== null}
        onOpenChange={(value) => {
          if (!value) {
            setHolidaysOf(null);
          }
        }}
      >
        <DialogContent closeLabel={t('common.close')}>
          <DialogHeader>
            <DialogTitle>{t('calendars.holidays')}</DialogTitle>
            <DialogDescription>{t('calendars.holidaysHint')}</DialogDescription>
          </DialogHeader>

          {shown !== null && (
            <div className="flex flex-col gap-3">
              {(shown.holidays ?? []).length === 0 ? (
                <p className="text-sm text-muted-foreground">{t('calendars.noHolidays')}</p>
              ) : (
                <ul className="flex max-h-64 flex-col gap-2 overflow-y-auto">
                  {(shown.holidays ?? []).map((item) => (
                    <li
                      key={item.day}
                      className="flex items-center justify-between gap-3 rounded-md border border-border p-2"
                    >
                      <span className="flex items-center gap-2 text-sm">
                        <span className="tabular-nums text-muted-foreground">{item.day}</span>
                        {item.name}
                        {item.is_working && (
                          <Badge variant="success">{t('calendars.transfer')}</Badge>
                        )}
                      </span>
                      <Button
                        variant="ghost"
                        size="sm"
                        aria-label={t('admin.deactivate')}
                        onClick={() => {
                          void (async () => {
                            try {
                              await removeHoliday.mutateAsync({
                                calendarId: shown.id,
                                day: item.day,
                              });
                              await refresh();
                            } catch (error) {
                              notifyError(error, t('common.somethingWrong'));
                            }
                          })();
                        }}
                      >
                        <Trash2 aria-hidden />
                      </Button>
                    </li>
                  ))}
                </ul>
              )}

              <div className="flex flex-wrap items-end gap-2">
                <Field id="holiday-day" label={t('calendars.day')} className="w-40">
                  <Input
                    {...fieldAria('holiday-day')}
                    type="date"
                    value={holidayDay}
                    onChange={(event) => {
                      setHolidayDay(event.target.value);
                    }}
                  />
                </Field>
                <Field id="holiday-name" label={t('admin.name')} className="flex-1">
                  <Input
                    {...fieldAria('holiday-name')}
                    value={holidayName}
                    onChange={(event) => {
                      setHolidayName(event.target.value);
                    }}
                  />
                </Field>
                <div className="flex items-center gap-2 pb-2">
                  <Checkbox
                    id="holiday-working"
                    checked={holidayWorking}
                    onCheckedChange={(checked) => {
                      setHolidayWorking(checked === true);
                    }}
                  />
                  <Label htmlFor="holiday-working" className="font-normal">
                    {t('calendars.markWorking')}
                  </Label>
                </div>
                <Button
                  className="mb-2"
                  disabled={holidayDay.length === 0 || holidayName.trim().length === 0}
                  onClick={() => {
                    void submitHoliday(shown.id);
                  }}
                >
                  <Plus aria-hidden />
                  {t('admin.add')}
                </Button>
              </div>
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
