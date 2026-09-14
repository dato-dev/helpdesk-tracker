/** Оболочка приложения: навигация, переключатели и место под содержимое. */

import { Link } from '@tanstack/react-router';
import {
  BarChart3,
  BookOpen,
  Columns3,
  Gauge,
  Languages,
  LifeBuoy,
  LogOut,
  Menu,
  Monitor,
  Moon,
  Settings,
  Sun,
  Ticket,
  UserRound,
} from 'lucide-react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';

import { useTheme, type Theme } from '@/components/theme-provider';
import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Separator } from '@/components/ui/separator';
import { useSession } from '@/features/auth/session';
import { useLiveUpdates } from '@/features/tickets/live-updates';
import { SUPPORTED_LANGUAGES, type Language } from '@/lib/i18n';
import { initials } from '@/lib/format';
import { cn } from '@/lib/utils';

import type { ReactNode } from 'react';

interface NavItem {
  to: string;
  labelKey:
    | 'dashboard'
    | 'tickets'
    | 'knowledge'
    | 'board'
    | 'analytics'
    | 'notifications'
    | 'admin';
  icon: typeof Ticket;
  /** Кому пункт показывается. Доступ всё равно проверяет сервер (FE-05). */
  visibility: 'all' | 'staff' | 'admin';
}

const NAV_ITEMS: readonly NavItem[] = [
  { to: '/', labelKey: 'dashboard', icon: Gauge, visibility: 'all' },
  { to: '/tickets', labelKey: 'tickets', icon: Ticket, visibility: 'all' },
  // База знаний доступна всем: ответ должен находиться до создания заявки.
  { to: '/knowledge', labelKey: 'knowledge', icon: BookOpen, visibility: 'all' },
  { to: '/board', labelKey: 'board', icon: Columns3, visibility: 'staff' },
  { to: '/analytics', labelKey: 'analytics', icon: BarChart3, visibility: 'staff' },
  { to: '/notifications', labelKey: 'notifications', icon: LifeBuoy, visibility: 'staff' },
  { to: '/admin', labelKey: 'admin', icon: Settings, visibility: 'admin' },
];

const THEME_ICONS: Record<Theme, typeof Sun> = { light: Sun, dark: Moon, system: Monitor };

export function AppShell({ children }: { children: ReactNode }) {
  const { t, i18n } = useTranslation();
  const { user, isStaff, isAdmin, signOut, status } = useSession();
  const { theme, setTheme } = useTheme();
  const [menuOpen, setMenuOpen] = useState(false);

  // Одно SSE-соединение на вкладку, а не по одному на экран.
  useLiveUpdates(status === 'authenticated');

  const visibleItems = NAV_ITEMS.filter((item) => {
    if (item.visibility === 'admin') {
      return isAdmin;
    }
    if (item.visibility === 'staff') {
      return isStaff;
    }
    return true;
  });

  const ThemeIcon = THEME_ICONS[theme];

  return (
    <div className="flex min-h-screen flex-col bg-background">
      <header className="sticky top-0 z-40 border-b border-border bg-background/95 backdrop-blur">
        <div className="mx-auto flex h-14 w-full max-w-7xl items-center gap-3 px-4">
          <Button
            variant="ghost"
            size="icon"
            className="md:hidden"
            aria-expanded={menuOpen}
            aria-label={t('nav.menu')}
            onClick={() => {
              setMenuOpen((open) => !open);
            }}
          >
            <Menu aria-hidden />
          </Button>

          <Link to="/" className="flex items-center gap-2 font-semibold">
            <LifeBuoy className="size-5 text-primary" aria-hidden />
            <span>{t('app.name')}</span>
          </Link>

          <nav aria-label={t('nav.menu')} className="ml-4 hidden items-center gap-1 md:flex">
            {visibleItems.map((item) => (
              <NavLink key={item.to} item={item} />
            ))}
          </nav>

          <div className="ml-auto flex items-center gap-1">
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="icon" aria-label={t('nav.language')}>
                  <Languages aria-hidden />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuLabel>{t('nav.language')}</DropdownMenuLabel>
                {SUPPORTED_LANGUAGES.map((language: Language) => (
                  <DropdownMenuItem
                    key={language}
                    onSelect={() => {
                      void i18n.changeLanguage(language);
                    }}
                    className={cn(i18n.language.startsWith(language) && 'font-medium text-primary')}
                  >
                    {language === 'ru' ? 'Русский' : 'English'}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>

            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="icon" aria-label={t('nav.theme')}>
                  <ThemeIcon aria-hidden />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuLabel>{t('nav.theme')}</DropdownMenuLabel>
                <DropdownMenuItem
                  onSelect={() => {
                    setTheme('light');
                  }}
                >
                  <Sun aria-hidden /> {t('theme.light')}
                </DropdownMenuItem>
                <DropdownMenuItem
                  onSelect={() => {
                    setTheme('dark');
                  }}
                >
                  <Moon aria-hidden /> {t('theme.dark')}
                </DropdownMenuItem>
                <DropdownMenuItem
                  onSelect={() => {
                    setTheme('system');
                  }}
                >
                  <Monitor aria-hidden /> {t('theme.system')}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>

            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="icon" aria-label={t('nav.profile')}>
                  <Avatar>
                    <AvatarFallback>{initials(user?.full_name ?? '?')}</AvatarFallback>
                  </Avatar>
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="min-w-56">
                <DropdownMenuLabel>
                  <span className="block text-sm font-medium text-foreground">
                    {user?.full_name}
                  </span>
                  <span className="block text-xs font-normal">{user?.email}</span>
                </DropdownMenuLabel>
                <DropdownMenuSeparator />
                <DropdownMenuItem asChild>
                  <Link to="/profile">
                    <UserRound aria-hidden /> {t('nav.profile')}
                  </Link>
                </DropdownMenuItem>
                <DropdownMenuItem
                  onSelect={() => {
                    void signOut();
                  }}
                >
                  <LogOut aria-hidden /> {t('nav.logout')}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>

        {menuOpen && (
          <nav aria-label={t('nav.menu')} className="border-t border-border px-4 py-2 md:hidden">
            <div className="flex flex-col gap-1">
              {visibleItems.map((item) => (
                <NavLink
                  key={item.to}
                  item={item}
                  onNavigate={() => {
                    setMenuOpen(false);
                  }}
                />
              ))}
            </div>
          </nav>
        )}
      </header>

      <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6">{children}</main>

      <footer className="border-t border-border">
        <div className="mx-auto flex w-full max-w-7xl items-center gap-2 px-4 py-3 text-xs text-muted-foreground">
          <span>{t('app.tagline')}</span>
          <Separator orientation="vertical" className="h-3" />
          <span>{t('app.name')}</span>
        </div>
      </footer>
    </div>
  );
}

function NavLink({ item, onNavigate }: { item: NavItem; onNavigate?: () => void }) {
  const { t } = useTranslation();
  const Icon = item.icon;

  return (
    <Link
      to={item.to}
      onClick={onNavigate}
      activeOptions={{ exact: item.to === '/' }}
      className="flex items-center gap-2 rounded-md px-3 py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground data-[status=active]:bg-accent data-[status=active]:text-accent-foreground"
    >
      <Icon className="size-4" aria-hidden />
      {t(`nav.${item.labelKey}`)}
    </Link>
  );
}
