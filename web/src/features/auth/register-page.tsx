import { zodResolver } from '@hookform/resolvers/zod';
import { Link, useNavigate } from '@tanstack/react-router';
import { LifeBuoy } from 'lucide-react';
import { useState } from 'react';
import { useForm } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { z } from 'zod';

import { registerUser } from '@/api/generated';
import { useToast } from '@/components/toast-provider';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Field, fieldAria } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import { formatApiError } from '@/lib/errors';

/**
 * Ограничения повторяют схему `RegisterIn` на бэкенде.
 *
 * Клиентская проверка не заменяет серверную — она лишь избавляет от заведомо
 * отвергаемого запроса. Требования к паролю (длина, словарь распространённых)
 * окончательно проверяет сервер (SEC-08).
 */
const PASSWORD_MIN_LENGTH = 12;
const NAME_MIN_LENGTH = 2;
const NAME_MAX_LENGTH = 255;

const schema = z.object({
  email: z.email(),
  full_name: z.string().min(NAME_MIN_LENGTH).max(NAME_MAX_LENGTH),
  password: z.string().min(PASSWORD_MIN_LENGTH),
});

type RegisterForm = z.infer<typeof schema>;

export function RegisterPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { notify } = useToast();
  const [formError, setFormError] = useState<string | null>(null);

  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<RegisterForm>({
    resolver: zodResolver(schema),
    defaultValues: { email: '', full_name: '', password: '' },
  });

  const onSubmit = handleSubmit(async (values) => {
    setFormError(null);
    try {
      await registerUser(values);
      notify(t('auth.registered'), { variant: 'success' });
      await navigate({ to: '/login' });
    } catch (error) {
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
          <CardTitle>{t('auth.registerTitle')}</CardTitle>
          <CardDescription>{t('auth.registerSubtitle')}</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={(event) => void onSubmit(event)} className="flex flex-col gap-4" noValidate>
            <Field id="email" label={t('auth.email')} error={errors.email && t('validation.email')}>
              <Input
                type="email"
                autoComplete="email"
                autoFocus
                {...fieldAria('email', errors.email && t('validation.email'))}
                {...register('email')}
              />
            </Field>

            <Field
              id="full_name"
              label={t('auth.fullName')}
              error={errors.full_name && t('validation.minLength', { count: NAME_MIN_LENGTH })}
            >
              <Input
                autoComplete="name"
                {...fieldAria(
                  'full_name',
                  errors.full_name && t('validation.minLength', { count: NAME_MIN_LENGTH }),
                )}
                {...register('full_name')}
              />
            </Field>

            <Field
              id="password"
              label={t('auth.password')}
              hint={t('auth.passwordHint', { count: PASSWORD_MIN_LENGTH })}
              error={errors.password && t('validation.minLength', { count: PASSWORD_MIN_LENGTH })}
            >
              <Input
                type="password"
                autoComplete="new-password"
                {...fieldAria(
                  'password',
                  errors.password && t('validation.minLength', { count: PASSWORD_MIN_LENGTH }),
                  t('auth.passwordHint', { count: PASSWORD_MIN_LENGTH }),
                )}
                {...register('password')}
              />
            </Field>

            {formError && (
              <p role="alert" className="text-sm text-destructive">
                {formError}
              </p>
            )}

            <Button type="submit" disabled={isSubmitting}>
              {t('auth.submitRegister')}
            </Button>

            <Link to="/login" className="text-center text-sm text-primary hover:underline">
              {t('auth.toLogin')}
            </Link>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
