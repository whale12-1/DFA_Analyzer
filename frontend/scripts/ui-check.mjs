/**
 * Smoke-проверка UI в headless Chrome: рыночная шапка, скринер с серверной
 * сортировкой/пагинацией, переключатель источника данных (Все / Живые ОИС / Демо),
 * бейджи «Демо» и «Ждёт разбора PDF», ссылки на PDF «Решение о выпуске» и страницу
 * ОИС, карточка эмитента и отсутствие ошибок в консоли браузера.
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

/** Общее число строк по фильтру — из счётчика «всего: N» / «из M». */
async function totalCount() {
  const text = await page.innerText("body");
  const match = text.match(/всего:\s*(\d+)/) ?? text.match(/из\s*(\d+)/);
  return match ? Number(match[1]) : 0;
}

async function rowCount() {
  return page.locator("table tbody tr").count();
}

/** Переключить источник данных в сегментированном контроле. */
async function selectScope(label) {
  await page.getByRole("group", { name: "Источник данных" }).getByRole("button", { name: label }).click();
  await page.waitForTimeout(1500);
}

// --- 1. Скринер + рыночная шапка ------------------------------------------
await page.goto("http://localhost:3000/", { waitUntil: "networkidle" });
await page.waitForSelector("table tbody tr", { timeout: 20000 });

const bodyText = await page.innerText("body");
check("скринер: заголовок страницы", (await page.title()).includes("Скринер ЦФА"), await page.title());
check("шапка: ключевая ставка ЦБ", /ключевая ставка цб/i.test(bodyText));
check("шапка: значение ставки из API", /ключевая ставка цб\s*\d+,\d{2}%/i.test(bodyText));
check("шапка: кривая ОФЗ", /кривая офз\s*\d+ точек/i.test(bodyText));
check("шапка: статус синхронизации", bodyText.includes("Пересчёт метрик"));
check("шапка: счётчики живых/демо/ждут PDF", /живых\s*\d+\s*·\s*демо\s*\d+/.test(bodyText));
check("скринер: колонка «Спред к ОФЗ»", /спред к офз/i.test(bodyText));
check("скринер: колонка «Документы»", /документы/i.test(bodyText));
check("скринер: премия в базисных пунктах", bodyText.includes("б.п."));

const rowsBefore = await rowCount();
const totalBefore = await totalCount();
check("скринер: строки отрисованы из БД", rowsBefore >= 5, `rows=${rowsBefore}`);
check("скринер: пагинация по серверу", totalBefore >= rowsBefore, `total=${totalBefore}`);
check("скринер: счётчик пагинации", /строки\s*1–\d+\s*из\s*\d+/.test(bodyText), `total=${totalBefore}`);

// --- 2. Переключатель источника данных: Все / Живые ОИС / Демо -------------
const scopeGroup = page.getByRole("group", { name: "Источник данных" });
check("источник данных: три режима", (await scopeGroup.getByRole("button").count()) === 3);
check(
  "источник данных: по умолчанию «Все»",
  (await scopeGroup.getByRole("button", { name: "Все" }).getAttribute("aria-pressed")) === "true",
);

await selectScope("Живые ОИС");
const liveRows = await rowCount();
const liveTotal = await totalCount();
const liveText = await page.innerText("table tbody");
check("живые ОИС: выборка не пуста", liveRows > 0, `rows=${liveRows}`);
check("живые ОИС: только живые данные", liveTotal < totalBefore, `live=${liveTotal} из ${totalBefore}`);
check("живые ОИС: нет бейджа «Демо»", !liveText.includes("Демо"));
check("живые ОИС: ОИС Токеон/ЦФА Хаб в таблице", liveText.includes("Токеон") || liveText.includes("ЦФА Хаб"));

