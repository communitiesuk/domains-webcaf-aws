from django.test import SimpleTestCase

from webcaf.sentry import scrub_sentry_event, scrub_sentry_span


class SentryFilterTests(SimpleTestCase):
    def test_drops_entra_callback_error_event(self):
        event = {
            "request": {
                "url": "https://webcaf.example/admin/entra/callback/?code=secret",
                "query_string": "code=secret",
            },
        }
        self.assertIsNone(scrub_sentry_event(event, {}))

    def test_drops_entra_callback_span(self):
        for name in ("url.path", "url.full"):
            with self.subTest(name=name):
                span = {
                    "attributes": {
                        name: {"value": "/admin/entra/callback/?code=secret", "type": "string"},
                    },
                }
                self.assertIsNone(scrub_sentry_span(span, {}))

    def test_retains_other_spans_and_removes_cloudfront_key(self):
        span = {
            "attributes": {
                "url.path": {"value": "/my-account/", "type": "string"},
                "http.request.header.x-cf-key": {"value": ["secret"], "type": "array"},
            },
        }
        self.assertEqual(
            scrub_sentry_span(span, {})["attributes"],
            {"url.path": {"value": "/my-account/", "type": "string"}},
        )

    def test_retains_other_events_and_removes_cloudfront_key(self):
        event = {
            "request": {
                "url": "https://webcaf.example/my-account/",
                "headers": {"X-Cf-Key": "secret", "Accept": "text/html"},
            },
        }
        self.assertEqual(scrub_sentry_event(event, {})["request"]["headers"], {"Accept": "text/html"})
