#!/usr/bin/env python3
"""Мониторинг появления нижних мест на pass.rw.by.

Скрипт периодически проверяет маршрут через rw_parser и отправляет
уведомление в ntfy, когда в купе или плацкарте появляются нижние места.

По умолчанию проверка выполняется сразу при запуске, затем каждый час.
Уведомление отправляется только при появлении мест: пока места остаются,
повторных сообщений нет.

Перед запуском задайте Bearer-токен в переменной окружения NTFY_TOKEN.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import date as date_type
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:
    import requests
except ImportError:  # requests нужен только для отправки уведомлений
    requests = None  # type: ignore[assignment]

import rw_parser as rp

DEFAULT_STATE_FILE = ".rw_monitor_state.json"
DEFAULT_INTERVAL = "1h"
DEFAULT_TOKEN_ENV = "NTFY_TOKEN"
DEFAULT_TIMEOUT = 30.0

CATEGORY_TYPES = {
    "all": (3, 4),
    "platzcart": (3,),
    "coupe": (4,),
}

logger = logging.getLogger("rw_monitor")


class MonitorError(RuntimeError):
    """Ошибка мониторинга."""


class NotificationError(MonitorError):
    """Не удалось отправить уведомление."""


@dataclass(frozen=True)
class SeatSnapshot:
    """Снимок свободных мест по одной категории одного поезда."""

    train_number: str
    travel_date: str
    from_code: str
    to_code: str
    from_name: str
    to_name: str
    car_type: int
    label: str
    lower: int
    upper: int
    total: int
    source_url: str

    @property
    def key(self) -> str:
        return (
            f"{self.travel_date}|{self.from_code}|{self.to_code}|"
            f"{self.train_number}|{self.car_type}"
        )


class NtfyNotifier:
    """Отправка сообщений в ntfy через requests."""

    def __init__(self, url: str, token: str, timeout: float = 20.0) -> None:
        token = token.strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        if not token:
            raise NotificationError("Пустой Bearer-токен для ntfy.")
        self.url = url
        self.token = token
        self.timeout = timeout

    def send(self, message: str) -> None:
        if requests is None:
            raise NotificationError(
                "Не установлен пакет requests. "
                "Установите его: python3 -m pip install -r requirements.txt"
            )

        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "text/plain; charset=utf-8",
            "User-Agent": "rw-seat-monitor/1.0",
        }
        try:
            response = requests.post(
                self.url,
                data=message.encode("utf-8"),
                headers=headers,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise NotificationError(f"Ошибка запроса к ntfy: {exc}") from exc

        if not 200 <= response.status_code < 300:
            body = (response.text or "").strip().replace("\n", " ")[:300]
            raise NotificationError(
                f"ntfy вернул HTTP {response.status_code}"
                + (f": {body}" if body else "")
            )
        logger.info("Уведомление отправлено в ntfy (HTTP %s).", response.status_code)


def parse_interval(value: str) -> int:
    """Разбирает интервал: 3600, 10s, 30m, 1h."""

    text = str(value).strip().lower()
    match = re.fullmatch(r"(\d+)\s*([smh]?)", text)
    if not match:
        raise argparse.ArgumentTypeError(
            "Интервал должен быть числом секунд или строкой вида 30s, 30m, 1h."
        )
    amount = int(match.group(1))
    unit = match.group(2) or "s"
    multiplier = {"s": 1, "m": 60, "h": 3600}[unit]
    seconds = amount * multiplier
    if seconds < 1:
        raise argparse.ArgumentTypeError("Интервал должен быть больше нуля.")
    return seconds


def format_interval(seconds: int) -> str:
    if seconds % 3600 == 0:
        return f"{seconds // 3600} ч"
    if seconds % 60 == 0:
        return f"{seconds // 60} мин"
    return f"{seconds} с"


def _now_local() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def _format_date(value: str) -> str:
    try:
        return date_type.fromisoformat(value).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return value


def load_state(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Не удалось прочитать файл состояния %s: %s", path, exc)
        return {}
    if not isinstance(data, dict):
        logger.warning("Файл состояния %s имеет неожиданный формат.", path)
        return {}
    checks = data.get("checks")
    if not isinstance(checks, dict):
        return {}
    return checks


def save_state(path: Path, checks: Dict[str, Any]) -> None:
    payload = {
        "version": 1,
        "updated_at": _now_local(),
        "checks": checks,
    }
    try:
        if path.parent and not path.parent.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except OSError as exc:
        logger.error("Не удалось сохранить файл состояния %s: %s", path, exc)


def collect_snapshots(
    result: rp.RouteResult,
    train_filter: Set[str],
    car_types: Sequence[int],
) -> List[SeatSnapshot]:
    """Собирает снимки по всем поездам и выбранным категориям."""

    snapshots: List[SeatSnapshot] = []
    for train in result.trains:
        if train_filter and train.number.casefold() not in train_filter:
            continue
        for car_type in car_types:
            category = train.seats.get(car_type)
            if category is None:
                continue
            snapshots.append(
                SeatSnapshot(
                    train_number=train.number,
                    travel_date=train.travel_date or result.travel_date,
                    from_code=train.from_code or result.from_code,
                    to_code=train.to_code or result.to_code,
                    from_name=train.from_name or result.from_name,
                    to_name=train.to_name or result.to_name,
                    car_type=car_type,
                    label=category.label,
                    lower=category.lower,
                    upper=category.upper,
                    total=category.total,
                    source_url=result.source_url,
                )
            )
    return snapshots


def is_new_availability(
    snapshot: SeatSnapshot,
    checks: Dict[str, Any],
    min_lower: int,
    notify_on_increase: bool = False,
) -> bool:
    """Нужно ли уведомлять о нижних местах в этом снимке."""

    if snapshot.lower < min_lower:
        return False

    previous = checks.get(snapshot.key)
    if not isinstance(previous, dict):
        # Первый запуск: если места уже есть, сообщаем о них.
        return True

    try:
        previous_lower = int(previous.get("lower", 0))
    except (TypeError, ValueError):
        previous_lower = 0

    if previous_lower < min_lower <= snapshot.lower:
        return True
    if notify_on_increase and snapshot.lower > previous_lower:
        return True
    return False


def select_new_snapshots(
    snapshots: Iterable[SeatSnapshot],
    checks: Dict[str, Any],
    min_lower: int,
    notify_on_increase: bool = False,
) -> List[SeatSnapshot]:
    return [
        snapshot
        for snapshot in snapshots
        if is_new_availability(
            snapshot,
            checks,
            min_lower=min_lower,
            notify_on_increase=notify_on_increase,
        )
    ]


def build_message(
    snapshots: Sequence[SeatSnapshot],
    result: rp.RouteResult,
    checked_at: str,
) -> str:
    lines = [
        "Появились свободные нижние места",
        f"{result.from_name} → {result.to_name}, {_format_date(result.travel_date)}",
        "",
    ]
    for snapshot in snapshots:
        lines.append(
            f"• Поезд {snapshot.train_number}, {snapshot.label}: "
            f"нижних {snapshot.lower}, верхних {snapshot.upper}, "
            f"всего {snapshot.total}"
        )
    lines.extend(
        [
            "",
            f"Проверено: {checked_at}",
            result.source_url,
        ]
    )
    return "\n".join(lines)


def update_state(
    checks: Dict[str, Any],
    snapshots: Sequence[SeatSnapshot],
    result: rp.RouteResult,
    checked_at: str,
    notified_keys: Set[str],
    failed_keys: Set[str],
) -> Dict[str, Any]:
    """Обновляет состояние, сохраняя старые значения для неудачных отправок."""

    updated: Dict[str, Any] = {
        key: dict(value) for key, value in checks.items() if isinstance(value, dict)
    }
    current_keys = {snapshot.key for snapshot in snapshots}

    for snapshot in snapshots:
        previous = updated.get(snapshot.key)
        item = dict(previous) if isinstance(previous, dict) else {}
        item.update(
            {
                "train": snapshot.train_number,
                "car_type": snapshot.car_type,
                "label": snapshot.label,
                "lower": snapshot.lower,
                "upper": snapshot.upper,
                "total": snapshot.total,
                "last_check": checked_at,
            }
        )
        if snapshot.key in notified_keys:
            item["last_notified_at"] = checked_at
            item["last_notified_lower"] = snapshot.lower
        updated[snapshot.key] = item

    # Если поезд/категория исчезли из выдачи, фиксируем ноль, чтобы
    # следующее появление мест снова считалось новым.
    prefixes = {
        f"{snapshot.travel_date}|{snapshot.from_code}|{snapshot.to_code}|"
        for snapshot in snapshots
    }
    if not prefixes:
        prefixes = {
            f"{result.travel_date}|{result.from_code}|{result.to_code}|"
        }
    for key, value in updated.items():
        if key in current_keys:
            continue
        if any(key.startswith(prefix) for prefix in prefixes):
            value["lower"] = 0
            value["upper"] = 0
            value["total"] = 0
            value["last_check"] = checked_at

    # Если отправка не удалась, возвращаем прежнее состояние этих ключей,
    # чтобы повторить уведомление на следующей проверке.
    for key in failed_keys:
        if key in checks:
            updated[key] = dict(checks[key])
        else:
            updated.pop(key, None)

    return updated


def resolve_route_url(args: argparse.Namespace) -> str:
    if args.url:
        return rp.normalize_route_url(args.url, date_override=args.date)

    if not args.from_code or not args.to_code or not args.date:
        raise MonitorError(
            "Укажите URL страницы расписания или одновременно "
            "--from-code, --to-code и --date."
        )
    try:
        travel_date = date_type.fromisoformat(args.date).isoformat()
    except (TypeError, ValueError) as exc:
        raise MonitorError(
            f"Дата должна быть в формате ГГГГ-ММ-ДД, получено: {args.date!r}"
        ) from exc
    return rp.build_route_url(
        from_code=args.from_code,
        to_code=args.to_code,
        travel_date=travel_date,
        from_name=args.from_name,
        to_name=args.to_name,
    )


def run_check(
    args: argparse.Namespace,
    url: str,
    checks: Dict[str, Any],
    notifier: Optional[NtfyNotifier],
    fetch_result: Callable[..., rp.RouteResult] = rp.collect_route,
) -> Tuple[bool, Dict[str, Any]]:
    """Одна проверка. Возвращает (успех, новое состояние)."""

    try:
        result = fetch_result(url, timeout=args.timeout, debug=args.debug)
    except rp.RwParserError as exc:
        logger.error("Не удалось проверить маршрут: %s", exc)
        return False, checks
    except Exception as exc:  # noqa: BLE001 - мониторинг не должен падать
        if args.debug:
            logger.exception("Непредвиденная ошибка проверки")
        else:
            logger.error("Непредвиденная ошибка проверки: %s", exc)
        return False, checks

    train_filter = {value.casefold() for value in args.train}
    snapshots = collect_snapshots(
        result,
        train_filter=train_filter,
        car_types=CATEGORY_TYPES[args.category],
    )

    if train_filter and not snapshots:
        logger.warning(
            "Поезд(а) %s не найдены или для них нет данных по выбранным категориям.",
            ", ".join(args.train),
        )

    summary = (
        ", ".join(
            f"{snapshot.train_number}/{snapshot.label}: нижних {snapshot.lower}"
            for snapshot in snapshots
        )
        or "нет данных по купе/плацкарту"
    )
    logger.info(
        "Проверка %s: %s; %s",
        _format_date(result.travel_date),
        result.from_name + " → " + result.to_name,
        summary,
    )

    new_snapshots = select_new_snapshots(
        snapshots,
        checks,
        min_lower=args.min_lower,
        notify_on_increase=args.notify_on_increase,
    )

    checked_at = _now_local()
    notified_keys: Set[str] = set()
    failed_keys: Set[str] = set()

    if new_snapshots:
        message = build_message(new_snapshots, result, checked_at)
        if args.dry_run:
            logger.info(
                "DRY-RUN: уведомление не отправлено. Текст сообщения:\n%s",
                message,
            )
        else:
            if notifier is None:
                logger.error("Не передан отправитель уведомлений.")
                failed_keys = {snapshot.key for snapshot in new_snapshots}
            else:
                try:
                    notifier.send(message)
                    notified_keys = {snapshot.key for snapshot in new_snapshots}
                except NotificationError as exc:
                    logger.error("Не удалось отправить уведомление: %s", exc)
                    failed_keys = {snapshot.key for snapshot in new_snapshots}

    if args.dry_run:
        # В dry-run не меняем состояние: реальный запуск должен увидеть
        # те же самые новые места.
        return not failed_keys, checks

    new_checks = update_state(
        checks,
        snapshots,
        result,
        checked_at,
        notified_keys=notified_keys,
        failed_keys=failed_keys,
    )
    save_state(Path(args.state_file), new_checks)
    return not failed_keys, new_checks


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Следит за появлением нижних мест в купе/плацкарте на pass.rw.by "
            "и отправляет уведомление в ntfy."
        )
    )
    parser.add_argument(
        "url",
        nargs="?",
        help="Ссылка на страницу pass.rw.by/ru/route/ с нужным маршрутом и датой.",
    )
    parser.add_argument(
        "--date",
        help="Дата поездки в формате ГГГГ-ММ-ДД (можно переопределить дату из ссылки).",
    )
    parser.add_argument("--from-code", help="Код станции отправления (from_exp).")
    parser.add_argument("--to-code", help="Код станции назначения (to_exp).")
    parser.add_argument("--from-name", default="", help="Название станции отправления.")
    parser.add_argument("--to-name", default="", help="Название станции назначения.")
    parser.add_argument(
        "--train",
        action="append",
        default=[],
        help="Номер поезда для мониторинга, например 239Б. Можно указать несколько раз.",
    )
    parser.add_argument(
        "--category",
        choices=sorted(CATEGORY_TYPES),
        default="all",
        help="Категории для мониторинга: all, platzcart, coupe (по умолчанию all).",
    )
    parser.add_argument(
        "--min-lower",
        type=int,
        default=1,
        help="Минимальное число нижних мест для уведомления (по умолчанию 1).",
    )
    parser.add_argument(
        "--notify-on-increase",
        action="store_true",
        help="Уведомлять также при увеличении числа нижних мест.",
    )
    parser.add_argument(
        "--interval",
        type=parse_interval,
        default=parse_interval(DEFAULT_INTERVAL),
        help="Интервал проверок: 1h, 30m, 300s или число секунд (по умолчанию 1h).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Выполнить одну проверку и выйти (удобно для cron/systemd timer).",
    )
    parser.add_argument(
        "--state-file",
        default=DEFAULT_STATE_FILE,
        help=f"Файл состояния (по умолчанию {DEFAULT_STATE_FILE}).",
    )
    parser.add_argument(
        "--ntfy-url",
        default=os.environ.get("NTFY_URL", ""),
        help="URL ntfy. Обязателен, если не задан через переменную NTFY_URL.",
    )
    parser.add_argument(
        "--token-env",
        default=DEFAULT_TOKEN_ENV,
        help=(
            f"Имя переменной окружения с Bearer-токеном "
            f"(по умолчанию {DEFAULT_TOKEN_ENV}; также читается NTFY_BEARER_TOKEN)."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Проверить маршрут, показать сообщение, но не отправлять его и не менять состояние.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"Таймаут HTTP-запроса в секундах (по умолчанию {DEFAULT_TIMEOUT:g}).",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Подробный вывод и traceback при ошибках.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if args.min_lower < 1:
        parser.error("--min-lower должен быть не меньше 1.")
    if args.timeout <= 0:
        parser.error("--timeout должен быть больше нуля.")

    ntfy_url = args.ntfy_url.strip()
    if ntfy_url and not ntfy_url.startswith(("http://", "https://")):
        parser.error("--ntfy-url должен начинаться с http:// или https://.")

    try:
        url = resolve_route_url(args)
    except (MonitorError, rp.RwParserError) as exc:
        parser.error(str(exc))

    token = os.environ.get(args.token_env, "").strip()
    if not token and args.token_env == DEFAULT_TOKEN_ENV:
        # Синоним на случай, если токен назвали более явно.
        token = os.environ.get("NTFY_BEARER_TOKEN", "").strip()
    if not args.dry_run:
        if not ntfy_url:
            parser.error(
                "Не задан URL ntfy. Укажите --ntfy-url или переменную NTFY_URL."
            )
        if requests is None:
            parser.error(
                "Не установлен пакет requests. Установите: "
                "python3 -m pip install -r requirements.txt"
            )
        if not token:
            parser.error(
                f"Не задан Bearer-токен в переменной окружения {args.token_env}. "
                "Для проверки без отправки используйте --dry-run."
            )

    notifier = None
    if not args.dry_run:
        try:
            notifier = NtfyNotifier(
                ntfy_url,
                token,
                timeout=min(args.timeout, 20.0),
            )
        except NotificationError as exc:
            parser.error(str(exc))

    state_path = Path(args.state_file).expanduser()
    checks = load_state(state_path)

    logger.info("Мониторинг: %s", url)
    logger.info("Интервал проверок: %s", format_interval(args.interval))
    logger.info("Файл состояния: %s", state_path)
    if args.dry_run:
        logger.info("Режим dry-run: уведомления не отправляются, состояние не меняется.")

    try:
        while True:
            success, checks = run_check(args, url, checks, notifier)

            if args.once:
                return 0 if success else 1

            if not success:
                logger.warning(
                    "Проверка завершилась с ошибкой; следующая попытка через %s.",
                    format_interval(args.interval),
                )
            time.sleep(args.interval)
    except KeyboardInterrupt:
        logger.info("Остановлено пользователем.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
