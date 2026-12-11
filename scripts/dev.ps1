<#
.SYNOPSIS
    Единая точка входа для разработки DFA Analyzer (Windows / PowerShell).

.DESCRIPTION
    Обёртка над uv / docker compose / npm. Все команды идемпотентны и запускаются
    из любого места: скрипт сам поднимается в корень репозитория.

.PARAMETER Command
    infra    — поднять PostgreSQL 16 + Redis 7 и дождаться healthy
    migrate  — применить миграции Alembic и проверить отсутствие дрейфа
    seed     — залить демо-данные (идемпотентно)
    sync-market — синхронизация ЦБ РФ → MOEX ISS → пересчёт метрик
    sync-ois — живые каталоги ОИС (Токеон, ЦФА Хаб, СПБ Биржа, ВТБ, Атомайз,
               Банк Уралсиб, ВТБ Капитал Трейдинг, Лайтхаус, МРЦ, Мадригал ОИС)
               + PDF решений + ИНН + метрики (-Source mrz,madrigal — выбранные)
    sync-issuers — ИНН по ОГРН + годовая бухотчётность ФНС (ГИР БО) в issuer_financials
    sync-ratings — кредитные рейтинги АКРА и Эксперт РА в issuer_ratings
               (-Source acra,raexpert — выбранные агентства, -Limit 15)
    extract-pdfs — разбор PDF «Решений о выпуске» (PyMuPDF, локально) + метрики
    recompute — пересчёт метрик выпусков и рисков эмитентов без сетевых запросов
    backend  — запустить API (uvicorn --reload) на BACKEND_PORT
    frontend — запустить Next.js dev на FRONTEND_PORT
    gen-api  — экспортировать openapi.json и сгенерировать типы TS
    check    — ruff + mypy + pytest + tsc --noEmit + eslint (+ next build с -WithBuild)
    test     — только pytest (с аргументами через -TestArgs)
    lint     — ruff check + eslint
    format   — ruff format + autofix
    reset    — удалить данные, поднять инфраструктуру, мигрировать и засидить
    status   — состояние контейнеров, портов и количество строк в таблицах
    help     — справка

.EXAMPLE
    ./scripts/dev.ps1 infra
    ./scripts/dev.ps1 sync-market
    ./scripts/dev.ps1 sync-ois -Limit 15
    ./scripts/dev.ps1 sync-ois -Source spbexchange,vtb -Limit 15
    ./scripts/dev.ps1 sync-ois -Source uralsib,vtbcapital,lighthouse -Limit 15
    ./scripts/dev.ps1 sync-issuers -Limit 0
    ./scripts/dev.ps1 sync-ratings -Limit 0
    ./scripts/dev.ps1 sync-ratings -Source acra -Limit 15
    ./scripts/dev.ps1 extract-pdfs -Limit 0
    ./scripts/dev.ps1 check -WithBuild
    ./scripts/dev.ps1 test -TestArgs "tests/unit/test_xirr.py -q"
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet(
        'infra', 'migrate', 'seed', 'sync-market', 'sync-ois', 'sync-issuers', 'sync-ratings',
        'extract-pdfs',
        'recompute', 'backend', 'frontend', 'gen-api', 'check', 'test', 'lint', 'format',
        'reset', 'status', 'help'
    )]
    [string]$Command = 'help',

    [switch]$WithBuild,
    [string]$TestArgs = '',
    #: Сколько свежих выпусков забирать с каждой площадки ОИС (0 — без лимита);
    #: для sync-issuers — сколько эмитентов загружать из ГИР БО.
    [int]$Limit = 15,
    #: sync-ois: слаги площадок через запятую (tokeon,cfahub,spbexchange,vtb,
    #: atomyze,uralsib,vtbcapital,lighthouse,mrz,madrigal); пусто — все подключённые.
    #: Принимает и список: -Source uralsib,vtbcapital,lighthouse
    [string[]]$Source = @(),
    #: extract-pdfs: разбирать все выпуски с PDF, а не только новые и needs_extraction.
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$RepoRoot = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $RepoRoot 'backend'
$FrontendDir = Join-Path $RepoRoot 'frontend'
$EnvFile = Join-Path $RepoRoot '.env'
$EnvExample = Join-Path $RepoRoot '.env.example'

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Write-Ok {
    param([string]$Message)
    Write-Host "    [ok] $Message" -ForegroundColor Green
}

