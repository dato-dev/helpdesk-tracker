/**
 * Форма источника личности.
 *
 * Тип выбирается один раз, при создании: сменить OIDC-провайдера на каталог
 * значило бы заменить все настройки соединения разом, а связи учётных записей
 * при этом остались бы указывать в никуда.
 *
 * Секреты — `client_secret` у OIDC и пароль служебной записи у каталога — сервер
 * обратно не отдаёт. При изменении поле остаётся пустым: пустое значение
 * означает «оставить прежний», а введённое — заменить.
 */

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import type { ProviderIn, ProviderOut, ProviderUpdate } from '@/api/model';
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
import type { RoleRule } from '@/features/admin/components/role-rules';
import { fromRules, toRules } from '@/features/admin/components/role-rules';
import { RoleRulesEditor } from '@/features/admin/components/role-rules-editor';

const CODE_PATTERN = /^[a-z0-9_-]{2,32}$/;
const DEFAULT_USER_FILTER = '(&(objectClass=person)(|(uid={login})(mail={login})))';
const DEFAULT_GROUP_FILTER = '(&(objectClass=groupOfNames)(member={dn}))';

interface Common {
  code: string;
  name: string;
  kind: 'oidc' | 'ldap';
  isActive: boolean;
  groupClaim: string;
  defaultRole: string;
  syncRoles: boolean;
  allowJit: boolean;
  allowLinkByEmail: boolean;
  emailDomains: string;
  rules: RoleRule[];
}

interface OidcFields {
  issuer: string;
  discoveryUrl: string;
  clientId: string;
  clientSecret: string;
}

interface LdapFields {
  serverUri: string;
  tlsMode: 'ldaps' | 'starttls';
  verifyCertificate: boolean;
  caCertificate: string;
  bindDn: string;
  bindPassword: string;
  userBaseDn: string;
  userFilter: string;
  uidAttribute: string;
  emailAttribute: string;
  nameAttribute: string;
  groupAttribute: string;
  groupBaseDn: string;
  groupFilter: string;
  syncEnabled: boolean;
}

function emptyCommon(): Common {
  return {
    code: '',
    name: '',
    kind: 'oidc',
    isActive: true,
    groupClaim: 'groups',
    defaultRole: 'user',
    syncRoles: true,
    allowJit: true,
    allowLinkByEmail: true,
    emailDomains: '',
    rules: [],
  };
}

function emptyOidc(): OidcFields {
  return { issuer: '', discoveryUrl: '', clientId: '', clientSecret: '' };
}

function emptyLdap(): LdapFields {
  return {
    serverUri: 'ldaps://',
    tlsMode: 'ldaps',
    verifyCertificate: true,
    caCertificate: '',
    bindDn: '',
    bindPassword: '',
    userBaseDn: '',
    userFilter: DEFAULT_USER_FILTER,
    uidAttribute: 'entryUUID',
    emailAttribute: 'mail',
    nameAttribute: 'cn',
    groupAttribute: 'memberOf',
    groupBaseDn: '',
    groupFilter: DEFAULT_GROUP_FILTER,
    syncEnabled: true,
  };
}

interface Props {
  open: boolean;
  editing: ProviderOut | null;
  onOpenChange: (open: boolean) => void;
  onSubmit: (payload: ProviderIn | ProviderUpdate) => Promise<void>;
}