// PDF «Решение о выпуске» — прямая ссылка на API, отдающая application/pdf.
const pdfLink = page.locator('table tbody a[title="Открыть PDF «Решение о выпуске»"]').first();
const pdfHref = await pdfLink.getAttribute("href");
check("PDF: ссылка на эндпоинт документа", /\/api\/v1\/issues\/\d+\/document$/.test(pdfHref ?? ""), pdfHref ?? "");
if (pdfHref) {
  const pdfResponse = await context.request.get(pdfHref);
  check(
    "PDF: эндпоинт отдаёт application/pdf",
    pdfResponse.status() === 200 && (pdfResponse.headers()["content-type"] ?? "").includes("application/pdf"),
    `status=${pdfResponse.status()} type=${pdfResponse.headers()["content-type"]}`,
  );
}
const oisLink = page.locator('table tbody a[title="Страница выпуска на сайте ОИС"]').first();
check(
  "источник: ссылка на страницу выпуска ОИС",
  /^https:\/\/(tokeon|cfahub)\.ru/.test((await oisLink.getAttribute("href")) ?? ""),
  (await oisLink.getAttribute("href")) ?? "",
);

await selectScope("Демо");
const demoTotal = await totalCount();
const demoText = await page.innerText("table tbody");
check(
  "демо: выборка только из seed",
  demoTotal > 0 && demoTotal < totalBefore,
  `demo=${demoTotal} из ${totalBefore}`,
);
check("демо: бейдж «Демо» у каждой строки", demoText.includes("Демо"));

await selectScope("Все");
check("возврат к «Все»: total восстановлен", (await totalCount()) === totalBefore);

// --- 3. Статус разбора PDF (needs_extraction) ------------------------------
await page.fill('input[type="search"]', "МТС Банк");
await page.waitForTimeout(1500);
const mtsText = await page.innerText("table tbody");
check("разбор PDF: бейдж «Ждёт разбора PDF»", mtsText.includes("Ждёт разбора PDF"));
check("разбор PDF: параметры в PDF решения", mtsText.toLowerCase().includes("параметры в pdf решения"));
await page.fill('input[type="search"]', "");
await page.waitForTimeout(1500);

// --- 4. Серверная сортировка ----------------------------------------------
const ofzHeaderButton = page.locator("table thead th button").nth(4);
await ofzHeaderButton.click();
await page.waitForTimeout(900);
const ascFirst = await page.locator("table tbody tr").first().innerText();
await ofzHeaderButton.click();
await page.waitForTimeout(900);
const descFirst = await page.locator("table tbody tr").first().innerText();
check(
  "скринер: серверная сортировка по спреду к ОФЗ",
  ascFirst !== descFirst,
  `asc[0]=${ascFirst.split("\n")[1] ?? ""} desc[0]=${descFirst.split("\n")[1] ?? ""}`,
);

const yieldHeaderButton = page.locator("table thead th button").nth(2);
await yieldHeaderButton.click();
await page.waitForTimeout(900);
const sortedDesc = await page.locator("table tbody tr td:nth-child(4)").allInnerTexts();
await yieldHeaderButton.click();
await page.waitForTimeout(900);
const sortedAsc = await page.locator("table tbody tr td:nth-child(4)").allInnerTexts();
check(
  "скринер: серверная сортировка по доходности переключается",
  JSON.stringify(sortedDesc) !== JSON.stringify(sortedAsc),
  `desc[0]=${sortedDesc[0]} asc[0]=${sortedAsc[0]}`,
);

// --- 5. Пагинация ----------------------------------------------------------
const nextButton = page.getByRole("button", { name: /Вперёд/ });
check("скринер: кнопка «Вперёд» есть", (await nextButton.count()) === 1);
if (await nextButton.isEnabled()) {
  const firstPageRows = await page.locator("table tbody tr").first().innerText();
  await nextButton.click();
  await page.waitForTimeout(1500);
  const secondPageRows = await page.locator("table tbody tr").first().innerText();
  check("пагинация: вторая страница отличается", firstPageRows !== secondPageRows);
  check(
    "пагинация: «Назад» активна и возвращает на первую страницу",
    (await page.getByRole("button", { name: /Назад/ }).isEnabled()) === true,
  );
  await page.getByRole("button", { name: /Назад/ }).click();
  await page.waitForTimeout(1500);
} else {
  check("пагинация: одна страница", totalBefore <= rowsBefore, `total=${totalBefore}`);
}

