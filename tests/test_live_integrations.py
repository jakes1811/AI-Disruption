import io
import os
import unittest
import zipfile
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import httpx

import main
from backend.integrations import gtfs, opensky, thingsboard
from backend.services import integration_service
from backend.services import asset_health


class _Response:
    def __init__(self, value=None, content=b""):
        self.value = value
        self.content = content

    def json(self):
        return self.value


class FlightTrackingTests(unittest.TestCase):
    def test_opensky_normalizes_tracking_without_scheduled_flight_claims(self):
        response = _Response({
            "time": 1796128800,
            "states": [[
                "abc123", "TEST123 ", "United Kingdom", 1796128799, 1796128800,
                -0.45, 51.47, 1200.0, False, 180.0, 90.0, 0.0, None, 1210.0,
                "1234", False, 0,
            ]],
        })
        with patch.dict(os.environ, {"OPENSKY_BOUNDS": "49,-1,54,3"}, clear=True), patch(
            "backend.integrations.opensky.request", return_value=response
        ) as request:
            aircraft = opensky.fetch_aircraft(
                datetime(2026, 12, 1, tzinfo=timezone.utc)
            )

        self.assertEqual(len(aircraft), 1)
        self.assertEqual(aircraft[0]["callsign"], "TEST123")
        self.assertEqual(aircraft[0]["data_kind"], "AIRCRAFT_TRACKING")
        self.assertEqual(aircraft[0]["longitude"], -0.45)
        self.assertNotIn("scheduled_departure", aircraft[0])
        request.assert_called_once()

    def test_opensky_requires_a_configured_bounding_box(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "OPENSKY_BOUNDS"):
                opensky.fetch_aircraft()


class GTFSAdapterTests(unittest.TestCase):
    def _schedule_zip(self, calendar="1111111", departure="11:00:00", arrival="12:30:00"):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            archive.writestr("agency.txt", "agency_id,agency_name,agency_timezone\nA,Operator,UTC\n")
            archive.writestr(
                "calendar.txt",
                "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                f"S,{','.join(calendar) },20261201,20261231\n",
            )
            archive.writestr("routes.txt", "route_id,route_short_name\nR,Express\n")
            archive.writestr("trips.txt", "route_id,service_id,trip_id\nR,S,T1\n")
            archive.writestr("stops.txt", "stop_id,stop_name\nA,Alpha\nB,Beta\n")
            archive.writestr(
                "stop_times.txt",
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                f"T1,{departure},{departure},A,1\nT1,{arrival},{arrival},B,2\n",
            )
        return content.getvalue()

    def test_schedule_uses_active_gtfs_day_and_normalizes_route_and_times(self):
        response = _Response(content=self._schedule_zip())
        with patch("backend.integrations.gtfs.request", return_value=response):
            records = gtfs.fetch_schedule(
                {"operator": "Test Rail", "schedule_url": "https://feeds.example/schedule.zip"},
                datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
            )

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["origin"], "Alpha")
        self.assertEqual(records[0]["route_name"], "Express")
        self.assertEqual(records[0]["status"], "SCHEDULED")
        self.assertEqual(records[0]["scheduled_departure"], "2026-12-01T11:00:00+00:00")

    def test_realtime_cancellation_is_not_confused_with_a_schedule(self):
        message = gtfs.gtfs_realtime_pb2.FeedMessage()
        message.header.gtfs_realtime_version = "2.0"
        entity = message.entity.add()
        entity.id = "entity-1"
        entity.trip_update.trip.trip_id = "trip-1"
        entity.trip_update.trip.schedule_relationship = 3
        entity.trip_update.delay = 300

        with patch(
            "backend.integrations.gtfs.request",
            return_value=_Response(content=message.SerializeToString()),
        ):
            payload = gtfs.fetch_realtime("https://feeds.example/trip-updates.pb", "Test Rail")

        self.assertEqual(payload["trips"][0]["status"], "CANCELLED")
        self.assertEqual(payload["trips"][0]["delay_seconds"], 300)
        self.assertEqual(payload["alerts"], [])

    def test_negative_realtime_delay_is_reported_as_early(self):
        message = gtfs.gtfs_realtime_pb2.FeedMessage()
        message.header.gtfs_realtime_version = "2.0"
        entity = message.entity.add()
        entity.id = "entity-early"
        entity.trip_update.trip.trip_id = "trip-early"
        entity.trip_update.delay = -120

        with patch(
            "backend.integrations.gtfs.request",
            return_value=_Response(content=message.SerializeToString()),
        ):
            payload = gtfs.fetch_realtime("https://feeds.example/trip-updates.pb", "Test Rail")

        self.assertEqual(payload["trips"][0]["status"], "EARLY")
        self.assertEqual(payload["trips"][0]["delay_seconds"], -120)

    def test_invalid_realtime_protobuf_is_reported(self):
        with patch(
            "backend.integrations.gtfs.request",
            return_value=_Response(content=b"not protobuf"),
        ):
            with self.assertRaises(ValueError):
                gtfs.fetch_realtime("https://feeds.example/trip-updates.pb", "Test Rail")


