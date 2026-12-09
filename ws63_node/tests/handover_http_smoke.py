"""HTTP smoke test for signoff submit/query and cross-zone protection."""
import json
from pathlib import Path
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ws63_node" / "dashboard"))
from server import Handler, Server, load_zones
from handover_signoff_smoke import case_dir, make_complete


def request_json(url, method="GET", payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urlopen(request) as response:
        return response.status, json.load(response)


def main():
    root = case_dir("http")
    east_watch, east_acks, now = make_complete(root, "east")
    west_watch, west_acks, _ = make_complete(root, "west")
    west_acks.write_text("[]", encoding="utf-8")
    config = root / "zones.json"
    config.write_text(json.dumps([
        {"id": "east", "name": "东区", "watch": east_watch.name, "confirmations": east_acks.name, "port": "off"},
        {"id": "west", "name": "西区", "watch": west_watch.name, "confirmations": west_acks.name, "port": "off"},
    ]), encoding="utf-8")
    with Server(("127.0.0.1", 0), Handler) as server:
        server.zones = load_zones(config)
        server.default_zone = "east"
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        base = "http://127.0.0.1:%d" % server.server_port
        try:
            status, created = request_json(base + "/api/signoff", "POST",
                                           {"zone": "east", "session": 469414747, "event_id": 2})
            assert status == 200 and created["created"] and created["signed"]
            status, duplicate = request_json(base + "/api/signoff", "POST",
                                             {"zone": "east", "session": 469414747, "event_id": 2})
            assert status == 200 and not duplicate["created"] and duplicate["record"] == created["record"]
            status, queried = request_json(base + "/api/signoff?zone=east&key=469414747:2")
            assert status == 200 and queried["signed"] and queried["record"] == created["record"]
            with urlopen(Request(base + "/api/signoff", data=json.dumps(
                    {"zone": "west", "session": 469414747, "event_id": 2}).encode("utf-8"),
                    method="POST", headers={"Content-Type": "application/json"})):
                raise AssertionError("west signoff unexpectedly accepted")
        except HTTPError as error:
            assert error.code == 409
            body = json.load(error)
            assert "confirmation" in body["missing"]
        finally:
            server.shutdown()
            worker.join()
    print(json.dumps({"status": "pass", "created": True, "duplicate_returns_original": True,
                      "query_after_submit": True, "cross_zone_missing_confirmation_blocked": True}, ensure_ascii=False))


if __name__ == "__main__":
    main()