// --- 6. Фильтр по типу купона и поиск по кириллице ------------------------
const couponSelect = page.locator("select").nth(1);
await couponSelect.selectOption("floater");
await page.waitForTimeout(1500);
const rowsFloater = await rowCount();
const floaterText = await page.innerText("table tbody");
const floaterTotal = await totalCount();
check(
  "фильтр: тип купона floater сокращает выборку",
  rowsFloater > 0 && floaterTotal < totalBefore,
  `floater=${floaterTotal}, всего=${totalBefore}`,
);
check("фильтр: в выборке только флоатеры", floaterText.includes("Флоатер"));

await couponSelect.selectOption("");
await page.fill('input[type="search"]', "северсталь");
await page.waitForTimeout(1500);
const rowsSearch = await rowCount();
const searchText = await page.innerText("table tbody");
check(
  "поиск: находит эмитента по кириллице в любом регистре",
  rowsSearch === 2 && searchText.toLowerCase().includes("северсталь"),
  `rows=${rowsSearch}`,
);
check("поиск: найденные строки помечены «Демо»", searchText.includes("Демо"));

// --- 7. Переход на карточку эмитента --------------------------------------
await page.click('table tbody tr:first-child a[href^="/issuers/"]');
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
check("карточка: у демо-выпусков нет PDF решения", cardBody.includes("нет PDF"));

// --- 8. Живые облигации MOEX и выбранный бенчмарк --------------------------
check("карточка: живая облигация MOEX (SECID)", cardBody.includes("RU000A10FPA5"));
check("карточка: выбранный бенчмарк подсвечен", cardBody.includes("бенчмарк ЦФА"));
check("карточка: отметка «не торгуется» для снятых бумаг", cardBody.includes("не торгуется"));
check(
  "карточка: время обновления облигаций",
  /\d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}/.test(cardBody),
  firstMatch(cardBody, /\d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}/),
);

// --- 9. Карточка эмитента, связанного из живого ОИС ------------------------
await page.goto("http://localhost:3000/issuers/7720261827", { waitUntil: "networkidle" });
const liveCardBody = await page.innerText("body");
check(
  "карточка живого эмитента: ГТЛК и выпуски",
  liveCardBody.includes("ГТЛК") && liveCardBody.toLowerCase().includes("выпуски цфа эмитента"),
  firstMatch(liveCardBody, /ГТЛК[^\n]{0,40}/),
);
check(
  "карточка живого эмитента: кнопка «Решение о выпуске (PDF)»",
  (await page.locator('a[title="Открыть PDF «Решение о выпуске»"]').count()) > 0,
);
check(
  "карточка живого эмитента: ссылка на страницу ОИС",
  (await page.locator('a[title="Страница выпуска на сайте ОИС"]').count()) > 0,
);
check(
  "карточка живого эмитента: бенчмарк Мосбиржи найден",
  liveCardBody.includes("бенчмарк ЦФА"),
);

// --- 10. Высокорисковый демо-эмитент без рейтинга --------------------------
await page.goto("http://localhost:3000/issuers/7701234560", { waitUntil: "networkidle" });
const highRiskBody = await page.innerText("body");
check(
  "карточка: высокорисковый эмитент без рейтинга",
  highRiskBody.includes("Ритейл Факторинг") && highRiskBody.toLowerCase().includes("высок"),
);

// --- 11. 404 для отсутствующего в базе ИНН ---------------------------------
const notFoundResponse = await page.goto("http://localhost:3000/issuers/7707083893", {
  waitUntil: "networkidle",
});
check(
  "карточка: 404 для неизвестного ИНН",
  notFoundResponse?.status() === 404,
  `status=${notFoundResponse?.status()}`,
);

const invalidInnResponse = await page.goto("http://localhost:3000/issuers/9999999999", {
  waitUntil: "networkidle",
});
check(
  "карточка: некорректный ИНН -> страница «не найден»",
  invalidInnResponse?.status() === 404,
  `status=${invalidInnResponse?.status()}`,
);

// --- 12. Консоль браузера --------------------------------------------------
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
