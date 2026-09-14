/**
 * Черновик ответа и сводка переписки (M14).
 *
 * Обе кнопки только предлагают текст. Черновик уходит в поле комментария,
 * откуда сотрудник правит и отправляет его сам; сводка показывается в диалоге.
 * Ни то ни другое не сохраняется в заявку и не уходит заявителю — на этом и
 * держится защита от инъекции в текст обращения: у ответа модели нет
 * полномочий.
 *
 * Показывать ли кнопки, решает карточка заявки: настроен ли поставщик, ей
 * сообщает разбор классификатора, который она и так запрашивает. Кнопка,
 * отвечающая отказом при каждом нажатии, хуже отсутствующей, а отдельный
 * запрос «а модель настроена?» на каждой карточке — лишний.
 */

import { useQueryClient } from '@tanstack/react-query';
import { FileText, Sparkles } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { getListTicketHistoryQueryKey, useDraftTicketReply, useSummarizeTicket } from '@/api/generated';
import { useToast } from '@/components/toast-provider';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Markup } from '@/components/ui/markup';

interface Props {
  ticketId: number;
  /** Заявка без переписки: сводить нечего, и сервер об этом скажет. */
  hasConversation: boolean;
  /** Куда положить черновик — в поле ответа сотрудника. */
  onDraft: (text: string) => void;
}

export function TicketAssistant({ ticketId, hasConversation, onDraft }: Props) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notifyError } = useToast();

  const draft = useDraftTicketReply();
  const summarize = useSummarizeTicket();
  const [summary, setSummary] = useState<string | null>(null);

  /* Обращение к модели попадает в журнал заявки, а он показан рядом. */
  const refreshHistory = async () => {
    await queryClient.invalidateQueries({ queryKey: getListTicketHistoryQueryKey(ticketId) });
  };

  const askDraft = async () => {
    try {
      const result = await draft.mutateAsync({ ticketId });
      onDraft(result.text);
      await refreshHistory();
    } catch (error) {
      // Текст берёт сервер: он объясняет и ненастроенную модель, и исчерпанный
      // лимит, и недоступность поставщика.
      notifyError(error, t('common.somethingWrong'));
    }
  };

  const askSummary = async () => {
    try {
      const result = await summarize.mutateAsync({ ticketId });
      setSummary(result.text);
      await refreshHistory();
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

  return (
    <>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={draft.isPending}
          onClick={() => {
            void askDraft();
          }}
        >
          <Sparkles aria-hidden />
          {t('assistant.draft')}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={summarize.isPending || !hasConversation}
          onClick={() => {
            void askSummary();
          }}
        >
          <FileText aria-hidden />
          {t('assistant.summary')}
        </Button>
      </div>

      <Dialog
        open={summary !== null}
        onOpenChange={(open) => {
          if (!open) {
            setSummary(null);
          }
        }}
      >
        <DialogContent closeLabel={t('common.close')}>
          <DialogHeader>
            <DialogTitle>{t('assistant.summaryTitle')}</DialogTitle>
            <DialogDescription>{t('assistant.summaryHint')}</DialogDescription>
          </DialogHeader>
          {/*
            * Ответ модели — такой же недоверенный текст, как и всё
            * пользовательское: он проходит через ту же очистку разметки (FE-02).
            */}
          <Markup value={summary ?? ''} />
        </DialogContent>
      </Dialog>
    </>
  );
}
