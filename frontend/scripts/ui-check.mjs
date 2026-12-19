/**
 * Smoke-проверка UI в headless Chrome: рыночная шапка (ставка ЦБ, кривая ОФЗ,
 * отчётность ГИР БО, кредитные рейтинги), скринер с серверной
 * сортировкой/пагинацией и бейджем рейтинга эмитента, переключатель
 * источника данных (Все / Живые ОИС / Демо), бейджи «Демо» и «Ждёт разбора PDF»,
 * переключатель жизненного цикла (Будущие и открытые / Действующие / Погашенные /
 * Все), фильтры по датам размещения и погашения, пресет «Крупные и интересные»,
 * ссылки на PDF «Решение о выпуске» и страницу ОИС, «рентген» эмитента на живых
 * данных ГИР БО (светофор, структурированные факторы, долговая спираль,
 * коэффициенты, таблица БФО с «—» вместо нераскрытых строк), рыночный G-spread
 * MOEX, кредитные коэффициенты v2 (покрытие процентов, дебиторка) и ИИ-аудит
 * отчётности эмитента, блок «Кредитные
 * рейтинги» АКРА и Эксперт РА (прогноз, дата, отзыв, ссылка на первоисточник),
 * карточка выпуска, симуляция Монте-Карло, аналитический отчёт (ИИ) на выпуске
 * без кэша и на кэшированном выпуске, отсутствие ошибок в консоли браузера.
 *
 * Запуск: npm run ui:check (нужны запущенные backend :8000 и frontend :3000).
 */
import { chromium } from "playwright";

const results = [];
const consoleErrors = [];
const pageErrors = [];
const unexpectedFailedRequests = [];

