/**
 * Профиль: учётная запись и привязанные чаты (M13).
 *
 * Код привязки выдаётся здесь, потому что здесь пользователь уже вошёл. Это
 * единственный способ связать собеседника в мессенджере с учётной записью: ни
 * адреса почты, ни телефона мессенджер боту не сообщает.
 *
 * Код показывается один раз и живёт минуты. Второй раз его не получить — можно
 * только выпустить новый.
 */

import { useQueryClient } from '@tanstack/react-query';
import { Link2, Link2Off, MessageSquare, Send } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  getListMyChannelsQueryKey,
  issueChannelCode,
  unlinkChannel,
  useListMyChannels,
} from '@/api/generated';
import { ChannelKind } from '@/api/model';
import type { ChannelLinkOut } from '@/api/model';
import { PageHeader } from '@/components/page-header';
import { ErrorState, LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { useSession } from '@/features/auth/session';
import { formatDateTime } from '@/lib/format';

/** Порядок разделов на экране: сначала то, чем пользуются чаще. */
const CHANNELS = [
  { kind: ChannelKind.telegram, icon: Send, command: '/link' },
  { kind: ChannelKind.mattermost, icon: MessageSquare, command: '/helpdesk link' },
] as const;

interface IssuedCode {
  channel: ChannelKind;
  code: string;
  expiresIn: number;
}

export function ProfilePage() {
  const { t } = useTranslation();
  const { user } = useSession();
  const queryClient = useQueryClient();
  const { notifyError } = useToast();

  const query = useListMyChannels();
  const [issued, setIssued] = useState<IssuedCode | null>(null);
  const [busy, setBusy] = useState<ChannelKind | null>(null);

  const refresh = () => queryClient.invalidateQueries({ queryKey: getListMyChannelsQueryKey() });

  const issue = async (channel: ChannelKind) => {
    setBusy(channel);
    try {
      const response = await issueChannelCode(channel);
      setIssued({ channel, code: response.code, expiresIn: response.expires_in });
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    } finally {
      setBusy(null);
    }
  };

  const unlink = async (channel: ChannelKind) => {
    setBusy(channel);
    try {
      await unlinkChannel(channel);
      await refresh();
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title={t('profile.title')} description={t('profile.subtitle')} />

      <Card>
        <CardHeader>
          <CardTitle>{t('profile.account')}</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-2 text-sm sm:grid-cols-2">
          <div>
            <span className="block text-muted-foreground">{t('profile.name')}</span>
            <span className="font-medium">{user?.full_name}</span>
          </div>
          <div>
            <span className="block text-muted-foreground">{t('profile.email')}</span>
            <span className="font-medium">{user?.email}</span>
          </div>
          <div className="sm:col-span-2">
            <span className="block text-muted-foreground">{t('profile.roles')}</span>
            <span className="mt-1 flex flex-wrap gap-1">
              {(user?.roles ?? []).map((role) => (
                <Badge key={role} variant="outline">
                  {role}
                </Badge>
              ))}
            </span>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t('profile.channels')}</CardTitle>
          <CardDescription>{t('profile.channelsHint')}</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {query.isPending ? (
            <LoadingState />
          ) : query.isError ? (
            <ErrorState
              error={query.error}
              onRetry={() => {
                void query.refetch();
              }}
            />
          ) : (
            CHANNELS.map(({ kind, icon: Icon, command }) => {
              const link: ChannelLinkOut | undefined = query.data.find(
                (item) => item.channel === kind,
              );
              return (
                <div
                  key={kind}
                  className="flex flex-wrap items-center gap-3 rounded-md border border-border p-3"
                >
                  <Icon className="size-5 text-muted-foreground" aria-hidden />
                  <div className="min-w-40 flex-1">
                    <span className="block font-medium">{t(`profile.channel.${kind}`)}</span>
                    {link ? (
                      <span className="block text-xs text-muted-foreground">
                        {link.display_name ?? link.external_id} ·{' '}
                        {formatDateTime(link.created_at)}
                      </span>
                    ) : (
                      <span className="block text-xs text-muted-foreground">
                        {t('profile.notLinked')}
                      </span>
                    )}
                  </div>

                  {link ? (
                    <Button
                      variant="outline"
                      disabled={busy === kind}
                      onClick={() => {
                        void unlink(kind);
                      }}
                    >
                      <Link2Off aria-hidden /> {t('profile.unlink')}
                    </Button>
                  ) : (
                    <Button
                      disabled={busy === kind}
                      onClick={() => {
                        void issue(kind);
                      }}
                    >
                      <Link2 aria-hidden /> {t('profile.link')}
                    </Button>
                  )}

                  {issued?.channel === kind && !link && (
                    <div className="w-full rounded-md bg-muted p-3 text-sm">
                      <p>
                        {t('profile.codeHint', {
                          command,
                          minutes: Math.round(issued.expiresIn / 60),
                        })}
                      </p>
                      <code className="mt-2 block text-center text-2xl font-semibold tracking-[0.3em]">
                        {issued.code}
                      </code>
                    </div>
                  )}
                </div>
              );
            })
          )}
        </CardContent>
      </Card>
    </div>
  );
}
