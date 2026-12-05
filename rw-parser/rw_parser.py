#!/usr/bin/env python3
"""Парсер свободных мест на pass.rw.by.

Скрипт получает страницу расписания по маршруту, находит поезда и для каждого
поезда запрашивает внутренний JSON-эндпоинт сайта, который отдаёт количество
свободных нижних и верхних мест по вагонам.

Пример:
    python3 rw_parser.py 'https://pass.rw.by/ru/route/?from=...&date=2026-12-05'
"""

from __future__ import annotations

import argparse
import gzip
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from datetime import date as date_type
from datetime import datetime, timezone
from http.cookiejar import Cookie, CookieJar
from typing import Any, Dict, List, Optional, Sequence, Tuple

BASE_URL = "https://pass.rw.by"
ROUTE_PATH = "/ru/route/"
CAR_PLACES_PATH = "/ru/ajax/route/car_places/"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0 Safari/537.36"
)

# Типы вагонов в API сайта: 3 — плацкарт, 4 — купе.
CAR_TYPE_LABELS = {3: "Плацкарт", 4: "Купе"}
CATEGORY_KEYS = {3: "platzcart", 4: "coupe"}
TARGET_CAR_TYPES = (3, 4)


class RwParserError(RuntimeError):
    """Ошибка получения или разбора данных."""


class ChallengeError(RwParserError):
    """Не удалось пройти антибот-проверку сайта."""


@dataclass
class CarSeatCount:
    """Свободные места в одном вагоне."""

    number: str
    class_name: str
    lower_main: int = 0
    lower_side: int = 0
    upper_main: int = 0
    upper_side: int = 0
    total_reported: Optional[int] = None

    @property
    def lower(self) -> int:
        return self.lower_main + self.lower_side

    @property
    def upper(self) -> int:
        return self.upper_main + self.upper_side

    @property
    def total(self) -> int:
        return self.lower + self.upper


@dataclass
class CategorySeats:
    """Свободные места по категории вагона (купе/плацкарт)."""

    car_type: int
    label: str
    lower_main: int = 0
    lower_side: int = 0
    upper_main: int = 0
    upper_side: int = 0
    cars: List[CarSeatCount] = field(default_factory=list)
    tariff_types: List[str] = field(default_factory=list)

    @property
    def lower(self) -> int:
        return self.lower_main + self.lower_side

    @property
    def upper(self) -> int:
        return self.upper_main + self.upper_side

    @property
    def total(self) -> int:
        return self.lower + self.upper


@dataclass
class Train:
    """Поезд из выдачи расписания."""

    number: str
    train_id: str
    from_code: str
    to_code: str
    travel_date: str
    from_time_unix: str
    departure: str
    arrival: str
    from_name: str
    to_name: str
    car_types: List[int] = field(default_factory=list)
    apply_modificator: str = ""
    seats: Dict[int, CategorySeats] = field(default_factory=dict)


@dataclass
class RouteResult:
    """Результат разбора маршрута."""

    source_url: str
    travel_date: str
    from_code: str
    to_code: str
    from_name: str
    to_name: str
    fetched_at: str
    trains: List[Train]


# ---------------------------------------------------------------------------
# HTTP-клиент
# ---------------------------------------------------------------------------


