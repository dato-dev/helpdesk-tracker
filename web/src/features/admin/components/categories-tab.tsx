import { useQueryClient } from '@tanstack/react-query';
import { Pencil, Plus, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  getListCategoriesQueryKey,
  useCreateCategory,
  useDeleteCategory,
  useListCategories,
  useUpdateCategory,
} from '@/api/generated';
import type { CategoryOut } from '@/api/model';
import { EmptyState, ErrorState, LoadingState } from '@/components/states';
import { useToast } from '@/components/toast-provider';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Field, fieldAria } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';

const NONE = 'none';
const NAME_MIN_LENGTH = 2;

export function CategoriesTab() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { notifyError } = useToast();

  const query = useListCategories();
  const create = useCreateCategory();
  const update = useUpdateCategory();
  const remove = useDeleteCategory();

  const [editing, setEditing] = useState<CategoryOut | null>(null);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState('');
  const [parentId, setParentId] = useState<string>(NONE);

  const refresh = () => queryClient.invalidateQueries({ queryKey: getListCategoriesQueryKey() });

  const openDialog = (category: CategoryOut | null) => {
    setEditing(category);
    setName(category?.name ?? '');
    setParentId(category?.parent_id == null ? NONE : String(category.parent_id));
    setOpen(true);
  };

  const submit = async () => {
    const data = {
      name: name.trim(),
      parent_id: parentId === NONE ? null : Number(parentId),
    };
    try {
      if (editing) {
        await update.mutateAsync({ categoryId: editing.id, data });
      } else {
        await create.mutateAsync({ data });
      }
      await refresh();
      setOpen(false);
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
      <div className="flex justify-end">
        <Button
          onClick={() => {
            openDialog(null);
          }}
        >
          <Plus aria-hidden />
          {t('admin.add')}
        </Button>
      </div>

      {query.data.length === 0 ? (
        <EmptyState title={t('admin.categories')} />
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-16">№</TableHead>
              <TableHead>{t('admin.name')}</TableHead>
              <TableHead>{t('admin.parent')}</TableHead>
              <TableHead className="w-32" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {query.data.map((category) => (
              <TableRow key={category.id}>
                <TableCell className="tabular-nums text-muted-foreground">{category.id}</TableCell>
                <TableCell className="font-medium">{category.name}</TableCell>
                <TableCell className="text-muted-foreground">
                  {category.parent_id == null
                    ? t('admin.noParent')
                    : (query.data.find((item) => item.id === category.parent_id)?.name ?? '—')}
                </TableCell>
                <TableCell className="text-right">
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('admin.editing')}
                    onClick={() => {
                      openDialog(category);
                    }}
                  >
                    <Pencil aria-hidden />
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={t('admin.deactivate')}
                    onClick={() => {
                      void (async () => {
                        try {
                          await remove.mutateAsync({ categoryId: category.id });
                          await refresh();
                        } catch (error) {
                          notifyError(error, t('common.somethingWrong'));
                        }
                      })();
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

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent closeLabel={t('common.close')}>
          <DialogHeader>
            <DialogTitle>{editing ? t('admin.editing') : t('admin.creating')}</DialogTitle>
          </DialogHeader>

          <Field id="category-name" label={t('admin.name')}>
            <Input
              {...fieldAria('category-name')}
              value={name}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          </Field>

          <Field id="category-parent" label={t('admin.parent')}>
            <Select value={parentId} onValueChange={setParentId}>
              <SelectTrigger id="category-parent">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NONE}>{t('admin.noParent')}</SelectItem>
                {query.data
                  .filter((item) => item.id !== editing?.id)
                  .map((item) => (
                    <SelectItem key={item.id} value={String(item.id)}>
                      {item.name}
                    </SelectItem>
                  ))}
              </SelectContent>
            </Select>
          </Field>

          <DialogFooter>
            <Button
              variant="ghost"
              onClick={() => {
                setOpen(false);
              }}
            >
              {t('common.cancel')}
            </Button>
            <Button
              disabled={name.trim().length < NAME_MIN_LENGTH}
              onClick={() => {
                void submit();
              }}
            >
              {t('common.save')}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
