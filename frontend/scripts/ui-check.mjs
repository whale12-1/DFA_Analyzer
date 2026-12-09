/**
 * Smoke-проверка UI в headless Chrome: рыночная шапка, скринер с серверной
 * сортировкой/пагинацией, колонка «Спред к ОФЗ», фильтры, карточка эмитента
 * с живыми облигациями MOEX и отсутствие ошибок в консоли браузера.
 *
 * Запуск: npm run ui:check (нужны запущенные backend :8000 и frontend :3000).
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

// --- 1. Скринер + рыночная шапка ------------------------------------------
await page.goto("http://localhost:3000/", { waitUntil: "networkidle" });
await page.waitForSelector("table tbody tr", { timeout: 20000 });

const bodyText = await page.innerText("body");
check(
  "скринер: заголовок страницы",
  (await page.title()).includes("Скринер ЦФА"),
  await page.title(),
);
check("шапка: ключевая ставка ЦБ", /ключевая ставка цб/i.test(bodyText));
check("шапка: значение ставки из API", /ключевая ставка цб\s*\d+,\d{2}%/i.test(bodyText));
check("шапка: кривая ОФЗ", /кривая офз\s*\d+ точек/i.test(bodyText));
check("шапка: статус синхронизации", bodyText.includes("Пересчёт метрик"));
check("скринер: колонка «Спред к ОФЗ»", /спред к офз/i.test(bodyText));
check("скринер: эмитент Норникель в таблице", bodyText.includes("Норникель"));
check("скринер: эмитент Северсталь в таблице", bodyText.includes("Северсталь"));
check("скринер: премия в базисных пунктах", bodyText.includes("б.п."));

const rowsBefore = await page.locator("table tbody tr").count();
check("скринер: строки отрисованы из БД", rowsBefore >= 5, `rows=${rowsBefore}`);
check("скринер: счётчик пагинации", /строки\s*1–\d+\s*из\s*\d+/.test(bodyText), `rows=${rowsBefore}`);

const yieldCells = await page.locator("table tbody tr td:nth-child(4)").allInnerTexts();
check(
  "скринер: доходность пришла из API (XIRR)",
  yieldCells.some((value) => /^\s*\d+,\d{2}%/.test(value)),
  yieldCells.slice(0, 2).join(" | "),
);

// серверная сортировка по G-spread: asc → desc, в desc первая строка — максимальный спред
const ofzHeaderButton = page.locator("table thead th button").nth(4);
await ofzHeaderButton.click();
await page.waitForTimeout(800);
const ascByOfz = await page.locator("table tbody tr").first().innerText();
await ofzHeaderButton.click();
await page.waitForTimeout(800);
const descByOfz = await page.locator("table tbody tr").first().innerText();
check(
  "скринер: серверная сортировка по спреду к ОФЗ",
  ascByOfz !== descByOfz && descByOfz.includes("SBER-CHMF-DISC-11"),
  `asc[0]=${ascByOfz.split("\n")[1] ?? ""} desc[0]=${descByOfz.split("\n")[1] ?? ""}`,
);

// сортировка по доходности переключается (серверный запрос sort_dir)
const yieldHeaderButton = page.locator("table thead th button").nth(2);
await yieldHeaderButton.click();
await page.waitForTimeout(800);
const sortedDesc = await page.locator("table tbody tr td:nth-child(4)").allInnerTexts();
await yieldHeaderButton.click();
await page.waitForTimeout(800);
const sortedAsc = await page.locator("table tbody tr td:nth-child(4)").allInnerTexts();
check(
  "скринер: серверная сортировка по доходности переключается",
  JSON.stringify(sortedDesc) !== JSON.stringify(sortedAsc),
  `desc[0]=${sortedDesc[0]} asc[0]=${sortedAsc[0]}`,
);

// пагинация: 5 выпусков < PAGE_SIZE, значит «Вперёд» недоступна
const nextButton = page.getByRole("button", { name: /Вперёд/ });
check("скринер: пагинация (кнопки страниц)", (await nextButton.count()) === 1);
check("скринер: «Вперёд» заблокирована на последней странице", await nextButton.isDisabled());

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
check("карточка: риск-скоринг", /\d+\/100/.test(cardBody));

// --- 5. Живые облигации MOEX и выбранный бенчмарк --------------------------
check("карточка: живая облигация MOEX (SECID)", cardBody.includes("RU000A10FPA5"));
check("карточка: выбранный бенчмарк подсвечен", cardBody.includes("бенчмарк ЦФА"));
check("карточка: отметка «не торгуется» для снятых бумаг", cardBody.includes("не торгуется"));
check("карточка: время обновления облигаций", bodyHasTime(cardBody), firstMatch(cardBody, /\d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}/));

// --- 6. Прямой заход на карточку другого эмитента --------------------------
await page.goto("http://localhost:3000/issuers/7701234560", { waitUntil: "networkidle" });
const highRiskBody = await page.innerText("body");
check(
  "карточка: высокорисковый эмитент без рейтинга",
  highRiskBody.includes("Ритейл Факторинг") && highRiskBody.toLowerCase().includes("высок"),
);

// --- 7. 404 для отсутствующего в базе ИНН (валидная контрольная сумма) ------
const notFoundResponse = await page.goto("http://localhost:3000/issuers/7707083893", {
  waitUntil: "networkidle",
});
check(
  "карточка: 404 для неизвестного ИНН",
  notFoundResponse?.status() === 404,
  `status=${notFoundResponse?.status()}`,
);

// --- 7b. Некорректный ИНН: API отдаёт 422, UI показывает страницу «не найдено»
const invalidInnResponse = await page.goto("http://localhost:3000/issuers/9999999999", {
  waitUntil: "networkidle",
});
check(
  "карточка: некорректный ИНН -> страница «не найден»",
  invalidInnResponse?.status() === 404,
  `status=${invalidInnResponse?.status()}`,
);

// --- 8. Консоль браузера ---------------------------------------------------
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

function firstMatch(text, pattern) {
  const match = text.match(pattern);
  return match ? match[0] : "";
}

function bodyHasTime(text) {
  return /\d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}/.test(text);
}