class RwClient:
    """Небольшой HTTP-клиент с поддержкой cookie и антибот-проверки."""

    def __init__(self, timeout: float = 30.0, debug: bool = False) -> None:
        self.timeout = timeout
        self.debug = debug
        self.cookies = CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies)
        )

    def _log(self, message: str) -> None:
        if self.debug:
            print(f"[debug] {message}", file=sys.stderr)

    @staticmethod
    def _default_headers() -> Dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,*/*;q=0.8"
            ),
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        }

    @staticmethod
    def _decode_response(raw: bytes, headers: Any) -> str:
        encoding = (headers.get("Content-Encoding") or "").lower()
        if encoding == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        elif encoding == "deflate":
            raw = zlib.decompress(raw)
        return raw.decode("utf-8", errors="replace")

    def _open(self, url: str, headers: Optional[Dict[str, str]] = None) -> Tuple[str, str]:
        request_headers = self._default_headers()
        if headers:
            request_headers.update(headers)
        request = urllib.request.Request(url, headers=request_headers)

        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read()
                text = self._decode_response(raw, response.headers)
                return text, response.geturl()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            text = self._decode_response(raw, exc.headers)
            if self._is_challenge(text):
                return text, url
            snippet = _clean_text(text)[:200]
            raise RwParserError(
                f"HTTP {exc.code} при запросе {url}"
                + (f": {snippet}" if snippet else "")
            ) from exc
        except urllib.error.URLError as exc:
            raise RwParserError(f"Сетевая ошибка при запросе {url}: {exc.reason}") from exc

    @staticmethod
    def _is_challenge(text: str) -> bool:
        return "hg-security=" in text and (
            "Verification" in text or "navigator.webdriver" in text
        )

    def _solve_challenge(self, text: str) -> None:
        match = re.search(r"hg-security=([^;]+)", text)
        if not match:
            raise ChallengeError("Сайт вернул проверку, но cookie hg-security не найден.")

        value = match.group(1).strip().strip("'\"")
        if not value:
            raise ChallengeError("Сайт вернул пустой cookie антибот-проверки.")

        cookie = Cookie(
            version=0,
            name="hg-security",
            value=value,
            port=None,
            port_specified=False,
            domain="pass.rw.by",
            domain_specified=True,
            domain_initial_dot=False,
            path="/",
            path_specified=True,
            secure=True,
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={},
            rfc2109=False,
        )
        self.cookies.set_cookie(cookie)
        self._log("антибот-cookie hg-security установлен")

    def get(self, url: str, headers: Optional[Dict[str, str]] = None) -> Tuple[str, str]:
        """GET с автоматическим прохождением проверки и повторами."""

        last_error: Optional[Exception] = None
        for attempt in range(1, 4):
            try:
                text, final_url = self._open(url, headers=headers)
            except RwParserError as exc:
                last_error = exc
                if attempt < 3:
                    time.sleep(0.8 * attempt)
                    continue
                raise

            if self._is_challenge(text):
                self._solve_challenge(text)
                time.sleep(0.3)
                continue

            return text, final_url

        raise ChallengeError(
            "Не удалось пройти антибот-проверку сайта pass.rw.by."
            + (f" Последняя ошибка: {last_error}" if last_error else "")
        )

    def get_json(
        self, url: str, headers: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        text, _ = self.get(url, headers=headers)
        try:
            data = json.loads(text.lstrip("\ufeff"))
        except json.JSONDecodeError as exc:
            raise RwParserError(
                "Сайт вернул не JSON вместо данных о местах. "
                "Возможно, изменился формат ответа."
            ) from exc
        if not isinstance(data, dict):
            raise RwParserError("Неожиданный формат JSON-ответа сайта.")
        return data


# ---------------------------------------------------------------------------
# Разбор HTML
# ---------------------------------------------------------------------------


def _clean_text(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", value)
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()


def _class_token_pattern(class_name: str) -> str:
    return r"(?<![\w-])" + re.escape(class_name) + r"(?![\w-])"


def _find_tag_body(block: str, class_name: str, tag: str = "div") -> str:
    pattern = re.compile(
        rf"<{tag}\b[^>]*\bclass=\"[^\"]*{_class_token_pattern(class_name)}"
        rf"[^\"]*\"[^>]*>(.*?)</{tag}>",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(block)
    return match.group(1) if match else ""


def _text_of(block: str, class_name: str, tag: str = "div") -> str:
    return _clean_text(_find_tag_body(block, class_name, tag=tag))


def _parse_attrs(tag_text: str) -> Dict[str, str]:
    attrs: Dict[str, str] = {}
    for match in re.finditer(
        r"([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*\"([^\"]*)\"", tag_text
    ):
        attrs[match.group(1)] = html.unescape(match.group(2))
    return attrs


def _find_row_attrs(block: str) -> Dict[str, str]:
    for match in re.finditer(r"<div\b[^>]*>", block, re.IGNORECASE):
        attrs = _parse_attrs(match.group(0))
        if "data-train-number" in attrs:
            return attrs
    return {}


def _extract_time(value: str) -> str:
    match = re.search(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b", value)
    return match.group(0) if match else value.strip()


def _as_int(value: Any) -> int:
    if value is None or value == "":
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _as_optional_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_route_page(
    page_html: str,
    fallback_date: str = "",
    fallback_from_code: str = "",
    fallback_to_code: str = "",
    fallback_from_name: str = "",
    fallback_to_name: str = "",
) -> List[Train]:
    """Извлекает поезда из HTML страницы /ru/route/."""

    row_starts = [
        match.start()
        for match in re.finditer(
            r"<div\b[^>]*class=\"[^\"]*"
            + _class_token_pattern("sch-table__row-wrap")
            + r"[^\"]*\"",
            page_html,
            re.IGNORECASE,
        )
    ]
    if not row_starts:
        raise RwParserError(
            "На странице расписания не найдено ни одного поезда. "
            "Проверьте маршрут, дату и коды станций."
        )

    trains: List[Train] = []
    seen: Dict[Tuple[str, str, str], Train] = {}

    for index, start in enumerate(row_starts):
        end = row_starts[index + 1] if index + 1 < len(row_starts) else len(page_html)
        block = page_html[start:end]

        info_match = re.search(r'data-train-info="([^"]*)"', block, re.DOTALL)
        info: Dict[str, Any] = {}
        if info_match:
            try:
                parsed = json.loads(html.unescape(info_match.group(1)))
                if isinstance(parsed, dict):
                    info = parsed
            except json.JSONDecodeError:
                info = {}

        row_attrs = _find_row_attrs(block)
        number = (
            row_attrs.get("data-train-number", "").strip()
            or _text_of(block, "train-number", tag="span")
        )
        if not number:
            continue

        train_id = row_attrs.get("data-train-id", "").strip()
        from_time_match = re.search(r'data-from-time-unix="(\d+)"', block)
        from_time_unix = from_time_match.group(1) if from_time_match else ""
        if not from_time_unix and train_id:
            parts = train_id.split("_")
            if len(parts) >= 3 and parts[2].isdigit():
                from_time_unix = parts[2]

        departure = _extract_time(_text_of(block, "train-from-time"))
        arrival = _extract_time(_text_of(block, "train-to-time"))
        from_name = _text_of(block, "train-from-name") or fallback_from_name
        to_name = _text_of(block, "train-to-name") or fallback_to_name

        car_types = {
            int(value) for value in re.findall(r'data-car-type="(\d+)"', block)
        }
        # Классы car_type_N остаются в разметке, даже если мест в категории
        # уже нет. Объединяем их с типами из кнопок выбора вагона, чтобы
        # показать нулевые категории, а не потерять их.
        car_types |= {
            int(value)
            for value in re.findall(
                r"(?<![\w-])car_type_(\d+)(?![\w-])", block
            )
        }
        if not car_types:
            car_types = set(TARGET_CAR_TYPES)

        apply_match = re.search(r'data-apply_modificator="([^"]*)"', block)
        apply_modificator = html.unescape(apply_match.group(1)) if apply_match else ""

        train = Train(
            number=number,
            train_id=train_id,
            from_code=str(info.get("from") or fallback_from_code or ""),
            to_code=str(info.get("to") or fallback_to_code or ""),
            travel_date=str(info.get("date") or fallback_date or ""),
            from_time_unix=from_time_unix,
            departure=departure,
            arrival=arrival,
            from_name=from_name,
            to_name=to_name,
            car_types=sorted(car_types),
            apply_modificator=apply_modificator,
        )

        key = (train.number, train.from_time_unix, train.travel_date)
        if key in seen:
            seen[key].car_types = sorted(
                set(seen[key].car_types) | set(train.car_types)
            )
            continue
        seen[key] = train
        trains.append(train)

    if not trains:
        raise RwParserError("Не удалось разобрать ни один поезд на странице расписания.")
    return trains


# ---------------------------------------------------------------------------
# Разбор JSON о местах
# ---------------------------------------------------------------------------


def aggregate_car_places(data: Dict[str, Any], car_type: int) -> CategorySeats:
    """Суммирует свободные места по всем вагонам одной категории."""

    label = CAR_TYPE_LABELS.get(car_type) or str(data.get("carType") or f"Тип {car_type}")
    category = CategorySeats(car_type=car_type, label=label)
    seen: set[Tuple[str, str]] = set()

    tariffs = data.get("tariffs") or []
    if not isinstance(tariffs, list):
        return category

    for tariff in tariffs:
        if not isinstance(tariff, dict):
            continue
        class_name = _clean_text(str(tariff.get("type") or ""))
        if class_name and class_name not in category.tariff_types:
            category.tariff_types.append(class_name)

        cars = tariff.get("cars") or []
        if not isinstance(cars, list):
            continue

        for car in cars:
            if not isinstance(car, dict):
                continue
            number = str(car.get("number") or "").strip()
            car_hash = str(car.get("hash") or "").strip()
            key = (number, car_hash)
            if key in seen:
                continue
            seen.add(key)

            item = CarSeatCount(
                number=number,
                class_name=class_name,
                lower_main=_as_int(car.get("lowerPlaces")),
                lower_side=_as_int(car.get("lowerSidePlaces")),
                upper_main=_as_int(car.get("upperPlaces")),
                upper_side=_as_int(car.get("upperSidePlaces")),
                total_reported=_as_optional_int(car.get("totalPlaces")),
            )
            category.cars.append(item)
            category.lower_main += item.lower_main
            category.lower_side += item.lower_side
            category.upper_main += item.upper_main
            category.upper_side += item.upper_side

    category.cars.sort(
        key=lambda car: (
            int(car.number) if car.number.isdigit() else 10**9,
            car.number,
        )
    )
    return category


# ---------------------------------------------------------------------------
# Запросы к сайту
# ---------------------------------------------------------------------------


def build_route_url(
    from_code: str,
    to_code: str,
    travel_date: str,
    from_name: str = "",
    to_name: str = "",
) -> str:
    params = [
        ("from", from_name or from_code),
        ("from_exp", from_code),
        ("to", to_name or to_code),
        ("to_exp", to_code),
        ("date", travel_date),
    ]
    return BASE_URL + ROUTE_PATH + "?" + urllib.parse.urlencode(params)


def _validate_date(value: str) -> str:
    try:
        return date_type.fromisoformat(value).isoformat()
    except (TypeError, ValueError) as exc:
        raise RwParserError(
            f"Дата должна быть в формате ГГГГ-ММ-ДД, получено: {value!r}"
        ) from exc


def normalize_route_url(url: str, date_override: Optional[str] = None) -> str:
    """Приводит ссылку к абсолютному виду и при необходимости меняет дату."""

    url = url.strip()
    if not url:
        raise RwParserError("Пустая ссылка на расписание.")

    if not re.match(r"^https?://", url, re.IGNORECASE):
        if not url.startswith("/"):
            url = "/" + url
        url = BASE_URL + url

    parsed = urllib.parse.urlsplit(url)
    host = parsed.netloc.lower()
    if host not in {"pass.rw.by", "www.pass.rw.by"}:
        raise RwParserError(
            "Поддерживаются только ссылки на pass.rw.by/ru/route/."
        )
    if not parsed.path.startswith("/ru/route"):
        raise RwParserError(
            "Ссылка должна вести на страницу расписания /ru/route/."
        )

    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    if date_override:
        query["date"] = [_validate_date(date_override)]
        # front_date — только подпись в форме; при смене даты убираем старую.
        query.pop("front_date", None)

    dates = query.get("date") or []
    if not dates or not dates[0]:
        raise RwParserError(
            "В ссылке нет параметра date. Укажите дату через --date."
        )
    query["date"] = [_validate_date(dates[0])]

    return urllib.parse.urlunsplit(
        (
            parsed.scheme or "https",
            parsed.netloc,
            parsed.path,
            urllib.parse.urlencode(query, doseq=True),
            "",
        )
    )


def fetch_category_seats(
    client: RwClient,
    train: Train,
    car_type: int,
    route_url: str,
) -> CategorySeats:
    """Запрашивает свободные места для поезда и категории вагона."""

    if not train.from_time_unix:
        raise RwParserError(
            f"Для поезда {train.number} не удалось определить время отправления."
        )
    if not train.from_code or not train.to_code:
        raise RwParserError(
            f"Для поезда {train.number} не удалось определить коды станций."
        )

    params = {
        "from": train.from_code,
        "to": train.to_code,
        "date": train.travel_date,
        "train_number": train.number,
        "car_type": str(car_type),
        "from_time": train.from_time_unix,
        "apply_modificator": train.apply_modificator,
    }
    url = BASE_URL + CAR_PLACES_PATH + "?" + urllib.parse.urlencode(params)
    headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Referer": route_url,
        "Accept": "application/json, text/javascript, */*; q=0.01",
    }
    client._log(f"запрос мест: поезд {train.number}, тип {car_type}")
    data = client.get_json(url, headers=headers)
    return aggregate_car_places(data, car_type)


