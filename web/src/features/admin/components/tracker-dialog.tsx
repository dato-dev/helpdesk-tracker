/**
 * Форма подключения к трекеру задач (M12).
 *
 * Вид трекера выбирается один раз, при создании: сменить его значило бы
 * заменить все параметры аутентификации разом, а уже заведённые связи заявок
 * остались бы указывать в никуда.
 *
 * Приватный ключ приложения и секрет вебхука сервер обратно не отдаёт. При
 * изменении поля остаются пустыми: пустое значение означает «оставить
 * прежний», введённое — заменить.
 */

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { TrackerKind } from '@/api/model';
import type { TrackerIn, TrackerOut, TrackerUpdate } from '@/api/model';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Field, fieldAria } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';

/** Код попадает в адрес вебхука, поэтому ограничен тем же, что и на сервере. */
const CODE_PATTERN = /^[a-z0-9][a-z0-9-]{1,63}$/;

/** Минимальная длина секрета вебхука — та же, что проверяет сервер. */
const MIN_SECRET = 16;

const DEFAULT_BASE_URL: Record<TrackerKind, string> = {
  github: 'https://api.github.com',
  gitlab: 'https://gitlab.example.com',
  jira: 'https://example.atlassian.net',
};

interface FormState {
  code: string;
  name: string;
  kind: TrackerKind;
  baseUrl: string;
  project: string;
  webhookSecret: string;
  isActive: boolean;
  commentsInternal: boolean;
  syncStatus: boolean;
  appId: string;
  installationId: string;
  privateKey: string;
  gitlabToken: string;
  jiraEmail: string;
  jiraToken: string;
  jiraTransition: string;
}

function empty(): FormState {
  return {
    code: '',
    name: '',
    kind: TrackerKind.github,
    baseUrl: DEFAULT_BASE_URL.github,
    project: '',
    webhookSecret: '',
    isActive: true,
    commentsInternal: true,
    syncStatus: true,
    appId: '',
    installationId: '',
    privateKey: '',
    gitlabToken: '',
    jiraEmail: '',
    jiraToken: '',
    jiraTransition: '',
  };
}

interface Props {
  open: boolean;
  editing: TrackerOut | null;
  onOpenChange: (open: boolean) => void;
  onSubmit: (payload: TrackerIn | TrackerUpdate) => Promise<void>;
}

