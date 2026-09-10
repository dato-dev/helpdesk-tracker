import { zodResolver } from '@hookform/resolvers/zod';
import { Link, useNavigate } from '@tanstack/react-router';
import { LifeBuoy } from 'lucide-react';
import { useState } from 'react';
import { useForm } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { z } from 'zod';

import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Field, fieldAria } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import { useSession } from '@/features/auth/session';
import { SsoButtons } from '@/features/auth/sso-buttons';
import { formatApiError } from '@/lib/errors';

const schema = z.object({
  email: z.email(),
  password: z.string().min(1),
});

type LoginForm = z.infer<typeof schema>;

export function LoginPage() {
  const { t } = useTranslation();
  const { signIn } = useSession();
  const navigate = useNavigate();
  const [formError, setFormError] = useState<string | null>(null);

  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<LoginForm>({
    resolver: zodResolver(schema),
    defaultValues: { email: '', password: '' },
  });

  const onSubmit = handleSubmit(async (values) => {
    setFormError(null);
    try {
      await signIn(values.email, values.password);
      await navigate({ to: '/' });
    } catch (error) {
      // Бэкенд намеренно отвечает одинаково на неизвестный адрес и на неверный
      // пароль (SEC-06), поэтому его формулировка и показывается как есть.
      setFormError(formatApiError(error, t('common.somethingWrong')));
    }
  });

  return (
    <div className="flex min-h-screen items-center justify-center bg-background px-4 py-10">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <div className="mb-2 flex items-center gap-2 text-primary">
            <LifeBuoy className="size-5" aria-hidden />
            <span className="font-semibold">{t('app.name')}</span>
          </div>
          <CardTitle>{t('auth.loginTitle')}</CardTitle>
          <CardDescription>{t('auth.loginSubtitle')}</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4" noValidate>
            <Field
              id="email"
              label={t('auth.email')}
              error={errors.email && t('validation.email')}
            >
              <Input
                type="email"
                autoComplete="email"
                autoFocus
                {...fieldAria('email', errors.email && t('validation.email'))}
                {...register('email')}
              />
            </Field>

            <Field
              id="password"
              label={t('auth.password')}
              error={errors.password && t('validation.required')}
            >
              <Input
                type="password"
                autoComplete="current-password"
                {...fieldAria('password', errors.password && t('validation.required'))}
                {...register('password')}
              />
            </Field>

            {formError && (
              <p role="alert" className="text-sm text-destructive">
                {formError}
              </p>
            )}

            <Button type="submit" disabled={isSubmitting}>
              {t('auth.submitLogin')}
            </Button>

            <Link to="/register" className="text-center text-sm text-primary hover:underline">
              {t('auth.toRegister')}
            </Link>
          </form>

          <div className="mt-4">
            <SsoButtons />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
