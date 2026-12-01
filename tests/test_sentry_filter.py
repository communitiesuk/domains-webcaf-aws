from django.test import SimpleTestCase

from webcaf.sentry import scrub_sentry_event


class SentryFilterTests(SimpleTestCase):
    def test_drops_entra_callback_errors_and_transactions(self):
        for event_type in ("error", "transaction"):
            with self.subTest(event_type=event_type):
                event = {
                    "type": event_type,
                    "request": {
                        "url": "https://webcaf.example/admin/entra/callback/?code=secret",
                        "query_string": "code=secret",
                    },
                }
                self.assertIsNone(scrub_sentry_event(event, {}))

    def test_retains_other_events_and_removes_cloudfront_key(self):
        event = {
            "request": {
                "url": "https://webcaf.example/my-account/",
                "headers": {"X-Cf-Key": "secret", "Accept": "text/html"},
            },
        }
        self.assertEqual(scrub_sentry_event(event, {})["request"]["headers"], {"Accept": "text/html"})
