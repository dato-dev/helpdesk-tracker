/** Создание заявки. Заявитель определяется по токену и в форме не задаётся (SEC-02). */

import { zodResolver } from '@hookform/resolvers/zod';
import { useQueryClient } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Controller, useForm, useWatch } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { z } from 'zod';

import { useCreateTicket } from '@/api/generated';
import { PageHeader } from '@/components/page-header';
import { useToast } from '@/components/toast-provider';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Field, fieldAria } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { TicketHints } from '@/features/tickets/components/ticket-hints';
import { useReference } from '@/features/tickets/reference';

// Границы повторяют схему `TicketCreate`: тема 5–200 символов, тело от 5.
const SUBJECT_MIN = 5;
const SUBJECT_MAX = 200;
const BODY_MIN = 5;
const NONE = 'none';

const schema = z.object({
  subject: z.string().min(SUBJECT_MIN).max(SUBJECT_MAX),
  body: z.string().min(BODY_MIN),
  priority_id: z.number().int().positive(),
  category_id: z.number().int().positive().nullable(),
  sla_policy_id: z.number().int().positive().nullable(),
});

type TicketForm = z.infer<typeof schema>;

export function TicketNewPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();
  const reference = useReference();

  const createTicket = useCreateTicket();

  const {
    register,
    control,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<TicketForm>({
    resolver: zodResolver(schema),
    defaultValues: {
      subject: '',
      body: '',
      priority_id: reference.priorities[0]?.id ?? 1,
      category_id: null,
      sla_policy_id: null,
    },
  });

  // Текст черновика нужен подсказкам. `useWatch` вместо `watch`: он
  // перерисовывает только то, что подписано, а не всю форму на каждую букву.
  const subject = useWatch({ control, name: 'subject' });
  const body = useWatch({ control, name: 'body' });

  const onSubmit = handleSubmit(async (values) => {
    try {
      const created = await createTicket.mutateAsync({ data: values });
      await queryClient.invalidateQueries({ queryKey: ['/api/v1/tickets/'] });
      notify(t('tickets.createdToast', { id: String(created.id) }), { variant: 'success' });
      await navigate({ to: '/tickets/$ticketId', params: { ticketId: String(created.id) } });
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  });

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title={t('tickets.createTitle')} />

      {/*
        * Колонка подсказок появляется, только когда подсказки есть: на стенде
        * без модели они пусты всегда, и форма не должна ради них ужиматься.
        * Ширина при этом не скачет по букве — она меняется вместе с самим
        * появлением карточек.
        */}
      <div className="grid gap-6 lg:has-[[data-hints]]:grid-cols-[minmax(0,1fr)_22rem]">
      <Card>
        <CardContent className="pt-5">
          <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4" noValidate>
            <Field
              id="subject"
              label={t('tickets.subject')}
              error={errors.subject && t('validation.minLength', { count: SUBJECT_MIN })}
            >
              <Input
                autoFocus
                maxLength={SUBJECT_MAX}
                {...fieldAria(
                  'subject',
                  errors.subject && t('validation.minLength', { count: SUBJECT_MIN }),
                )}
                {...register('subject')}
              />
            </Field>

            <Field
              id="body"
              label={t('tickets.body')}
              error={errors.body && t('validation.minLength', { count: BODY_MIN })}
            >
              <Textarea
                rows={8}
                {...fieldAria('body', errors.body && t('validation.minLength', { count: BODY_MIN }))}
                {...register('body')}
              />
            </Field>

            <div className="grid gap-4 sm:grid-cols-3">
              <Controller
                control={control}
                name="priority_id"
                render={({ field }) => (
                  <Field id="priority_id" label={t('tickets.priority')}>
                    <Select
                      value={String(field.value)}
                      onValueChange={(value) => {
                        field.onChange(Number(value));
                      }}
                    >
                      <SelectTrigger id="priority_id" aria-label={t('tickets.priority')}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {reference.priorities.map((priority) => (
                          <SelectItem key={priority.id} value={String(priority.id)}>
                            {priority.code}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </Field>
                )}
              />

              <Controller
                control={control}
                name="category_id"
                render={({ field }) => (
                  <Field id="category_id" label={t('tickets.category')}>
                    <Select
                      value={field.value === null ? NONE : String(field.value)}
                      onValueChange={(value) => {
                        field.onChange(value === NONE ? null : Number(value));
                      }}
                    >
                      <SelectTrigger id="category_id" aria-label={t('tickets.category')}>
                        <SelectValue placeholder={t('tickets.noCategory')} />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value={NONE}>{t('tickets.noCategory')}</SelectItem>
                        {reference.categories.map((category) => (
                          <SelectItem key={category.id} value={String(category.id)}>
                            {category.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </Field>
                )}
              />

              <Controller
                control={control}
                name="sla_policy_id"
                render={({ field }) => (
                  <Field id="sla_policy_id" label={t('tickets.sla')}>
                    <Select
                      value={field.value === null ? NONE : String(field.value)}
                      onValueChange={(value) => {
                        field.onChange(value === NONE ? null : Number(value));
                      }}
                    >
                      <SelectTrigger id="sla_policy_id" aria-label={t('tickets.sla')}>
                        <SelectValue placeholder={t('tickets.noSla')} />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value={NONE}>{t('tickets.noSla')}</SelectItem>
                        {reference.slaPolicies.map((policy) => (
                          <SelectItem key={policy.id} value={String(policy.id)}>
                            {policy.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </Field>
                )}
              />
            </div>

            <div className="flex justify-end gap-2">
              <Button
                type="button"
                variant="ghost"
                onClick={() => {
                  void navigate({ to: '/tickets' });
                }}
              >
                {t('common.cancel')}
              </Button>
              <Button type="submit" disabled={isSubmitting}>
                {t('tickets.create')}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

        {/*
          * Подсказки сбоку, а не под кнопкой: они должны попадаться на глаза
          * во время набора, иначе человек увидит их, уже нажав «Создать».
          */}
        <aside className="flex flex-col gap-4">
          <TicketHints subject={subject} body={body} />
        </aside>
      </div>
    </div>
  );
}