def collect_route(
    url: str,
    timeout: float = 30.0,
    debug: bool = False,
) -> RouteResult:
    """Основной сценарий: страница расписания -> места по поездам."""

    client = RwClient(timeout=timeout, debug=debug)
    page_html, final_url = client.get(url)

    parsed_url = urllib.parse.urlsplit(final_url)
    query = urllib.parse.parse_qs(parsed_url.query)
    fallback_date = (query.get("date") or [""])[0]
    fallback_from_code = (query.get("from_exp") or [""])[0]
    fallback_to_code = (query.get("to_exp") or [""])[0]
    fallback_from_name = (query.get("from") or [""])[0]
    fallback_to_name = (query.get("to") or [""])[0]

    trains = parse_route_page(
        page_html,
        fallback_date=fallback_date,
        fallback_from_code=fallback_from_code,
        fallback_to_code=fallback_to_code,
        fallback_from_name=fallback_from_name,
        fallback_to_name=fallback_to_name,
    )

    for train in trains:
        if train.car_types:
            requested_types = [
                car_type
                for car_type in TARGET_CAR_TYPES
                if car_type in train.car_types
            ]
        else:
            requested_types = list(TARGET_CAR_TYPES)

        for car_type in requested_types:
            try:
                train.seats[car_type] = fetch_category_seats(
                    client, train, car_type, final_url
                )
            except RwParserError as exc:
                label = CAR_TYPE_LABELS.get(car_type, f"тип {car_type}")
                raise RwParserError(
                    f"Поезд {train.number}, {label}: {exc}"
                ) from exc
            time.sleep(0.1)

    first = trains[0]
    fetched_at = datetime.now(timezone.utc).astimezone().strftime(
        "%Y-%m-%d %H:%M:%S %Z"
    )
    return RouteResult(
        source_url=final_url,
        travel_date=first.travel_date or fallback_date,
        from_code=first.from_code or fallback_from_code,
        to_code=first.to_code or fallback_to_code,
        from_name=first.from_name or fallback_from_name,
        to_name=first.to_name or fallback_to_name,
        fetched_at=fetched_at,
        trains=trains,
    )