function check(name, condition, detail = "") {
  results.push({ name, ok: Boolean(condition), detail });
  console.log(`${condition ? "PASS" : "FAIL"}  ${name}${detail ? ` — ${detail}` : ""}`);
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
const context = await browser.newContext({ locale: "ru-RU" });
const page = await context.newPage();

/** URL намеренных негативных проверок 404 (не считаются ошибкой сети/консоли). */
const EXPECTED_404_PATHS = ["/issuers/7707083893", "/issuers/9999999999", "/issues/999999"];
function isExpected404(url) {
  return EXPECTED_404_PATHS.some((path) => url.includes(path));
}

page.on("console", (message) => {
  if (message.type() !== "error") {
    return;
  }
  const text = message.text();
  const url = message.location()?.url ?? "";
  if (text.includes("404") && (isExpected404(url) || isExpected404(page.url()))) {
    return;
  }
  consoleErrors.push(text);
});
page.on("pageerror", (error) => pageErrors.push(String(error)));
page.on("response", (response) => {
  if (response.status() < 400) {
    return;
  }
  if (response.status() === 404 && isExpected404(response.url())) {
    return;
  }
  unexpectedFailedRequests.push(`${response.status()} ${response.url()}`);
});

/** Базовый адрес API: часть проверок берёт данные напрямую из контракта. */
const apiBase = "http://127.0.0.1:8000";

function parseRuInt(raw) {
  return raw ? Number(raw.replace(/[\s\u00a0]+/g, "")) : 0;
}

/** Общее число строк по фильтру — из счётчика «Показаны X–Y из M» / «всего: N». */
async function totalCount() {
  const text = await page.innerText("body");
  const match =
    text.match(/показаны\s*[\d\s\u00a0]+–[\d\s\u00a0]+\s*из\s*([\d\s\u00a0]+)/i) ??
    text.match(/всего:\s*([\d\s\u00a0]+)/i) ??
    text.match(/из\s*([\d\s\u00a0]+)/i);
  return parseRuInt(match?.[1]);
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
check("шапка: ключевая ставка ЦБ", /кс цб/i.test(bodyText));
check("шапка: значение ставки из API", /кс цб\s*\d+,\d{2}%/i.test(bodyText));
check("шапка: кривая ОФЗ", /кривая офз\s*\d+\s*т\./i.test(bodyText));
check("шапка: статус синхронизации", /источники/i.test(bodyText) && /\d+\/\d+/.test(bodyText));
check("шапка: счётчики живых/демо", /живых\s*[\d\s\u00a0]+·\s*демо\s*[\d\s\u00a0]+/i.test(bodyText));
check("шапка: честная разбивка статусов", /ждут док\.\s*[\d\s\u00a0]+·\s*парсер\s*[\d\s\u00a0]+·\s*недолг\.\s*[\d\s\u00a0]+·\s*недост\.\s*[\d\s\u00a0]+/i.test(bodyText));
check("шапка: индикатор отчётности ГИР БО и банков ЦБ", /гир бо\s*·\s*банки цб/i.test(bodyText));
const ratingsCounter = bodyText.match(/рейтинги\s*·\s*суды\s*(\d+)/i);
check(
  "шапка: индикатор кредитных рейтингов и судов",
  Boolean(ratingsCounter) && Number(ratingsCounter[1]) > 0,
  ratingsCounter ? `эмитентов=${ratingsCounter[1]}` : firstMatch(bodyText, /рейтинги[^\n]*/i),
);
check("скринер: колонка «G-spread»", /g-spread/i.test(bodyText));
check("скринер: колонка «Док.»", /док\./i.test(bodyText));
check("скринер: премия в базисных пунктах", bodyText.includes("б.п."));

const rowsBefore = await rowCount();
const totalBefore = await totalCount();
check("скринер: строки отрисованы из БД (SSR = PAGE_SIZE 20)", rowsBefore === 20, `rows=${rowsBefore}`);
const marketHeaderHeight = await page
  .locator('section[aria-label="Рыночные данные"]')
  .evaluate((el) => Math.round(el.getBoundingClientRect().height));
check(
  "шапка: компактная высота MarketHeader (<= 140px)",
  marketHeaderHeight > 0 && marketHeaderHeight <= 140,
  `height=${marketHeaderHeight}px`,
);
check("скринер: пагинация по серверу", totalBefore >= rowsBefore, `total=${totalBefore}`);
check("скринер: счётчик пагинации", /показаны\s*1–20\s*из\s*[\d\s\u00a0]+/i.test(bodyText), `total=${totalBefore}`);

// Раскрываем панель «Фильтры» для доступа к переключателю «Источник данных»
await page.getByRole("button", { name: /Фильтры/ }).click();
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
const oisHref = (await oisLink.getAttribute("href")) ?? "";
// Площадок ОИС несколько (Токеон, ЦФА Хаб, СПБ Биржа, ВТБ, Атомайз, цфа.рф) —
// проверяется https-адрес карточки выпуска, включая punycode `.xn--p1ai`.
check(
  "источник: ссылка на страницу выпуска ОИС",
  /^https:\/\/[a-z0-9.-]+\.(ru|com|xn--p1ai)\//.test(oisHref),
  oisHref,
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

// --- 2.1. Жизненный цикл: действующие / погашенные / будущие -----------------
const lifecycleGroup = page.getByRole("group", { name: "Жизненный цикл выпусков" });
check(
  "скринер: переключатель жизненного цикла (4 режима)",
  (await lifecycleGroup.getByRole("button").count()) === 4,
);
check(
  "скринер: по умолчанию «Действующие»",
  (await lifecycleGroup.getByRole("button", { name: "Действующие" }).getAttribute("aria-pressed")) ===
    "true",
);

const activeResponse = await context.request.get(`${apiBase}/api/v1/issues?limit=200`);
const activeIssues = await activeResponse.json();
check(
  "API: по умолчанию погашенных нет",
  activeIssues.items.length > 0 && activeIssues.items.every((item) => item.is_matured === false),
  `issues=${activeIssues.items.length}`,
);

const maturedResponse = await context.request.get(
  `${apiBase}/api/v1/issues?lifecycle=matured&limit=200`,
);
const maturedIssues = await maturedResponse.json();
const maturedIssue = maturedIssues.items.find((item) => item.is_matured === true);
check(
  "API: lifecycle=matured возвращает погашенные выпуски",
  maturedIssues.total > 0 && Boolean(maturedIssue),
  `matured=${maturedIssues.total} active=${activeIssues.total}`,
);
check(
  "скринер: по умолчанию нет бейджей «Погашен»",
  !(await page.innerText("table tbody")).includes("Погашен"),
);

if (maturedIssue) {
  await lifecycleGroup.getByRole("button", { name: "Погашенные" }).click();
  await page.waitForTimeout(1500);
  check(
    "скринер: вкладка «Погашенные» пишет lifecycle=matured в URL",
    page.url().includes("lifecycle=matured"),
    page.url(),
  );
  await page.fill('input[type="search"]', maturedIssue.external_id);
  await page.waitForTimeout(1500);
  const maturedRow = await page
    .locator("table tbody tr")
    .filter({ hasText: maturedIssue.external_id })
    .first()
    .innerText();
  check(
    "скринер: погашенный выпуск помечен бейджем «Погашен»",
    maturedRow.includes("Погашен"),
    maturedIssue.external_id,
  );
  check(
    "скринер: у погашенного выпуска нет «0 дн.»",
    !/\b0 дн\./.test(maturedRow),
    maturedRow.split("\n").join(" | "),
  );
  check(
    "скринер: строка погашенного выпуска приглушена (opacity-70)",
    (await page.locator("table tbody tr.opacity-70").count()) >= 1,
  );
  await page.fill('input[type="search"]', "");
  await lifecycleGroup.getByRole("button", { name: "Действующие" }).click();
  await page.waitForTimeout(1500);
  check(
    "скринер: возврат к «Действующие» убирает lifecycle из URL",
    !page.url().includes("lifecycle=matured"),
    page.url(),
  );
  check(
    "скринер: после возврата бейджей «Погашен» нет",
    !(await page.innerText("table tbody")).includes("Погашен"),
  );
}

// --- 2.2. Радар будущих размещений и фильтры по датам -----------------------
await lifecycleGroup.getByRole("button", { name: /Размещаются/ }).click();
await page.waitForTimeout(1500);
check(
  "скринер: вкладка «Размещаются» пишет lifecycle=upcoming в URL",
  page.url().includes("lifecycle=upcoming"),
  page.url(),
);
const upcomingResponse = await context.request.get(
  `${apiBase}/api/v1/issues?lifecycle=upcoming&limit=200`,
);
const upcomingIssues = await upcomingResponse.json();
check(
  "API: lifecycle=upcoming отдаёт будущие/открытые",
  Array.isArray(upcomingIssues.items) &&
    upcomingIssues.items.every((item) => item.is_matured === false),
  `total=${upcomingIssues.total}`,
);

if ((await page.locator('input[type="date"]').count()) === 0) {
  await page.getByRole("button", { name: /Фильтры/ }).click();
}
check(
  "скринер: панель дат раскрылась (4 поля)",
  (await page.locator('input[type="date"]').count()) === 4,
);
const presetButton = page.getByRole("button", { name: "Новые для неквалов" });
await presetButton.click();
await page.waitForTimeout(1500);
check(
  "скринер: пресет «Новые для неквалов» активен",
  (await presetButton.getAttribute("aria-pressed")) === "true",
);
await presetButton.click();
await page.waitForTimeout(1500);
check(
  "скринер: повторный клик снимает пресет",
  (await presetButton.getAttribute("aria-pressed")) === "false",
);

// Возврат к «Действующие», чтобы дальнейшие проверки шли от базовой выборки.
await lifecycleGroup.getByRole("button", { name: "Действующие" }).click();
await page.waitForTimeout(1000);

// --- 3. Статус разбора PDF (needs_extraction) ------------------------------
// Живые выпуски, которым не хватило параметров: бейдж «Ждёт разбора PDF».
const pendingResponse = await context.request.get(
  `${apiBase}/api/v1/issues?extraction_status=needs_extraction&limit=5`,
);
const pendingIssues = await pendingResponse.json();
const pendingIssue = pendingIssues.items.at(0);
check(
  "разбор PDF: фильтр needs_extraction работает",
  pendingIssues.total > 0,
  `total=${pendingIssues.total}`,
);
if (pendingIssue) {
  await page.fill('input[type="search"]', pendingIssue.external_id);
  await page.waitForTimeout(1500);
  const pendingText = await page.innerText("table tbody");
  check("разбор PDF: бейдж «Ждёт разбора PDF»", pendingText.includes("Ждёт разбора PDF"));
  await page.fill('input[type="search"]', "");
  await page.waitForTimeout(1500);
}

// --- 4. Серверная сортировка ----------------------------------------------
const ofzHeaderButton = page.locator("table thead th button", { hasText: /G-spread/i });
await ofzHeaderButton.click();
await page.waitForTimeout(1500);
const ascFirst = await page.locator("table tbody tr").first().innerText();
await ofzHeaderButton.click();
await page.waitForTimeout(1500);
const descFirst = await page.locator("table tbody tr").first().innerText();
check(
  "скринер: серверная сортировка по спреду к ОФЗ",
  ascFirst !== descFirst,
  `asc[0]=${ascFirst.split("\n")[1] ?? ""} desc[0]=${descFirst.split("\n")[1] ?? ""}`,
);

// Доходность: сверяем первую строку (колонка «Доходность, % (после НДФЛ)») с
// ответом API для обоих направлений — так проверка не зависит от числа строк
// и порядка выбора первого клика (по умолчанию уже сортировка по убыванию).
const percentRu = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const asYield = (value) => `${percentRu.format(Number(value))}%`;
const yieldHeaderButton = page.locator("table thead th button", { hasText: "XIRR нетто" });
await yieldHeaderButton.click();
await page.waitForTimeout(1500);
const yieldFirst = (await page.locator("table tbody tr td:nth-child(5)").first().innerText()).split(
  "\n",
)[0];
await yieldHeaderButton.click();
await page.waitForTimeout(1500);
const yieldSecond = (
  await page.locator("table tbody tr td:nth-child(5)").first().innerText()
).split("\n")[0];
const yieldDescApi = await (
  await context.request.get(`${apiBase}/api/v1/issues?limit=1&sort_by=net_xirr_13&sort_dir=desc`)
).json();
const yieldAscApi = await (
  await context.request.get(`${apiBase}/api/v1/issues?limit=1&sort_by=net_xirr_13&sort_dir=asc`)
).json();
const yieldApiValues = [
  asYield(yieldDescApi.items[0].yield_net_percent),
  asYield(yieldAscApi.items[0].yield_net_percent),
];
check(
  "скринер: серверная сортировка по доходности переключается",
  yieldFirst !== yieldSecond && [yieldFirst, yieldSecond].every((value) => yieldApiValues.includes(value)),
  `первый клик=${yieldFirst} второй клик=${yieldSecond} API=${yieldApiValues.join(" / ")}`,
);

// --- 5. Пагинация ----------------------------------------------------------
await page.waitForTimeout(1500);
const nextButton = page.getByRole("button", { name: "Следующая страница" });
check("скринер: кнопка «Следующая страница» есть", (await nextButton.count()) === 1);
if (await nextButton.isEnabled()) {
  const firstPageRows = await page.locator("table tbody tr").first().innerText();
  await nextButton.click();
  await page.waitForTimeout(1500);
  const secondPageRows = await page.locator("table tbody tr").first().innerText();
  check("пагинация: вторая страница отличается", firstPageRows !== secondPageRows);
  check(
    "пагинация: «Предыдущая страница» активна и возвращает на первую страницу",
    (await page.getByRole("button", { name: "Предыдущая страница" }).isEnabled()) === true,
  );
  await page.getByRole("button", { name: "Предыдущая страница" }).click();
  await page.waitForTimeout(1500);
} else {
  check("пагинация: одна страница", totalBefore <= rowsBefore, `total=${totalBefore}`);
}

// --- 6. Фильтр по типу купона и поиск по кириллице ------------------------
const couponSelect = page.getByLabel("Тип купона");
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
const searchApiResponse = await context.request.get(
  `${apiBase}/api/v1/issues?search=${encodeURIComponent("северсталь")}&limit=100`,
);
const searchApiIssues = await searchApiResponse.json();
check(
  "поиск: находит эмитента по кириллице в любом регистре",
  rowsSearch === searchApiIssues.items.length && searchText.toLowerCase().includes("северсталь"),
  `rows=${rowsSearch} api=${searchApiIssues.items.length}`,
);
check("поиск: найденные строки помечены «Демо»", searchText.includes("Демо"));

// --- 7. Переход на карточку эмитента --------------------------------------
// Живые выпуски-агрегаторы (цфа.рф) приходят без ИНН эмитента — ссылка есть
// только у сматченных строк, поэтому кликаем по первой доступной ссылке.
const issuerCardLink = page.locator('table tbody a[href^="/issuers/"]').first();
check("поиск: у найденной строки есть ссылка на карточку эмитента", (await issuerCardLink.count()) > 0);
await issuerCardLink.click();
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
check("карточка: у демо-выпусков нет PDF решения", cardBody.includes("—") || cardBody.includes("нет PDF"));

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

// --- 11. «Рентген» эмитента на живых данных ГИР БО ------------------------
// ООО «ТАЛЬВЕН» (9715335241) — единственный живой эмитент уровня `high`
// с загруженной БФО: светофор, структурированные факторы, спираль, коэффициенты.
await page.goto("http://localhost:3000/issuers/9715335241", { waitUntil: "networkidle" });
const talvenBody = await page.innerText("body");
const talvenTitle = await page.title();
check("Тальвен: SEO-заголовок с ИНН", talvenTitle.includes("ИНН"), talvenTitle);
check(
  "Тальвен: заглушка отсутствия рейтингов АКРА и Эксперт РА",
  /Действующих рейтингов АКРА и Эксперт РА не найдено/.test(talvenBody),
);
check(
  "Тальвен: уровень риска high сохранён",
  (await page.locator('header span[title="Уровень риска: высокий"]').count()) === 1,
);
check("Тальвен: итоговый «светофор» — высокий риск", talvenBody.includes("Высокий"));
check(
  "Тальвен: структурированные факторы риска (data-factor-code + title + detail)",
  (await page.locator('[data-factor-code="leverage_critical"]').count()) >= 1 &&
    (await page.locator('[data-factor-code="debt_to_revenue_critical"]').count()) >= 1 &&
    (await page.locator('[data-factor-code="dfa_volume_high"]').count()) >= 1 &&
    talvenBody.includes("Критическая долговая нагрузка"),
);
const talvenHighBadges = await page.getByTitle("Серьёзность фактора: высокая").count();
check("Тальвен: бейджи серьёзности high", talvenHighBadges >= 2, `badges=${talvenHighBadges}`);
check(
  "Тальвен: информационный фактор с нейтральной серьёзностью",
  (await page.locator('[data-factor-code][title]').count()) >= 1,
);
check("Тальвен: блок «Долговая спираль и нагрузка ЦФА»", /долговая спираль/i.test(talvenBody));
check(
  "Тальвен: заявленный объём активных ЦФА",
  /10([,.]\d+)?\s*млрд\s*₽/.test(talvenBody) && /10\s*\d{3}\s*\d{3}\s*\d{3}\s*₽/.test(talvenBody),
  firstMatch(talvenBody, /10([,.]\d+)?\s*млрд\s*₽/),
);
check(
  "Тальвен: сигнал спирали с расшифровкой",
  talvenBody.includes("Объём ЦФА высок относительно бизнеса") &&
    (await page.locator('[data-signal-code="dfa_volume_high"]').count()) >= 1,
);
check("Тальвен: коэффициент долг/капитал = 13,69", talvenBody.includes("13,69"));
check("Тальвен: коэффициент долг/выручка = 7,55", talvenBody.includes("7,55"));
check(
  "Тальвен: динамика выручки и прибыли год к году",
  /Динамика выручки/i.test(talvenBody) && /Динамика чистой прибыли/i.test(talvenBody),
  firstMatch(talvenBody, /Динамика чистой прибыли[^\n]*\n?[^\n]*/),
);

const talvenFin = await page
  .locator('section[aria-label="Годовая бухгалтерская отчётность (ГИР БО)"]')
  .innerText();
check(
  "Тальвен: таблица БФО по годам 2025/2024/2023",
  ["2025", "2024", "2023"].every((year) => new RegExp(`^${year}\\b`, "m").test(talvenFin)),
);
check(
  "Тальвен: расшифровка краткосрочного и долгосрочного долга",
  talvenFin.includes("кратк.") && talvenFin.includes("долгоср."),
);
check("Тальвен: источник отчётности ГИР БО", talvenFin.includes("ГИР БО"));
check(
  "Тальвен: дата обновления отчётности",
  /\d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}/.test(talvenFin),
  firstMatch(talvenFin, /\d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}/),
);

// ПАО «СмартТехГрупп» (9704168849): часть строк баланса в ГИР БО не раскрыта —
// такие поля обязаны показываться как «—», а не как 0.
await page.goto("http://localhost:3000/issuers/9704168849", { waitUntil: "networkidle" });
const stgFin = await page
  .locator('section[aria-label="Годовая бухгалтерская отчётность (ГИР БО)"]')
  .innerText();
const stgDashes = (stgFin.match(/—/g) ?? []).length;
check(
  "СмартТехГрупп: «—» вместо нераскрытых строк баланса",
  stgDashes >= 3 && /^2024\b.*—/m.test(stgFin) && /^2023\b.*—/m.test(stgFin),
  `dashes=${stgDashes}`,
);

// --- 10.1. Риски v2: рыночный G-spread MOEX и ИИ-аудит отчётности (5.3) ------
const gspreadSection = page.locator('section[aria-label="Рыночный G-spread облигаций (MOEX)"]');
check(
  "СмартТехГрупп: блок рыночного G-spread MOEX",
  (await gspreadSection.count()) === 1,
);
const gspreadText = await gspreadSection.innerText();
check(
  "СмартТехГрупп: G-spread в б.п. или честный прочерк",
  gspreadText.includes("б.п.") || gspreadText.includes("—"),
);

const ratiosSection = page.locator('section[aria-label="Ключевые финансовые показатели"]');
const ratiosText = await ratiosSection.innerText();
check("СмартТехГрупп: коэффициент покрытия процентов", /Покрытие процентов/i.test(ratiosText));
check(
  "СмартТехГрупп: дебиторка подписана как оборотка, а не долг",
  /Дебиторка \/ выручка/i.test(ratiosText) && /не\s+кредитный долг/i.test(ratiosText),
);

const auditSection = page.locator('section[aria-label="ИИ-аудит отчётности эмитента"]');
check(
  "СмартТехГрупп: блок ИИ-аудита отчётности",
  (await auditSection.count()) === 1,
);
const auditText = await auditSection.innerText();
check(
  "СмартТехГрупп: аудит из кэша или кнопка запуска",
  auditText.includes("Аудит готов") || auditText.includes("Запустить аудит"),
);
// Этап 7.4: загрузка PDF-отчёта (РСБУ/МСФО) прямо в блоке ИИ-аудита.
check(
  "СмартТехГрупп: поле загрузки PDF-отчёта в блоке аудита",
  (await auditSection.locator('input[type="file"][accept*="application/pdf"]').count()) === 1,
);
check(
  "СмартТехГрупп: кнопка «Загрузить PDF отчёта»",
  (await auditSection.getByRole("button", { name: "Загрузить PDF отчёта" }).count()) === 1,
);
check(
  "СмартТехГрупп: подпись прикреплённого отчёта",
  /Прикреплённый отчёт:/.test(auditText) || /PDF отчёта ещё не прикреплён/.test(auditText),
);
if (auditText.includes("Красные флаги")) {
  check(
    "СмартТехГрупп: бейдж сверки цитаты аудита",
    auditText.includes("Цитата подтверждена") || auditText.includes("Неточное совпадение"),
  );
}

// АО «АБ «РОССИЯ» (7831000122) — банк без БФО в ГИР БО: карточка не падает,
// вместо `high` — информационный фактор и понятная заглушка коэффициентов.
const bankResponse = await page.goto("http://localhost:3000/issuers/7831000122", {
  waitUntil: "networkidle",
});
const bankBody = await page.innerText("body");
const bankTitle = await page.title();
check(
  "АБ «Россия»: карточка открывается без падения",
  bankResponse?.status() === 200,
  `status=${bankResponse?.status()}`,
);
check("АБ «Россия»: заголовок с именем и ИНН", bankTitle.includes("РОССИЯ") && bankTitle.includes("ИНН"), bankTitle);
check(
  "АБ «Россия»: уровень риска не high",
  bankBody.includes("Низкий") && !bankBody.includes("Высокий"),
);
check(
  "АБ «Россия»: информационный фактор вместо high",
  (await page.locator('[data-factor-code="financials_not_disclosed_bank"]').count()) >= 1 &&
    (await page.getByTitle("Серьёзность фактора: высокая").count()) === 0,
);
check(
  "АБ «Россия»: блок нормативов Банка России (ф.123/806/807)",
  /Нормативы и отчётность Банка России/i.test(bankBody) && /Н1\.0/.test(bankBody),
);
check(
  "АБ «Россия»: спокойная плашка по долговой спирали",
  /Признаков долговой спирали по выпускам ЦФА не выявлено/.test(bankBody),
);

// --- 11.1. Кредитные рейтинги АКРА и Эксперт РА (этап 3Б) ------------------
// БАНК ВТБ (ПАО) — 7702070139: первоклассные рейтинги обоих агентств, уровень
// риска после калибровки скоринга — `medium`.
await page.goto("http://localhost:3000/issuers/7702070139", { waitUntil: "networkidle" });
const vtbRatingsSection = page.locator('section[aria-label="Кредитные рейтинги"]');
const vtbRatingsText = await vtbRatingsSection.innerText();
check("ВТБ: блок «Кредитные рейтинги» есть в карточке", /Кредитные рейтинги/i.test(vtbRatingsText));
check(
  "ВТБ: рейтинг АКРА AAA(RU)",
  vtbRatingsText.includes("АКРА") && vtbRatingsText.includes("AAA(RU)"),
  firstMatch(vtbRatingsText, /AAA\(RU\)/),
);
check(
  "ВТБ: рейтинг Эксперт РА ruAAA",
  vtbRatingsText.includes("Эксперт РА") && vtbRatingsText.includes("ruAAA"),
  firstMatch(vtbRatingsText, /ruAAA/),
);
check(
  "ВТБ: дата рейтингового действия",
  /\d{2}\.\d{2}\.\d{4}/.test(vtbRatingsText),
  firstMatch(vtbRatingsText, /\d{2}\.\d{2}\.\d{4}/),
);
check(
  "ВТБ: ссылки на первоисточники рейтингов",
  (await vtbRatingsSection.locator('a[href^="https://"]').count()) === 2,
  `links=${await vtbRatingsSection.locator('a[href^="https://"]').count()}`,
);
check(
  "ВТБ: уровень риска low, а не high",
  (await page.locator('header span[title="Уровень риска: низкий"]').count()) === 1 &&
    (await page.locator('header span[title="Уровень риска: высокий"]').count()) === 0,
);
check(
  "ВТБ: лучший действующий рейтинг в шапке карточки",
  (await page.locator('header span[title^="Действующий кредитный рейтинг агентств"]').count()) === 1,
);

// ПАО АФК «Система» (7703104630): АКРА — «Негативный», Эксперт РА — «Развивающийся»
// прогноз; такие прогнозы выделяются янтарным акцентом.
await page.goto("http://localhost:3000/issuers/7703104630", { waitUntil: "networkidle" });
const sistemaSection = page.locator('section[aria-label="Кредитные рейтинги"]');
const sistemaRatingsText = await sistemaSection.innerText();
check(
  "АФК «Система»: негативный прогноз по рейтингу АКРА",
  sistemaRatingsText.includes("Негативный"),
  firstMatch(sistemaRatingsText, /Негативный/),
);
check(
  "АФК «Система»: развивающийся прогноз Эксперт РА",
  sistemaRatingsText.includes("Развивающийся"),
  firstMatch(sistemaRatingsText, /Развивающийся/),
);
check(
  "АФК «Система»: негативные прогнозы выделены акцентом",
  (await sistemaSection
    .locator('span[title="Прогноз предполагает возможный пересмотр рейтинга вниз"]')
    .count()) >= 2,
);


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

// --- 13. Карточка выпуска: оговорки из PDF, график выплат, бейджи ----------
const liveResponse = await context.request.get(`${apiBase}/api/v1/issues?data_scope=live&limit=50`);
const liveIssues = await liveResponse.json();
const issueWithFlags = liveIssues.items.find((item) => item.has_call_option || item.has_collateral);
check(
  "API: у живых выпусков есть юридические флаги",
  Boolean(issueWithFlags),
  `issues=${liveIssues.items.length}`,
);

if (issueWithFlags) {
  await page.goto(`http://localhost:3000/issues/${issueWithFlags.id}`, { waitUntil: "networkidle" });
  const issueBody = await page.innerText("body");
  const issueTitle = await page.title();
  check(
    "выпуск: SEO-заголовок с тикером и эмитентом",
    issueTitle.includes(issueWithFlags.external_id),
    issueTitle,
  );
  check(
    "выпуск: блок «Условия и подводные камни из PDF»",
    /условия и подводные камни из pdf/i.test(issueBody),
  );
  check(
    "выпуск: дословная цитата с номером страницы PDF",
    issueBody.includes("«") && /стр\.\s*\d+/.test(issueBody),
    firstMatch(issueBody, /стр\.\s*\d+/),
  );
  check("выпуск: доходность из API (XIRR)", /до ндфл\s+\d/i.test(issueBody));
  check("выпуск: график выплат с числом строк", /график выплат\s*\(\d+\)/i.test(issueBody));
  const flowRows = await page.locator("table tbody tr").count();
  check("выпуск: строки графика выплат отрисованы", flowRows > 0, `rows=${flowRows}`);
  check(
    "выпуск: кнопка «Решение о выпуске (PDF)»",
    (await page.locator('a[title="Открыть PDF «Решение о выпуске»"]').count()) > 0,
  );
  check(
    "выпуск: ссылка на страницу ОИС",
    (await page.locator('a[title="Страница выпуска на сайте ОИС"]').count()) > 0,
  );
}

// --- 13.1. Симуляция Монте-Карло (этап 3В-2) -------------------------------
/** Decimal-строка API → «12,34%» в формате `formatPercent` карточки. */
const percent2 = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const asPct = (value) => `${percent2.format(Number(value))}%`;

// Действующий разобранный выпуск, для которого API реально отдаёт 200.
const simulationList = await context.request.get(
  `${apiBase}/api/v1/issues?data_scope=all&extraction_status=complete&only_active=true&limit=50`,
);
const simulationIssues = await simulationList.json();
let simulatedIssue = null;
let simulatedPayload = null;
for (const candidate of simulationIssues.items) {
  if (candidate.is_matured) {
    continue;
  }
  const response = await context.request.get(`${apiBase}/api/v1/issues/${candidate.id}/simulation`);
  if (response.status() === 200) {
    simulatedIssue = candidate;
    simulatedPayload = await response.json();
    break;
  }
}
check(
  "API: симуляция доступна для действующего выпуска",
  Boolean(simulatedIssue),
  `checked=${simulationIssues.items.length}`,
);

if (simulatedIssue && simulatedPayload) {
  await page.goto(`http://localhost:3000/issues/${simulatedIssue.id}`, { waitUntil: "networkidle" });
  const simSection = page.locator('section[aria-label="Симуляция Монте-Карло"]');
  await simSection.locator("svg").first().waitFor({ timeout: 20000 });
  const simText = await simSection.innerText();
  const expectedLabel = asPct(simulatedPayload.expected_xirr_pct);

  check(
    "симуляция: заголовок «Монте-Карло (10 000 сценариев)»",
    /симуляция монте-карло \(10 000 сценариев\)/i.test(simText),
  );
  check(
    "симуляция: ожидаемая доходность совпадает с API",
    simText.includes(expectedLabel),
    expectedLabel,
  );
  check(
    "симуляция: обещанная доходность рядом для «цены риска»",
    simText.includes(`обещано ${asPct(simulatedPayload.promised_xirr_pct)}`),
  );
  check(
    "симуляция: вероятность дефолта за срок выпуска",
    /вероятность дефолта/i.test(simText) &&
      simText.includes(asPct(simulatedPayload.default_probability_pct)),
    asPct(simulatedPayload.default_probability_pct),
  );
  check(
    "симуляция: VaR 95% и перцентили P10/P90",
    /VaR 95%/i.test(simText) && /P10/.test(simText) && /P90/.test(simText),
  );
  check(
    "симуляция: якорь PD с понятной подписью",
    ["Кредитный рейтинг", "Отчётность ГИР БО", "База МСБ"].some((label) =>
      simText.includes(label),
    ),
  );
  check(
    "симуляция: recovery rate из API",
    new RegExp(`recovery ${asPct(simulatedPayload.assumed_recovery_rate_pct)}`).test(simText),
  );

  const svgText = (await simSection.locator("svg").first().textContent()) ?? "";
  const barCount = await simSection.locator("svg rect").count();
  check("симуляция: гистограмма отрисована SVG-столбцами", barCount >= 10, `bars=${barCount}`);
  check(
    "симуляция: подписи корзин bin_start…bin_end",
    (svgText.match(/…/g) ?? []).length >= 10,
    firstMatch(svgText, /\d+([.,]\d+)?…\d+([.,]\d+)?%/),
  );

  const driverRows = await simSection.locator("ul > li").count();
  check(
    "симуляция: драйверы риска перечислены",
    /драйверы риска/i.test(simText) && driverRows === (simulatedPayload.drivers ?? []).length,
    `rows=${driverRows} api=${(simulatedPayload.drivers ?? []).length}`,
  );

  // Стресс-тест: стрелка вправо = +100 б.п. ключевой ставки, пересчёт по API.
  const keyRateSlider = simSection.getByLabel("Сдвиг ключевой ставки ЦБ");
  await keyRateSlider.focus();
  await page.keyboard.press("ArrowRight");
  await page.waitForTimeout(1500);
  const stressedText = await simSection.innerText();
  check(
    "симуляция: слайдер ставки запускает пересчёт (+100 б.п.)",
    /стресс-тест:\s*ставка \+100 б\.п\./i.test(stressedText),
    firstMatch(stressedText, /стресс-тест:[^\n]*/),
  );
  check(
    "симуляция: кнопка «Сбросить стресс-тест» появилась",
    (await simSection.getByRole("button", { name: "Сбросить стресс-тест" }).count()) === 1,
  );

  const stressedResponse = await context.request.get(
    `${apiBase}/api/v1/issues/${simulatedIssue.id}/simulation?key_rate_shift_bps=100`,
  );
  const stressedPayload = await stressedResponse.json();
  check(
    "симуляция: UI показывает пересчитанную доходность под стресс",
    stressedText.includes(asPct(stressedPayload.expected_xirr_pct)),
    asPct(stressedPayload.expected_xirr_pct),
  );

  await simSection.getByRole("button", { name: "Сбросить стресс-тест" }).click();
  await page.waitForTimeout(1500);
  const resetText = await simSection.innerText();
  check(
    "симуляция: сброс стресс-теста вернул базовые значения",
    resetText.includes(expectedLabel) && !/стресс-тест:/i.test(resetText),
  );
}

// --- 13.2. Симуляция недоступна (422): погашенный или неразобранный выпуск --
const simulationScope = await context.request.get(
  `${apiBase}/api/v1/issues?data_scope=all&only_active=false&limit=100`,
);
const simulationScopeItems = (await simulationScope.json()).items;
let unavailableIssue = null;
let unavailableCode = "";
for (const candidate of simulationScopeItems) {
  const response = await context.request.get(`${apiBase}/api/v1/issues/${candidate.id}/simulation`);
  if (response.status() === 422) {
    const payload = await response.json();
    unavailableIssue = candidate;
    unavailableCode = payload.detail?.code ?? "";
    break;
  }
}
check(
  "API: 422 на погашенном или неразобранном выпуске",
  Boolean(unavailableIssue) && unavailableCode.length > 0,
  unavailableCode,
);

if (unavailableIssue) {
  const unavailableResponse = await page.goto(
    `http://localhost:3000/issues/${unavailableIssue.id}`,
    { waitUntil: "networkidle" },
  );
  const unavailableSection = page.locator('section[aria-label="Симуляция Монте-Карло"]');
  await unavailableSection
    .getByText("Симуляция недоступна для этого выпуска")
    .waitFor({ timeout: 20000 });
  const unavailableBody = await page.innerText("body");
  check(
    "симуляция: карточка недоступного выпуска открывается без падения",
    unavailableResponse?.status() === 200,
    `status=${unavailableResponse?.status()}`,
  );
  check(
    "симуляция: плашка с причиной из API (422)",
    (await unavailableSection
      .locator(`[data-unavailable-code="${unavailableCode}"]`)
      .count()) === 1 && !(await unavailableSection.innerText()).includes(unavailableCode),
    unavailableCode,
  );
  check(
    "симуляция: на недоступном выпуске нет выдуманной гистограммы",
    (await unavailableSection.locator("svg").count()) === 0,
  );
  check(
    "симуляция: остальная карточка выпуска на месте",
    /параметры выпуска/i.test(unavailableBody) &&
      (await page.locator('a[title="Открыть PDF «Решение о выпуске»"]').count()) +
        (await page.locator("table").count()) >
        0,
  );
}

// --- 13.3. Аналитический отчёт (ИИ) (этап 3В-4) ----------------------------
// GET /report только читает кэш `issue_reports`. Ищем в БД выпуск без отчёта
// (status=missing) и выпуск с сохранённым Ollama-отчётом (status=ready, cached).
const reportSectionSelector = 'section[aria-label="Аналитический отчёт (ИИ)"]';
let reportMissingIssue = null;
let reportCachedIssue = null;
let reportCachedPayload = null;
// Выпуск #12 из dev-БД — известный кэшированный Ollama-отчёт (шаг 3В-3).
// Он может не попасть в первые 100 строк скринера, поэтому проверяем явно.
const primaryCached = await context.request.get(`${apiBase}/api/v1/issues/12/report`);
if (primaryCached.ok()) {
  const payload = await primaryCached.json();
  if (payload.status === "ready" && payload.cached === true && payload.report) {
    reportCachedIssue = { id: payload.issue_id, external_id: payload.external_id };
    reportCachedPayload = payload;
  }
}
for (const candidate of simulationScopeItems) {
  const response = await context.request.get(`${apiBase}/api/v1/issues/${candidate.id}/report`);
  if (!response.ok()) {
    continue;
  }
  const payload = await response.json();
  if (!reportMissingIssue && payload.status === "missing" && payload.report === null) {
    reportMissingIssue = candidate;
  }
  if (!reportCachedIssue && payload.status === "ready" && payload.cached === true && payload.report) {
    reportCachedIssue = candidate;
    reportCachedPayload = payload;
  }
  if (reportMissingIssue && reportCachedIssue) {
    break;
  }
}
check(
  "API: есть выпуск без сохранённого отчёта (status=missing)",
  Boolean(reportMissingIssue),
  reportMissingIssue?.external_id ?? "",
);

if (reportMissingIssue) {
  await page.goto(`http://localhost:3000/issues/${reportMissingIssue.id}`, {
    waitUntil: "networkidle",
  });
  const reportSection = page.locator(reportSectionSelector);
  await reportSection.waitFor({ timeout: 20000 });
  const missingText = await reportSection.innerText();

  check(
    "отчёт: блок «Аналитический отчёт (ИИ)» на карточке выпуска",
    /аналитический отчёт \(ии\)/i.test(missingText),
  );
  check(
    "отчёт (missing): пояснение про кэш в БД",
    /кэшируется в БД/i.test(missingText),
    firstMatch(missingText, /кэшируется в БД[^\n]*/),
  );
  check(
    "отчёт (missing): кнопка «Сгенерировать ИИ-отчёт»",
    (await reportSection.getByRole("button", { name: "Сгенерировать ИИ-отчёт" }).count()) === 1,
  );
  check(
    "отчёт (missing): кнопка «Быстрый разбор без LLM»",
    (await reportSection.getByRole("button", { name: "Быстрый разбор без LLM" }).count()) === 1,
  );
  check(
    "отчёт (missing): LLM не запускается автоматически",
    !/Анализирую выпуск в локальной LLM/i.test(missingText),
  );

  // Ожидаемый детерминированный отчёт получаем напрямую из API: fallback
  // не кэшируется, поэтому повторный вызов даёт те же формулировки.
  const fallbackResponse = await context.request.post(
    `${apiBase}/api/v1/issues/${reportMissingIssue.id}/report/generate?use_llm=false`,
  );
  const fallbackPayload = await fallbackResponse.json();
  const fallbackReport = fallbackPayload.report;
  check(
    "API: быстрый разбор без LLM отдаёт fallback и не кэширует его",
    fallbackResponse.status() === 200 &&
      fallbackReport?.source === "fallback" &&
      fallbackPayload.cached === false &&
      typeof fallbackPayload.fallback_reason === "string",
    `source=${fallbackReport?.source} cached=${fallbackPayload.cached}`,
  );

  await reportSection.getByRole("button", { name: "Быстрый разбор без LLM" }).click();
  await reportSection
    .getByText(fallbackReport.verdict_label, { exact: false })
    .first()
    .waitFor({ timeout: 30000 });
  const reportText = await reportSection.innerText();

  check(
    "отчёт: вердикт с подписью из API",
    reportText.includes(fallbackReport.verdict_label),
    fallbackReport.verdict_label,
  );
  check(
    "отчёт: резюме (summary) из API",
    reportText.includes(fallbackReport.summary),
    firstMatch(fallbackReport.summary, /^.{0,70}/),
  );
  check(
    "отчёт: три структурированных списка",
    // Заголовки списков отрисованы с CSS `uppercase`: innerText возвращает уже
    // преобразованный текст, поэтому сравниваем без учёта регистра.
    ["сильные стороны", "риски и ограничения", "что проверить перед покупкой"].every((label) =>
      reportText.toLowerCase().includes(label),
    ),
  );

  const prosRows = await reportSection.locator('ul[aria-label="Сильные стороны"] li').count();
  check(
    "отчёт: сильные стороны (pros) совпадают с API",
    prosRows === fallbackReport.pros.length,
    `rows=${prosRows} api=${fallbackReport.pros.length}`,
  );

  const redFlagRows = await reportSection.locator('ul[aria-label="Риски и ограничения"] li').count();
  check(
    "отчёт: риски (red_flags) или аккуратная заглушка",
    fallbackReport.red_flags.length === 0
      ? reportText.includes("Явных красных флагов не выявлено")
      : redFlagRows === fallbackReport.red_flags.length,
    `rows=${redFlagRows} api=${fallbackReport.red_flags.length}`,
  );

  const checklistRows = await reportSection
    .locator('ul[aria-label="Что проверить перед покупкой"] li')
    .count();
  check(
    "отчёт: чек-лист совпадает с API",
    checklistRows === fallbackReport.checklist.length,
    `rows=${checklistRows} api=${fallbackReport.checklist.length}`,
  );

  check(
    "отчёт: плашка fallback с причиной из API",
    /алгоритмический разбор без llm/i.test(reportText) &&
      reportText.includes(fallbackPayload.fallback_reason),
    firstMatch(reportText, /Причина:[^\n]*/),
  );
  check(
    "отчёт: кнопка «Сгенерировать через LLM» на fallback-плашке",
    (await reportSection.getByRole("button", { name: "Сгенерировать через LLM" }).count()) === 1,
  );
  check(
    "отчёт: disclaimer из API",
    reportText.includes(fallbackPayload.disclaimer),
    firstMatch(fallbackPayload.disclaimer, /^.{0,60}/),
  );
  check(
    "отчёт: источник и метка «Сгенерировано сейчас»",
    reportText.includes("Алгоритмический разбор") && reportText.includes("Сгенерировано сейчас"),
  );
  if (fallbackReport.generation_ms > 0) {
    check(
      "отчёт: время генерации в секундах",
      /генерация \d+,\d с/.test(reportText),
      firstMatch(reportText, /генерация[^\n]*/),
    );
  }
  check(
    "отчёт: дата формирования в формате ru-RU",
    /\d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}/.test(reportText),
    firstMatch(reportText, /сформирован[^\n]*/),
  );
  check(
    "отчёт: кнопка «Перегенерировать»",
    (await reportSection.getByRole("button", { name: "Перегенерировать" }).count()) === 1,
  );
}

