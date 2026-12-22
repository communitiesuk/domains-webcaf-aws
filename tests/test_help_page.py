import re
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from django.utils.html import escape

from tests.test_views.base_view_test import BaseViewTest

HEADING = '<h1 class="govuk-heading-l">Get help with the CAF for local government</h1>'
GUIDANCE_URL = "https://guidance.example.gov.uk/caf/"
WEBINARS_URL = "https://webinars.example.gov.uk/recordings/"


@override_settings(
    ENABLED_2FA=False,
    GET_HELP_GUIDANCE_URL=GUIDANCE_URL,
    GET_HELP_WEBINARS_URL=WEBINARS_URL,
)
class GetHelpPageTest(BaseViewTest):
    def main_content(self, response):
        return re.search(r"<main\b[^>]*>(.*?)</main>", response.content.decode(), re.S).group(1)

    def back_link(self, response):
        links = re.findall(
            r'<a class="govuk-back-link app-back-link--link-colour"\s+href="([^"]*)">Back</a>',
            response.content.decode(),
        )
        self.assertEqual(len(links), 1, "expected exactly one Back link")
        return links[0]

    def link(self, response, text):
        """The attributes of the one link in the main content with this text."""
        tags = re.findall(rf"<a\b([^>]*)>{re.escape(text)}</a>", self.main_content(response))
        self.assertEqual(len(tags), 1, f"expected exactly one link reading {text!r}")
        return dict(re.findall(r'([\w-]+)="([^"]*)"', tags[0]))

    # AC1
    def test_footer_get_help_opens_the_page_signed_out(self):
        for page in [reverse("index"), reverse("cookies"), "/no-such-page/"]:
            with self.subTest(page=page):
                footer = re.search(r"<footer\b.*?</footer>", self.client.get(page).content.decode(), re.S).group(0)
                self.assertIn(f'href="{reverse("help")}"', footer)

        response = self.client.get(reverse("help"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "help.html")
        self.assertContains(response, HEADING, html=True)
        self.assertRegex(response.content.decode(), r"<title>Get help\s+- ")

    def test_footer_get_help_opens_the_page_signed_in(self):
        for role in ["organisation_lead", "organisation_user", "cyber_advisor", "assessor", "reviewer"]:
            with self.subTest(role=role):
                client, _ = self._login_with_role(role, self.test_organisation)
                dashboard = client.get(reverse("my-account"), follow=True)
                footer = re.search(r"<footer\b.*?</footer>", dashboard.content.decode(), re.S).group(0)
                self.assertIn(f'href="{reverse("help")}"', footer)

                response = client.get(reverse("help"))

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, HEADING, html=True)

    def test_footer_old_govassure_help_content_is_gone(self):
        response = self.client.get(reverse("help"))

        for old in ["GovAssure", "dsit.gov.uk", "CAF version 3.2", "ncsc.gov.uk"]:
            self.assertNotIn(old, self.main_content(response))

    # AC2
    def test_back_link_returns_to_the_previous_webcaf_page(self):
        for previous in [reverse("cookies"), reverse("index"), "/my-account/?page=2"]:
            with self.subTest(previous=previous):
                response = self.client.get(reverse("help"), headers={"referer": f"http://testserver{previous}"})

                self.assertEqual(self.back_link(response), f"http://testserver{previous}".replace("&", "&amp;"))

    def test_back_link_escapes_the_previous_page_address(self):
        previous = 'http://testserver/my-account/?a=1&b="><script>alert(1)</script>'

        response = self.client.get(reverse("help"), headers={"referer": previous})

        self.assertEqual(self.back_link(response), escape(previous))
        self.assertNotIn("<script>alert(1)</script>", response.content.decode())

    def test_back_link_follows_the_page_a_signed_in_person_came_from(self):
        client, _ = self._login_with_role("organisation_lead", self.test_organisation)
        previous = f"http://testserver{reverse('view-profiles')}"

        response = client.get(reverse("help"), headers={"referer": previous})

        self.assertEqual(self.back_link(response), previous)
        self.assertEqual(client.get(self.back_link(response)).status_code, 200)

    def test_back_link_ignores_addresses_outside_webcaf(self):
        unsafe = [
            "https://evil.example/",
            "http://evil.example/public/help/",
            "//evil.example/",
            "http://testserver.evil.example/",
            "http://testserver@evil.example/",
            "javascript:alert(1)",
            "/public/cookies/",
            "",
        ]
        for referrer in unsafe:
            with self.subTest(referrer=referrer):
                response = self.client.get(reverse("help"), headers={"referer": referrer})

                self.assertEqual(self.back_link(response), reverse("index"))

    def test_back_link_does_not_downgrade_a_secure_page(self):
        response = self.client.get(reverse("help"), secure=True, headers={"referer": "http://testserver/"})

        self.assertEqual(self.back_link(response), reverse("index"))

    def test_back_link_without_a_previous_page_goes_to_the_start_page_or_dashboard(self):
        self.assertEqual(self.back_link(self.client.get(reverse("help"))), reverse("index"))

        client, _ = self._login_with_role("organisation_lead", self.test_organisation)
        self.assertEqual(self.back_link(client.get(reverse("help"))), reverse("my-account"))

    def test_back_link_never_points_at_the_help_page_itself(self):
        help_url = f"http://testserver{reverse('help')}"

        response = self.client.get(reverse("help"), headers={"referer": help_url})

        self.assertEqual(self.back_link(response), reverse("index"))

    def test_back_link_never_points_at_the_help_page_with_a_different_query_string(self):
        help_url = f"http://testserver{reverse('help')}"
        cases = [
            (reverse("help"), f"{help_url}?source=footer"),
            (f"{reverse('help')}?source=footer", help_url),
            (f"{reverse('help')}?a=1", f"{help_url}?b=2"),
        ]
        for current, referrer in cases:
            with self.subTest(current=current, referrer=referrer):
                response = self.client.get(current, headers={"referer": referrer})

                self.assertEqual(self.back_link(response), reverse("index"))

    # AC3
    def test_guidance_and_webinar_links_open_in_a_new_tab(self):
        response = self.client.get(reverse("help"))
        expected = {
            "Read the CAF for local government guidance (opens in new tab)": GUIDANCE_URL,
            "Watch previous webinars on the Local Digital website (opens in new tab)": WEBINARS_URL,
        }

        for text, url in expected.items():
            with self.subTest(link=text):
                attributes = self.link(response, text)
                self.assertEqual(attributes["href"], url)
                self.assertEqual(attributes["target"], "_blank")
                self.assertEqual(attributes["rel"], "noreferrer noopener")

    def test_only_the_two_external_links_open_in_a_new_tab(self):
        main = self.main_content(self.client.get(reverse("help")))

        self.assertEqual(main.count('target="_blank"'), 2)

    # AC4 and the order in AC6
    def test_sections_are_in_the_design_order(self):
        main = self.main_content(self.client.get(reverse("help")))

        self.assertEqual(
            re.findall(r"<h[12]\b[^>]*>(.*?)</h[12]>", main, re.S),
            [
                "Get help with the CAF for local government",
                "Read the guidance",
                "Contact the CAF team",
                "Watch previous webinars",
                "Contact your WARP",
                "Give feedback",
            ],
        )

    def test_sections_have_the_specified_text(self):
        response = self.client.get(reverse("help"))

        for paragraph in [
            'Email <a href="mailto:caf@localdigital.gov.uk" class="govuk-link">caf@localdigital.gov.uk</a> '
            "to ask a question, report a problem or share feedback. We aim to reply within 5 working days.",
            "MHCLG runs regular webinars on the CAF and the independent assurance process.",
            "Your Warning, Advice and Reporting Point (WARP) can help with local cyber issues "
            "and share how other councils are dealing with them.",
            "Tell us what worked, what did not, or what is missing. We read every response.",
        ]:
            with self.subTest(paragraph=paragraph):
                self.assertContains(response, f'<p class="govuk-body">{paragraph}</p>', html=True)
        self.assertNotContains(response, "cafsupport@communities.gov.uk")

    def test_sections_back_link_comes_before_the_heading(self):
        html = self.client.get(reverse("help")).content.decode()

        self.assertLess(html.index("govuk-back-link"), html.index("<h1"))

    def test_beta_phase_banner_has_the_design_text(self):
        with patch.dict("os.environ", {"ENVIRONMENT": "staging"}):
            html = self.client.get(reverse("help")).content.decode()

        banner = re.search(r'<div class="govuk-phase-banner\b.*?</div>\s*</div>', html, re.S).group(0)
        self.assertRegex(banner, r"<strong[^>]*>\s*Beta\s*</strong>")
        self.assertRegex(
            banner,
            r"This is a new service\. Your <a class='govuk-link' href='[^']+' target='_blank' "
            r"rel='noreferrer noopener'>feedback</a> will help us improve it\.",
        )

    # AC5
    def test_give_feedback_button_goes_to_the_feedback_form(self):
        attributes = self.link(self.client.get(reverse("help")), "Give feedback")
        self.assertEqual(attributes["href"], reverse("feedback"))
        self.assertEqual(attributes["class"], "govuk-button govuk-button--secondary govuk-!-font-weight-bold")
        self.assertNotIn("target", attributes)

    def test_give_feedback_button_opens_the_form_signed_out_and_signed_in(self):
        signed_in, _ = self._login_with_role("organisation_user", self.test_organisation)
        for name, client in [("signed out", self.client), ("signed in", signed_in)]:
            with self.subTest(name):
                href = self.link(client.get(reverse("help")), "Give feedback")["href"]

                response = client.get(href, headers={"referer": f"http://testserver{reverse('help')}"})

                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "feedback/form.html")
                self.assertContains(response, "Give feedback on this service")


@override_settings(ENABLED_2FA=False)
class GetHelpPageDefaultLinksTest(BaseViewTest):
    """The addresses the page uses when no GET_HELP_* variable is set."""

    def href(self, text):
        main = re.search(r"<main\b[^>]*>(.*?)</main>", self.client.get(reverse("help")).content.decode(), re.S).group(1)
        hrefs = re.findall(rf'<a\b[^>]*\bhref="([^"]*)"[^>]*>{re.escape(text)}</a>', main)
        self.assertEqual(len(hrefs), 1, f"expected exactly one link reading {text!r}")
        return hrefs[0]

    def test_guidance_link_goes_to_the_caf_guidance_on_security_gov_uk(self):
        self.assertEqual(
            self.href("Read the CAF for local government guidance (opens in new tab)"),
            "https://www.security.gov.uk/policy-and-guidance/cyber-assessment-framework-caf-for-local-government/",
        )

    def test_give_feedback_button_goes_to_the_feedback_form_without_any_setting(self):
        self.assertEqual(self.href("Give feedback"), "/public/feedback/")