function Assert-Command {
    param([string]$Name, [string]$Hint)
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Не найдена команда '$Name'. $Hint"
    }
}

function Invoke-Checked {
    param([string]$Title, [scriptblock]$Action)
    Write-Step $Title
    & $Action
    if ($LASTEXITCODE -ne 0) {
        throw "Шаг '$Title' завершился с кодом $LASTEXITCODE"
    }
}

function Ensure-EnvFile {
    if (-not (Test-Path $EnvFile)) {
        Copy-Item $EnvExample $EnvFile
        Write-Ok "создан .env из .env.example"
    }
}

function Import-DotEnv {
    <# Загружает .env в переменные окружения текущего процесса. #>
    if (-not (Test-Path $EnvFile)) { return }
    Get-Content $EnvFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -eq '' -or $line.StartsWith('#')) { return }
        $index = $line.IndexOf('=')
        if ($index -lt 1) { return }
        $key = $line.Substring(0, $index).Trim()
        $value = $line.Substring($index + 1).Trim()
        [System.Environment]::SetEnvironmentVariable($key, $value, 'Process')
    }
}

function Wait-Healthy {
    param([string]$Container, [int]$TimeoutSeconds = 90)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $status = (docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' $Container 2>$null)
        if ($status -eq 'healthy' -or $status -eq 'running') {
            Write-Ok "$Container -> $status"
            return
        }
        Start-Sleep -Seconds 2
    }
    throw "Контейнер $Container не стал healthy за $TimeoutSeconds секунд"
}

function Invoke-Infra {
    Ensure-EnvFile
    Import-DotEnv
    Assert-Command 'docker' 'Установите Docker Desktop.'
    Invoke-Checked 'Запуск PostgreSQL 16 и Redis 7' { docker compose up -d }
    Wait-Healthy 'dfa_postgres'
    Wait-Healthy 'dfa_redis'
}

function Invoke-Migrate {
    Import-DotEnv
    Invoke-Checked 'Применение миграций Alembic' {
        Push-Location $BackendDir
        try { uv run alembic upgrade head } finally { Pop-Location }
    }
    Invoke-Checked 'Проверка дрейфа моделей и БД (alembic check)' {
        Push-Location $BackendDir
        try { uv run alembic check } finally { Pop-Location }
    }
}

function Invoke-Seed {
    Import-DotEnv
    Invoke-Checked 'Идемпотентный seed демо-данных' {
        Push-Location $BackendDir
        try { uv run python -m scripts.seed } finally { Pop-Location }
    }
}

function Invoke-SyncMarket {
    Import-DotEnv
    Invoke-Checked 'Синхронизация рыночных данных (ЦБ РФ → MOEX ISS → метрики)' {
        Push-Location $BackendDir
        try { uv run python -m scripts.sync_market } finally { Pop-Location }
    }
}

function Invoke-SyncOis {
    Import-DotEnv
    $sourceArg = ''
    $hint = 'все площадки'
    if ($Source.Count -gt 0) {
        $slugs = ($Source -join ',')
        $sourceArg = " --source $slugs"
        $hint = $slugs
    }
    Invoke-Checked "Синхронизация каталогов ОИС ($hint, limit=$Limit, 0 = без лимита)" {
        Push-Location $BackendDir
        try { Invoke-Expression "uv run python -m scripts.sync_ois --limit $Limit$sourceArg" } finally { Pop-Location }
    }
}

function Invoke-SyncIssuers {
    Import-DotEnv
    Invoke-Checked "Синхронизация эмитентов и бухотчётности ГИР БО (limit=$Limit, 0 = все эмитенты)" {
        Push-Location $BackendDir
        try { uv run python -m scripts.sync_issuers --limit $Limit } finally { Pop-Location }
    }
}