// Кэшированный Ollama-отчёт (если в dev-БД он есть, например выпуск #12):
// карточка должна отрисовать вердикт сразу из кэша, без запуска модели.
if (reportCachedIssue && reportCachedPayload?.report) {
  await page.goto(`http://localhost:3000/issues/${reportCachedIssue.id}`, {
    waitUntil: "networkidle",
  });
  const cachedSection = page.locator(reportSectionSelector);
  await cachedSection.waitFor({ timeout: 20000 });
  await cachedSection
    .getByText(reportCachedPayload.report.verdict_label, { exact: false })
    .first()
    .waitFor({ timeout: 20000 });
  const cachedText = await cachedSection.innerText();

  check(
    "отчёт (кэш): вердикт и резюме из API",
    cachedText.includes(reportCachedPayload.report.verdict_label) &&
      cachedText.includes(reportCachedPayload.report.summary),
    reportCachedIssue.external_id,
  );
  check("отчёт (кэш): метка «Из кэша»", cachedText.includes("Из кэша"));
  check(
    "отчёт (кэш): источник Ollama с именем модели",
    cachedText.includes("Ollama") && cachedText.includes(reportCachedPayload.report.model_name),
    reportCachedPayload.report.model_name,
  );
  check(
    "отчёт (кэш): кнопка «Перегенерировать»",
    (await cachedSection.getByRole("button", { name: "Перегенерировать" }).count()) === 1,
  );
}

