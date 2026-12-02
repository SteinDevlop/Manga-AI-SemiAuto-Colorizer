import { test } from '@playwright/test';

test('Inspeccionar página de login', async ({ page }) => {
  console.log('🔐 Navegando a login...');
  await page.goto('http://127.0.0.1:5173/auth/login', { waitUntil: 'networkidle' });
  await page.waitForTimeout(2000);

  const content = await page.content();
  console.log('📄 HTML de login (primeros 3000 chars):');
  console.log(content.substring(0, 3000));

  // Listar todos los inputs
  const inputs = page.locator('input');
  const inputCount = await inputs.count();
  console.log(`\n📥 Inputs encontrados: ${inputCount}`);
  for (let i = 0; i < inputCount; i++) {
    const input = inputs.nth(i);
    const type = await input.getAttribute('type');
    const name = await input.getAttribute('name');
    const placeholder = await input.getAttribute('placeholder');
    const id = await input.getAttribute('id');
    console.log(`   Input ${i}: type=${type} name=${name} placeholder=${placeholder} id=${id}`);
  }

  // Listar todos los botones
  const buttons = page.locator('button');
  const btnCount = await buttons.count();
  console.log(`\n🔘 Botones: ${btnCount}`);
  for (let i = 0; i < btnCount; i++) {
    const btn = buttons.nth(i);
    const text = await btn.textContent();
    console.log(`   Botón ${i}: "${text?.trim()}"`);
  }
});
