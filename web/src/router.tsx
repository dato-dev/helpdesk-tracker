/**
 * Дерево маршрутов.
 *
 * Маршруты описаны кодом, а не файловой структурой: генератор файловых
 * маршрутов держит в репозитории производный `routeTree.gen.ts`, который
 * приходится перегенерировать и коммитить. Типизация одинакова в обоих
 * вариантах — `Link to="/tickets/$ticketId"` проверяется компилятором.
 *
 * Защита разделов — в компонентах-обёртках (`RequireSession`, `RequireRole`):
 * сессия проверяется асинхронно, и до её проверки маршрут не может решить,
 * пускать ли пользователя.
 */

import {
  createRootRoute,
  createRoute,
  createRouter,
  lazyRouteComponent,
  Outlet,
  useParams,
} from '@tanstack/react-router';
import { useTranslation } from 'react-i18next';

import { AppShell } from '@/components/layout/app-shell';
import {
  RedirectIfAuthenticated,
  RequireRole,
  RequireSession,
} from '@/components/layout/protected';
import { Button } from '@/components/ui/button';
import { LoginPage } from '@/features/auth/login-page';
import { RegisterPage } from '@/features/auth/register-page';
import { SsoCallbackPage } from '@/features/auth/sso-callback-page';
import { AnalyticsPage } from '@/features/analytics/analytics-page';
import { DashboardPage } from '@/features/dashboard/dashboard-page';
import { ArticleEditorPage } from '@/features/knowledge/article-editor-page';
import { ArticlePage } from '@/features/knowledge/article-page';
import { KnowledgePage } from '@/features/knowledge/knowledge-page';
import { NotificationsPage } from '@/features/notifications/notifications-page';
import { ProfilePage } from '@/features/profile/profile-page';
import { TicketDetailPage } from '@/features/tickets/ticket-detail-page';
import { TicketNewPage } from '@/features/tickets/ticket-new-page';
import { TicketsPage } from '@/features/tickets/tickets-page';

/*
 * Доска и админ-панель грузятся отдельными частями: доска тянет за собой
 * библиотеку перетаскивания, админка — свой набор экранов, и обеим не место в
 * бандле, который скачивает заявитель, открывший список своих заявок.
 */
const BoardPage = lazyRouteComponent(
  () => import('@/features/tickets/board-page'),
  'BoardPage',
);
const AdminPage = lazyRouteComponent(() => import('@/features/admin/admin-page'), 'AdminPage');

function NotFound() {
  const { t } = useTranslation();
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-3 text-center">
      <h1 className="text-2xl font-semibold">{t('common.notFound')}</h1>
      <p className="text-sm text-muted-foreground">{t('common.notFoundHint')}</p>
      <Button asChild variant="outline">
        <a href="/">{t('common.goHome')}</a>
      </Button>
    </div>
  );
}

const rootRoute = createRootRoute({
  component: Outlet,
  notFoundComponent: NotFound,
});

const loginRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/login',
  component: () => (
    <RedirectIfAuthenticated>
      <LoginPage />
    </RedirectIfAuthenticated>
  ),
});

const registerRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/register',
  component: () => (
    <RedirectIfAuthenticated>
      <RegisterPage />
    </RedirectIfAuthenticated>
  ),
});

/*
 * Адрес возврата от внешнего провайдера. Зарегистрирован у него как
 * `redirect_uri`, поэтому путь нельзя менять, не поменяв настройку провайдера.
 * Обёртки RedirectIfAuthenticated здесь нет намеренно: страница сама решает,
 * куда вести, и делает это после обмена кода на сессию.
 */
function ssoCallbackSearch(search: Record<string, unknown>) {
  // Параметры приходят от провайдера, то есть из внешнего источника: доверять
  // их форме нельзя, поэтому берётся только то, что действительно строка.
  const asString = (value: unknown) =>
    typeof value === 'string' && value.length > 0 ? value : undefined;
  return {
    code: asString(search.code),
    state: asString(search.state),
    error: asString(search.error),
  };
}

const ssoCallbackRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/auth/callback',
  validateSearch: ssoCallbackSearch,
  component: SsoCallbackPage,
});

/** Всё, что ниже, требует открытой сессии. */
const appRoute = createRoute({
  getParentRoute: () => rootRoute,
  id: 'app',
  component: () => (
    <RequireSession>
      <AppShell>
        <Outlet />
      </AppShell>
    </RequireSession>
  ),
});

const dashboardRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/',
  component: DashboardPage,
});

const ticketsRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/tickets',
  component: TicketsPage,
});

const ticketNewRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/tickets/new',
  component: TicketNewPage,
});

function TicketDetailRoute() {
  const { ticketId } = useParams({ from: '/app/tickets/$ticketId' });
  return <TicketDetailPage ticketId={Number(ticketId)} />;
}

const ticketDetailRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/tickets/$ticketId',
  component: TicketDetailRoute,
});

const knowledgeRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/knowledge',
  component: KnowledgePage,
});

/*
 * Писать статьи может сотрудник: статья — это ответ от имени службы. Сервер
 * отвечает заявителю 403 и без обёртки, но показывать ему форму, которую всё
 * равно не сохранить, незачем.
 */
const articleNewRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/knowledge/new',
  component: () => (
    <RequireRole allow="staff">
      <ArticleEditorPage />
    </RequireRole>
  ),
});

function ArticleRoute() {
  const { articleId } = useParams({ from: '/app/knowledge/$articleId' });
  return <ArticlePage articleId={Number(articleId)} />;
}

const articleRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/knowledge/$articleId',
  component: ArticleRoute,
});

function ArticleEditRoute() {
  const { articleId } = useParams({ from: '/app/knowledge/$articleId/edit' });
  return <ArticleEditorPage articleId={Number(articleId)} />;
}

const articleEditRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/knowledge/$articleId/edit',
  component: () => (
    <RequireRole allow="staff">
      <ArticleEditRoute />
    </RequireRole>
  ),
});

const boardRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/board',
  component: () => (
    <RequireRole allow="staff">
      <BoardPage />
    </RequireRole>
  ),
});

/*
 * Отчёт считается по всем заявкам организации, поэтому раздел закрыт ролью
 * сотрудника. Сервер проверяет то же самое: обёртка лишь не показывает
 * заведомо недоступное (FE-05).
 */
const analyticsRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/analytics',
  component: () => (
    <RequireRole allow="staff">
      <AnalyticsPage />
    </RequireRole>
  ),
});

const notificationsRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/notifications',
  component: () => (
    <RequireRole allow="staff">
      <NotificationsPage />
    </RequireRole>
  ),
});

const profileRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/profile',
  component: ProfilePage,
});

const adminRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/admin',
  component: () => (
    <RequireRole allow="admin">
      <AdminPage />
    </RequireRole>
  ),
});

const routeTree = rootRoute.addChildren([
  loginRoute,
  registerRoute,
  ssoCallbackRoute,
  appRoute.addChildren([
    dashboardRoute,
    ticketsRoute,
    // Статический сегмент объявлен раньше параметра: иначе `/tickets/new`
    // разобрался бы как заявка с идентификатором «new».
    ticketNewRoute,
    ticketDetailRoute,
    knowledgeRoute,
    // Статический сегмент раньше параметра — по той же причине, что и у заявок.
    articleNewRoute,
    articleRoute,
    articleEditRoute,
    boardRoute,
    analyticsRoute,
    notificationsRoute,
    profileRoute,
    adminRoute,
  ]),
]);

export const router = createRouter({
  routeTree,
  defaultPreload: 'intent',
  scrollRestoration: true,
});

declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router;
  }
}