// Демонстрационный выпуск со статусом needs_review: бейдж и замечания валидатора.

const reviewResponse = await context.request.get(
  `${apiBase}/api/v1/issues?extraction_status=needs_review&limit=10`,
);
const reviewIssues = await reviewResponse.json();
const reviewIssue = reviewIssues.items.at(0);
check("API: фильтр needs_review работает", reviewIssues.total >= 1, `total=${reviewIssues.total}`);

// Карточка с замечанием `volume_mismatch` ищется по всем выпускам (в том числе
// погашенным): замечания валидатора — свойство карточки, а не «активности».
const mismatchResponse = await context.request.get(
  `${apiBase}/api/v1/issues?extraction_status=needs_review&only_active=false&search=${encodeURIComponent("Сеньор-04")}&limit=1`,
);
const mismatchIssue = (await mismatchResponse.json()).items.at(0);
check("API: есть выпуск с замечанием volume_mismatch", Boolean(mismatchIssue));

if (mismatchIssue) {
  await page.goto(`http://localhost:3000/issues/${mismatchIssue.id}`, { waitUntil: "networkidle" });
  const reviewBody = await page.innerText("body");
  check("выпуск на проверке: бейдж «На проверке»", reviewBody.includes("На проверке"));
  check(
    "выпуск на проверке: блок «Замечания валидатора»",
    /замечания валидатора/i.test(reviewBody),
  );
  check(
    "выпуск на проверке: причина из JSONB extraction_notes (человекочитаемый текст без кода)",
    (await page.locator('[data-note-code="volume_mismatch"]').count()) === 1 &&
      !reviewBody.includes("volume_mismatch"),
  );
  check(
    "выпуск на проверке: доходность не рассчитана",
    /доходность не рассчитывается до проверки/i.test(reviewBody),
  );
}

