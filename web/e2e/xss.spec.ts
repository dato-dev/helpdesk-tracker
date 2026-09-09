import { expect, test } from './fixtures';

/**
 * FE-02: заявка с разметкой в теме.
 *
 * До M7 такая тема исполняла код у каждого, кто открыл список заявок. Тест
 * проверяет главное: скрипт не выполняется, а тема видна как текст.
 */
test('разметка в теме заявки не исполняется', async ({ authedPage: page }) => {
  let dialogAppeared = false;
  page.on('dialog', (dialog) => {
    dialogAppeared = true;
    void dialog.dismiss();
  });

  const subject = `<img src=x onerror="alert('xss')">Тема ${Date.now().toString(36)}`;

  await page.goto('/tickets/new');
  await page.getByLabel('Тема').fill(subject);
  await page.getByLabel('Описание').fill('<script>alert("xss")</script> обычный текст');
  await page.getByRole('button', { name: 'Создать заявку' }).click();

  await expect(page.getByRole('heading', { name: subject })).toBeVisible();

  await page.goto('/tickets');
  await expect(page.getByText(subject)).toBeVisible();

  expect(dialogAppeared).toBe(false);
  await expect(page.locator('img[src="x"]')).toHaveCount(0);
});
