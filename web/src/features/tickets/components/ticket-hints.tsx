/**
 * Подсказки в форме создания заявки (M14): готовые ответы и возможные дубли.
 *
 * Смысл экрана — дать человеку уйти без заявки. Поэтому подсказки стоят рядом с
 * формой, а не после отправки: ответ, показанный после создания обращения,
 * экономит время только поддержке.
 *
 * Ничего не блокируется. Ни статья, ни похожая заявка не мешают нажать
 * «Создать»: система может ошибиться, а человек знает о своём случае больше.
 *
 * Запросы уходят после паузы в наборе — за каждым стоит обращение к внешней
 * модели, и посимвольный опрос сжигал бы её лимит. Пока модель не настроена,
 * обе подсказки просто пусты: сервер отвечает пустым списком, а не ошибкой.
 */

import { useQuery } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import { BookOpen, CopyCheck } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { findDuplicateTickets, useSuggestArticles } from '@/api/generated';
import type { ArticleBrief, SimilarTicket } from '@/api/model';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { useReference } from '@/features/tickets/reference';
import { useDebounced } from '@/lib/use-debounced';

/** Пауза в наборе, после которой имеет смысл спрашивать. */
const TYPING_PAUSE_MS = 500;

/** Короче этого текст ничего осмысленного не значит: спрашивать не о чем. */
const MIN_QUERY = 8;

interface Props {
  subject: string;
  body: string;
}

export function TicketHints({ subject, body }: Props) {
  const { t } = useTranslation();

  const draft = useDebounced({ subject: subject.trim(), body: body.trim() }, TYPING_PAUSE_MS);
  const text = `${draft.subject} ${draft.body}`.trim();
  const enabled = text.length >= MIN_QUERY && draft.subject.length > 0;

  const articles = useSuggestArticles({ q: text }, { query: { enabled } });

  /*
   * Поиск дубликатов — POST, но по смыслу это чтение: он ничего не создаёт, а
   * тело нужно потому, что описание заявки в адресную строку не помещается.
   * Поэтому запрос и оформлен запросом, а не мутацией: так он кэшируется по
   * тексту черновика и не уходит повторно, когда человек вернулся к прежней
   * формулировке.
   */
  const duplicates = useQuery({
    queryKey: ['/api/v1/tickets/duplicates', draft.subject, draft.body],
    queryFn: ({ signal }) =>
      findDuplicateTickets({ subject: draft.subject, body: draft.body }, { signal }),
    enabled,
  });

  const foundArticles = articles.data ?? [];
  const foundTickets = duplicates.data ?? [];

  if (foundArticles.length === 0 && foundTickets.length === 0) {
    return null;
  }

  return (
    <div data-hints className="flex flex-col gap-4">
      {foundTickets.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <CopyCheck className="size-4 text-muted-foreground" aria-hidden />
              {t('duplicates.title')}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-2">
            <p className="text-sm text-muted-foreground">{t('duplicates.hint')}</p>
            <ul className="flex flex-col gap-2">
              {foundTickets.map((ticket) => (
                <li key={ticket.id}>
                  <SimilarTicketRow ticket={ticket} />
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      {foundArticles.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <BookOpen className="size-4 text-muted-foreground" aria-hidden />
              {t('knowledge.suggestions')}
            </CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-2">
            <p className="text-sm text-muted-foreground">{t('knowledge.suggestionsHint')}</p>
            <ul className="flex flex-col gap-2">
              {foundArticles.map((article) => (
                <li key={article.id}>
                  <ArticleHintRow article={article} />
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

export function SimilarTicketRow({ ticket }: { ticket: SimilarTicket }) {
  const { t } = useTranslation();
  const reference = useReference();
  const status = reference.statusById.get(ticket.status_id);

  return (
    <Link
      to="/tickets/$ticketId"
      params={{ ticketId: String(ticket.id) }}
      className="flex items-start justify-between gap-3 rounded-md border border-border p-3 transition-colors hover:bg-accent"
    >
      <span className="min-w-0">
        <span className="block truncate text-sm font-medium">{ticket.subject}</span>
        <span className="text-xs text-muted-foreground">
          {t('tickets.number', { id: String(ticket.id) })} · {status?.name ?? '—'}
        </span>
      </span>
    </Link>
  );
}

function ArticleHintRow({ article }: { article: ArticleBrief }) {
  return (
    <Link
      to="/knowledge/$articleId"
      params={{ articleId: String(article.id) }}
      className="flex flex-col gap-1 rounded-md border border-border p-3 transition-colors hover:bg-accent"
    >
      <span className="text-sm font-medium">{article.title}</span>
      <span className="text-xs text-muted-foreground">{article.snippet}</span>
    </Link>
  );
}
