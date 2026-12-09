import re

from django.test import TestCase
from django.urls import reverse


class PrivacyNoticeTest(TestCase):
    def test_public_notice_has_the_page_title_and_ordered_sections(self):
        response = self.client.get(reverse("privacy"))

        self.assertContains(
            response,
            "<title>Privacy notice - Assess and manage your council's cyber resilience - GOV.UK</title>",
            html=True,
        )
        html = response.content.decode()
        main_content = html.split("<main ", 1)[1].split("</main>", 1)[0]
        self.assertEqual(
            re.findall(r"<h([1-6])[^>]*>([^<]+)</h\1>", main_content),
            [
                ("1", "Privacy notice"),
                ("2", "Who we are"),
                ("2", "What data we collect"),
                ("2", "Why we collect your data"),
                ("2", "What we do with your data"),
                ("2", "How long we keep your data"),
                ("2", "Your rights"),
                ("2", "Contact us"),
            ],
        )
        back_link = f'<a class="govuk-back-link" href="{reverse("index")}">Back</a>'
        self.assertContains(response, back_link, html=True)
        self.assertLess(html.index("govuk-phase-banner"), html.index(back_link))
        self.assertLess(html.index(back_link), html.index("<main "))

    def test_back_falls_back_to_start_for_unusable_referrers(self):
        privacy_url = reverse("privacy")
        help_url = reverse("help")
        referrers = [
            f"https://external.example{help_url}",
            f"http://testserver{help_url}",
            f"https://testserver:8080{help_url}",
            f"https://testserver{privacy_url}?source=footer",
            "https://testserver/public/%70rivacy/",
            "https://[malformed/path",
            "https://testserver//external.example/path",
            r"https://testserver/\external.example/path",
        ]
        for referrer in referrers:
            with self.subTest(referrer=referrer):
                response = self.client.get(privacy_url, secure=True, headers={"referer": referrer})

                self.assertContains(
                    response, f'<a class="govuk-back-link" href="{reverse("index")}">Back</a>', html=True
                )