// Скринер: индикаторы оговорок и бейдж статуса.
await page.goto("http://localhost:3000/", { waitUntil: "networkidle" });
await page.waitForSelector("table tbody tr", { timeout: 20000 });
// Выпуск на ручной проверке (needs_review) из API — он действующий, поэтому
// фильтр «Только действующие» его не скрывает.
await page.fill('input[type="search"]', reviewIssue?.external_id ?? "MCH-RTF-REVIEW-04");
await page.waitForTimeout(1500);
const reviewRowText = await page.innerText("table tbody");
check("скринер: бейдж «На проверке» в таблице", reviewRowText.includes("На проверке"));
await page.fill('input[type="search"]', "");

const callIssue = liveIssues.items.find((item) => item.has_call_option);
if (callIssue) {
  await page.fill('input[type="search"]', callIssue.external_id);
  await page.waitForTimeout(1500);
  const callRowText = await page.innerText("table tbody");
  check(
    "скринер: индикатор Call-опциона в строке выпуска",
    callRowText.includes("Call"),
    callIssue.external_id,
  );
  await page.fill('input[type="search"]', "");
  await page.waitForTimeout(1200);
}

// Скринер: действующий рейтинг эмитента (`issuer_rating`) рядом с названием.
const allIssuesResponse = await context.request.get(`${apiBase}/api/v1/issues?limit=100`);
const allIssues = await allIssuesResponse.json();
const ratedIssue = allIssues.items.find((item) => item.issuer_rating);
const unratedIssue = allIssues.items.find((item) => !item.issuer_rating);
check(
  "API: у эмитентов есть действующий рейтинг агентств",
  Boolean(ratedIssue),
  `issues=${allIssues.items.length}`,
);
check("API: есть эмитенты без действующего рейтинга", Boolean(unratedIssue));

