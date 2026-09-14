/**
 * Конструктор правил автоматизации: триггер → условия → действия (M15).
 *
 * Перед сохранением правило можно прогнать по живому архиву: «сухой прогон»
 * показывает, к каким заявкам оно подошло бы и что именно изменило бы, ничего
 * не меняя ([ADR-0017](../../../../docs/adr/0017-automation-rules.md)).
 *
 * Правило применяется к заявке не более одного раза, а изменения, сделанные
 * правилом, других правил не запускают — поэтому прогон и показывает ровно то,
 * что произойдёт.
 */

import { useQueryClient } from '@tanstack/react-query';
import { FlaskConical, Pencil, Plus, Power, Trash2, X } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  getListAutomationRulesQueryKey,
  previewAutomationRule,
  useCreateAutomationRule,
  useDeleteAutomationRule,
  useListAutomationRules,
  useUpdateAutomationRule,
} from '@/api/generated';
import { ActionKind, ConditionField, Operator, TriggerKind } from '@/api/model';
import type { ActionIn, ConditionIn, PreviewOut, RuleOut } from '@/api/model';
import { EmptyState, ErrorState, LoadingState } from '@/components/states';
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

/**
 * Операторы, допустимые полю. Повторяет `domain/automation.supported_operators`.
 *
 * Дублирование одностороннее: решение принимает сервер, а форма лишь не
 * предлагает заведомо неверную пару — правило с «приоритет содержит 3» не
 * сработало бы никогда.
 */
const OPERATORS_BY_FIELD: Record<ConditionField, Operator[]> = {
  [ConditionField.status]: [Operator.eq, Operator.ne, Operator.contains],
  [ConditionField.source]: [Operator.eq, Operator.ne, Operator.contains],
  [ConditionField.subject]: [Operator.eq, Operator.ne, Operator.contains],
  [ConditionField.category_id]: [Operator.eq, Operator.ne, Operator.is_empty, Operator.is_not_empty],
  [ConditionField.team_id]: [Operator.eq, Operator.ne, Operator.is_empty, Operator.is_not_empty],
  [ConditionField.assignee_id]: [
    Operator.eq,
    Operator.ne,
    Operator.is_empty,
    Operator.is_not_empty,
  ],
  [ConditionField.priority_id]: [Operator.eq, Operator.ne],
  [ConditionField.minutes_since_created]: [Operator.gte, Operator.lte, Operator.eq, Operator.ne],
  [ConditionField.minutes_since_updated]: [Operator.gte, Operator.lte, Operator.eq, Operator.ne],
  [ConditionField.minutes_without_reply]: [Operator.gte, Operator.lte, Operator.eq, Operator.ne],
};

/** Операторы, которым значение не нужно: поле проверяется на пустоту. */
const WITHOUT_VALUE: Operator[] = [Operator.is_empty, Operator.is_not_empty];

const EMPTY_CONDITION: ConditionIn = {
  field: ConditionField.status,
  operator: Operator.eq,
  value: '',
};

const EMPTY_ACTION: ActionIn = { kind: ActionKind.set_priority, value: '' };

interface RuleForm {
  name: string;
  trigger: TriggerKind;
  is_active: boolean;
  position: number;
  conditions: ConditionIn[];
  actions: ActionIn[];
}

const EMPTY_RULE: RuleForm = {
  name: '',
  trigger: TriggerKind.created,
  is_active: true,
  position: 0,
  conditions: [],
  actions: [{ ...EMPTY_ACTION }],
};

function formOf(rule: RuleOut): RuleForm {
  return {
    name: rule.name,
    trigger: rule.trigger,
    is_active: rule.is_active,
    position: rule.position,
    conditions: (rule.conditions ?? []).map((item) => ({ ...item })),
    actions: (rule.actions ?? []).map((item) => ({ ...item })),
  };
}

