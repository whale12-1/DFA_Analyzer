"""Экспорт OpenAPI-схемы в `backend/openapi.json`.

Схема — контракт API и единственный источник правды для клиентов
(Next.js/TypeScript, будущий Flutter/Dart). Запуск:

    uv run python -m scripts.export_openapi
    uv run python -m scripts.export_openapi --output ../frontend/openapi.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from api.main import create_app
from core.config import BACKEND_DIR, get_settings


def export_openapi(output: Path) -> Path:
    """Сгенерировать openapi.json и записать его на диск."""
    app = create_app(get_settings())
    schema = app.openapi()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return output


def main() -> None:
    """CLI-обёртка."""
    parser = argparse.ArgumentParser(description="Экспорт OpenAPI-схемы DFA Analyzer")
    parser.add_argument(
        "--output",
        type=Path,
        default=BACKEND_DIR / "openapi.json",
        help="Путь к выходному файлу (по умолчанию backend/openapi.json)",
    )
    args = parser.parse_args()
    path = export_openapi(args.output)
    print(f"OpenAPI записан: {path}")


if __name__ == "__main__":
    main()
