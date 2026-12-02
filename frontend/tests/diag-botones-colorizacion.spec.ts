import { test, expect } from '@playwright/test';

test('Diagnosticar y probar botones Cancel/Relaunch en /jobs', async ({ page }) => {
  // Capturar errores de consola
  const consoleErrors: string[] = [];
  page.on('console', msg => {
    if (msg.type() === 'error') {
      consoleErrors.push(msg.text());
      console.log(`❌ Consola: ${msg.text()}`);
    }
  });

  // 1. Ir a login
  console.log('🔐 Navegando a /login...');
  await page.goto('http://127.0.0.1:5173/login', { waitUntil: 'networkidle' });

  // 2. Esperar a que cargue el formulario de login
  console.log('⏳ Esperando inputs de login...');
  await page.waitForSelector('input#login-email', { timeout: 10000 });
  await page.waitForSelector('input#login-password', { timeout: 10000 });

  // 3. Llenar credenciales
  console.log('📝 Iniciando sesión...');
  await page.fill('input#login-email', 'admin@manga.local');
  await page.fill('input#login-password', 'Admin12345678');

  // 4. Hacer clic en Ingresar
  const loginBtn = page.locator('button.btn.btn-vermilion[type="submit"]');
  await loginBtn.click();

  // 5. Esperar a que redirija
  console.log('⏳ Esperando redirección después del login...');
  await page.waitForTimeout(3000);
  const urlAfterLogin = page.url();
  console.log(`📍 URL después del login: ${urlAfterLogin}`);

  // 6. Ir a /jobs
  console.log('🔍 Navegando a /jobs...');
  await page.goto('http://127.0.0.1:5173/jobs', { waitUntil: 'networkidle' });
  await page.waitForTimeout(3000);

  // 7. Verificar contenido
  const pageContent = await page.textContent('body');
  console.log(`\n📄 Página /jobs:`);
  console.log(pageContent.substring(0, 3000));

  // 8. Verificar tabla de jobs
  const table = page.locator('table');
  const tableCount = await table.count();
  console.log(`\n📊 Tablas: ${tableCount}`);

  const rows = page.locator('table tbody tr');
  const rowCount = await rows.count();
  console.log(`📋 Filas de jobs: ${rowCount}`);

  // 9. Inspeccionar cada fila y sus botones
  for (let i = 0; i < rowCount; i++) {
    const row = rows.nth(i);
    const cells = row.locator('td');
    const cellCount = await cells.count();
    console.log(`\n📍 Fila ${i}: ${cellCount} celdas`);

    for (let j = 0; j < cellCount; j++) {
      const cell = cells.nth(j);
      const text = await cell.textContent();
      console.log(`   Celda ${j}: "${text?.trim()}"`);

      const buttons = cell.locator('button');
      const btnCount = await buttons.count();
      if (btnCount > 0) {
        console.log(`   🔘 Botones: ${btnCount}`);
        for (let k = 0; k < btnCount; k++) {
          const btn = buttons.nth(k);
          const btnText = await btn.textContent();
          const btnDisabled = await btn.isDisabled();
          const btnVisible = await btn.isVisible();
          console.log(`      Botón ${k}: "${btnText?.trim()}" visible=${btnVisible} disabled=${btnDisabled}`);
        }
      }
    }
  }

  // 10. Intentar clic en Cancel
  const cancelButtons = page.locator('button:has-text("Cancel")');
  const cancelCount = await cancelButtons.count();
  console.log(`\n🔴 Botones "Cancel": ${cancelCount}`);

  if (cancelCount > 0) {
    const btn = cancelButtons.first();
    console.log(`   Visible: ${await btn.isVisible()}, Disabled: ${await btn.isDisabled()}`);
    if (await btn.isVisible() && !(await btn.isDisabled())) {
      console.log('👉 Haciendo clic en Cancel...');
      await btn.click();
      await page.waitForTimeout(2000);
      console.log('✅ Clic en Cancel ejecutado');
    }
  }

  // 11. Intentar clic en Relaunch
  const relaunchButtons = page.locator('button:has-text("Relaunch")');
  const relaunchCount = await relaunchButtons.count();
  console.log(`🟢 Botones "Relaunch": ${relaunchCount}`);

  // 12. Resumen
  console.log(`\n========================================`);
  console.log(`📊 RESUMEN:`);
  console.log(`   - Jobs: ${rowCount}`);
  console.log(`   - Botones Cancel: ${cancelCount}`);
  console.log(`   - Botones Relaunch: ${relaunchCount}`);
  console.log(`   - Errores consola: ${consoleErrors.length}`);
  console.log(`========================================`);
});
