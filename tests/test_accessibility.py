import re

from django.test import TestCase, override_settings
from django.urls import reverse

from tests.test_views.base_view_test import BaseViewTest


@override_settings(FOOTER_ACCESSIBILITY_STATEMENT_ENABLED=True)
class AccessibilityStatementTest(TestCase):
    def test_statement_is_public_and_shows_the_required_content_in_order(self):
        response = self.client.get(reverse("accessibility"))

        self.assertTemplateUsed(response, "accessibility_statement.html")
        self.assertContains(
            response,
            "<title>Accessibility statement - Assess and manage your council's cyber resilience - GOV.UK</title>",
            html=True,
        )
        html = response.content.decode()
        main_content = html.split("<main ", 1)[1].split("</main>", 1)[0]
        self.assertEqual(
            re.findall(r"<h([12])[^>]*>\s*([^<]+?)\s*</h\1>", main_content),
            [
                ("1", "Accessibility statement"),
                ("2", "How accessible this service is"),
                ("2", "Feedback and contact information"),
                ("2", "Enforcement procedure"),
            ],
        )
        introduction = "This statement applies to the Assess and manage your council's cyber resilience service."
        self.assertInHTML(f'<p class="govuk-body">{introduction}</p>', main_content)
        self.assertLess(main_content.index(introduction), main_content.index("How accessible this service is"))
        self.assertInHTML(
            '<p class="govuk-body">If you need information in a different format, email '
            '<a class="govuk-link" href="mailto:caf@localdigital.gov.uk">caf@localdigital.gov.uk</a>.</p>',
            main_content,
        )
        back_link = f'<a class="govuk-back-link" href="{reverse("index")}">Back</a>'
        self.assertContains(response, back_link, html=True)
        self.assertLess(html.index(back_link), html.index("<main "))

    def test_back_falls_back_to_start_if_the_referrer_is_unusable(self):
        statement_url = reverse("accessibility")
        help_url = reverse("help")
        referrers = [
            f"https://external.example{help_url}",
            f"http://testserver{help_url}",
            f"https://testserver:8080{help_url}",
            "https://[malformed/path",
            "https://testserver//external.example/path",
            r"https://testserver/\external.example/path",
            f"https://testserver{statement_url}?source=footer",
        ]
        for referrer in referrers:
            with self.subTest(referrer=referrer):
                response = self.client.get(statement_url, secure=True, headers={"referer": referrer})

                self.assertContains(
                    response, f'<a class="govuk-back-link" href="{reverse("index")}">Back</a>', html=True
                )


@override_settings(FOOTER_ACCESSIBILITY_STATEMENT_ENABLED=False)
class DisabledAccessibilityStatementTest(BaseViewTest):
    def test_direct_url_serves_only_the_existing_statement_signed_in_and_signed_out(self):
        signed_in, _ = self._login_with_role("organisation_lead", self.test_organisation)
        statement_url = reverse("accessibility")

        for auth_state, client in [("signed out", self.client), ("signed in", signed_in)]:
            with self.subTest(auth_state=auth_state):
                response = client.get(statement_url)

                self.assertTemplateUsed(response, "accessibility.html")
                self.assertTemplateNotUsed(response, "accessibility_statement.html")
                self.assertContains(response, "Accessibility statement for 'Complete a WebCAF self-assessment'")
                self.assertNotContains(response, "[To be completed after the accessibility audit.")
                self.assertNotContains(response, "[Standard EHRC wording to be added.]")
                self.assertNotContains(
                    response,
                    f'<a class="govuk-footer__link" href="{statement_url}">Accessibility statement</a>',
                    html=True,
                )
