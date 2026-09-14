/**
 * Редактор статьи базы знаний (M14).
 *
 * Один экран на создание и на правку: поля те же, а различие — в том, какой
 * запрос уходит и передаётся ли номер версии.
 *
 * Номер версии уходит на сервер именно тот, который редактор видел при
 * открытии. Расхождение означает, что статью успели изменить, и сохранение
 * отклоняется — без этого двое, открывшие статью одновременно, молча затирают
 * работу друг друга.
 */

import { zodResolver } from '@hookform/resolvers/zod';
import { useQueryClient } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Controller, useForm } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { z } from 'zod';

import { useCreateArticle, useGetArticle, useUpdateArticle } from '@/api/generated';
import { ArticleState, Visibility } from '@/api/model';
import { PageHeader } from '@/components/page-header';
import { ErrorState, LoadingState } from '@/components/states';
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
import { useReference } from '@/features/tickets/reference';

// Границы повторяют схему `ArticleCreate`: заголовок 3–255 символов, тело от 1.
const TITLE_MIN = 3;
const TITLE_MAX = 255;
const BODY_MIN = 1;
const NONE = 'none';

const schema = z.object({
  title: z.string().min(TITLE_MIN).max(TITLE_MAX),
  body: z.string().min(BODY_MIN),
  category_id: z.number().int().positive().nullable(),
  visibility: z.enum([Visibility.public, Visibility.internal]),
  state: z.enum([ArticleState.draft, ArticleState.published, ArticleState.archived]),
});

type ArticleForm = z.infer<typeof schema>;

const EMPTY: ArticleForm = {
  title: '',
  body: '',
  category_id: null,
  // Черновик по умолчанию: опубликовать написанное наполовину проще, чем
  // отозвать опубликованное.
  visibility: Visibility.public,
  state: ArticleState.draft,
};

export function ArticleEditorPage({ articleId }: { articleId?: number }) {
  const existing = useGetArticle(articleId ?? 0, { query: { enabled: articleId !== undefined } });

  if (articleId !== undefined && existing.isPending) {
    return <LoadingState />;
  }

  if (articleId !== undefined && existing.isError) {
    return (
      <ErrorState
        error={existing.error}
        onRetry={() => {
          void existing.refetch();
        }}
      />
    );
  }

  const loaded = existing.data;

  /*
   * Форма создаётся, когда статья уже на руках, и получает её значения
   * начальными. Наполнять форму позже, через `reset`, нельзя: выпадающие списки
   * Radix — управляемые, и подмена значения под ними сбрасывает выбор в пустую
   * строку, а сохранение молча отвергается проверкой схемы.
   */
  return (
    <ArticleForm
      key={loaded?.id ?? 'new'}
      articleId={articleId}
      version={loaded?.version}
      initial={
        loaded
          ? {
              title: loaded.title,
              body: loaded.body,
              category_id: loaded.category_id,
              visibility: loaded.visibility,
              state: loaded.state,
            }
          : EMPTY
      }
    />
  );
}

interface FormProps {
  articleId: number | undefined;
  version: number | undefined;
  initial: ArticleForm;
}

function ArticleForm({ articleId, version, initial }: FormProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();
  const reference = useReference();

  const createArticle = useCreateArticle();
  const updateArticle = useUpdateArticle();

  const {
    register,
    control,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<ArticleForm>({ resolver: zodResolver(schema), defaultValues: initial });

  const onSubmit = handleSubmit(async (values) => {
    try {
      if (articleId === undefined) {
        const created = await createArticle.mutateAsync({ data: values });
        notify(t('knowledge.created'), { variant: 'success' });
        await queryClient.invalidateQueries({ queryKey: ['/api/v1/knowledge/'] });
        await navigate({ to: '/knowledge/$articleId', params: { articleId: String(created.id) } });
        return;
      }

      await updateArticle.mutateAsync({
        articleId,
        // Версия — та, что была открыта: сервер сверит её с текущей и отвергнет
        // сохранение поверх чужой правки.
        data: { ...values, version },
      });
      notify(t('knowledge.saved'), { variant: 'success' });
      await queryClient.invalidateQueries({ queryKey: ['/api/v1/knowledge/'] });
      await navigate({ to: '/knowledge/$articleId', params: { articleId: String(articleId) } });
    } catch (error) {
      // Текст берётся от сервера: он и объясняет конфликт версий, и называет
      // актуальный номер.
      notifyError(error, t('common.somethingWrong'));
    }
  });

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title={articleId === undefined ? t('knowledge.create') : t('knowledge.edit')}
        description={t('knowledge.editorHint')}
      />

      <Card>
        <CardContent className="pt-5">
          <form
            onSubmit={(event) => void onSubmit(event)}
            className="flex flex-col gap-4"
            noValidate
          >
            <Field
              id="article-title"
              label={t('knowledge.articleTitle')}
              error={errors.title && t('validation.minLength', { count: TITLE_MIN })}
            >
              <Input
                autoFocus
                maxLength={TITLE_MAX}
                {...fieldAria(
                  'article-title',
                  errors.title && t('validation.minLength', { count: TITLE_MIN }),
                )}
                {...register('title')}
              />
            </Field>

            <Field
              id="article-body"
              label={t('knowledge.articleBody')}
              error={errors.body && t('validation.required')}
            >
              <Textarea
                rows={16}
                {...fieldAria('article-body', errors.body && t('validation.required'))}
                {...register('body')}
              />
            </Field>

            <div className="grid gap-4 sm:grid-cols-3">
              <Controller
                control={control}
                name="category_id"
                render={({ field }) => (
                  <Field id="article-category" label={t('tickets.category')}>
                    <Select
                      value={field.value === null ? NONE : String(field.value)}
                      onValueChange={(value) => {
                        field.onChange(value === NONE ? null : Number(value));
                      }}
                    >
                      <SelectTrigger id="article-category" aria-label={t('tickets.category')}>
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
                name="visibility"
                render={({ field }) => (
                  <Field
                    id="article-visibility"
                    label={t('knowledge.visibilityLabel')}
                    hint={t('knowledge.visibilityHint')}
                  >
                    <Select value={field.value} onValueChange={field.onChange}>
                      <SelectTrigger
                        id="article-visibility"
                        aria-label={t('knowledge.visibilityLabel')}
                      >
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value={Visibility.public}>
                          {t('knowledge.visibility.public')}
                        </SelectItem>
                        <SelectItem value={Visibility.internal}>
                          {t('knowledge.visibility.internal')}
                        </SelectItem>
                      </SelectContent>
                    </Select>
                  </Field>
                )}
              />

              <Controller
                control={control}
                name="state"
                render={({ field }) => (
                  <Field
                    id="article-state"
                    label={t('knowledge.stateLabel')}
                    hint={t('knowledge.stateHint')}
                  >
                    <Select value={field.value} onValueChange={field.onChange}>
                      <SelectTrigger id="article-state" aria-label={t('knowledge.stateLabel')}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value={ArticleState.draft}>
                          {t('knowledge.state.draft')}
                        </SelectItem>
                        <SelectItem value={ArticleState.published}>
                          {t('knowledge.state.published')}
                        </SelectItem>
                        <SelectItem value={ArticleState.archived}>
                          {t('knowledge.state.archived')}
                        </SelectItem>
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
                  void navigate({ to: '/knowledge' });
                }}
              >
                {t('common.cancel')}
              </Button>
              <Button type="submit" disabled={isSubmitting}>
                {t('common.save')}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
