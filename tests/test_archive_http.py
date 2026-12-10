from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from service.application import Application
from service.domain import workflow
from service.http_api import ApiServer
from tests.test_archive import ticket_input


class ArchiveHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.app = Application(Path(directory.name) / "http-archive.sqlite", workflow.configure,
                              workflow.ACTIONS, workflow.REPLAY_ACTIONS)
        cls.api = ApiServer(("127.0.0.1", 0), cls.app)
        cls.addClassCleanup(cls.api.server_close)
        worker = Thread(target=cls.api.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 2)
        cls.addClassCleanup(cls.api.shutdown)

    def post(self, action, body, headers=None):
        conn = HTTPConnection(*self.api.server_address, timeout=3)
        self.addCleanup(conn.close)
        conn.request("POST", f"/v1/actions/{action}", json.dumps(body),
                     {"Content-Type": "application/json", **(headers or {})})
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_archive_ticket_lifecycle_over_http_with_idempotency(self):
        status, body = self.post("open-archive-ticket", ticket_input("http-ticket"))
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["next"]["question"], "seal")

        status, first = self.post("accept-archive-inquiry",
                                  {"ticket": "http-ticket", "at": 100},
                                  {"Idempotency-Key": "http-accept-1"})
        self.assertEqual(status, 200)
        status, replay = self.post("accept-archive-inquiry",
                                   {"ticket": "http-ticket", "at": 100},
                                   {"Idempotency-Key": "http-accept-1"})
        self.assertEqual(status, 200)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["result"], first["result"])

        status, body = self.post("answer-archive-inquiry",
                                 {"ticket": "http-ticket", "seq": 1, "at": 101, "answer": "same"})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["state"], "resolved")

        status, body = self.post("read-archive-ticket", {"ticket": "http-ticket"})
        self.assertEqual(status, 200)
        record, = body["result"]["acceptances"]
        self.assertEqual((record["copies"], record["fee"], record["cap"]), (["a"], 1, 4))

    def test_invalid_ticket_input_returns_422(self):
        bad = ticket_input("bad-ticket")
        bad["scenarios"][0]["groups"] = [["a"]]  # 没有覆盖联号 b
        status, body = self.post("open-archive-ticket", bad)
        self.assertEqual(status, 422)
        self.assertEqual(body["error"]["code"], "invalid_action_input")


if __name__ == '__main__':
    unittest.main()
