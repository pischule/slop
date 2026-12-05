import json
import unittest
from urllib.parse import parse_qs, urlsplit

import rw_parser


ROUTE_ROW = """
<div class="sch-table__row-wrap js-row from_evening to_morning car_type_3 car_type_4"
     data-train-info="{&quot;from&quot;:&quot;2100190&quot;,&quot;to&quot;:&quot;2000000&quot;,&quot;date&quot;:&quot;2026-12-05&quot;}">
  <div class="sch-table__row" data-ticket_selling_allowed="true"
       data-train-id="1_639Б_1796486880_1796527620"
       data-train-number="639Б" data-train-type="interregional_economy">
    <div class="sch-table__cell cell-2">
      <div class="sch-table__time train-from-time" data-sort="departure" data-value="1107619">19:08</div>
      <div class="sch-table__station train-from-name">Полоцк</div>
      <div class="sch-table__time train-to-time" data-sort="arrival" data-value="1148359">
        06:27
      </div>
      <div class="sch-table__station train-to-name">Москва Белорусская</div>
    </div>
    <a class="sch-table__t-quant js-train-modal dash" data-car-type="3"
       data-from-time-unix="1796486880"><span>106</span></a>
    <a class="sch-table__t-quant js-train-modal dash" data-car-type="4"
       data-from-time-unix="1796486880"><span>18</span></a>
  </div>
</div>
"""


PLATZ_JSON = {
    "carType": "Плацкартный",
    "tariffs": [
        {
            "type": "Плацкартный (3Б)",
            "cars": [
                {
                    "number": "12",
                    "hash": "a",
                    "upperPlaces": 12,
                    "lowerPlaces": 0,
                    "upperSidePlaces": 6,
                    "lowerSidePlaces": 4,
                    "totalPlaces": 22,
                },
                {
                    "number": "15",
                    "hash": "b",
                    "upperPlaces": 18,
                    "lowerPlaces": 7,
                    "upperSidePlaces": 8,
                    "lowerSidePlaces": 8,
                    "totalPlaces": 41,
                },
            ],
        }
    ],
}

COUPE_JSON = {
    "carType": "Купейный",
    "tariffs": [
        {
            "type": "Купейный (2К)",
            "cars": [
                {
                    "number": "13",
                    "hash": "c",
                    "upperPlaces": 6,
                    "lowerPlaces": 0,
                },
                {
                    "number": "14",
                    "hash": "d",
                    "upperPlaces": 11,
                    "lowerPlaces": 1,
                },
            ],
        }
    ],
}


class RoutePageTests(unittest.TestCase):
    def test_parse_train_and_car_types(self):
        trains = rw_parser.parse_route_page(ROUTE_ROW)

        self.assertEqual(len(trains), 1)
        train = trains[0]
        self.assertEqual(train.number, "639Б")
        self.assertEqual(train.from_code, "2100190")
        self.assertEqual(train.to_code, "2000000")
        self.assertEqual(train.travel_date, "2026-12-05")
        self.assertEqual(train.from_time_unix, "1796486880")
        self.assertEqual(train.departure, "19:08")
        self.assertEqual(train.arrival, "06:27")
        self.assertEqual(train.from_name, "Полоцк")
        self.assertEqual(train.to_name, "Москва Белорусская")
        self.assertEqual(train.car_types, [3, 4])

    def test_page_without_trains_raises(self):
        with self.assertRaises(rw_parser.RwParserError):
            rw_parser.parse_route_page("<html><body>Ничего нет</body></html>")

    def test_sold_out_category_from_row_class_is_kept(self):
        # В разметке остался только модал купе, но плацкарт тоже должен
        # попасть в запрос, чтобы показать по нему нули.
        row = ROUTE_ROW.replace('data-car-type="3"', 'data-car-type="4"')
        trains = rw_parser.parse_route_page(row)
        self.assertEqual(trains[0].car_types, [3, 4])

    def test_duplicate_train_rows_are_merged(self):
        trains = rw_parser.parse_route_page(ROUTE_ROW + ROUTE_ROW)
        self.assertEqual(len(trains), 1)


