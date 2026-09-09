import { expect, test } from './fixtures';

/**
 * Сценарий «создание заявки → комментарий», проходящий целиком через интерфейс
 * и настоящий API. Сессия открыта фикстурой `authedPage`.
 */
test('заявитель создаёт заявку и комментирует её', async ({ authedPage: page }) => {
  await page.goto('/');
  await page.getByRole('link', { name: 'Заявки' }).click();
  await page.getByRole('link', { name: 'Создать заявку' }).first().click();

  const subject = `Не открывается почта ${Date.now().toString(36)}`;
  await page.getByLabel('Тема').fill(subject);
  await page.getByLabel('Описание').fill('Клиент показывает ошибку подключения к серверу.');
  await page.getByRole('button', { name: 'Создать заявку' }).click();

  await expect(page.getByRole('heading', { name: subject })).toBeVisible();

  await page.getByLabel('Переписка').fill('Перезагрузка не помогла.');
  await page.getByRole('button', { name: 'Отправить' }).click();

  await expect(page.getByText('Перезагрузка не помогла.')).toBeVisible();
});

test('заявитель не видит разделы сотрудников', async ({ authedPage: page }) => {
  await page.goto('/');

  await expect(page.getByRole('link', { name: 'Доска' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Администрирование' })).toHaveCount(0);

  // Прямой переход тоже не открывает раздел: решение принимает сервер, а
  // интерфейс показывает отказ, а не пустой экран (FE-05).
  await page.goto('/admin');
  await expect(page.getByText('Доступ закрыт')).toBeVisible();
});
