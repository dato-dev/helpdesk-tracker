/**
 * Статья базы знаний: текст, история правок, действия редактора (M14).
 *
 * Недоступная статья приходит с ответом «не найдена», а не «нет прав»: экран
 * показывает ровно то, что ответил сервер, и не пытается это истолковать —
 * иначе интерфейс подсказывал бы, что статья существует.
 */

import { useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from '@tanstack/react-router';
import { History, Pencil, RotateCcw, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  getGetArticleQueryKey,
  getListArticleVersionsQueryKey,
  useDeleteArticle,
  useGetArticle,
  useListArticleVersions,
  useRestoreArticleVersion,
} from '@/api/generated';
import { PageHeader } from '@/components/page-header';
import { ErrorState, LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Markup } from '@/components/ui/markup';
import { Separator } from '@/components/ui/separator';
import { useSession } from '@/features/auth/session';
import { ArticleStateBadge } from '@/features/knowledge/components/article-badges';
import { useReference } from '@/features/tickets/reference';
import { formatDateTime } from '@/lib/format';

export function ArticlePage({ articleId }: { articleId: number }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();
  const { isStaff } = useSession();
  const reference = useReference();

  const articleQuery = useGetArticle(articleId);
  // История доступна только сотрудникам: заявителю важен ответ, а не то,
  // сколько раз его переписывали. Заявителю запрос не отправляется вовсе,
  // иначе каждая открытая статья давала бы 403 в консоли.
  const versionsQuery = useListArticleVersions(articleId, { query: { enabled: isStaff } });

  const restoreVersion = useRestoreArticleVersion();
  const removeArticle = useDeleteArticle();

  const [showHistory, setShowHistory] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  if (articleQuery.isPending) {
    return <LoadingState />;
  }

  if (articleQuery.isError) {
    return (
      <ErrorState
        error={articleQuery.error}
        onRetry={() => {
          void articleQuery.refetch();
        }}
      />
    );
  }

  const article = articleQuery.data;
  const category = article.category_id === null ? null : reference.categoryById.get(article.category_id);

  const refresh = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: getGetArticleQueryKey(articleId) }),
      queryClient.invalidateQueries({ queryKey: getListArticleVersionsQueryKey(articleId) }),
      queryClient.invalidateQueries({ queryKey: ['/api/v1/knowledge/'] }),
    ]);
  };

  const restore = async (version: number) => {
    try {
      await restoreVersion.mutateAsync({ articleId, number: version });
      notify(t('knowledge.restored', { version: String(version) }), { variant: 'success' });
      setShowHistory(false);
      await refresh();
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title={article.title}
        description={t('knowledge.versionNumber', { version: String(article.version) })}
        actions={
          isStaff ? (
            <>
              <Button
                variant="outline"
                onClick={() => {
                  setShowHistory(true);
                }}
              >
                <History aria-hidden />
                {t('knowledge.history')}
              </Button>
              <Button asChild variant="outline">
                <Link to="/knowledge/$articleId/edit" params={{ articleId: String(article.id) }}>
                  <Pencil aria-hidden />
                  {t('knowledge.edit')}
                </Link>
              </Button>
              <Button
                variant="outline"
                onClick={() => {
                  setConfirmDelete(true);
                }}
              >
                <Trash2 aria-hidden />
                {t('knowledge.delete')}
              </Button>
            </>
          ) : undefined
        }
      />

      <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
        <ArticleStateBadge state={article.state} visibility={article.visibility} />
        <span>{category?.name ?? t('tickets.noCategory')}</span>
        <Separator orientation="vertical" className="h-3" />
        <span>{t('knowledge.updated', { at: formatDateTime(article.updated_at) })}</span>
      </div>

      <Card>
        <CardContent className="pt-5">
          <Markup value={article.body} />
        </CardContent>
      </Card>

      <Dialog open={showHistory} onOpenChange={setShowHistory}>
        <DialogContent closeLabel={t('common.close')}>
          <DialogHeader>
            <DialogTitle>{t('knowledge.history')}</DialogTitle>
            <DialogDescription>{t('knowledge.historyHint')}</DialogDescription>
          </DialogHeader>

          {versionsQuery.isPending ? (
            <LoadingState />
          ) : (
            <ul className="flex max-h-96 flex-col gap-2 overflow-y-auto">
              {(versionsQuery.data ?? []).map((item) => (
                <li
                  key={item.version}
                  className="flex items-center justify-between gap-3 rounded-md border border-border p-3"
                >
                  <div className="flex min-w-0 flex-col">
                    <span className="truncate text-sm font-medium">{item.title}</span>
                    <span className="text-xs text-muted-foreground">
                      {t('knowledge.versionNumber', { version: String(item.version) })} ·{' '}
                      {formatDateTime(item.created_at)}
                    </span>
                  </div>
                  {item.version !== article.version && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        void restore(item.version);
                      }}
                    >
                      <RotateCcw aria-hidden />
                      {t('knowledge.restore')}
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={confirmDelete} onOpenChange={setConfirmDelete}>
        <DialogContent closeLabel={t('common.close')}>
          <DialogHeader>
            <DialogTitle>{t('knowledge.delete')}</DialogTitle>
            <DialogDescription>{t('knowledge.deleteConfirm')}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="ghost"
              onClick={() => {
                setConfirmDelete(false);
              }}
            >
              {t('common.cancel')}
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                void (async () => {
                  try {
                    await removeArticle.mutateAsync({ articleId });
                    notify(t('knowledge.deleted'));
                    await queryClient.invalidateQueries({ queryKey: ['/api/v1/knowledge/'] });
                    await navigate({ to: '/knowledge' });
                  } catch (error) {
                    notifyError(error, t('common.somethingWrong'));
                  }
                })();
              }}
            >
              {t('common.confirm')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
