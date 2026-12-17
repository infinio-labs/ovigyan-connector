"""Regression tests for the findings of the full review: each one failed before its fix."""
import http.server
import threading
import urllib.error
from datetime import datetime
from types import SimpleNamespace as Row

import pytest

from ovigyan_connector import netutil
from ovigyan_connector.adapters import EsslX2008Adapter
from ovigyan_connector.cloud import CloudClient, CloudError
from ovigyan_connector.outbox import Outbox
from ovigyan_connector.state import LocalDevice, StateStore
from ovigyan_connector.transport import EventTransport


class _Server:
    """A throwaway local web server: `handler(request_handler)` answers every GET and POST."""

    def __init__(self, handler):
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                handler(self)

            do_POST = do_GET

            def log_message(self, *args):
                pass

        self.http = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        outer.seen = []

    def close(self):
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def servers():
    made = []

    def make(handler):
        made.append(_Server(handler))
        return made[-1]

    yield make
    for server in made:
        server.close()


class TestNoRedirects:
    def test_the_credential_is_never_sent_to_where_a_redirect_points(self, servers):
        seen = []
        target = servers(lambda h: (seen.append(h.headers.get("authorization")), h.send_response(200), h.end_headers(), h.wfile.write(b"{}")))
        front = servers(lambda h: (h.send_response(302), h.send_header("location", target.url + "/x"), h.end_headers()))
        client = CloudClient(front.url, "ovigyan_conn_secret", max_retries=0)
        with pytest.raises(CloudError):
            client.config()
        assert seen == []

    def test_event_delivery_refuses_a_redirect_too(self, servers):
        seen = []
        target = servers(lambda h: (seen.append(h.headers.get("authorization")), h.send_response(200), h.end_headers(), h.wfile.write(b"{}")))
        front = servers(lambda h: (h.send_response(307), h.send_header("location", target.url), h.end_headers()))
        transport = EventTransport(front.url + "/api/attendance/device-events", "", "SN1", credential="ovigyan_conn_secret", max_retries=0)
        with pytest.raises(urllib.error.HTTPError):
            transport.send([{"eventId": "1"}])
        assert seen == []


class TestBadAnswers:
    def test_an_empty_heartbeat_answer_is_fine(self, servers):
        site = servers(lambda h: (h.send_response(200), h.send_header("content-length", "0"), h.end_headers()))
        assert EventTransport(site.url + "/api/attendance/device-events", "", "SN1", credential="c", max_retries=0).heartbeat() == {}

    def test_an_answer_that_is_not_json_does_not_stop_the_other_terminals(self, tmp_path, monkeypatch):
        from fake_cloud import PAIR_KEY, FakeCloud
        from ovigyan_connector.service import ConnectorService

        with FakeCloud() as cloud:
            service = ConnectorService(StateStore(tmp_path), http_retries=0, retry_backoff_seconds=0, reader=lambda d, tz: [])
            service.pair(cloud.url, PAIR_KEY)
            state = service.store.load()
            state.devices = [LocalDevice(host="10.0.0.1", serial="A1"), LocalDevice(host="10.0.0.2", serial="B2")]
            service.store.save(state)
            cloud.approve("A1")
            cloud.approve("B2")

            def not_json(self, url, body):
                raise ValueError("Expecting value")  # what json.loads raises on a proxy's HTML page

            monkeypatch.setattr(EventTransport, "_send_request", not_json)
            report = service.run_cycle()
        assert report.connector == "ok" and [d.serial for d in report.devices] == ["A1", "B2"]
        assert all("Could not reach the school's server" in d.message for d in report.devices)


class TestDamagedRecord:
    def test_one_unreadable_record_does_not_hide_the_others(self, monkeypatch, capsys):
        good = Row(user_id="7", timestamp=datetime(2026, 1, 1, 9, 0), punch=0, status=1, uid=1)
        bad = Row(user_id="8", timestamp=None, punch=0, status=1, uid=2)
        later = Row(user_id="9", timestamp=datetime(2026, 1, 1, 9, 5), punch=0, status=1, uid=3)

        class Conn:
            def get_attendance(self):
                return [good, bad, later]

            def disconnect(self):
                pass

        class FakeZK:
            def __init__(self, *a, **k):
                pass

            def connect(self):
                return Conn()

        import sys
        import types

        module = types.ModuleType("zk")
        module.ZK = FakeZK
        monkeypatch.setitem(sys.modules, "zk", module)
        events = EsslX2008Adapter("10.0.0.5", 4370, 0, 5, "Asia/Kolkata").read_events()
        assert [e.device_user_id for e in events] == ["7", "9"]
        assert "skipped an unreadable record" in capsys.readouterr().err


