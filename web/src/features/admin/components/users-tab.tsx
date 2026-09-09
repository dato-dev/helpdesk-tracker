import { useQueryClient } from '@tanstack/react-query';
import { ShieldCheck, UserX } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  getListUserRolesQueryKey,
  getListUsersQueryKey,
  useDeactivateUser,
  useGrantUserRole,
  useListRoles,
  useListUserRoles,
  useListUsers,
  useRevokeUserRole,
} from '@/api/generated';
import type { UserOut } from '@/api/model';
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { useSession } from '@/features/auth/session';

const PAGE_SIZE = 25;

export function UsersTab() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notifyError } = useToast();
  const { user: currentUser } = useSession();

  const [page, setPage] = useState(0);
  const [rolesFor, setRolesFor] = useState<UserOut | null>(null);
  const [deactivating, setDeactivating] = useState<UserOut | null>(null);

  const query = useListUsers({ limit: PAGE_SIZE, offset: page * PAGE_SIZE });
  const deactivate = useDeactivateUser();

  const pages = Math.max(1, Math.ceil((query.data?.total ?? 0) / PAGE_SIZE));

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
      {query.data.items.length === 0 ? (
        <EmptyState title={t('admin.users')} />
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t('admin.name')}</TableHead>
              <TableHead>Email</TableHead>
              <TableHead className="w-32">{t('notifications.status')}</TableHead>
              <TableHead className="w-40" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.data.items.map((item) => (
              <TableRow key={item.id}>
                <TableCell className="font-medium">{item.full_name}</TableCell>
                <TableCell className="text-muted-foreground">{item.email}</TableCell>
                <TableCell>
                  <Badge variant={item.is_active ? 'success' : 'secondary'}>
                    {item.is_active ? t('admin.active') : t('admin.inactive')}
                  </Badge>
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('admin.roles')}
                    onClick={() => {
                      setRolesFor(item);
                    }}
                  >
                    <ShieldCheck aria-hidden />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('admin.deactivate')}
                    // Собственную запись отключить нельзя — это же правило
                    // проверяет и сервер, здесь кнопка просто не предлагается.
                    disabled={!item.is_active || item.id === currentUser?.id}
                    onClick={() => {
                      setDeactivating(item);
                    }}
                  >
                    <UserX aria-hidden />
                  </Button>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}

      {pages > 1 && (
        <nav className="flex items-center justify-between">
          <Button
            variant="outline"
            size="sm"
            disabled={page === 0}
            onClick={() => {
              setPage((current) => Math.max(0, current - 1));
            }}
          >
            {t('common.prev')}
          </Button>
          <span className="text-sm text-muted-foreground">
            {t('common.page', { page: String(page + 1), pages: String(pages) })}
          </span>
          <Button
            variant="outline"
            size="sm"
            disabled={page + 1 >= pages}
            onClick={() => {
              setPage((current) => current + 1);
            }}
          >
            {t('common.next')}
          </Button>
        </nav>
      )}

      {rolesFor && (
        <RolesDialog
          user={rolesFor}
          onClose={() => {
            setRolesFor(null);
          }}
        />
      )}

      <Dialog
        open={deactivating !== null}
        onOpenChange={(open) => {
          if (!open) {
            setDeactivating(null);
          }
        }}
      >
        <DialogContent closeLabel={t('common.close')}>
          <DialogHeader>
            <DialogTitle>{t('admin.deactivate')}</DialogTitle>
            <DialogDescription>
              {t('admin.deactivateConfirm', { email: deactivating?.email ?? '' })}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              variant="ghost"
              onClick={() => {
                setDeactivating(null);
              }}
            >
              {t('common.cancel')}
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                const target = deactivating;
                if (!target) {
                  return;
                }
                void (async () => {
                  try {
                    await deactivate.mutateAsync({ userId: target.id });
                    await queryClient.invalidateQueries({ queryKey: getListUsersQueryKey() });
                    setDeactivating(null);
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

/**
 * Роли пользователя.
 *
 * `GET /users/{id}/roles` отдаёт только идентификаторы, поэтому названия
 * берутся из справочника `GET /roles/`.
 */
function RolesDialog({ user, onClose }: { user: UserOut; onClose: () => void }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notifyError } = useToast();

  const roles = useListRoles();
  const assigned = useListUserRoles(user.id);
  const grant = useGrantUserRole();
  const revoke = useRevokeUserRole();

  const assignedIds = new Set((assigned.data ?? []).map((link) => link.role_id));

  const refresh = () =>
    queryClient.invalidateQueries({ queryKey: getListUserRolesQueryKey(user.id) });

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) {
          onClose();
        }
      }}
    >
      <DialogContent closeLabel={t('common.close')}>
        <DialogHeader>
          <DialogTitle>{t('admin.manageRoles', { name: user.full_name })}</DialogTitle>
        </DialogHeader>

        {roles.isPending || assigned.isPending ? (
          <LoadingState />
        ) : (
          <ul className="flex flex-col gap-2">
            {(roles.data ?? []).map((role) => {
              const isAssigned = assignedIds.has(role.id);
              return (
                <li key={role.id} className="flex items-center justify-between gap-3">
                  <span className="font-medium">{role.name}</span>
                  <Button
                    variant={isAssigned ? 'outline' : 'default'}
                    size="sm"
                    onClick={() => {
                      void (async () => {
                        try {
                          if (isAssigned) {
                            await revoke.mutateAsync({ userId: user.id, roleId: role.id });
                          } else {
                            await grant.mutateAsync({
                              userId: user.id,
                              data: { role_id: role.id },
                            });
                          }
                          await refresh();
                        } catch (error) {
                          notifyError(error, t('common.somethingWrong'));
                        }
                      })();
                    }}
                  >
                    {isAssigned ? t('admin.revokeRole') : t('admin.grantRole')}
                  </Button>
                </li>
              );
            })}
          </ul>
        )}

        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>
            {t('common.close')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