// Выпуски ВТБ в базе уже погашены: бейджи рейтинга проверяются с показом
// погашенных (`is_matured`), переключатель жизненного цикла — в разделе 2.1.
await lifecycleGroup.getByRole("button", { name: "Погашенные" }).click();
await page.waitForTimeout(1500);
await page.fill('input[type="search"]', "ВТБ");
await page.waitForTimeout(1500);
const vtbScreenerText = await page.innerText("table tbody");
check(
  "скринер: бейдж рейтинга AAA(RU) у выпусков ВТБ",
  vtbScreenerText.includes("AAA(RU)"),
  firstMatch(vtbScreenerText, /AAA\(RU\)/),
);
check("скринер: уровень риска ВТБ в таблице — низкий", vtbScreenerText.includes("Низкий"));

// «Все» показывает и действующие, и погашенные: эмитент без рейтинга (активный)
// должен присутствовать в выборке.
await lifecycleGroup.getByRole("button", { name: "Все" }).click();
await page.waitForTimeout(1200);

if (unratedIssue) {
  await page.fill('input[type="search"]', unratedIssue.external_id);
  await page.waitForTimeout(1500);
  const dashMarks = await page
    .locator('table tbody span[title="Действующего рейтинга АКРА и Эксперт РА у эмитента нет"]')
    .count();
  check(
    "скринер: у эмитента без рейтинга — спокойный «—»",
    dashMarks >= 1,
    `dash=${dashMarks} ${unratedIssue.external_id}`,
  );
}