function Invoke-SyncRatings {
    Import-DotEnv
    $sourceArg = ''
    $hint = 'АКРА + Эксперт РА'
    if ($Source.Count -gt 0) {
        $slugs = ($Source -join ',')
        $sourceArg = " --source $slugs"
        $hint = $slugs
    }
    Invoke-Checked "Синхронизация кредитных рейтингов ($hint, limit=$Limit, 0 = все эмитенты)" {
        Push-Location $BackendDir
        try { Invoke-Expression "uv run python -m scripts.sync_ratings --limit $Limit$sourceArg" } finally { Pop-Location }
    }
}

function Invoke-ExtractPdfs {
    Import-DotEnv
    $forceArg = if ($Force) { ' --force' } else { '' }
    $sourceArg = ''
    $hint = 'все выпуски с документом'
    if ($Source.Count -gt 0) {
        $slugs = ($Source -join ',')
        $sourceArg = " --source $slugs"
        $hint = $slugs
    }
    Invoke-Checked "Разбор PDF «Решений о выпуске» ($hint, limit=$Limit, force=$([bool]$Force))" {
        Push-Location $BackendDir
        try { Invoke-Expression "uv run python -m scripts.extract_pdfs --limit $Limit$forceArg$sourceArg" } finally { Pop-Location }
    }
}

function Invoke-Recompute {
    Import-DotEnv
    Invoke-Checked 'Пересчёт метрик выпусков и рисков эмитентов (без сети)' {
        Push-Location $BackendDir
        try { uv run python -m scripts.recompute } finally { Pop-Location }
    }
}

function Invoke-Backend {
    Import-DotEnv
    $port = if ($env:BACKEND_PORT) { $env:BACKEND_PORT } else { '8000' }
    $host_ = if ($env:BACKEND_HOST) { $env:BACKEND_HOST } else { '127.0.0.1' }
    Write-Step "API: http://$host_`:$port  (Swagger: /docs)"
    Push-Location $BackendDir
    try { uv run uvicorn api.main:app --reload --host $host_ --port $port } finally { Pop-Location }
}

function Invoke-Frontend {
    Import-DotEnv
    $port = if ($env:FRONTEND_PORT) { $env:FRONTEND_PORT } else { '3000' }
    if (-not (Test-Path (Join-Path $FrontendDir 'node_modules'))) {
        Invoke-Checked 'Установка npm-зависимостей' {
            Push-Location $FrontendDir
            try { npm install } finally { Pop-Location }
        }
    }
    Write-Step "Frontend: http://localhost:$port"
    Push-Location $FrontendDir
    try { npm run dev -- --port $port } finally { Pop-Location }
}

function Invoke-GenApi {
    Invoke-Checked 'Экспорт OpenAPI-схемы' {
        Push-Location $BackendDir
        try { uv run python -m scripts.export_openapi } finally { Pop-Location }
    }
    Invoke-Checked 'Генерация TypeScript-типов из OpenAPI' {
        Push-Location $FrontendDir
        try { npm run gen:api } finally { Pop-Location }
    }
}

function Invoke-Lint {
    Invoke-Checked 'ruff check (backend)' {
        Push-Location $BackendDir
        try { uv run ruff check . } finally { Pop-Location }
    }
    Invoke-Checked 'eslint (frontend)' {
        Push-Location $FrontendDir
        try { npm run lint } finally { Pop-Location }
    }
}

function Invoke-Tests {
    $suffix = if ($TestArgs) { " $TestArgs" } else { '' }
    Invoke-Checked "pytest$suffix" {
        Push-Location $BackendDir
        try { Invoke-Expression "uv run pytest$suffix" } finally { Pop-Location }
    }
}

function Invoke-Format {
    Invoke-Checked 'ruff format + autofix (backend)' {
        Push-Location $BackendDir
        try {
            uv run ruff format .
            uv run ruff check . --fix
        } finally { Pop-Location }
    }
}

