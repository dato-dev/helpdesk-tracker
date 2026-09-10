# Подключение Authentik

Пошаговая настройка для целевого провайдера проекта. Для Keycloak, GitLab,
Google Workspace и Microsoft Entra ID порядок тот же — меняются названия экранов
и имя claim'а с группами.

## 1. Провайдер в Authentik

**Applications → Providers → Create → OAuth2/OpenID Provider**

| Поле | Значение |
|---|---|
| Name | `helpdesk` |
| Authorization flow | `default-provider-authorization-explicit-consent` (или implicit) |
| Client type | **Confidential** |
| Client ID | скопировать |
| Client Secret | скопировать — показывается здесь и в настройках провайдера |
| Redirect URIs | `https://helpdesk.example.com/auth/callback` |
| Signing Key | любой сертификат подписи (по умолчанию — самоподписанный) |

Адрес возврата обязан совпадать точно, включая схему и завершающий сегмент:
приложение собирает его из `PUBLIC_BASE_URL` и `OIDC_REDIRECT_PATH` и в запросе
от клиента не принимает.

**Applications → Applications → Create**: привязать созданный провайдер и
ограничить доступ политикой, если вход разрешён не всем.

## 2. Группы в claim `groups`

По умолчанию Authentik групп в токен не кладёт. **Customisation → Property
Mappings → Create → Scope Mapping**:

* Name: `helpdesk-groups`
* Scope name: `profile` (или отдельный `groups`, тогда добавьте его в
  `scopes` провайдера в helpdesk)
* Expression:

```python
return {"groups": [group.name for group in request.user.ak_groups.all()]}
```

Затем в провайдере OAuth2 добавьте это отображение в **Scopes**.

Проверить результат можно на `https://<authentik>/application/o/userinfo/` или
в разделе провайдера, вкладка **Preview**.

## 3. Издатель

Authentik публикует документ конфигурации по адресу

```
https://<authentik>/application/o/<slug приложения>/.well-known/openid-configuration
```

Значение `issuer` из него — **с завершающим слэшем** — и есть то, что
записывается в настройки провайдера. Точное совпадение обязательно: приложение
сверяет `iss` строкой и отвергает несовпадение.

## 4. Провайдер в helpdesk

Через API (администратором):

```bash
curl -X POST https://helpdesk.example.com/api/v1/identity-providers/ \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{
    "code": "authentik",
    "name": "Вход через Authentik",
    "issuer": "https://id.example.com/application/o/helpdesk/",
    "client_id": "<Client ID>",
    "client_secret": "<Client Secret>",
    "scopes": "openid profile email",
    "group_claim": "groups",
    "role_rules": {"helpdesk-admins": "admin", "helpdesk-agents": "agent"},
    "default_role": "user",
    "email_domains": "example.com"
  }'
```

Проверить связь, не дожидаясь первого живого пользователя:

```bash
curl -X POST https://helpdesk.example.com/api/v1/identity-providers/1/check \
  -H "Authorization: Bearer $TOKEN"
```

Ответ содержит адреса, прочитанные у провайдера. Ошибка здесь означает опечатку
в издателе или недоступность Authentik — и то и другое иначе обнаружилось бы
только при первой неудачной попытке входа.

## 5. Что произойдёт при первом входе

1. На экране входа появится кнопка «Вход через Authentik».
2. Пользователь вернётся на `/auth/callback` с кодом, который фронтенд
   немедленно обменяет на сессию и уберёт из адресной строки.
3. Учётная запись будет заведена по данным токена (`allow_jit`), либо связана с
   существующей по адресу — но только если Authentik сообщил
   `email_verified: true`.
4. Роль определится группой: `helpdesk-agents` → `agent`, `helpdesk-admins` →
   `admin`, остальные → `user`.

## Разбор неполадок

| Симптом | Причина |
|---|---|
| `Провайдер не подтвердил вход` | Смотрите журнал бэкенда: там причина отказа целиком — несовпадение издателя, аудитории, `nonce` или подписи |
| `Учётная запись с таким адресом уже существует` | Authentik не прислал `email_verified`; связывание по адресу без него не выполняется |
| `Домен вашего адреса не разрешён` | Адрес не входит в `email_domains` |
| Роли не меняются | Группы не попали в токен — проверьте Scope Mapping и поле `group_claim` |
| Ключ подписи не найден | Authentik сменил сертификат; кэш сбрасывается запросом `POST /identity-providers/{id}/check` |

## Локальный стенд

Для разработки без TLS задайте `OIDC_ALLOW_INSECURE=true`. В production
приложение с этой настройкой не стартует: по незащищённому каналу уходит код
авторизации, обмен которого даёт полный доступ к учётной записи.