# ---------------------------------------------------------------------------
# Вывод
# ---------------------------------------------------------------------------


def _format_date(value: str) -> str:
    try:
        return date_type.fromisoformat(value).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return value


def category_to_dict(category: CategorySeats) -> Dict[str, Any]:
    return {
        "car_type": category.car_type,
        "label": category.label,
        "lower": category.lower,
        "upper": category.upper,
        "total": category.total,
        "lower_main": category.lower_main,
        "lower_side": category.lower_side,
        "upper_main": category.upper_main,
        "upper_side": category.upper_side,
        "cars_count": len(category.cars),
        "tariffs": list(category.tariff_types),
        "cars": [
            {
                "number": car.number,
                "class": car.class_name,
                "lower": car.lower,
                "upper": car.upper,
                "total": car.total,
                "lower_main": car.lower_main,
                "lower_side": car.lower_side,
                "upper_main": car.upper_main,
                "upper_side": car.upper_side,
                "total_reported": car.total_reported,
            }
            for car in category.cars
        ],
    }


def train_to_dict(train: Train) -> Dict[str, Any]:
    categories: Dict[str, Any] = {}
    for car_type in sorted(train.seats):
        category = train.seats[car_type]
        key = CATEGORY_KEYS.get(car_type, f"type_{car_type}")
        categories[key] = category_to_dict(category)

    return {
        "number": train.number,
        "train_id": train.train_id,
        "from": {"code": train.from_code, "name": train.from_name},
        "to": {"code": train.to_code, "name": train.to_name},
        "date": train.travel_date,
        "departure": train.departure,
        "arrival": train.arrival,
        "car_types": list(train.car_types),
        "categories": categories,
    }