function Invoke-CheckAll {
    Invoke-Checked 'ruff check' {
        Push-Location $BackendDir
        try { uv run ruff check . } finally { Pop-Location }
    }
    Invoke-Checked 'ruff format --check' {
        Push-Location $BackendDir
        try { uv run ruff format --check . } finally { Pop-Location }
    }
    Invoke-Checked 'mypy src tests (strict)' {
        Push-Location $BackendDir
        try { uv run mypy src tests } finally { Pop-Location }
    }
    Invoke-Tests
    Invoke-Checked 'tsc --noEmit (frontend)' {
        Push-Location $FrontendDir
        try { npm run typecheck } finally { Pop-Location }
    }
    Invoke-Checked 'eslint (frontend)' {
        Push-Location $FrontendDir
        try { npm run lint } finally { Pop-Location }
    }
    if ($WithBuild) {
        Invoke-Checked 'next build' {
            Push-Location $FrontendDir
            try { npm run build } finally { Pop-Location }
        }
    }
    Write-Host ""
    Write-Host "Все проверки пройдены." -ForegroundColor Green
}

function Invoke-Reset {
    Ensure-EnvFile
    Import-DotEnv
    Assert-Command 'docker' 'Установите Docker Desktop.'
    Write-Step 'Удаление контейнеров и томов (данные будут потеряны)'
    docker compose down -v
    Invoke-Infra
    Invoke-Migrate
    Invoke-Seed
    Write-Ok 'окружение пересоздано с нуля'
}

function Get-EnvOrDefault {
    <# Значение переменной окружения процесса или значение по умолчанию. #>
    param([string]$Name, [string]$Default)
    $value = [System.Environment]::GetEnvironmentVariable($Name, 'Process')
    if ([string]::IsNullOrWhiteSpace($value)) { return $Default }
    return $value
}

function Invoke-Status {
    Import-DotEnv
    Write-Step 'Контейнеры'
    docker compose ps --format 'table {{.Name}}\t{{.Image}}\t{{.Status}}'
    Write-Step 'Порты'
    $backendPort = Get-EnvOrDefault 'BACKEND_PORT' '8000'
    $frontendPort = Get-EnvOrDefault 'FRONTEND_PORT' '3000'
    $postgresPort = Get-EnvOrDefault 'POSTGRES_PORT' '5432'
    $redisPort = Get-EnvOrDefault 'REDIS_PORT' '6379'
    @(
        @{ Name = 'API'; Url = "http://127.0.0.1:$backendPort/health/ready" },
        @{ Name = 'Swagger'; Url = "http://127.0.0.1:$backendPort/docs" },
        @{ Name = 'Frontend'; Url = "http://localhost:$frontendPort" },
        @{ Name = 'Postgres'; Url = "localhost:$postgresPort" },
        @{ Name = 'Redis'; Url = "localhost:$redisPort" }
    ) | ForEach-Object { Write-Host ("    {0,-10} {1}" -f $_.Name, $_.Url) }
    Write-Step 'Данные'
    docker exec dfa_postgres psql -U postgres -d dfa_analyzer -c "select (select count(*) from issuers) as issuers, (select count(*) from dfa_issues) as issues, (select count(*) from cashflows) as cashflows, (select count(*) from moex_bonds) as moex_bonds, (select count(*) from raw_documents) as raw_documents;"
    docker exec dfa_postgres psql -U postgres -d dfa_analyzer -c "select (select count(*) from cbr_key_rates) as key_rates, (select count(*) from ofz_yield_curve) as ofz_points, (select count(*) from issue_metrics) as issue_metrics, (select count(*) from sync_runs) as sync_runs;"
    docker exec dfa_postgres psql -U postgres -d dfa_analyzer -c "select (select count(*) from dfa_issues where not is_demo) as live_issues, (select count(*) from dfa_issues where is_demo) as demo_issues, (select count(*) from dfa_issues where extraction_status = 'needs_extraction') as needs_extraction, (select count(*) from dfa_issues where extraction_status = 'needs_review') as needs_review, (select count(*) from dfa_issues where document_raw_id is not null) as with_pdf;"
    docker exec dfa_postgres psql -U postgres -d dfa_analyzer -c "select (select count(*) from dfa_issues where extraction_status = 'complete') as complete_issues, (select count(*) from dfa_issues where extracted_at is not null) as pdf_extracted, (select count(*) from dfa_issues where has_call_option) as call_option, (select count(*) from dfa_issues where has_put_option) as put_option, (select count(*) from dfa_issues where has_collateral) as collateral;"
}

