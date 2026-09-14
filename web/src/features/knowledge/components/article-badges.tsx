/**
 * Метки состояния и видимости статьи (M14).
 *
 * Опубликованная публичная статья меток не получает: это обычное положение
 * вещей, и отмечать его значит приучать не читать метки вовсе. Отмечается
 * только то, что меняет смысл прочитанного: черновик, архив, внутренняя.
 */

import { EyeOff, FileEdit, Archive } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { ArticleState, Visibility } from '@/api/model';
import { Badge } from '@/components/ui/badge';

interface Props {
  state: ArticleState;
  visibility: Visibility;
}

export function ArticleStateBadge({ state, visibility }: Props) {
  const { t } = useTranslation();

  return (
    <>
      {state === ArticleState.draft && (
        <Badge variant="warning">
          <FileEdit className="size-3" aria-hidden />
          {t('knowledge.state.draft')}
        </Badge>
      )}
      {state === ArticleState.archived && (
        <Badge variant="secondary">
          <Archive className="size-3" aria-hidden />
          {t('knowledge.state.archived')}
        </Badge>
      )}
      {visibility === Visibility.internal && (
        <Badge variant="outline">
          <EyeOff className="size-3" aria-hidden />
          {t('knowledge.visibility.internal')}
        </Badge>
      )}
    </>
  );
}