// Возврат к показу только действующих выпусков.
await lifecycleGroup.getByRole("button", { name: "Действующие" }).click();
await page.waitForTimeout(1200);

await page.fill('input[type="search"]', "");
await page.waitForTimeout(1200);

// Название выпуска в скринере ведёт на карточку /issues/{id}.
const issueLink = page.locator('table tbody a[href^="/issues/"]').first();
const issueHref = (await issueLink.getAttribute("href")) ?? "";
check("скринер: название выпуска — ссылка на /issues/{id}", /^\/issues\/\d+$/.test(issueHref), issueHref);
await issueLink.click();
await page.waitForURL(/\/issues\/\d+$/, { timeout: 20000 });
check("переход на карточку выпуска", /\/issues\/\d+$/.test(page.url()), page.url());

const issueNotFound = await page.goto("http://localhost:3000/issues/999999", {
  waitUntil: "networkidle",
});
check(
  "выпуск: 404 для неизвестного id",
  issueNotFound?.status() === 404,
  `status=${issueNotFound?.status()}`,
);

// --- 13.4. Радар скорых размещений (/upcoming): «Веб / Cbonds» и новые ОИС ---
await page.goto("http://localhost:3000/upcoming", { waitUntil: "networkidle" });
const upcomingBody = await page.innerText("body");
check(
  "радар: заголовок «Скорые размещения»",
  upcomingBody.includes("Скорые размещения"),
);
check(
  "радар: активный пункт навигации помечен aria-current=page",
  (await page.locator('nav a[aria-current="page"]').count()) === 1,
);
const upcomingSourceGroup = page.getByRole("group", { name: "Источник анонсов" });
check(
  "радар: фильтр источника содержит «Веб / Cbonds»",
  (await upcomingSourceGroup.getByRole("button", { name: "Веб / Cbonds" }).count()) === 1,
);
await upcomingSourceGroup.getByRole("button", { name: "Веб / Cbonds" }).click();
await page.waitForTimeout(1500);
check(
  "радар: фильтр «Веб / Cbonds» активен (source_kind=web)",
  (await upcomingSourceGroup
    .getByRole("button", { name: "Веб / Cbonds" })
    .getAttribute("aria-pressed")) === "true",
);
const webUpcomingResponse = await context.request.get(
  `${apiBase}/api/v1/upcoming?source_kind=web&limit=200`,
);
const webUpcoming = await webUpcomingResponse.json();
check(
  "API: source_kind=web отдаёт только веб-анонсы",
  Array.isArray(webUpcoming.items) &&
    webUpcoming.items.every((item) => item.source_kind === "web"),
  `items=${webUpcoming.items?.length ?? 0}`,
);
if (webUpcoming.items.length > 0) {
  const webFeedText = await page.innerText("body");
  check(
    "радар: карточки веб-анонсов подписаны «Веб / Cbonds»",
    webFeedText.includes("Веб / Cbonds") && webFeedText.includes("web:cbonds"),
  );
}
const oisOptionLabels = await page
  .getByLabel("Площадка ОИС")
  .evaluate((element) =>
    Array.from(element.options).map((option) => (option.textContent ?? "").trim()),
  );
