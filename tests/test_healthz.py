from django.test import SimpleTestCase, override_settings
from django.urls import reverse

WEBCAF_HOST = "webcaf.example.gov.uk"
ALB_HEADERS = {"host": "10.0.1.23:8010", "user-agent": "ELB-HealthChecker/2.0"}


@override_settings(DEBUG=False, ALLOWED_HOSTS=[WEBCAF_HOST])
class HealthCheckTest(SimpleTestCase):
    def test_get_healthz_accepts_alb_probe(self):
        response = self.client.get("/healthz", headers=ALB_HEADERS)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"OK")
        self.assertEqual(response.headers["Content-Type"], "text/plain")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_ordinary_route_still_accepts_configured_host(self):
        response = self.client.get(reverse("cookies"), headers={"host": WEBCAF_HOST}, secure=True)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "cookies.html")

    def test_host_validation_applies_outside_exact_get_healthz(self):
        for method, path in (
            ("GET", reverse("cookies")),
            ("GET", "/healthz/"),
            ("HEAD", "/healthz"),
            ("POST", "/healthz"),
        ):
            with self.subTest(method=method, path=path):
                response = self.client.generic(method, path, headers=ALB_HEADERS)

                self.assertEqual(response.status_code, 400)
