/**
 * Администрирование: справочники, пользователи и их роли.
 *
 * Все операции здесь доступны только роли `admin`. Клиент лишь не показывает
 * лишнего — разрешение выдаёт сервер (`AdminDep`), и подделка роли во вкладке
 * ничего не открывает (FE-05).
 */

import { useTranslation } from 'react-i18next';

import { PageHeader } from '@/components/page-header';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { CategoriesTab } from '@/features/admin/components/categories-tab';
import { IdentityTab } from '@/features/admin/components/identity-tab';
import { PrioritiesTab } from '@/features/admin/components/priorities-tab';
import { SlaTab } from '@/features/admin/components/sla-tab';
import { StatusesTab } from '@/features/admin/components/statuses-tab';
import { UsersTab } from '@/features/admin/components/users-tab';

export function AdminPage() {
  const { t } = useTranslation();

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title={t('admin.title')} />

      <Tabs defaultValue="categories">
        <TabsList>
          <TabsTrigger value="categories">{t('admin.categories')}</TabsTrigger>
          <TabsTrigger value="statuses">{t('admin.statuses')}</TabsTrigger>
          <TabsTrigger value="priorities">{t('admin.priorities')}</TabsTrigger>
          <TabsTrigger value="sla">{t('admin.sla')}</TabsTrigger>
          <TabsTrigger value="users">{t('admin.users')}</TabsTrigger>
          <TabsTrigger value="identity">{t('admin.identity')}</TabsTrigger>
        </TabsList>

        <TabsContent value="categories">
          <CategoriesTab />
        </TabsContent>
        <TabsContent value="statuses">
          <StatusesTab />
        </TabsContent>
        <TabsContent value="priorities">
          <PrioritiesTab />
        </TabsContent>
        <TabsContent value="sla">
          <SlaTab />
        </TabsContent>
        <TabsContent value="users">
          <UsersTab />
        </TabsContent>
        <TabsContent value="identity">
          <IdentityTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}
