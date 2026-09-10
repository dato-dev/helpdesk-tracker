/**
 * Редактор правил «группа каталога → роль системы».
 *
 * Пары, а не текстовое поле с JSON: администратор пишет названия групп своей
 * организации, и опечатка в фигурной скобке не должна стоить ему сохранения
 * всей формы.
 */

import { Plus, Trash2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { RoleRule } from '@/features/admin/components/role-rules';
import { ASSIGNABLE_ROLES, emptyRule } from '@/features/admin/components/role-rules';

interface Props {
  value: RoleRule[];
  onChange: (rules: RoleRule[]) => void;
}

export function RoleRulesEditor({ value, onChange }: Props) {
  const { t } = useTranslation();

  const update = (id: string, patch: Partial<RoleRule>) => {
    onChange(value.map((rule) => (rule.id === id ? { ...rule, ...patch } : rule)));
  };

  return (
    <div className="flex flex-col gap-2">
      {value.length === 0 && (
        <p className="text-sm text-muted-foreground">{t('identity.noRules')}</p>
      )}

      {value.map((rule) => (
        <div key={rule.id} className="flex items-center gap-2">
          <Input
            aria-label={t('identity.group')}
            placeholder={t('identity.groupPlaceholder')}
            value={rule.group}
            onChange={(event) => {
              update(rule.id, { group: event.target.value });
            }}
          />
          <span aria-hidden className="text-muted-foreground">
            →
          </span>
          <Select
            value={rule.role}
            onValueChange={(role) => {
              update(rule.id, { role });
            }}
          >
            <SelectTrigger className="w-40" aria-label={t('identity.role')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ASSIGNABLE_ROLES.map((role) => (
                <SelectItem key={role} value={role}>
                  {role}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            variant="ghost"
            size="sm"
            aria-label={t('identity.removeRule')}
            onClick={() => {
              onChange(value.filter((item) => item.id !== rule.id));
            }}
          >
            <Trash2 aria-hidden />
          </Button>
        </div>
      ))}

      <div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => {
            onChange([...value, emptyRule()]);
          }}
        >
          <Plus aria-hidden />
          {t('identity.addRule')}
        </Button>
      </div>
    </div>
  );
}
