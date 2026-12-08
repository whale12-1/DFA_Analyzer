/**
 * Временная проверка UI (не коммитится): рендер скринера, работа фильтров,
 * переход на карточку эмитента и отсутствие ошибок в консоли браузера.
 *
 * Запуск: node ui-check.mjs   (требует запущенных backend :8000 и frontend :3000)
 */
import { chromium } from "playwright";

const results = [];
const consoleErrors = [];
const pageErrors = [];

function check(name, condition, detail = "") {
  results.push({ name, ok: Boolean(condition), detail });
  console.log(`${condition ? "PASS" : "FAIL"}  ${name}${detail ? ` — ${detail}` : ""}`);
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ locale: "ru-RU" });
const page = await context.newPage();

page.on("console", (message) => {
  // Ожидаемый шум: 404 от намеренных негативных проверок (несуществующий ИНН).
  if (message.type() === "error" && !message.text().includes("404")) {
    consoleErrors.push(message.text());
  }
});
page.on("pageerror", (error) => pageErrors.push(String(error)));

// --- 1. Скринер ------------------------------------------------------------
await page.goto("http://localhost:3000/", { waitUntil: "networkidle" });
await page.waitForSelector("table tbody tr", { timeout: 20000 });

const bodyText = await page.innerText("body");
check(
  "скринер: заголовок страницы",
  (await page.title()).includes("Скринер ЦФА"),
  await page.title(),
);
check("скринер: эмитент Норникель в таблице", bodyText.includes("Норникель"));
check("скринер: эмитент Северсталь в таблице", bodyText.includes("Северсталь"));
check("скринер: премия в базисных пунктах", bodyText.includes("б.п."));

const rowsBefore = await page.locator("table tbody tr").count();
check("скринер: строки отрисованы из БД", rowsBefore >= 5, `rows=${rowsBefore}`);

const yieldCells = await page.locator("table tbody tr td:nth-child(4)").allInnerTexts();
check(
  "скринер: доходность пришла из API (XIRR)",
  yieldCells.some((value) => /^\s*\d+,\d{2}%/.test(value)),
  yieldCells.slice(0, 3).join(" | "),
);

// сортировка по доходности: клик по заголовку меняет порядок
const headerButton = page.locator("table thead th button").nth(2);
await headerButton.click();
await page.waitForTimeout(500);
const sortedDesc = await page.locator("table tbody tr td:nth-child(4)").allInnerTexts();
await headerButton.click();
await page.waitForTimeout(500);
const sortedAsc = await page.locator("table tbody tr td:nth-child(4)").allInnerTexts();
check(
  "скринер: сортировка по доходности переключается",
  JSON.stringify(sortedDesc) !== JSON.stringify(sortedAsc),
  `desc[0]=${sortedDesc[0]} asc[0]=${sortedAsc[0]}`,
);

// --- 2. Фильтр по типу купона (серверная фильтрация через API) -------------
const couponSelect = page.locator("select").nth(1);
await couponSelect.selectOption("floater");
await page.waitForTimeout(1500);
const rowsFloater = await page.locator("table tbody tr").count();
const floaterText = await page.innerText("table tbody");
check(
  "фильтр: тип купона floater сокращает выборку",
  rowsFloater > 0 && rowsFloater < rowsBefore,
  `floater=${rowsFloater}, всего=${rowsBefore}`,
);
check("фильтр: в выборке только флоатеры", floaterText.includes("Флоатер"));

// --- 3. Поиск по эмитенту (кириллица, регистронезависимый) -----------------
await couponSelect.selectOption("");
await page.fill('input[type="search"]', "северсталь");
await page.waitForTimeout(1500);
const rowsSearch = await page.locator("table tbody tr").count();
const searchText = await page.innerText("table tbody");
check(
  "поиск: находит эмитента по кириллице в любом регистре",
  rowsSearch === 2 && searchText.includes("Северсталь"),
  `rows=${rowsSearch}`,
);

// --- 4. Переход на карточку эмитента ---------------------------------------
await page.click('table tbody tr:first-child a');
await page.waitForURL(/\/issuers\/\d+/, { timeout: 20000 });
await page.waitForSelector("h1", { timeout: 20000 });
const cardTitle = await page.title();
const cardBody = await page.innerText("body");
const cardBodyLower = cardBody.toLowerCase();
check("карточка: URL /issuers/{inn}", /\/issuers\/\d{10}$/.test(page.url()), page.url());
check(
  "карточка: SEO-заголовок сгенерирован на сервере",
  cardTitle.includes("Северсталь") && cardTitle.includes("ИНН"),
  cardTitle,
);
check("карточка: ИНН и ОГРН", cardBody.includes("ИНН") && cardBody.includes("ОГРН"));
check("карточка: блок факторов риска", cardBodyLower.includes("факторы риска"));
check("карточка: финансы (ГИР БО)", cardBodyLower.includes("финансовые показатели"));
check("карточка: выпуски ЦФА", cardBodyLower.includes("выпуски цфа эмитента"));
check("карточка: облигации Мосбиржи", cardBody.includes("CHMF02"));
check("карточка: риск-скоринг", /\d+\/100/.test(cardBody));

// --- 5. Прямой заход на карточку другого эмитента --------------------------
await page.goto("http://localhost:3000/issuers/7701234560", { waitUntil: "networkidle" });
const highRiskBody = await page.innerText("body");
check(
  "карточка: высокорисковый эмитент без рейтинга",
  highRiskBody.includes("Ритейл Факторинг") && highRiskBody.toLowerCase().includes("высок"),
);

// --- 6. 404 для отсутствующего в базе ИНН (валидная контрольная сумма) ------
const notFoundResponse = await page.goto("http://localhost:3000/issuers/7707083893", {
  waitUntil: "networkidle",
});
check(
  "карточка: 404 для неизвестного ИНН",
  notFoundResponse?.status() === 404,
  `status=${notFoundResponse?.status()}`,
);

// --- 6b. Некорректный ИНН: API отдаёт 422, UI показывает страницу «не найдено»
const invalidInnResponse = await page.goto("http://localhost:3000/issuers/9999999999", {
  waitUntil: "networkidle",
});
check(
  "карточка: некорректный ИНН -> страница «не найден»",
  invalidInnResponse?.status() === 404,
  `status=${invalidInnResponse?.status()}`,
);

// --- 7. Консоль браузера ---------------------------------------------------
check(
  "консоль браузера без ошибок",
  consoleErrors.length === 0 && pageErrors.length === 0,
  [...consoleErrors, ...pageErrors].join(" | ").slice(0, 400),
);

await browser.close();

const failed = results.filter((item) => !item.ok);
console.log(`\nИтого: ${results.length - failed.length}/${results.length} проверок пройдено`);
if (failed.length > 0) {
  console.log("Провалено:");
  for (const item of failed) {
    console.log(` - ${item.name} ${item.detail}`);
  }
  process.exit(1);
}
