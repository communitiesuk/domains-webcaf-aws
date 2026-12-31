"""CS-940: Gunicorn access logs must not include feedback query strings or referrers."""

from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from gunicorn.glogging import Logger

from gunicorn_conf import access_log_format


class GunicornAccessLogTest(TestCase):
    def access_line(self, path, query, referrer):
        # Exercise Gunicorn's own access logging and formatting without modifying
        # the process-wide logger configuration or starting a real server.
        logger = Logger.__new__(Logger)
        logger.cfg = SimpleNamespace(access_log_format=access_log_format)
        logger._access_log_enabled = True
        logger.access_log = Mock()
        query_suffix = f"?{query}" if query else ""
        environ = {
            "REQUEST_METHOD": "GET",
            "RAW_URI": path + query_suffix,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "SERVER_PROTOCOL": "HTTP/1.1",
            "HTTP_REFERER": referrer,
            "HTTP_USER_AGENT": "Test browser",
            "REMOTE_ADDR": "127.0.0.1",
        }
        response = SimpleNamespace(status="200 OK", sent=120, headers=[("trace_id", "test-session")])
        logger.access(response, [], environ, timedelta(milliseconds=100))
        logger.access_log.info.assert_called_once()
        fmt, atoms = logger.access_log.info.call_args.args
        return fmt % atoms

    def test_access_log_omits_query_strings_and_referrers(self):
        feedback_path = "/admin/webcaf/feedback/"
        query = "text=private-feedback&email=person%40example.gov.uk"
        referrer = f"https://webcaf.example.gov.uk{feedback_path}?{query}"

        requests = (
            (feedback_path, query),
            ("/admin/", ""),
            ("/oidc/callback/", query),
            ("/admin/entra/callback/", query),
        )
        for path, request_query in requests:
            with self.subTest(path=path):
                line = self.access_line(path, request_query, referrer)
                self.assertNotIn("private-feedback", line)
                self.assertNotIn("person%40example.gov.uk", line)
                self.assertNotIn(referrer, line)
                self.assertIn(f"GET {path} HTTP/1.1 200 120 0.100000 - Test browser", line)
                self.assertIn("sess=test-session", line)
                self.assertIn("Test browser", line)
