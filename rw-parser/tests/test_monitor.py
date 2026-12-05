import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import monitor
import rw_parser as rp


def make_result(lower_platz=0, lower_coupe=0):
    train = rp.Train(
        number="239Б",
        train_id="1_239Б_1796486880_1796527620",
        from_code="2100190",
        to_code="2000000",
        travel_date="2027-01-09",
        from_time_unix="1796486880",
        departure="18:29",
        arrival="05:44",
        from_name="Полоцк",
        to_name="Москва Белорусская",
        car_types=[3, 4],
        seats={
            3: rp.CategorySeats(
                car_type=3,
                label="Плацкарт",
                lower_main=lower_platz,
                upper_main=68,
            ),
            4: rp.CategorySeats(
                car_type=4,
                label="Купе",
                lower_main=lower_coupe,
                upper_main=9,
            ),
        },
    )
    return rp.RouteResult(
        source_url="https://pass.rw.by/ru/route/?date=2027-01-09",
        travel_date="2027-01-09",
        from_code="2100190",
        to_code="2000000",
        from_name="Полоцк",
        to_name="Москва Белорусская",
        fetched_at="2026-11-23 00:00:00 MSK",
        trains=[train],
    )


def make_args(**overrides):
    values = {
        "url": None,
        "date": None,
        "from_code": None,
        "to_code": None,
        "from_name": "",
        "to_name": "",
        "train": [],
        "category": "all",
        "min_lower": 1,
        "notify_on_increase": False,
        "interval": 3600,
        "once": True,
        "state_file": ".rw_monitor_state.json",
        "ntfy_url": "https://ntfy.example/alerts",
        "token_env": monitor.DEFAULT_TOKEN_ENV,
        "dry_run": False,
        "timeout": 30.0,
        "debug": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class IntervalTests(unittest.TestCase):
    def test_parse_interval(self):
        self.assertEqual(monitor.parse_interval("1h"), 3600)
        self.assertEqual(monitor.parse_interval("30m"), 1800)
        self.assertEqual(monitor.parse_interval("10s"), 10)
        self.assertEqual(monitor.parse_interval("120"), 120)

    def test_invalid_interval(self):
        with self.assertRaises(Exception):
            monitor.parse_interval("soon")


class SnapshotTests(unittest.TestCase):
    def test_collect_snapshots(self):
        snapshots = monitor.collect_snapshots(
            make_result(lower_platz=3, lower_coupe=0),
            train_filter=set(),
            car_types=(3, 4),
        )

        self.assertEqual(len(snapshots), 2)
        self.assertEqual(snapshots[0].train_number, "239Б")
        self.assertEqual(snapshots[0].lower, 3)
        self.assertEqual(snapshots[1].lower, 0)
        self.assertIn("2027-01-09|2100190|2000000|239Б|3", snapshots[0].key)

    def test_train_filter_is_case_insensitive(self):
        snapshots = monitor.collect_snapshots(
            make_result(lower_platz=1),
            train_filter={"239б"},
            car_types=(3,),
        )
        self.assertEqual(len(snapshots), 1)

    def test_new_availability_transitions(self):
        snapshot = monitor.collect_snapshots(
            make_result(lower_platz=1),
            train_filter=set(),
            car_types=(3,),
        )[0]

        self.assertTrue(monitor.is_new_availability(snapshot, {}, 1))
        self.assertTrue(
            monitor.is_new_availability(
                snapshot, {snapshot.key: {"lower": 0}}, 1
            )
        )
        self.assertFalse(
            monitor.is_new_availability(
                snapshot, {snapshot.key: {"lower": 1}}, 1
            )
        )
        higher = monitor.collect_snapshots(
            make_result(lower_platz=2),
            train_filter=set(),
            car_types=(3,),
        )[0]
        self.assertTrue(
            monitor.is_new_availability(
                higher,
                {snapshot.key: {"lower": 1}},
                1,
                notify_on_increase=True,
            )
        )

    def test_min_lower(self):
        snapshot = monitor.collect_snapshots(
            make_result(lower_platz=1),
            train_filter=set(),
            car_types=(3,),
        )[0]

        self.assertFalse(monitor.is_new_availability(snapshot, {}, 2))


class MessageTests(unittest.TestCase):
    def test_build_message(self):
        result = make_result(lower_platz=2, lower_coupe=1)
        snapshots = monitor.collect_snapshots(
            result,
            train_filter=set(),
            car_types=(3, 4),
        )
        message = monitor.build_message(
            snapshots, result, "2026-11-23 01:00:00 MSK"
        )

        self.assertIn("239Б", message)
        self.assertIn("Плацкарт", message)
        self.assertIn("нижних 2", message)
        self.assertIn("Купе", message)
        self.assertIn("09.01.2027", message)
        self.assertIn("https://pass.rw.by", message)


class FakeResponse:
    def __init__(self, status_code=200, text="ok"):
        self.status_code = status_code
        self.text = text


class FakeRequests:
    class RequestException(Exception):
        pass

    def __init__(self, response=None):
        self.response = response or FakeResponse()
        self.calls = []

    def post(self, url, data=None, headers=None, timeout=None):
        self.calls.append(
            {"url": url, "data": data, "headers": headers, "timeout": timeout}
        )
        return self.response


class NotifierTests(unittest.TestCase):
    def test_send_uses_bearer_token(self):
        fake = FakeRequests()
        with patch.object(monitor, "requests", fake):
            notifier = monitor.NtfyNotifier(
                "https://ntfy.example/alerts", "tk_test_token"
            )
            notifier.send("Hi")

        self.assertEqual(len(fake.calls), 1)
        call = fake.calls[0]
        self.assertEqual(call["url"], "https://ntfy.example/alerts")
        self.assertEqual(call["data"], b"Hi")
        self.assertEqual(
            call["headers"]["Authorization"], "Bearer tk_test_token"
        )

    def test_bearer_prefix_is_not_duplicated(self):
        fake = FakeRequests()
        with patch.object(monitor, "requests", fake):
            notifier = monitor.NtfyNotifier("https://ntfy.example/alerts", "Bearer secret")
            notifier.send("Hi")

        self.assertEqual(
            fake.calls[0]["headers"]["Authorization"], "Bearer secret"
        )

    def test_non_2xx_raises(self):
        fake = FakeRequests(FakeResponse(status_code=401, text="unauthorized"))
        with patch.object(monitor, "requests", fake):
            notifier = monitor.NtfyNotifier("https://ntfy.example/alerts", "secret")
            with self.assertRaises(monitor.NotificationError):
                notifier.send("Hi")

    def test_missing_requests_raises(self):
        with patch.object(monitor, "requests", None):
            notifier = monitor.NtfyNotifier("https://ntfy.example/alerts", "secret")
            with self.assertRaises(monitor.NotificationError):
                notifier.send("Hi")


class StateTests(unittest.TestCase):
    def test_update_state_resets_missing_snapshot(self):
        result = make_result(lower_platz=0)
        snapshots = monitor.collect_snapshots(result, set(), (3,))
        key = snapshots[0].key
        checks = {key: {"lower": 5, "upper": 10, "total": 15}}

        updated = monitor.update_state(
            checks,
            snapshots,
            result,
            "2026-11-23 01:00:00 MSK",
            notified_keys=set(),
            failed_keys=set(),
        )

        self.assertEqual(updated[key]["lower"], 0)

    def test_failed_notification_keeps_previous_state(self):
        result = make_result(lower_platz=2)
        snapshots = monitor.collect_snapshots(result, set(), (3,))
        key = snapshots[0].key
        checks = {key: {"lower": 0, "upper": 10, "total": 10}}

        updated = monitor.update_state(
            checks,
            snapshots,
            result,
            "2026-11-23 01:00:00 MSK",
            notified_keys=set(),
            failed_keys={key},
        )

        self.assertEqual(updated[key]["lower"], 0)

    def test_successful_notification_saves_new_state(self):
        result = make_result(lower_platz=2)
        snapshots = monitor.collect_snapshots(result, set(), (3,))
        key = snapshots[0].key

        updated = monitor.update_state(
            {},
            snapshots,
            result,
            "2026-11-23 01:00:00 MSK",
            notified_keys={key},
            failed_keys=set(),
        )

        self.assertEqual(updated[key]["lower"], 2)
        self.assertEqual(updated[key]["last_notified_lower"], 2)


class RunCheckTests(unittest.TestCase):
    def test_dry_run_does_not_send_or_change_state(self):
        result = make_result(lower_platz=1)
        args = make_args(dry_run=True)

        class Notifier:
            def __init__(self):
                self.called = False

            def send(self, message):
                self.called = True

        notifier = Notifier()
        success, checks = monitor.run_check(
            args,
            "https://pass.rw.by/ru/route/?date=2027-01-09",
            {},
            notifier,
            fetch_result=lambda *a, **k: result,
        )

        self.assertTrue(success)
        self.assertEqual(checks, {})
        self.assertFalse(notifier.called)

    def test_notifies_once_and_keeps_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            result = make_result(lower_platz=1)
            args = make_args(state_file=str(state_file), dry_run=False)

            class Notifier:
                def __init__(self):
                    self.messages = []

                def send(self, message):
                    self.messages.append(message)

            notifier = Notifier()
            fetch = lambda *a, **k: result

            success, checks = monitor.run_check(
                args,
                "https://pass.rw.by/ru/route/?date=2027-01-09",
                {},
                notifier,
                fetch_result=fetch,
            )
            self.assertTrue(success)
            self.assertEqual(len(notifier.messages), 1)
            self.assertEqual(len(checks), 2)
            self.assertTrue(state_file.exists())

            # Места не изменились — повторного сообщения быть не должно.
            success, checks = monitor.run_check(
                args,
                "https://pass.rw.by/ru/route/?date=2027-01-09",
                checks,
                notifier,
                fetch_result=fetch,
            )
            self.assertTrue(success)
            self.assertEqual(len(notifier.messages), 1)

            # Места закончились, затем появились снова — сообщаем ещё раз.
            empty = make_result(lower_platz=0)
            success, checks = monitor.run_check(
                args,
                "https://pass.rw.by/ru/route/?date=2027-01-09",
                checks,
                notifier,
                fetch_result=lambda *a, **k: empty,
            )
            self.assertTrue(success)
            self.assertEqual(len(notifier.messages), 1)

            success, checks = monitor.run_check(
                args,
                "https://pass.rw.by/ru/route/?date=2027-01-09",
                checks,
                notifier,
                fetch_result=fetch,
            )
            self.assertTrue(success)
            self.assertEqual(len(notifier.messages), 2)

            saved = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertIn("checks", saved)


if __name__ == "__main__":
    unittest.main()
