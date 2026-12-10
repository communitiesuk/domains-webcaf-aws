import re

from django.urls import reverse

from tests.test_views.base_view_test import BaseViewTest


class PrivacyNoticeTest(BaseViewTest):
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

    def test_back_falls_back_to_start_or_dashboard_for_unusable_referrers(self):
        client, _ = self._login_with_role("organisation_lead", self.test_organisation)
        privacy_url = reverse("privacy")
        help_url = reverse("help")
        referrers = [
            None,
            f"https://external.example{help_url}",
            f"http://testserver{help_url}",
            f"https://testserver:8080{help_url}",
            f"https://testserver{privacy_url}?source=footer",
            "https://testserver/public/%70rivacy/",
            f"https://testserver{reverse('data-usage-policy')}?source=bookmark",
            "https://[malformed/path",
            "https://testserver//external.example/path",
            r"https://testserver/\external.example/path",
        ]
        for browser, fallback in [(self.client, "index"), (client, "my-account")]:
            for referrer in referrers:
                with self.subTest(fallback=fallback, referrer=referrer):
                    headers = {"referer": referrer} if referrer is not None else {}
                    response = browser.get(privacy_url, secure=True, headers=headers)

                    self.assertContains(
                        response, f'<a class="govuk-back-link" href="{reverse(fallback)}">Back</a>', html=True
                    )

    def test_old_policy_address_redirects_to_the_notice(self):
        client, _ = self._login_with_role("organisation_lead", self.test_organisation)
        for browser, fallback in [(self.client, "index"), (client, "my-account")]:
            with self.subTest(fallback=fallback):
                response = browser.get("/public/data-usage-policy/", follow=True)

                self.assertEqual(response.redirect_chain, [(reverse("privacy"), 302)])
                self.assertContains(response, '<h1 class="govuk-heading-xl">Privacy notice</h1>', html=True)
                self.assertContains(
                    response, f'<a class="govuk-back-link" href="{reverse(fallback)}">Back</a>', html=True
                )

    def test_old_policy_address_is_not_listed_on_help_or_in_the_sitemap(self):
        for url in [reverse("help"), "/sitemap.xml"]:
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertNotContains(response, reverse("data-usage-policy"))
