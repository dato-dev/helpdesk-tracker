/**
 * База знаний: поиск и список статей (M14).
 *
 * Поиск стоит первым, а список — под ним: в базу знаний приходят с вопросом, а
 * не читать оглавление. Пустая строка показывает последние обновлённые статьи —
 * так раздел не выглядит пустым до первого запроса.
 *
 * Читать может любой вошедший, включая заявителя: ответ должен находиться до
 * создания заявки. Видимость ограничивает сервер, а не этот экран.
 */

import { Link } from '@tanstack/react-router';
import { BookOpen, Plus, Search } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { useListArticles, useSearchArticles } from '@/api/generated';
import type { ArticleBrief } from '@/api/model';
import { PageHeader } from '@/components/page-header';
import { EmptyState, ErrorState, LoadingState } from '@/components/states';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { useSession } from '@/features/auth/session';
import { ArticleStateBadge } from '@/features/knowledge/components/article-badges';
import { useDebounced } from '@/lib/use-debounced';

/** Пауза перед запросом: за ней стоит обращение к внешней модели. */
const TYPING_PAUSE_MS = 350;

/** Сколько статей показывать в списке без запроса. */
const PAGE_SIZE = 20;

export function KnowledgePage() {
  const { t } = useTranslation();
  const { isStaff } = useSession();

  const [query, setQuery] = useState('');
  const search = useDebounced(query.trim(), TYPING_PAUSE_MS);
  const searching = search.length > 0;

  const searchQuery = useSearchArticles({ q: search }, { query: { enabled: searching } });
  const listQuery = useListArticles({ limit: PAGE_SIZE }, { query: { enabled: !searching } });

  const items: ArticleBrief[] = searching ? (searchQuery.data ?? []) : (listQuery.data?.items ?? []);
  const active = searching ? searchQuery : listQuery;

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title={t('knowledge.title')}
        description={t('knowledge.intro')}
        actions={
          isStaff ? (
            <Button asChild>
              <Link to="/knowledge/new">
                <Plus aria-hidden />
                {t('knowledge.create')}
              </Link>
            </Button>
          ) : undefined
        }
      />

      <Card>
        <CardContent className="pt-5">
          <div className="flex flex-col gap-2">
            <Label htmlFor="kb-search">{t('knowledge.searchLabel')}</Label>
            <div className="relative">
              <Search
                className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
                aria-hidden
              />
              <Input
                id="kb-search"
                className="pl-9"
                placeholder={t('knowledge.searchPlaceholder')}
                value={query}
                onChange={(event) => {
                  setQuery(event.target.value);
                }}
              />
            </div>
            <p className="text-xs text-muted-foreground">{t('knowledge.searchHint')}</p>
          </div>
        </CardContent>
      </Card>

      {active.isPending ? (
        <LoadingState />
      ) : active.isError ? (
        <ErrorState
          error={active.error}
          onRetry={() => {
            void active.refetch();
          }}
        />
      ) : items.length === 0 ? (
        <EmptyState
          title={searching ? t('knowledge.nothingFound') : t('knowledge.empty')}
          description={searching ? t('knowledge.nothingFoundHint') : t('knowledge.emptyHint')}
        />
      ) : (
        <ul className="flex flex-col gap-3">
          {items.map((article) => (
            <li key={article.id}>
              <ArticleRow article={article} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ArticleRow({ article }: { article: ArticleBrief }) {
  return (
    <Link
      to="/knowledge/$articleId"
      params={{ articleId: String(article.id) }}
      className="flex items-start gap-3 rounded-lg border border-border p-4 transition-colors hover:bg-accent"
    >
      <BookOpen className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
      <div className="flex min-w-0 flex-col gap-1">
        <span className="flex flex-wrap items-center gap-2 font-medium">
          {article.title}
          <ArticleStateBadge state={article.state} visibility={article.visibility} />
        </span>
        <span className="text-sm text-muted-foreground">{article.snippet}</span>
      </div>
    </Link>
  );
}