export function TrackerDialog({ open, editing, onOpenChange, onSubmit }: Props) {
  const { t } = useTranslation();
  const [form, setForm] = useState<FormState>(empty);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) {
      return;
    }
    if (!editing) {
      setForm(empty());
      return;
    }
    setForm({
      code: editing.code,
      name: editing.name,
      kind: editing.kind,
      baseUrl: editing.base_url,
      project: editing.project,
      webhookSecret: '',
      isActive: editing.is_active,
      commentsInternal: editing.comments_internal,
      syncStatus: editing.sync_status,
      appId: editing.github?.app_id ?? '',
      installationId: editing.github?.installation_id ?? '',
      privateKey: '',
      gitlabToken: '',
      jiraEmail: editing.jira?.email ?? '',
      jiraToken: '',
      jiraTransition: editing.jira?.close_transition ?? '',
    });
  }, [open, editing]);

  const set = <K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((current) => ({ ...current, [key]: value }));
  };

  const isGithub = form.kind === TrackerKind.github;
  const isGitlab = form.kind === TrackerKind.gitlab;
  const isJira = form.kind === TrackerKind.jira;
  // Подсказка к секретам зависит от режима: при изменении пустое поле означает
  // «оставить прежний».
  const secretHint = editing ? t('trackers.secretKeepHint') : t('trackers.secretHint');
  const keyHint = editing ? t('trackers.secretKeepHint') : t('trackers.privateKeyHint');
  // Секреты обязательны только при создании: при изменении пустое поле
  // означает «оставить прежний».
  const secretsRequired = editing === null;

  const invalid =
    (!editing && !CODE_PATTERN.test(form.code)) ||
    form.name.trim().length < 2 ||
    form.baseUrl.trim().length < 8 ||
    form.project.trim().length === 0 ||
    (form.webhookSecret.length > 0 && form.webhookSecret.length < MIN_SECRET) ||
    (isGithub &&
      (form.appId.trim().length === 0 ||
        form.installationId.trim().length === 0 ||
        (secretsRequired && form.privateKey.trim().length === 0))) ||
    (isGitlab && secretsRequired && form.gitlabToken.trim().length === 0) ||
    (isJira && secretsRequired && form.jiraToken.trim().length === 0);

  const build = (): TrackerIn | TrackerUpdate => {
    const shared = {
      name: form.name.trim(),
      base_url: form.baseUrl.trim(),
      project: form.project.trim(),
      comments_internal: form.commentsInternal,
      sync_status: form.syncStatus,
      ...(form.webhookSecret ? { webhook_secret: form.webhookSecret } : {}),
    };

    const github = isGithub
      ? {
          github: {
            app_id: form.appId.trim(),
            installation_id: form.installationId.trim(),
            // Пустой ключ не отправляется вовсе: сервер поймёт это как
            // «оставить прежний».
            ...(form.privateKey.trim() ? { private_key: form.privateKey.trim() } : {}),
          },
        }
      : {};

    const gitlab =
      isGitlab && form.gitlabToken.trim()
        ? { gitlab: { token: form.gitlabToken.trim() } }
        : isGitlab
          ? { gitlab: {} }
          : {};

    const jira = isJira
      ? {
          jira: {
            email: form.jiraEmail.trim() || null,
            close_transition: form.jiraTransition.trim() || null,
            ...(form.jiraToken.trim() ? { token: form.jiraToken.trim() } : {}),
          },
        }
      : {};

    if (editing) {
      return { ...shared, is_active: form.isActive, ...github, ...gitlab, ...jira };
    }
    return { ...shared, code: form.code.trim(), kind: form.kind, ...github, ...gitlab, ...jira };
  };

  const submit = async () => {
    setSaving(true);
    try {
      await onSubmit(build());
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        closeLabel={t('common.close')}
        className="max-h-[85vh] overflow-y-auto sm:max-w-2xl"
      >
        <DialogHeader>
          <DialogTitle>{editing ? t('trackers.editing') : t('trackers.creating')}</DialogTitle>
        </DialogHeader>

        <div className="flex flex-col gap-4">
          {!editing && (
            <div className="grid gap-4 sm:grid-cols-2">
              <Field id="tracker-kind" label={t('trackers.kind')} hint={t('trackers.kindHint')}>
                <Select
                  value={form.kind}
                  onValueChange={(kind) => {
                    const next = kind as TrackerKind;
                    setForm((current) => ({
                      ...current,
                      kind: next,
                      baseUrl: DEFAULT_BASE_URL[next],
                    }));
                  }}
                >
                  <SelectTrigger {...fieldAria('tracker-kind', undefined, t('trackers.kindHint'))}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={TrackerKind.github}>GitHub</SelectItem>
                    <SelectItem value={TrackerKind.gitlab}>GitLab</SelectItem>
                    <SelectItem value={TrackerKind.jira}>Jira</SelectItem>
                  </SelectContent>
                </Select>
              </Field>

              <Field id="tracker-code" label={t('trackers.code')} hint={t('trackers.codeHint')}>
                <Input
                  {...fieldAria('tracker-code', undefined, t('trackers.codeHint'))}
                  value={form.code}
                  onChange={(event) => {
                    set('code', event.target.value);
                  }}
                  placeholder="backend-github"
                />
              </Field>
            </div>
          )}

          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="tracker-name" label={t('trackers.name')}>
              <Input
                {...fieldAria('tracker-name')}
                value={form.name}
                onChange={(event) => {
                  set('name', event.target.value);
                }}
              />
            </Field>

            <Field id="tracker-project" label={t('trackers.project')} hint={t('trackers.projectHint')}>
              <Input
                {...fieldAria('tracker-project', undefined, t('trackers.projectHint'))}
                value={form.project}
                onChange={(event) => {
                  set('project', event.target.value);
                }}
                placeholder="team/backend"
              />
            </Field>
          </div>

          <Field id="tracker-url" label={t('trackers.baseUrl')} hint={t('trackers.baseUrlHint')}>
            <Input
              {...fieldAria('tracker-url', undefined, t('trackers.baseUrlHint'))}
              value={form.baseUrl}
              onChange={(event) => {
                set('baseUrl', event.target.value);
              }}
            />
          </Field>

          <Field
            id="tracker-secret"
            label={t('trackers.webhookSecret')}
            hint={secretHint}
          >
            <Input
              {...fieldAria('tracker-secret', undefined, secretHint)}
              type="password"
              value={form.webhookSecret}
              onChange={(event) => {
                set('webhookSecret', event.target.value);
              }}
              autoComplete="new-password"
            />
          </Field>

          {isGithub && (
            <>
              <div className="grid gap-4 sm:grid-cols-2">
                <Field id="tracker-app" label={t('trackers.appId')}>
                  <Input
                    {...fieldAria('tracker-app')}
                    value={form.appId}
                    onChange={(event) => {
                      set('appId', event.target.value);
                    }}
                  />
                </Field>
                <Field id="tracker-installation" label={t('trackers.installationId')}>
                  <Input
                    {...fieldAria('tracker-installation')}
                    value={form.installationId}
                    onChange={(event) => {
                      set('installationId', event.target.value);
                    }}
                  />
                </Field>
              </div>

              <Field
                id="tracker-key"
                label={t('trackers.privateKey')}
                hint={keyHint}
              >
                <Textarea
                  {...fieldAria('tracker-key', undefined, keyHint)}
                  rows={5}
                  value={form.privateKey}
                  onChange={(event) => {
                    set('privateKey', event.target.value);
                  }}
                  placeholder="-----BEGIN RSA PRIVATE KEY-----"
                  className="font-mono text-xs"
                />
              </Field>
            </>
          )}

          {isGitlab && (
            <Field
              id="tracker-token"
              label={t('trackers.gitlabToken')}
              hint={editing ? t('trackers.secretKeepHint') : t('trackers.gitlabTokenHint')}
            >
              <Input
                {...fieldAria(
                  'tracker-token',
                  undefined,
                  editing ? t('trackers.secretKeepHint') : t('trackers.gitlabTokenHint'),
                )}
                type="password"
                value={form.gitlabToken}
                onChange={(event) => {
                  set('gitlabToken', event.target.value);
                }}
                autoComplete="new-password"
                placeholder="glpat-…"
              />
            </Field>
          )}

          {isJira && (
            <>
              <Field
                id="tracker-jira-email"
                label={t('trackers.jiraEmail')}
                hint={t('trackers.jiraEmailHint')}
              >
                <Input
                  {...fieldAria('tracker-jira-email', undefined, t('trackers.jiraEmailHint'))}
                  value={form.jiraEmail}
                  onChange={(event) => {
                    set('jiraEmail', event.target.value);
                  }}
                  placeholder="bot@example.com"
                />
              </Field>

              <Field
                id="tracker-jira-token"
                label={t('trackers.jiraToken')}
                hint={editing ? t('trackers.secretKeepHint') : t('trackers.jiraTokenHint')}
              >
                <Input
                  {...fieldAria(
                    'tracker-jira-token',
                    undefined,
                    editing ? t('trackers.secretKeepHint') : t('trackers.jiraTokenHint'),
                  )}
                  type="password"
                  value={form.jiraToken}
                  onChange={(event) => {
                    set('jiraToken', event.target.value);
                  }}
                  autoComplete="new-password"
                />
              </Field>

              <Field
                id="tracker-jira-transition"
                label={t('trackers.jiraTransition')}
                hint={t('trackers.jiraTransitionHint')}
              >
                <Input
                  {...fieldAria(
                    'tracker-jira-transition',
                    undefined,
                    t('trackers.jiraTransitionHint'),
                  )}
                  value={form.jiraTransition}
                  onChange={(event) => {
                    set('jiraTransition', event.target.value);
                  }}
                  placeholder={t('trackers.jiraTransitionPlaceholder')}
                />
              </Field>
            </>
          )}

          <div className="flex flex-col gap-3">
            <Label className="flex items-center gap-2 font-normal">
              <Checkbox
                checked={form.commentsInternal}
                onCheckedChange={(checked) => {
                  set('commentsInternal', checked === true);
                }}
              />
              {t('trackers.commentsInternal')}
            </Label>
            <p className="pl-6 text-xs text-muted-foreground">
              {t('trackers.commentsInternalHint')}
            </p>

            <Label className="flex items-center gap-2 font-normal">
              <Checkbox
                checked={form.syncStatus}
                onCheckedChange={(checked) => {
                  set('syncStatus', checked === true);
                }}
              />
              {t('trackers.syncStatus')}
            </Label>
            <p className="pl-6 text-xs text-muted-foreground">{t('trackers.syncStatusHint')}</p>

            {editing && (
              <Label className="flex items-center gap-2 font-normal">
                <Checkbox
                  checked={form.isActive}
                  onCheckedChange={(checked) => {
                    set('isActive', checked === true);
                  }}
                />
                {t('trackers.active')}
              </Label>
            )}
          </div>
        </div>

        <DialogFooter>
          <Button
            variant="outline"
            onClick={() => {
              onOpenChange(false);
            }}
          >
            {t('common.cancel')}
          </Button>
          <Button
            disabled={invalid || saving}
            onClick={() => {
              void submit();
            }}
          >
            {t('common.save')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