class TestStateFromANewerVersion:
    def test_a_field_this_version_does_not_know_is_ignored(self, tmp_path):
        store = StateStore(tmp_path)
        store.home.mkdir(parents=True, exist_ok=True)
        store.path.write_text('{"status":"paired","devices":[{"host":"10.0.0.1","port":4370,"password":0,"serial":"A1","brand_new_field":"x"}],"future":1}')
        assert [d.serial for d in store.load().devices] == ["A1"]


class TestLocalPage:
    def test_a_non_ascii_cookie_or_link_is_refused_not_a_crash(self, tmp_path):
        import http.client

        from ovigyan_connector.service import ConnectorService
        from ovigyan_connector.ui import COOKIE, UiServer

        service = ConnectorService(StateStore(tmp_path))
        server = UiServer(service, 0)
        server.start()
        try:
            for path, headers in (("/?t=%C3%A9%C3%A9", {}), ("/api/status", {"cookie": f"{COOKIE}=é"})):
                conn = http.client.HTTPConnection("127.0.0.1", server.port)
                conn.request("GET", path, headers={"host": f"127.0.0.1:{server.port}", **{k: v.encode("utf-8").decode("latin-1") for k, v in headers.items()}})
                assert conn.getresponse().status in {401, 403}
        finally:
            server.shutdown()
            server.server_close()

    @pytest.mark.skipif(__import__("os").name != "posix", reason="POSIX permissions")
    def test_the_page_secret_is_owner_only(self, tmp_path):
        from ovigyan_connector.service import ConnectorService
        from ovigyan_connector.ui import ui_token

        service = ConnectorService(StateStore(tmp_path))
        ui_token(service)
        assert (tmp_path / "ui-token").stat().st_mode & 0o777 == 0o600


class TestAddingATerminalDoesNotHoldTheLock:
    def test_the_page_is_not_held_up_while_a_terminal_is_probed(self, tmp_path):
        from ovigyan_connector.devices import DeviceInfo
        from ovigyan_connector.service import ConnectorService

        entered, release = threading.Event(), threading.Event()

        def slow_probe(host, port, password, timeout):
            entered.set()
            release.wait(5)
            return DeviceInfo("SN9", "X2008", "1.0")

        service = ConnectorService(StateStore(tmp_path), prober=slow_probe)
        worker = threading.Thread(target=service.add_device, args=("10.0.0.9",))
        worker.start()
        assert entered.wait(5)
        got = service._lock.acquire(timeout=1)  # another thread (the loop, or another page request) can still work
        assert got
        service._lock.release()
        release.set()
        worker.join(5)
        assert [d.serial for d in service.store.load().devices] == ["SN9"]


class TestOutbox:
    def test_a_whole_terminal_read_is_queued_once_and_skips_what_was_delivered(self):
        box = Outbox(":memory:")
        box.enqueue_many([("a", {"n": 1}), ("b", {"n": 2})])
        box.acknowledge(["a"])
        box.enqueue_many([("a", {"n": 1}), ("b", {"n": 2}), ("c", {"n": 3})])
        assert [event_id for event_id, _ in box.pending()] == ["b", "c"]


class TestUpdateFolder:
    def test_root_does_not_follow_a_link_in_place_of_the_updates_folder(self, tmp_path):
        from ovigyan_connector.updater import apply_staged

        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "ovigyan-connector").write_bytes(b"keep me")
        (tmp_path / "updates").symlink_to(elsewhere)
        assert "link" in apply_staged(tmp_path, tmp_path / "installed")
        assert (elsewhere / "ovigyan-connector").read_bytes() == b"keep me"


def test_the_error_reporter_is_pinned_to_the_version_it_was_written_for():
    from pathlib import Path

    assert "sentry-sdk>=2.0,<3" in (Path(__file__).parent.parent / "pyproject.toml").read_text()