export function ProviderDialog({ open, editing, onOpenChange, onSubmit }: Props) {
  const { t } = useTranslation();
  const [common, setCommon] = useState<Common>(emptyCommon);
  const [oidc, setOidc] = useState<OidcFields>(emptyOidc);
  const [ldap, setLdap] = useState<LdapFields>(emptyLdap);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) {
      return;
    }
    if (!editing) {
      setCommon(emptyCommon());
      setOidc(emptyOidc());
      setLdap(emptyLdap());
      return;
    }

    setCommon({
      code: editing.code,
      name: editing.name,
      kind: editing.kind === 'ldap' ? 'ldap' : 'oidc',
      isActive: editing.is_active,
      groupClaim: editing.group_claim,
      defaultRole: editing.default_role ?? '',
      syncRoles: editing.sync_roles,
      allowJit: editing.allow_jit,
      allowLinkByEmail: editing.allow_link_by_email,
      emailDomains: editing.email_domains ?? '',
      rules: fromRules(editing.role_rules),
    });
    setOidc(
      editing.oidc
        ? {
            issuer: editing.oidc.issuer,
            discoveryUrl: editing.oidc.discovery_url ?? '',
            clientId: editing.oidc.client_id,
            clientSecret: '',
          }
        : emptyOidc(),
    );
    setLdap(
      editing.ldap
        ? {
            serverUri: editing.ldap.server_uri,
            tlsMode: editing.ldap.tls_mode === 'starttls' ? 'starttls' : 'ldaps',
            verifyCertificate: editing.ldap.verify_certificate,
            caCertificate: '',
            bindDn: editing.ldap.bind_dn,
            bindPassword: '',
            userBaseDn: editing.ldap.user_base_dn,
            userFilter: editing.ldap.user_filter,
            uidAttribute: editing.ldap.uid_attribute,
            emailAttribute: editing.ldap.email_attribute,
            nameAttribute: editing.ldap.name_attribute,
            groupAttribute: editing.ldap.group_attribute,
            groupBaseDn: editing.ldap.group_base_dn ?? '',
            groupFilter: editing.ldap.group_filter ?? '',
            syncEnabled: editing.ldap.sync_enabled,
          }
        : emptyLdap(),
    );
  }, [open, editing]);

  const isLdap = common.kind === 'ldap';
  const secretRequired = editing === null;
  const invalid =
    (!editing && !CODE_PATTERN.test(common.code)) ||
    common.name.trim().length < 2 ||
    (isLdap
      ? ldap.serverUri.length < 8 ||
        ldap.bindDn.length === 0 ||
        ldap.userBaseDn.length === 0 ||
        !ldap.userFilter.includes('{login}') ||
        (secretRequired && ldap.bindPassword.length === 0)
      : oidc.issuer.length === 0 ||
        oidc.clientId.length === 0 ||
        (secretRequired && oidc.clientSecret.length === 0));

  const build = (): ProviderIn | ProviderUpdate => {
    const shared = {
      name: common.name.trim(),
      is_active: common.isActive,
      group_claim: common.groupClaim.trim() || 'groups',
      role_rules: toRules(common.rules),
      default_role: common.defaultRole.trim() || null,
      sync_roles: common.syncRoles,
      allow_jit: common.allowJit,
      allow_link_by_email: common.allowLinkByEmail,
      email_domains: common.emailDomains.trim() || null,
    };

    const connection = isLdap
      ? {
          ldap: {
            server_uri: ldap.serverUri.trim(),
            tls_mode: ldap.tlsMode,
            verify_certificate: ldap.verifyCertificate,
            ca_certificate: ldap.caCertificate.trim() || null,
            bind_dn: ldap.bindDn.trim(),
            bind_password: ldap.bindPassword,
            user_base_dn: ldap.userBaseDn.trim(),
            user_filter: ldap.userFilter.trim(),
            uid_attribute: ldap.uidAttribute.trim(),
            email_attribute: ldap.emailAttribute.trim(),
            name_attribute: ldap.nameAttribute.trim(),
            group_attribute: ldap.groupAttribute.trim(),
            group_base_dn: ldap.groupBaseDn.trim() || null,
            group_filter: ldap.groupFilter.trim() || null,
            sync_enabled: ldap.syncEnabled,
          },
        }
      : {
          oidc: {
            issuer: oidc.issuer.trim(),
            discovery_url: oidc.discoveryUrl.trim() || null,
            client_id: oidc.clientId.trim(),
            client_secret: oidc.clientSecret,
          },
        };

    if (editing) {
      // Пустой секрет означает «оставить прежний»: сервер его не возвращает, и
      // подставить сюда старое значение неоткуда.
      const keepSecret = isLdap ? ldap.bindPassword === '' : oidc.clientSecret === '';
      return keepSecret ? shared : { ...shared, ...connection };
    }
    return { ...shared, code: common.code.trim(), kind: common.kind, ...connection };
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
      <DialogContent closeLabel={t('common.close')} className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{editing ? t('identity.editing') : t('identity.creating')}</DialogTitle>
        </DialogHeader>

        <div className="flex flex-col gap-4">
          {!editing && (
            <div className="grid gap-4 sm:grid-cols-2">
              <Field
                id="provider-kind"
                label={t('identity.kind')}
                hint={t('identity.kindHint')}
              >
                <Select
                  value={common.kind}
                  onValueChange={(kind) => {
                    setCommon({ ...common, kind: kind === 'ldap' ? 'ldap' : 'oidc' });
                  }}
                >
                  <SelectTrigger {...fieldAria('provider-kind')}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="oidc">OIDC / SSO</SelectItem>
                    <SelectItem value="ldap">LDAP / Active Directory</SelectItem>
                  </SelectContent>
                </Select>
              </Field>

              <Field id="provider-code" label={t('identity.code')} hint={t('identity.codeHint')}>
                <Input
                  {...fieldAria('provider-code')}
                  value={common.code}
                  onChange={(event) => {
                    setCommon({ ...common, code: event.target.value });
                  }}
                />
              </Field>
            </div>
          )}

          <Field id="provider-name" label={t('identity.name')} hint={t('identity.nameHint')}>
            <Input
              {...fieldAria('provider-name')}
              value={common.name}
              onChange={(event) => {
                setCommon({ ...common, name: event.target.value });
              }}
            />
          </Field>

          {isLdap ? (
            <LdapSection value={ldap} onChange={setLdap} secretRequired={secretRequired} />
          ) : (
            <OidcSection value={oidc} onChange={setOidc} secretRequired={secretRequired} />
          )}

          <fieldset className="flex flex-col gap-3 rounded-md border p-4">
            <legend className="px-1 text-sm font-medium">{t('identity.rolesSection')}</legend>

            {!isLdap && (
              <Field
                id="provider-claim"
                label={t('identity.groupClaim')}
                hint={t('identity.groupClaimHint')}
              >
                <Input
                  {...fieldAria('provider-claim')}
                  value={common.groupClaim}
                  onChange={(event) => {
                    setCommon({ ...common, groupClaim: event.target.value });
                  }}
                />
              </Field>
            )}

            <RoleRulesEditor
              value={common.rules}
              onChange={(rules) => {
                setCommon({ ...common, rules });
              }}
            />

            <Field
              id="provider-default-role"
              label={t('identity.defaultRole')}
              hint={t('identity.defaultRoleHint')}
            >
              <Input
                {...fieldAria('provider-default-role')}
                value={common.defaultRole}
                onChange={(event) => {
                  setCommon({ ...common, defaultRole: event.target.value });
                }}
              />
            </Field>

            <Toggle
              id="provider-sync-roles"
              label={t('identity.syncRoles')}
              hint={t('identity.syncRolesHint')}
              checked={common.syncRoles}
              onChange={(syncRoles) => {
                setCommon({ ...common, syncRoles });
              }}
            />
          </fieldset>

          <fieldset className="flex flex-col gap-3 rounded-md border p-4">
            <legend className="px-1 text-sm font-medium">{t('identity.accountsSection')}</legend>

            <Toggle
              id="provider-jit"
              label={t('identity.allowJit')}
              hint={t('identity.allowJitHint')}
              checked={common.allowJit}
              onChange={(allowJit) => {
                setCommon({ ...common, allowJit });
              }}
            />
            <Toggle
              id="provider-link"
              label={t('identity.allowLink')}
              hint={t('identity.allowLinkHint')}
              checked={common.allowLinkByEmail}
              onChange={(allowLinkByEmail) => {
                setCommon({ ...common, allowLinkByEmail });
              }}
            />
            <Field
              id="provider-domains"
              label={t('identity.emailDomains')}
              hint={t('identity.emailDomainsHint')}
            >
              <Input
                {...fieldAria('provider-domains')}
                value={common.emailDomains}
                onChange={(event) => {
                  setCommon({ ...common, emailDomains: event.target.value });
                }}
              />
            </Field>
            <Toggle
              id="provider-active"
              label={t('identity.isActive')}
              hint={t('identity.isActiveHint')}
              checked={common.isActive}
              onChange={(isActive) => {
                setCommon({ ...common, isActive });
              }}
            />
          </fieldset>
        </div>

        <DialogFooter>
          <Button
            variant="ghost"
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

function Toggle({
  id,
  label,
  hint,
  checked,
  onChange,
}: {
  id: string;
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (value: boolean) => void;
}) {
  return (
    <div className="flex items-start gap-3">
      <Checkbox id={id} checked={checked} onCheckedChange={(value) => { onChange(value === true); }} />
      <div className="grid gap-1">
        <Label htmlFor={id}>{label}</Label>
        {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
      </div>
    </div>
  );
}

function OidcSection({
  value,
  onChange,
  secretRequired,
}: {
  value: OidcFields;
  onChange: (value: OidcFields) => void;
  secretRequired: boolean;
}) {
  const { t } = useTranslation();
  return (
    <fieldset className="flex flex-col gap-3 rounded-md border p-4">
      <legend className="px-1 text-sm font-medium">{t('identity.oidcSection')}</legend>

      <Field id="oidc-issuer" label={t('identity.issuer')} hint={t('identity.issuerHint')}>
        <Input
          {...fieldAria('oidc-issuer')}
          placeholder="https://id.example.com/application/o/helpdesk/"
          value={value.issuer}
          onChange={(event) => {
            onChange({ ...value, issuer: event.target.value });
          }}
        />
      </Field>

      <div className="grid gap-4 sm:grid-cols-2">
        <Field id="oidc-client" label={t('identity.clientId')}>
          <Input
            {...fieldAria('oidc-client')}
            value={value.clientId}
            onChange={(event) => {
              onChange({ ...value, clientId: event.target.value });
            }}
          />
        </Field>
        <Field
          id="oidc-secret"
          label={t('identity.clientSecret')}
          hint={secretRequired ? undefined : t('identity.secretKeep')}
        >
          <Input
            {...fieldAria('oidc-secret')}
            type="password"
            autoComplete="off"
            value={value.clientSecret}
            onChange={(event) => {
              onChange({ ...value, clientSecret: event.target.value });
            }}
          />
        </Field>
      </div>

      <Field
        id="oidc-discovery"
        label={t('identity.discoveryUrl')}
        hint={t('identity.discoveryHint')}
      >
        <Input
          {...fieldAria('oidc-discovery')}
          value={value.discoveryUrl}
          onChange={(event) => {
            onChange({ ...value, discoveryUrl: event.target.value });
          }}
        />
      </Field>
    </fieldset>
  );
}

function LdapSection({
  value,
  onChange,
  secretRequired,
}: {
  value: LdapFields;
  onChange: (value: LdapFields) => void;
  secretRequired: boolean;
}) {
  const { t } = useTranslation();
  return (
    <fieldset className="flex flex-col gap-3 rounded-md border p-4">
      <legend className="px-1 text-sm font-medium">{t('identity.ldapSection')}</legend>

      <div className="grid gap-4 sm:grid-cols-2">
        <Field id="ldap-uri" label={t('identity.serverUri')} hint={t('identity.serverUriHint')}>
          <Input
            {...fieldAria('ldap-uri')}
            placeholder="ldaps://dc.example.com:636"
            value={value.serverUri}
            onChange={(event) => {
              onChange({ ...value, serverUri: event.target.value });
            }}
          />
        </Field>
        <Field id="ldap-tls" label={t('identity.tlsMode')} hint={t('identity.tlsModeHint')}>
          <Select
            value={value.tlsMode}
            onValueChange={(mode) => {
              const tlsMode = mode === 'starttls' ? 'starttls' : 'ldaps';
              onChange({
                ...value,
                tlsMode,
                // Схема адреса обязана соответствовать режиму, иначе сервер
                // отвергнет настройку — подставляем сразу.
                serverUri: value.serverUri.replace(
                  /^ldaps?:\/\//,
                  tlsMode === 'ldaps' ? 'ldaps://' : 'ldap://',
                ),
              });
            }}
          >
            <SelectTrigger {...fieldAria('ldap-tls')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="ldaps">LDAPS (636)</SelectItem>
              <SelectItem value="starttls">StartTLS (389)</SelectItem>
            </SelectContent>
          </Select>
        </Field>
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <Field id="ldap-bind-dn" label={t('identity.bindDn')} hint={t('identity.bindDnHint')}>
          <Input
            {...fieldAria('ldap-bind-dn')}
            placeholder="cn=helpdesk,ou=service,dc=example,dc=com"
            value={value.bindDn}
            onChange={(event) => {
              onChange({ ...value, bindDn: event.target.value });
            }}
          />
        </Field>
        <Field
          id="ldap-bind-password"
          label={t('identity.bindPassword')}
          hint={secretRequired ? undefined : t('identity.secretKeep')}
        >
          <Input
            {...fieldAria('ldap-bind-password')}
            type="password"
            autoComplete="off"
            value={value.bindPassword}
            onChange={(event) => {
              onChange({ ...value, bindPassword: event.target.value });
            }}
          />
        </Field>
      </div>

      <Field id="ldap-base" label={t('identity.userBaseDn')} hint={t('identity.userBaseDnHint')}>
        <Input
          {...fieldAria('ldap-base')}
          placeholder="ou=people,dc=example,dc=com"
          value={value.userBaseDn}
          onChange={(event) => {
            onChange({ ...value, userBaseDn: event.target.value });
          }}
        />
      </Field>

      <Field id="ldap-filter" label={t('identity.userFilter')} hint={t('identity.userFilterHint')}>
        <Textarea
          {...fieldAria('ldap-filter')}
          rows={2}
          value={value.userFilter}
          onChange={(event) => {
            onChange({ ...value, userFilter: event.target.value });
          }}
        />
      </Field>

      <div className="grid gap-4 sm:grid-cols-3">
        <Field id="ldap-uid" label={t('identity.uidAttribute')} hint={t('identity.uidHint')}>
          <Input
            {...fieldAria('ldap-uid')}
            value={value.uidAttribute}
            onChange={(event) => {
              onChange({ ...value, uidAttribute: event.target.value });
            }}
          />
        </Field>
        <Field id="ldap-mail" label={t('identity.emailAttribute')}>
          <Input
            {...fieldAria('ldap-mail')}
            value={value.emailAttribute}
            onChange={(event) => {
              onChange({ ...value, emailAttribute: event.target.value });
            }}
          />
        </Field>
        <Field id="ldap-name" label={t('identity.nameAttribute')}>
          <Input
            {...fieldAria('ldap-name')}
            value={value.nameAttribute}
            onChange={(event) => {
              onChange({ ...value, nameAttribute: event.target.value });
            }}
          />
        </Field>
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <Field
          id="ldap-group-attr"
          label={t('identity.groupAttribute')}
          hint={t('identity.groupAttributeHint')}
        >
          <Input
            {...fieldAria('ldap-group-attr')}
            value={value.groupAttribute}
            onChange={(event) => {
              onChange({ ...value, groupAttribute: event.target.value });
            }}
          />
        </Field>
        <Field id="ldap-group-base" label={t('identity.groupBaseDn')}>
          <Input
            {...fieldAria('ldap-group-base')}
            placeholder="ou=groups,dc=example,dc=com"
            value={value.groupBaseDn}
            onChange={(event) => {
              onChange({ ...value, groupBaseDn: event.target.value });
            }}
          />
        </Field>
      </div>

      <Field
        id="ldap-group-filter"
        label={t('identity.groupFilter')}
        hint={t('identity.groupFilterHint')}
      >
        <Textarea
          {...fieldAria('ldap-group-filter')}
          rows={2}
          value={value.groupFilter}
          onChange={(event) => {
            onChange({ ...value, groupFilter: event.target.value });
          }}
        />
      </Field>

      <Toggle
        id="ldap-verify"
        label={t('identity.verifyCertificate')}
        hint={t('identity.verifyCertificateHint')}
        checked={value.verifyCertificate}
        onChange={(verifyCertificate) => {
          onChange({ ...value, verifyCertificate });
        }}
      />
      <Toggle
        id="ldap-sync"
        label={t('identity.syncEnabled')}
        hint={t('identity.syncEnabledHint')}
        checked={value.syncEnabled}
        onChange={(syncEnabled) => {
          onChange({ ...value, syncEnabled });
        }}
      />
    </fieldset>
  );
}