def result_to_dict(result: RouteResult) -> Dict[str, Any]:
    return {
        "source_url": result.source_url,
        "fetched_at": result.fetched_at,
        "route": {
            "from": {"code": result.from_code, "name": result.from_name},
            "to": {"code": result.to_code, "name": result.to_name},
            "date": result.travel_date,
        },
        "trains": [train_to_dict(train) for train in result.trains],
    }


def format_human(result: RouteResult, details: bool = False) -> str:
    lines: List[str] = []
    lines.append(f"Маршрут: {result.from_name} → {result.to_name}")
    lines.append(f"Дата: {_format_date(result.travel_date)}")
    lines.append(f"Данные на: {result.fetched_at}")
    lines.append("")

    for train_index, train in enumerate(result.trains):
        if train_index:
            lines.append("")
        lines.append(f"Поезд {train.number}: {train.from_name} → {train.to_name}")
        times = f"  Отправление: {train.departure}"
        if train.arrival:
            times += f"    Прибытие: {train.arrival}"
        lines.append(times)

        categories = [train.seats.get(3), train.seats.get(4)]
        if not any(categories):
            lines.append("  Нет данных по купе и плацкарту.")
            continue

        lines.append(
            f"  {'Категория':<10} {'Нижние':>7} {'Верхние':>8} {'Всего':>7}"
        )
        for category in categories:
            if category is None:
                continue
            if category.cars:
                lines.append(
                    f"  {category.label:<10} {category.lower:>7} "
                    f"{category.upper:>8} {category.total:>7}"
                )
            else:
                lines.append(
                    f"  {category.label:<10} {'0':>7} {'0':>8} {'0':>7}"
                    "  (нет вагонов с местами)"
                )

        for category in categories:
            if category is None or not category.cars:
                continue
            if category.lower_side or category.upper_side:
                lines.append(
                    f"  {category.label}: "
                    f"нижние {category.lower} = {category.lower_main} осн. "
                    f"+ {category.lower_side} бок.; "
                    f"верхние {category.upper} = {category.upper_main} осн. "
                    f"+ {category.upper_side} бок."
                )
            else:
                lines.append(
                    f"  {category.label}: нижние {category.lower}, "
                    f"верхние {category.upper}"
                )

            if details:
                for car in category.cars:
                    lines.append(
                        f"    вагон {car.number} ({car.class_name}): "
                        f"нижние {car.lower}, верхние {car.upper}, "
                        f"всего {car.total}"
                    )

    lines.append("")
    lines.append(f"Источник: {result.source_url}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Показывает количество свободных нижних и верхних мест "
            "в купе и плацкарте по маршруту pass.rw.by."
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
        "--json",
        action="store_true",
        dest="as_json",
        help="Вывести результат в JSON.",
    )
    parser.add_argument(
        "--details",
        action="store_true",
        help="Показать разбивку по каждому вагону.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Таймаут HTTP-запроса в секундах (по умолчанию 30).",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Печатать отладочные сообщения в stderr.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        if args.url:
            url = normalize_route_url(args.url, date_override=args.date)
        else:
            if not args.from_code or not args.to_code or not args.date:
                parser.error(
                    "Укажите URL страницы расписания или одновременно "
                    "--from-code, --to-code и --date."
                )
            url = build_route_url(
                from_code=args.from_code,
                to_code=args.to_code,
                travel_date=_validate_date(args.date),
                from_name=args.from_name,
                to_name=args.to_name,
            )

        result = collect_route(
            url,
            timeout=args.timeout,
            debug=args.debug,
        )
    except RwParserError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Прервано.", file=sys.stderr)
        return 130

    if args.as_json:
        json.dump(result_to_dict(result), sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
    else:
        print(format_human(result, details=args.details))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