function Show-Help {
    @"
DFA Analyzer — команды разработки

  ./scripts/dev.ps1 infra       поднять PostgreSQL 16 + Redis 7 (healthcheck)
  ./scripts/dev.ps1 migrate     alembic upgrade head + проверка дрейфа
  ./scripts/dev.ps1 seed        демо-данные (идемпотентно)
  ./scripts/dev.ps1 sync-market ЦБ РФ + MOEX ISS -> пересчёт метрик
  ./scripts/dev.ps1 sync-ois    каталоги ОИС + PDF решений + ИНН + метрики
                                (-Limit 15 по умолчанию, 0 = без лимита)
                                (-Source spbexchange,vtb,atomyze,uralsib,
                                 vtbcapital,lighthouse — только эти площадки)
  ./scripts/dev.ps1 sync-issuers  ИНН по ОГРН + годовая БФО ФНС (ГИР БО)
                                (-Limit 15 по умолчанию, 0 = все эмитенты)
  ./scripts/dev.ps1 sync-ratings  кредитные рейтинги АКРА и Эксперт РА -> issuer_ratings
                                (-Limit 15 по умолчанию, 0 = все эмитенты)
                                (-Source acra,raexpert — только эти агентства)
  ./scripts/dev.ps1 extract-pdfs  разбор PDF решений (PyMuPDF, офлайн) + метрики
                                (-Limit 0 = все, -Force = переразобрать всё)
  ./scripts/dev.ps1 recompute   пересчёт метрик и рисков эмитентов (без сети)
  ./scripts/dev.ps1 backend     API на http://127.0.0.1:8000 (+ /docs)
  ./scripts/dev.ps1 frontend    Next.js на http://localhost:3000
  ./scripts/dev.ps1 gen-api     openapi.json -> frontend/src/api/generated
  ./scripts/dev.ps1 check       ruff + mypy + pytest + tsc + eslint
  ./scripts/dev.ps1 check -WithBuild   то же + next build
  ./scripts/dev.ps1 test -TestArgs "tests/unit/test_xirr.py -q"
  ./scripts/dev.ps1 lint        ruff check + eslint
  ./scripts/dev.ps1 format      ruff format + autofix
  ./scripts/dev.ps1 reset       удалить данные и пересоздать окружение
  ./scripts/dev.ps1 status      контейнеры, порты, количество строк

Первый запуск: Copy-Item .env.example .env; ./scripts/dev.ps1 infra
"@ | Write-Host
}

switch ($Command) {
    'infra' { Invoke-Infra }
    'migrate' { Invoke-Migrate }
    'seed' { Invoke-Seed }
    'sync-market' { Invoke-SyncMarket }
    'sync-ois' { Invoke-SyncOis }
    'sync-issuers' { Invoke-SyncIssuers }
    'sync-ratings' { Invoke-SyncRatings }
    'extract-pdfs' { Invoke-ExtractPdfs }
    'recompute' { Invoke-Recompute }
    'backend' { Invoke-Backend }
    'frontend' { Invoke-Frontend }
    'gen-api' { Invoke-GenApi }
    'check' { Invoke-CheckAll }
    'test' { Invoke-Tests }
    'lint' { Invoke-Lint }
    'format' { Invoke-Format }
    'reset' { Invoke-Reset }
    'status' { Invoke-Status }
    default { Show-Help }
}
