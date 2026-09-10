/**
 * Источники личности: SSO через OIDC и каталоги LDAP.
 *
 * Раздел закрыт ролью `admin` — как и весь экран администрирования. Клиент лишь
 * не показывает лишнего: разрешение выдаёт сервер, и подделка роли во вкладке
 * ничего не открывает (FE-05).
 */

import { useQueryClient } from '@tanstack/react-query';
import { KeyRound, Pencil, Plug, Plus, RefreshCw, Server, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  checkIdentityProvider,
  createIdentityProvider,
  deleteIdentityProvider,
  getListIdentityProvidersQueryKey,
  syncIdentityProvider,
  updateIdentityProvider,
  useListIdentityProviders,
} from '@/api/generated';
import type { ProviderIn, ProviderOut, ProviderUpdate } from '@/api/model';
import { EmptyState, ErrorState, LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { ProviderDialog } from '@/features/admin/components/provider-dialog';

const PAGE_SIZE = 100;

export function IdentityTab() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notify, notifyError } = useToast();

  const query = useListIdentityProviders({ limit: PAGE_SIZE });
  const [editing, setEditing] = useState<ProviderOut | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<number | null>(null);

  const refresh = () =>
    queryClient.invalidateQueries({ queryKey: getListIdentityProvidersQueryKey() });

  const submit = async (payload: ProviderIn | ProviderUpdate) => {
    try {
      if (editing) {
        await updateIdentityProvider(editing.id, payload);
      } else {
        await createIdentityProvider(payload as ProviderIn);
      }
      await refresh();
      setOpen(false);
    } catch (error) {
      notifyError(error, t('common.somethingWrong'));
    }
  };

  /** Обратиться к источнику и показать, что он о себе сообщил. */
  const check = async (provider: ProviderOut) => {
    setBusy(provider.id);
    try {
      const report = await checkIdentityProvider(provider.id);
      notify(t('identity.check'), {
        description: Object.entries(report)
          .filter(([, value]) => value !== '')
          .map(([key, value]) => `${key}: ${value}`)
          .join(', '),
      });
    } catch (error) {
      notifyError(error, t('identity.checkFailed'));
    } finally {
      setBusy(null);
    }
  };

  /** Свести состав учётных записей с каталогом, не дожидаясь воркера. */
  const sync = async (provider: ProviderOut) => {
    setBusy(provider.id);
    try {
      const report = await syncIdentityProvider(provider.id);
      if (report.failed) {
        notifyError(new Error(report.failed), t('identity.syncFailed'));
      } else {
        notify(t('identity.sync'), {
          description: t('identity.syncDone', {
            seen: report.seen,
            linked: report.linked,
            deactivated: report.deactivated,
          }),
        });
        await refresh();
      }
    } catch (error) {
      notifyError(error, t('identity.syncFailed'));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (provider: ProviderOut) => {
    try {
      await deleteIdentityProvider(provider.id);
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

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-start justify-between gap-4">
        <p className="max-w-2xl text-sm text-muted-foreground">{t('identity.intro')}</p>
        <Button
          onClick={() => {
            setEditing(null);
            setOpen(true);
          }}
        >
          <Plus aria-hidden />
          {t('admin.add')}
        </Button>
      </div>

      {query.data.items.length === 0 ? (
        <EmptyState title={t('identity.empty')} description={t('identity.emptyHint')} />
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t('identity.name')}</TableHead>
              <TableHead className="w-40">{t('identity.kind')}</TableHead>
              <TableHead>{t('identity.endpoint')}</TableHead>
              <TableHead className="w-32">{t('identity.linked')}</TableHead>
              <TableHead className="w-52" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.data.items.map((provider) => (
              <TableRow key={provider.id}>
                <TableCell>
                  <div className="flex flex-col">
                    <span className="font-medium">{provider.name}</span>
                    <span className="text-xs text-muted-foreground">{provider.code}</span>
                  </div>
                </TableCell>
                <TableCell>
                  <div className="flex items-center gap-2">
                    {provider.kind === 'ldap' ? (
                      <Server className="size-4 text-muted-foreground" aria-hidden />
                    ) : (
                      <KeyRound className="size-4 text-muted-foreground" aria-hidden />
                    )}
                    <span className="text-sm">
                      {provider.kind === 'ldap' ? 'LDAP' : 'OIDC'}
                    </span>
                    {!provider.is_active && (
                      <Badge variant="outline">{t('identity.disabled')}</Badge>
                    )}
                  </div>
                </TableCell>
                <TableCell className="max-w-xs truncate text-sm text-muted-foreground">
                  {provider.ldap?.server_uri ?? provider.oidc?.issuer ?? '—'}
                </TableCell>
                <TableCell className="tabular-nums">{provider.linked_accounts}</TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={busy === provider.id}
                    aria-label={t('identity.check')}
                    title={t('identity.check')}
                    onClick={() => {
                      void check(provider);
                    }}
                  >
                    <Plug aria-hidden />
                  </Button>
                  {provider.kind === 'ldap' && (
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={busy === provider.id}
                      aria-label={t('identity.sync')}
                      title={t('identity.sync')}
                      onClick={() => {
                        void sync(provider);
                      }}
                    >
                      <RefreshCw aria-hidden />
                    </Button>
                  )}
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('admin.editing')}
                    onClick={() => {
                      setEditing(provider);
                      setOpen(true);
                    }}
                  >
                    <Pencil aria-hidden />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('identity.remove')}
                    onClick={() => {
                      void remove(provider);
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

      <ProviderDialog
        open={open}
        editing={editing}
        onOpenChange={setOpen}
        onSubmit={submit}
      />
    </div>
  );
}