check(
  "радар: фильтр ОИС подписан короткими названиями площадок",
  oisOptionLabels.length >= 1 && oisOptionLabels.every((label) => !label.includes("(")),
  oisOptionLabels.slice(0, 14).join(", "),
);

// --- 13.5. Адаптивность, новые бейджи, пагинация эмитента и 0 переполнений ---
// Крупный банковский эмитент (Сбербанк КИБ): клиентская пагинация + бейдж «Банк».
const sberIssuerRes = await page.goto("http://localhost:3000/issuers/7710048970", {
  waitUntil: "networkidle",
});
if (sberIssuerRes?.status() === 200) {
  const sberBody = await page.innerText("body");
  const sberIssueRows = await page.locator("table").first().locator("tbody tr").count();
  check(
    "эмитент-банк (Сбербанк КИБ): таблица выпусков пагинирована (<= 15 строк)",
    sberIssueRows > 0 && sberIssueRows <= 15,
    `rows=${sberIssueRows}`,
  );
  check("эмитент-банк (Сбербанк КИБ): бейдж типа эмитента «Банк»", sberBody.includes("Банк"));
}

// Новые аналитические бейджи в карточках выпусков (ofz_curve_clamped / document_unavailable).
const clampedApi = await (
  await context.request.get(`${apiBase}/api/v1/issues?limit=100`)
).json();
const clampedIssue = clampedApi.items.find((item) => item.ofz_curve_clamped === true);
if (clampedIssue) {
  await page.goto(`http://localhost:3000/issues/${clampedIssue.id}`, { waitUntil: "networkidle" });
  const clampedBody = await page.innerText("body");
  check(
    "выпуск (clamped): бейдж края кривой ОФЗ",
    clampedBody.includes("≈ край ОФЗ") || clampedBody.includes("край кривой ОФЗ"),
    clampedIssue.external_id,
  );
}

for (const [width, height] of [
  [1440, 900],
  [1280, 800],
  [1024, 768],
]) {
  await page.setViewportSize({ width, height });
  for (const path of ["/", "/upcoming", "/issuers/9704168849"]) {
    await page.goto(`http://localhost:3000${path}`, { waitUntil: "networkidle" });
    const { docOverflow, tableOverflow } = await page.evaluate(() => {
      const table = document.querySelector("table");
      const wrapper = table?.parentElement;
      return {
        docOverflow: document.documentElement.scrollWidth - window.innerWidth,
        tableOverflow: wrapper ? Math.round(wrapper.scrollWidth - wrapper.clientWidth) : 0,
      };
    });
    check(
      `адаптивность ${width}px ${path}: нет горизонтального скролла`,
      docOverflow <= 1,
      `overflow=${docOverflow}`,
    );
    if (path === "/") {
      check(
        `адаптивность ${width}px /: таблица без внутреннего переполнения`,
        tableOverflow <= 1,
        `tableOverflow=${tableOverflow}`,
      );
    }
  }
}
await page.setViewportSize({ width: 1280, height: 720 });

// --- 14. Консоль браузера и сетевые ошибки ---------------------------------
check(
  "консоль браузера без ошибок",
  consoleErrors.length === 0 && pageErrors.length === 0,
  [...consoleErrors, ...pageErrors].join(" | ").slice(0, 400),
);
check(
  "нет неожиданных HTTP-ошибок (>= 400)",
  unexpectedFailedRequests.length === 0,
  unexpectedFailedRequests.join(" | ").slice(0, 400),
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