export function AutomationTab() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();

  const query = useListAutomationRules();
  const create = useCreateAutomationRule();
  const update = useUpdateAutomationRule();
  const remove = useDeleteAutomationRule();

  const [editing, setEditing] = useState<RuleOut | null>(null);
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState<RuleForm>(EMPTY_RULE);
  const [preview, setPreview] = useState<PreviewOut[] | null>(null);

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: getListAutomationRulesQueryKey() });
  };

  const openDialog = (rule: RuleOut | null) => {
    setEditing(rule);
    setForm(rule ? formOf(rule) : { ...EMPTY_RULE, actions: [{ ...EMPTY_ACTION }] });
    setPreview(null);
    setOpen(true);
  };

  const patch = (changes: Partial<RuleForm>) => {
    setForm((current) => ({ ...current, ...changes }));
  };

  const submit = async () => {
    const data = { ...form, name: form.name.trim() };
    try {
      if (editing) {
        await update.mutateAsync({ ruleId: editing.id, data });
      } else {
        await create.mutateAsync({ data });
      }
      await refresh();
      setOpen(false);
    } catch (error) {
      // Текст берёт сервер: он объясняет и неподходящий оператор, и правило по
      // времени без условия на время.
      notifyError(error, t('common.somethingWrong'));
    }
  };

  const dryRun = async () => {
    try {
      setPreview(await previewAutomationRule({ ...form, name: form.name.trim() || 'preview' }));
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

  const toggle = async (rule: RuleOut) => {
    try {
      await update.mutateAsync({
        ruleId: rule.id,
        data: { ...formOf(rule), is_active: !rule.is_active },
      });
      await refresh();
      notify(rule.is_active ? t('automation.disabled') : t('automation.enabled'));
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
      <div className="flex items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">{t('automation.intro')}</p>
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
        <EmptyState title={t('automation.empty')} description={t('automation.emptyHint')} />
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-16">{t('automation.position')}</TableHead>
              <TableHead>{t('admin.name')}</TableHead>
              <TableHead className="w-48">{t('automation.trigger')}</TableHead>
              <TableHead>{t('automation.summary')}</TableHead>
              <TableHead className="w-36" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.data.map((rule) => (
              <TableRow key={rule.id} className={rule.is_active ? undefined : 'opacity-60'}>
                <TableCell className="tabular-nums text-muted-foreground">
                  {rule.position}
                </TableCell>
                <TableCell className="font-medium">
                  <span className="flex items-center gap-2">
                    {rule.name}
                    {!rule.is_active && <Badge variant="secondary">{t('automation.off')}</Badge>}
                  </span>
                </TableCell>
                <TableCell>{t(`automation.triggers.${rule.trigger}`)}</TableCell>
                <TableCell className="text-sm text-muted-foreground">
                  {t('automation.counts', {
                    conditions: String((rule.conditions ?? []).length),
                    actions: String((rule.actions ?? []).length),
                  })}
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={rule.is_active ? t('automation.disable') : t('automation.enable')}
                    onClick={() => {
                      void toggle(rule);
                    }}
                  >
                    <Power aria-hidden />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('admin.editing')}
                    onClick={() => {
                      openDialog(rule);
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
                          await remove.mutateAsync({ ruleId: rule.id });
                          await refresh();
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
            <DialogDescription>{t('automation.editorHint')}</DialogDescription>
          </DialogHeader>

          <div className="flex max-h-[60vh] flex-col gap-4 overflow-y-auto pr-1">
            <Field id="rule-name" label={t('admin.name')}>
              <Input
                {...fieldAria('rule-name')}
                value={form.name}
                onChange={(event) => {
                  patch({ name: event.target.value });
                }}
              />
            </Field>

            <div className="grid gap-4 sm:grid-cols-2">
              <Field id="rule-trigger" label={t('automation.trigger')}>
                <Select
                  value={form.trigger}
                  onValueChange={(value) => {
                    patch({ trigger: value as TriggerKind });
                  }}
                >
                  <SelectTrigger id="rule-trigger" aria-label={t('automation.trigger')}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {Object.values(TriggerKind).map((kind) => (
                      <SelectItem key={kind} value={kind}>
                        {t(`automation.triggers.${kind}`)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>

              <Field
                id="rule-position"
                label={t('automation.position')}
                hint={t('automation.positionHint')}
              >
                <Input
                  {...fieldAria('rule-position', undefined, t('automation.positionHint'))}
                  type="number"
                  min={0}
                  value={form.position}
                  onChange={(event) => {
                    patch({ position: Number(event.target.value) });
                  }}
                />
              </Field>
            </div>

            <ConditionsEditor
              conditions={form.conditions}
              onChange={(conditions) => {
                patch({ conditions });
              }}
            />

            <ActionsEditor
              actions={form.actions}
              onChange={(actions) => {
                patch({ actions });
              }}
            />

            {preview !== null && <PreviewResult found={preview} />}
          </div>

          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => {
                void dryRun();
              }}
            >
              <FlaskConical aria-hidden />
              {t('automation.dryRun')}
            </Button>
            <Button
              variant="ghost"
              onClick={() => {
                setOpen(false);
              }}
            >
              {t('common.cancel')}
            </Button>
            <Button
              disabled={form.name.trim().length === 0}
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

function ConditionsEditor({
  conditions,
  onChange,
}: {
  conditions: ConditionIn[];
  onChange: (value: ConditionIn[]) => void;
}) {
  const { t } = useTranslation();

  const replace = (index: number, changes: Partial<ConditionIn>) => {
    onChange(conditions.map((item, position) => (position === index ? { ...item, ...changes } : item)));
  };

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <span className="text-sm font-medium">{t('automation.conditions')}</span>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => {
            onChange([...conditions, { ...EMPTY_CONDITION }]);
          }}
        >
          <Plus aria-hidden />
          {t('automation.addCondition')}
        </Button>
      </div>
      {/* Все условия соединены «и»; «или» выражается вторым правилом. */}
      <p className="text-xs text-muted-foreground">{t('automation.conditionsHint')}</p>

      {conditions.map((item, index) => (
        <div key={index} className="flex flex-wrap items-center gap-2">
          <Select
            value={item.field}
            onValueChange={(value) => {
              const field = value as ConditionField;
              const allowed = OPERATORS_BY_FIELD[field];
              // Оператор сбрасывается на допустимый полю: иначе форма позволила
              // бы сохранить пару, которую сервер всё равно отвергнет.
              replace(index, { field, operator: allowed[0] ?? Operator.eq });
            }}
          >
            <SelectTrigger className="w-56" aria-label={t('automation.field')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {Object.values(ConditionField).map((field) => (
                <SelectItem key={field} value={field}>
                  {t(`automation.fields.${field}`)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <Select
            value={item.operator}
            onValueChange={(value) => {
              replace(index, { operator: value as Operator });
            }}
          >
            <SelectTrigger className="w-40" aria-label={t('automation.operator')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(OPERATORS_BY_FIELD[item.field] ?? []).map((operator) => (
                <SelectItem key={operator} value={operator}>
                  {t(`automation.operators.${operator}`)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          {!WITHOUT_VALUE.includes(item.operator) && (
            <Input
              className="w-40"
              aria-label={t('automation.value')}
              value={item.value ?? ''}
              onChange={(event) => {
                replace(index, { value: event.target.value });
              }}
            />
          )}

          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-label={t('automation.removeCondition')}
            onClick={() => {
              onChange(conditions.filter((_, position) => position !== index));
            }}
          >
            <X aria-hidden />
          </Button>
        </div>
      ))}
    </div>
  );
}

function ActionsEditor({
  actions,
  onChange,
}: {
  actions: ActionIn[];
  onChange: (value: ActionIn[]) => void;
}) {
  const { t } = useTranslation();

  const replace = (index: number, changes: Partial<ActionIn>) => {
    onChange(actions.map((item, position) => (position === index ? { ...item, ...changes } : item)));
  };

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <span className="text-sm font-medium">{t('automation.actions')}</span>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => {
            onChange([...actions, { ...EMPTY_ACTION }]);
          }}
        >
          <Plus aria-hidden />
          {t('automation.addAction')}
        </Button>
      </div>

      {actions.map((item, index) => (
        <div key={index} className="flex flex-wrap items-center gap-2">
          <Select
            value={item.kind}
            onValueChange={(value) => {
              replace(index, { kind: value as ActionKind, value: '' });
            }}
          >
            <SelectTrigger className="w-56" aria-label={t('automation.action')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {Object.values(ActionKind).map((kind) => (
                <SelectItem key={kind} value={kind}>
                  {t(`automation.actionKinds.${kind}`)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          {item.kind === ActionKind.notify ? (
            <Select
              value={item.value === '' ? 'assignee' : (item.value ?? 'assignee')}
              onValueChange={(value) => {
                replace(index, { value });
              }}
            >
              <SelectTrigger className="w-40" aria-label={t('automation.value')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="assignee">{t('automation.targets.assignee')}</SelectItem>
                <SelectItem value="team">{t('automation.targets.team')}</SelectItem>
              </SelectContent>
            </Select>
          ) : (
            <Input
              className="w-40"
              aria-label={t('automation.value')}
              value={item.value ?? ''}
              onChange={(event) => {
                replace(index, { value: event.target.value });
              }}
            />
          )}

          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-label={t('automation.removeAction')}
            onClick={() => {
              onChange(actions.filter((_, position) => position !== index));
            }}
          >
            <X aria-hidden />
          </Button>
        </div>
      ))}
    </div>
  );
}

function PreviewResult({ found }: { found: PreviewOut[] }) {
  const { t } = useTranslation();

  if (found.length === 0) {
    return (
      <p className="rounded-md border border-dashed border-border p-3 text-sm text-muted-foreground">
        {t('automation.previewEmpty')}
      </p>
    );
  }

  return (
    <div className="flex flex-col gap-2 rounded-md border border-border p-3">
      <span className="text-sm font-medium">
        {t('automation.previewFound', { count: String(found.length) })}
      </span>
      <ul className="flex max-h-48 flex-col gap-1 overflow-y-auto text-sm">
        {found.map((item) => (
          <li key={item.ticket_id} className="flex flex-wrap items-center gap-2">
            <span className="tabular-nums text-muted-foreground">#{item.ticket_id}</span>
            <span className="truncate">{item.subject}</span>
            {(item.changes ?? []).length === 0 ? (
              <Badge variant="secondary">{t('automation.noChange')}</Badge>
            ) : (
              (item.changes ?? []).map((change) => (
                <Badge key={change.field} variant="outline">
                  {change.field}: {change.old_value ?? '—'} → {change.new_value ?? '—'}
                </Badge>
              ))
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
