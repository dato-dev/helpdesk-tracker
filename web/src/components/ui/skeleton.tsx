import type { ComponentProps } from 'react';

import { cn } from '@/lib/utils';

/** Заглушка на время загрузки: сохраняет вёрстку и не даёт странице прыгать. */
export function Skeleton({ className, ...props }: ComponentProps<'div'>) {
  return <div className={cn('animate-pulse rounded-md bg-muted', className)} {...props} />;
}