class CarPlacesTests(unittest.TestCase):
    def test_platzcart_includes_side_places(self):
        category = rw_parser.aggregate_car_places(PLATZ_JSON, 3)

        self.assertEqual(category.lower_main, 7)
        self.assertEqual(category.lower_side, 12)
        self.assertEqual(category.lower, 19)
        self.assertEqual(category.upper_main, 30)
        self.assertEqual(category.upper_side, 14)
        self.assertEqual(category.upper, 44)
        self.assertEqual(category.total, 63)
        self.assertEqual(len(category.cars), 2)

    def test_coupe_has_no_side_places(self):
        category = rw_parser.aggregate_car_places(COUPE_JSON, 4)

        self.assertEqual(category.lower, 1)
        self.assertEqual(category.upper, 17)
        self.assertEqual(category.total, 18)
        self.assertEqual(category.lower_side, 0)
        self.assertEqual(category.upper_side, 0)

    def test_same_car_in_two_tariffs_is_counted_once(self):
        data = json.loads(json.dumps(PLATZ_JSON))
        data["tariffs"].append(data["tariffs"][0])
        category = rw_parser.aggregate_car_places(data, 3)

        self.assertEqual(category.total, 63)
        self.assertEqual(len(category.cars), 2)

    def test_empty_tariffs_give_zero_category(self):
        category = rw_parser.aggregate_car_places({"tariffs": []}, 3)

        self.assertEqual(category.total, 0)
        self.assertEqual(category.cars, [])


class UrlTests(unittest.TestCase):
    def test_build_route_url(self):
        url = rw_parser.build_route_url("2100190", "2000000", "2026-12-05")
        query = parse_qs(urlsplit(url).query)

        self.assertIn("pass.rw.by/ru/route/", url)
        self.assertEqual(query["from_exp"], ["2100190"])
        self.assertEqual(query["to_exp"], ["2000000"])
        self.assertEqual(query["date"], ["2026-12-05"])

    def test_date_override_and_front_date_removal(self):
        url = (
            "https://pass.rw.by/ru/route/?from=Полоцк&from_exp=2100190"
            "&to=Москва&to_exp=2000000&front_date=5+дек.+2026"
            "&date=2026-12-05"
        )
        result = rw_parser.normalize_route_url(url, "2026-12-06")
        query = parse_qs(urlsplit(result).query)

        self.assertEqual(query["date"], ["2026-12-06"])
        self.assertNotIn("front_date", query)
        self.assertEqual(query["from_exp"], ["2100190"])

    def test_invalid_host_is_rejected(self):
        with self.assertRaises(rw_parser.RwParserError):
            rw_parser.normalize_route_url(
                "https://example.com/ru/route/?date=2026-12-05"
            )

    def test_invalid_date_is_rejected(self):
        with self.assertRaises(rw_parser.RwParserError):
            rw_parser.normalize_route_url(
                "https://pass.rw.by/ru/route/?date=2026-12-05",
                "05.12.2026",
            )


class OutputTests(unittest.TestCase):
    def make_result(self):
        train = rw_parser.Train(
            number="639Б",
            train_id="1_639Б_1796486880_1796527620",
            from_code="2100190",
            to_code="2000000",
            travel_date="2026-12-05",
            from_time_unix="1796486880",
            departure="19:08",
            arrival="06:27",
            from_name="Полоцк",
            to_name="Москва Белорусская",
            car_types=[3, 4],
            seats={
                3: rw_parser.aggregate_car_places(PLATZ_JSON, 3),
                4: rw_parser.aggregate_car_places(COUPE_JSON, 4),
            },
        )
        return rw_parser.RouteResult(
            source_url="https://pass.rw.by/ru/route/?date=2026-12-05",
            travel_date="2026-12-05",
            from_code="2100190",
            to_code="2000000",
            from_name="Полоцк",
            to_name="Москва Белорусская",
            fetched_at="2026-11-22 23:00:00 MSK",
            trains=[train],
        )

    def test_human_output_contains_required_counts(self):
        text = rw_parser.format_human(self.make_result())

        self.assertIn("Плацкарт", text)
        self.assertIn("Купе", text)
        self.assertIn("19", text)
        self.assertIn("44", text)
        self.assertIn("63", text)
        self.assertIn("1", text)
        self.assertIn("17", text)
        self.assertIn("18", text)

    def test_json_output_has_categories(self):
        data = rw_parser.result_to_dict(self.make_result())

        self.assertEqual(data["route"]["from"]["code"], "2100190")
        categories = data["trains"][0]["categories"]
        self.assertEqual(categories["platzcart"]["lower"], 19)
        self.assertEqual(categories["platzcart"]["upper"], 44)
        self.assertEqual(categories["coupe"]["total"], 18)


if __name__ == "__main__":
    unittest.main()