class ThingsBoardTests(unittest.TestCase):
    def test_reads_mapped_numeric_telemetry_with_provider_timestamp(self):
        response = _Response({"motor_temperature": [{"ts": 1796128800000, "value": "83.2"}]})
        config = {
            "THINGSBOARD_URL": "https://tb.example",
            "THINGSBOARD_API_KEY": "test-key",
            "THINGSBOARD_DEVICE_ASSETS_JSON": '{"BAG-T5-M3":{"device_id":"device-id","key":"motor_temperature"}}',
        }
        with patch.dict(os.environ, config, clear=True), patch(
            "backend.integrations.thingsboard.request", return_value=response
        ) as request:
            result = thingsboard.fetch_latest()

        self.assertEqual(result[0]["asset_id"], "BAG-T5-M3")
        self.assertEqual(result[0]["value"], 83.2)
        self.assertEqual(result[0]["source"], "ThingsBoard")
        self.assertEqual(
            request.call_args.kwargs["headers"]["X-Authorization"],
            "ApiKey test-key",
        )

    def test_missing_telemetry_key_is_not_reported_as_a_valid_empty_feed(self):
        config = {
            "THINGSBOARD_URL": "https://tb.example",
            "THINGSBOARD_API_KEY": "test-key",
            "THINGSBOARD_DEVICE_ASSETS_JSON": '{"BAG-T5-M3":{"device_id":"device-id","key":"motor_temperature"}}',
        }
        with patch.dict(os.environ, config, clear=True), patch(
            "backend.integrations.thingsboard.request", return_value=_Response({})
        ):
            with self.assertRaisesRegex(ValueError, "omitted telemetry key"):
                thingsboard.fetch_latest()


class IntegrationModeTests(unittest.TestCase):
    def test_provider_event_deduplication_uses_stable_record_id(self):
        cursor = Mock()
        cursor.fetchone.return_value = {"exists": 1}

        exists = asset_health.provider_event_exists(
            cursor,
            "BAG-T5-M3",
            "MQTT",
            datetime(2026, 12, 1, tzinfo=timezone.utc),
            "event-123",
        )

        self.assertTrue(exists)
        query, parameters = cursor.execute.call_args.args
        self.assertIn("source_record_id = %s", query)
        self.assertEqual(parameters, ("BAG-T5-M3", "MQTT", "event-123"))

    def test_live_mode_rejects_demo_scenario_and_manual_sensor_input(self):
        with patch("main.integration_service.get_operating_mode", return_value="LIVE"):
            with self.assertRaises(main.HTTPException) as scenario:
                main.simulate_event(main.DisruptionEventIn(scenario_id="lhr_runway_storm"))
            with self.assertRaises(main.HTTPException) as reading:
                main.record_asset_reading("BAG-T5-M3", main.AssetReadingIn(value=99))

        self.assertEqual(scenario.exception.status_code, 409)
        self.assertEqual(reading.exception.status_code, 409)

    def test_provider_failure_uses_stale_status_when_cache_exists(self):
        with patch(
            "backend.services.integration_service._failure_status",
            return_value="STALE",
        ), patch("backend.services.integration_service._record_source") as record_source:
            result = integration_service._refresh_category(
                "OpenSky Network",
                "flight_tracking",
                lambda: (_ for _ in ()).throw(httpx.ConnectError("offline")),
                lambda item: item["id"],
                datetime.now(timezone.utc),
            )

        self.assertEqual(result["status"], "STALE")
        self.assertIn("offline", result["error"])
        record_source.assert_called_once()


if __name__ == "__main__":
    unittest.main()
