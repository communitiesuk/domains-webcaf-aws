import re
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from webcaf.webcaf.models import (
    AllowedEmailDomain,
    Organisation,
    OrganisationEmailDomain,
    OrgRegistration,
    RegistrationStatus,
    UserProfile,
    UserProfileRole,
)
from webcaf.webcaf.utils.council_registration import (
    ADDITIONAL_COUNCILS,
    CONFIRMED_COUNCIL,
    NEEDS_OTHER_COUNCILS,
    matching_councils,
)
from webcaf.webcaf.utils.registration import complete_registration, record_decision, save_details, submit_registration


class CouncilMatchingTest(TestCase):
    def test_only_active_council_links_for_the_exact_normalised_domain(self):
        domain = AllowedEmailDomain.objects.create(domain="münchen.example")
        other = AllowedEmailDomain.objects.create(domain="other.example")
        first = Organisation.objects.create(name="A Council", organisation_type="council", gss_code="E06000001")
        second = Organisation.objects.create(name="B Council", organisation_type="council", gss_code="E06000002")
        retired = Organisation.objects.create(name="C Council", organisation_type="council", gss_code="E06000003")
        OrganisationEmailDomain.objects.create(domain=domain, organisation=second)
        OrganisationEmailDomain.objects.create(domain=domain, organisation=first, is_primary=True)
        OrganisationEmailDomain.objects.create(domain=domain, organisation=retired, status="retired")
        OrganisationEmailDomain.objects.create(domain=other, organisation=retired)
        for kind in ("mhclg", "independent-assurer"):
            org = Organisation.objects.create(name=kind, organisation_type=kind)
            OrganisationEmailDomain.objects.create(domain=domain, organisation=org)

        self.assertEqual(matching_councils("person@MÜNCHEN.EXAMPLE."), [first, second])
        self.assertEqual(matching_councils("person@sub.münchen.example"), [])

    def test_missing_or_invalid_email_has_no_match(self):
        for email in ("", "missing-domain", "@example.gov.uk", "a@@example.gov.uk", "a@bad..domain"):
            with self.subTest(email=email):
                self.assertEqual(matching_councils(email), [])


@override_settings(
    SSO_MODE="internal-access",
    COUNCIL_REGISTRATION_ENABLED=True,
    FOOTER_ACCESSIBILITY_STATEMENT_ENABLED=True,
    ENABLED_2FA=False,
    LOGIN_URL="oidc_authentication_init",
    AUTHENTICATION_BACKENDS=("webcaf.auth.OIDCBackend", "django.contrib.auth.backends.ModelBackend"),
    OIDC_RP_CLIENT_ID="test-client",
    OIDC_RP_CLIENT_SECRET="test-secret",  # pragma: allowlist secret
    OIDC_OP_TOKEN_ENDPOINT="https://example.test/token",
    OIDC_OP_USER_ENDPOINT="https://example.test/userinfo",
    OIDC_OP_JWKS_ENDPOINT="https://example.test/jwks",
)
class CouncilRegistrationTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="claimant", email="person@example.gov.uk")
        cls.council = Organisation.objects.create(
            name="West & East Council", organisation_type="council", gss_code="E06000001"
        )
        cls.other = Organisation.objects.create(name="Other Council", organisation_type="council", gss_code="E06000002")
        cls.domain = AllowedEmailDomain.objects.create(domain="example.gov.uk")
        cls.link = OrganisationEmailDomain.objects.create(domain=cls.domain, organisation=cls.council)
        cls.start = reverse("register-your-council")
        cls.confirm = reverse("confirm-council")
        cls.others = reverse("other-councils")

    def setUp(self):
        self.client.force_login(self.user, backend="webcaf.auth.OIDCBackend")

    def answer(self, value):
        return self.client.post(self.confirm, {"suggestion": self.council.pk, "confirmation": value})

    def answer_others(self, value, *, change=None):
        query = {"change": change} if change else None
        return self.client.post(
            reverse("other-councils", query=query), {"council": self.council.pk, "other_councils": value}
        )

    def select_additional_council(self):
        self.assertRedirects(self.answer("yes"), self.others)
        self.assertRedirects(self.answer_others("yes"), reverse("select-other-councils"), fetch_redirect_response=False)
        # Screen 29 (CS-985) will populate these IDs after validating the selection.
        session = self.client.session
        session[ADDITIONAL_COUNCILS] = [self.other.pk]
        session.save()

    def assert_no_access(self):
        self.assertFalse(OrgRegistration.objects.filter(claimant=self.user).exists())
        self.assertFalse(UserProfile.objects.filter(user=self.user).exists())
        self.assertFalse(UserProfileRole.objects.filter(user_profile__user=self.user).exists())
        self.assertNotIn("current_profile_id", self.client.session)
        self.assertEqual(self.client.get(reverse("view-draft-assessments")).status_code, 403)

    @patch.dict("os.environ", ENVIRONMENT="staging")
    def test_single_match_introduction_and_confirmation(self):
        self.assertRedirects(self.client.get(reverse("my-account")), self.start)
        intro = self.client.get(self.start)
        self.assertContains(
            intro, "<title>Register your council – Assess and manage your council’s cyber resilience – GOV.UK</title>"
        )
        self.assertContains(intro, 'class="govuk-heading-l ')
        self.assertContains(
            intro, "You have signed in. Before you can use this service, you need to register your council."
        )
        self.assertContains(
            intro,
            "We will use your email address to suggest your council. You can also request access to other councils if you need it.",
        )
        self.assertContains(
            intro,
            "The Ministry of Housing, Communities and Local Government (MHCLG) will check your request before giving you access.",
        )
        self.assertNotContains(intro, "govuk-back-link")
        self.assertRedirects(self.client.post(self.start), self.confirm)
        question = self.client.get(self.confirm)
        self.assertContains(
            question,
            "<title>Is this your council? – Assess and manage your council’s cyber resilience – GOV.UK</title>",
        )
        self.assertContains(question, f'href="{self.start}">Back</a>')
        self.assertContains(question, 'class="govuk-caption-l ')
        self.assertContains(
            question, '<h1 class="govuk-fieldset__heading">Is West &amp; East Council your&nbsp;council?</h1>'
        )
        self.assertContains(question, 'aria-describedby="council-hint"')
        self.assertContains(
            question, "We matched your email address to this council. Check it is right before you continue."
        )
        self.assertContains(question, 'type="radio"', count=2)
        self.assertContains(question, "Yes, this is my council")
        self.assertContains(question, "No, this is not my council")
        self.assertNotContains(question, " checked")
        for page in (intro, question):
            self.assertContains(page, "Sign out")
            self.assertContains(page, "Beta")
            self.assertContains(page, "This is a new service.")
            self.assertContains(page, 'class="govuk-button ')
            self.assertNotContains(page, "Dashboard")
            self.assertNotContains(page, self.user.email)
            for label in ("Get help", "Cookies", "Accessibility statement", "Privacy notice"):
                self.assertContains(page, label)
        self.assertNotIn(CONFIRMED_COUNCIL, self.client.session)

    def test_yes_is_retained_in_the_session_only_and_can_be_changed_to_no(self):
        self.assertRedirects(self.answer("yes"), reverse("other-councils"), fetch_redirect_response=False)
        self.assertEqual(self.client.session[CONFIRMED_COUNCIL], self.council.pk)
        self.assertContains(self.client.get(self.confirm), 'value="yes" required checked')
        self.assert_no_access()
        self.assertRedirects(self.answer("no"), reverse("incorrect-council"), fetch_redirect_response=False)
        self.assertNotIn(CONFIRMED_COUNCIL, self.client.session)
        self.assert_no_access()

    @patch.dict("os.environ", ENVIRONMENT="staging")
    def test_other_councils_question_starts_unanswered(self):
        self.assertRedirects(self.answer("yes"), self.others)
        page = self.client.get(self.others)
        self.assertContains(
            page,
            "<title>Do you need access to any other councils? – Assess and manage your council’s cyber resilience – GOV.UK</title>",
        )
        self.assertContains(page, f'href="{self.confirm}">Back</a>')
        self.assertContains(page, "Register your council")
        self.assertContains(page, "You might need access to more than one council if you work for a shared service")
        self.assertContains(page, "MHCLG will check requests for access for other councils.")
        self.assertContains(
            page, "Most people only need access to their own council. Choose ‘No’ if this applies to you."
        )
        self.assertContains(page, 'aria-describedby="other-councils-hint"')
        self.assertContains(page, 'type="radio"', count=2)
        self.assertNotContains(page, " checked")
        self.assertContains(page, "Sign out")
        self.assertContains(page, "Beta")
        self.assertNotContains(page, self.user.email)
        self.assertNotIn(NEEDS_OTHER_COUNCILS, self.client.session)

    def test_other_councils_errors_and_correction_preserve_the_confirmed_council(self):
        self.answer("yes")
        for data in ({}, {"other_councils": "invalid"}):
            page = self.client.post(self.others, {"council": self.council.pk, **data})
            self.assertTemplateUsed(page, "council-registration/other-councils.html")
            self.assertContains(page, "<title>Error: Do you need access to any other councils?")
            self.assertContains(page, "There is a problem")
            self.assertContains(page, "Select yes if you need access to any other councils", count=2)
            self.assertContains(page, 'href="#id_other_councils_0"')
            self.assertContains(page, 'aria-describedby="other-councils-hint other-councils-error"')
            self.assertContains(page, "govuk-form-group--error")
            self.assertContains(page, f'href="{self.confirm}">Back</a>')
            self.assertNotIn(NEEDS_OTHER_COUNCILS, self.client.session)
        for answer, destination in (("no", "registration-details"), ("yes", "select-other-councils")):
            self.assertRedirects(self.answer_others(answer), reverse(destination), fetch_redirect_response=False)
            self.assertIs(self.client.session[NEEDS_OTHER_COUNCILS], answer == "yes")
            self.assertEqual(self.client.session[CONFIRMED_COUNCIL], self.council.pk)
            self.assertRedirects(self.answer("yes"), self.others)
            page = self.client.get(self.others)
            self.assertContains(page, f'value="{answer}" required checked')
            self.assertNotContains(page, "There is a problem")
            self.assert_no_access()

    def test_unchanged_yes_and_invalid_post_retain_selections_until_no_is_saved(self):
        self.select_additional_council()
        self.assertRedirects(self.answer_others("yes"), reverse("select-other-councils"), fetch_redirect_response=False)
        self.assertContains(self.answer_others("invalid"), "There is a problem")
        self.assertIs(self.client.session[NEEDS_OTHER_COUNCILS], True)
        self.assertEqual(self.client.session[ADDITIONAL_COUNCILS], [self.other.pk])
        self.assertRedirects(self.answer_others("no"), reverse("registration-details"), fetch_redirect_response=False)
        self.assertNotIn(ADDITIONAL_COUNCILS, self.client.session)
        self.assertIs(self.client.session[NEEDS_OTHER_COUNCILS], False)
        self.assert_no_access()

    def test_other_councils_requires_current_confirmation_on_get_and_post(self):
        self.assertRedirects(self.client.get(self.others), self.confirm)
        self.assertRedirects(self.answer_others("yes"), self.confirm)
        self.assertNotIn(NEEDS_OTHER_COUNCILS, self.client.session)
        self.select_additional_council()
        stale = self.client.post(self.others, {"council": self.other.pk, "other_councils": "no"})
        self.assertRedirects(stale, self.confirm)
        self.assertEqual(self.client.session[ADDITIONAL_COUNCILS], [self.other.pk])
        self.answer("no")
        self.assertRedirects(self.client.get(self.others), self.confirm)
        self.assertNotIn(NEEDS_OTHER_COUNCILS, self.client.session)
        self.assertNotIn(ADDITIONAL_COUNCILS, self.client.session)

    def test_change_requires_saved_details_and_a_known_review_page(self):
        self.answer("yes")
        self.answer_others("no")
        self.assertRedirects(
            self.answer_others("no", change="first"), reverse("registration-details"), fetch_redirect_response=False
        )
        save_details(self.user, self.council.pk, full_name="A Claimant", job_title="Head of IT")
        self.assertRedirects(
            self.answer_others("no", change="https://example.org/"),
            reverse("registration-details"),
            fetch_redirect_response=False,
        )

    def test_change_from_either_review_preserves_answers_and_back_link_on_error(self):
        self.select_additional_council()
        save_details(self.user, self.council.pk, full_name="A Claimant", job_title="Head of IT")
        for origin, destination in (("first", "check-first-registration"), ("join", "check-join-council")):
            url = reverse("other-councils", query={"change": origin})
            page = self.client.get(url)
            self.assertContains(page, 'value="yes" required checked')
            self.assertContains(page, f'href="{reverse(destination)}">Back</a>')
            error = self.answer_others("", change=origin)
            self.assertContains(error, f'href="{reverse(destination)}">Back</a>')
            self.assertEqual(self.client.session[ADDITIONAL_COUNCILS], [self.other.pk])
            self.assertRedirects(
                self.answer_others("yes", change=origin),
                reverse("check-multiple-councils"),
                fetch_redirect_response=False,
            )

    def test_change_to_no_preserves_primary_details_and_rechecks_registration_status(self):
        self.select_additional_council()
        draft = save_details(self.user, self.council.pk, full_name="A Claimant", job_title="Head of IT")
        self.assertRedirects(
            self.answer_others("no", change="first"), reverse("check-first-registration"), fetch_redirect_response=False
        )
        self.assertNotIn(ADDITIONAL_COUNCILS, self.client.session)
        url = reverse("other-councils", query={"change": "first"})
        self.assertContains(self.client.get(url), 'value="no" required checked')

        # Another claimant submits while this claimant is editing Screen 04.
        claimant = User.objects.create_user(username="another")
        other_draft = save_details(claimant, self.council.pk, full_name="Another claimant")
        submit_registration(claimant, other_draft.pk)
        for origin in ("first", "join"):
            self.assertRedirects(
                self.answer_others("no", change=origin), reverse("check-join-council"), fetch_redirect_response=False
            )
        draft.refresh_from_db()
        self.assertEqual(draft.status, RegistrationStatus.IN_PROGRESS)
        self.assertEqual(draft.user_profile.full_name, "A Claimant")
        self.assertEqual(draft.user_profile.job_title, "Head of IT")
        self.assertFalse(draft.user_profile.has_access)
        self.assertFalse(UserProfile.objects.filter(user=self.user, organisation=self.other).exists())

    def test_change_to_yes_collects_missing_councils_before_review(self):
        self.answer("yes")
        save_details(self.user, self.council.pk, full_name="A Claimant", job_title="Head of IT")
        for origin in ("first", "join"):
            self.answer_others("no")
            self.assertRedirects(
                self.answer_others("yes", change=origin),
                reverse("select-other-councils", query={"change": origin}),
                fetch_redirect_response=False,
            )
            self.assertIs(self.client.session[NEEDS_OTHER_COUNCILS], True)

    @override_settings(OIDC_OP_LOGOUT_ENDPOINT="")
    def test_unavailable_step_preserves_registration_page_and_sign_out_through_middleware(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.user, backend="webcaf.auth.OIDCBackend")
        response = browser.get(reverse("registration-details"))

        self.assertContains(response, "Sorry, the service is unavailable", status_code=503)
        self.assertContains(response, "Sign out", status_code=503)
        self.assertNotContains(response, self.user.email, status_code=503)
        self.assertTemplateUsed(response, "service-unavailable.html")
        self.assertTemplateNotUsed(response, "500.html")
        self.assertIn("no-store", response.headers["Cache-Control"])

        form = re.search(
            rf'<form method="post" action="{reverse("logout")}" data-sign-out[^>]*>(.*?)</form>',
            response.content.decode(),
            re.S,
        )
        self.assertIsNotNone(form)
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', form.group(1)).group(1)
        self.assertRedirects(browser.post(reverse("logout"), {"csrfmiddlewaretoken": token}), reverse("signed-out"))
        self.assertNotIn("_auth_user_id", browser.session)

    def test_missing_or_invalid_answer_redisplays_the_same_form_and_saves_nothing(self):
        message = escape("Select 'Yes, this is my council' if West & East Council is your council")
        for data in ({}, {"confirmation": "invalid"}):
            response = self.client.post(self.confirm, {"suggestion": self.council.pk, **data})
            self.assertTemplateUsed(response, "council-registration/confirm.html")
            self.assertContains(response, "<title>Error: Is this your council?")
            self.assertContains(response, "There is a problem")
            self.assertContains(response, 'href="#id_confirmation_0"')
            self.assertContains(response, 'id="id_confirmation_0"')
            self.assertContains(response, 'aria-describedby="council-hint council-error"')
            self.assertContains(response, "govuk-form-group--error")
            self.assertContains(response, message, count=2)
            self.assertNotIn(CONFIRMED_COUNCIL, self.client.session)

    def test_multiple_matches_start_at_introduction_and_skip_confirmation(self):
        OrganisationEmailDomain.objects.create(domain=self.domain, organisation=self.other)
        self.assertRedirects(self.client.get(reverse("my-account")), self.start)
        for response in (
            self.client.post(self.start),
            self.client.get(self.confirm),
            self.answer("yes"),
            self.client.get(self.others),
            self.answer_others("yes"),
        ):
            self.assertRedirects(response, reverse("select-councils"), fetch_redirect_response=False)
        self.assertNotIn(CONFIRMED_COUNCIL, self.client.session)

    def test_retired_match_bypasses_introduction_and_invalidates_previous_confirmation(self):
        self.select_additional_council()
        self.link.status = "retired"
        self.link.save()
        for url in (self.others, reverse("my-account"), self.start, self.confirm):
            self.assertRedirects(
                self.client.get(url), reverse("email-not-linked-to-council"), fetch_redirect_response=False
            )
            self.assertNotIn(CONFIRMED_COUNCIL, self.client.session)
            self.assertNotIn(NEEDS_OTHER_COUNCILS, self.client.session)
            self.assertNotIn(ADDITIONAL_COUNCILS, self.client.session)

    def test_changed_or_tampered_suggestion_requires_review(self):
        response = self.client.post(self.confirm, {"suggestion": self.other.pk, "confirmation": "yes"})
        self.assertRedirects(response, self.confirm)
        self.link.organisation = self.other
        self.link.save()
        self.assertRedirects(self.answer("yes"), self.confirm)
        self.assertContains(self.client.get(self.confirm), "Is Other Council your&nbsp;council?")
        self.assertNotIn(CONFIRMED_COUNCIL, self.client.session)

    def test_new_membership_prevents_confirmation_from_an_old_tab(self):
        self.select_additional_council()
        UserProfile.objects.create(
            user=self.user,
            organisation=self.council,
            role="organisation_user",
            access_status=UserProfile.AccessStatus.ACTIVE,
        )
        for response in (self.answer_others("no"), self.client.get(self.start), self.answer("yes")):
            self.assertRedirects(response, reverse("my-account"))
        self.assertNotIn(CONFIRMED_COUNCIL, self.client.session)
        self.assertNotIn(NEEDS_OTHER_COUNCILS, self.client.session)
        self.assertNotIn(ADDITIONAL_COUNCILS, self.client.session)

    def test_pending_profile_with_a_role_cannot_access_assessments(self):
        profile = UserProfile.objects.create(
            user=self.user,
            organisation=self.council,
            role="organisation_lead",
            access_status=UserProfile.AccessStatus.PENDING,
        )
        self.assertRedirects(self.client.get(reverse("my-account")), self.start)
        self.assertRedirects(self.client.post(self.start), self.confirm)
        self.assertRedirects(self.answer("yes"), reverse("other-councils"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("view-draft-assessments")).status_code, 403)
        self.assertNotIn("current_profile_id", self.client.session)
        profile.refresh_from_db()
        self.assertFalse(profile.has_access)

    def test_my_account_clears_confirmed_council_when_access_is_granted(self):
        self.select_additional_council()
        self.assertEqual(self.client.session[CONFIRMED_COUNCIL], self.council.pk)
        active = UserProfile.objects.create(
            user=self.user,
            organisation=self.council,
            role="organisation_user",
            access_status=UserProfile.AccessStatus.ACTIVE,
        )
        self.assertEqual(self.client.get(reverse("my-account")).status_code, 200)
        self.assertEqual(self.client.session["current_profile_id"], active.pk)
        self.assertNotIn(CONFIRMED_COUNCIL, self.client.session)
        self.assertNotIn(NEEDS_OTHER_COUNCILS, self.client.session)
        self.assertNotIn(ADDITIONAL_COUNCILS, self.client.session)

    def assert_returning_claimant_redirects(self, destination):
        for method, url in (
            ("post", self.others),
            ("get", self.others),
            ("get", reverse("my-account")),
            ("get", self.start),
            ("post", self.start),
            ("get", self.confirm),
            ("post", self.confirm),
        ):
            with self.subTest(destination=destination, method=method, url=url):
                if method == "post" and url == self.others:
                    response = self.answer_others("no")
                elif method == "post":
                    response = self.client.post(url, {"suggestion": self.council.pk, "confirmation": "yes"})
                else:
                    response = self.client.get(url)
                self.assertRedirects(response, reverse(destination), fetch_redirect_response=False)
                self.assertNotIn(CONFIRMED_COUNCIL, self.client.session)
                self.assertNotIn(NEEDS_OTHER_COUNCILS, self.client.session)
                self.assertNotIn(ADDITIONAL_COUNCILS, self.client.session)
                self.assertNotIn("current_profile_id", self.client.session)

    def test_draft_can_revisit_confirmation_until_submitted(self):
        draft = save_details(self.user, self.council.pk, full_name="Council claimant")
        self.assertRedirects(self.client.get(reverse("my-account")), self.start)
        self.select_additional_council()
        self.assertNotIn("current_profile_id", self.client.session)
        draft.refresh_from_db()
        self.assertEqual(draft.status, RegistrationStatus.IN_PROGRESS)

        submit_registration(self.user, draft.pk)
        self.assert_returning_claimant_redirects("registration-pending")
        self.assertEqual(self.client.get(reverse("view-draft-assessments")).status_code, 403)

    def test_approval_and_completion_do_not_grant_access_or_restart_registration(self):
        reviewer = User.objects.create_superuser(username="reviewer", password=None)
        draft = save_details(self.user, self.council.pk, full_name="Council claimant")
        submit_registration(self.user, draft.pk)
        record_decision(reviewer, draft.pk, outcome=RegistrationStatus.APPROVED)
        self.assert_returning_claimant_redirects("registration-approved")
        complete_registration(reviewer, draft.pk)
        self.assert_returning_claimant_redirects("registration-completed")

    def test_rejection_survives_profile_removal_and_domain_change(self):
        reviewer = User.objects.create_superuser(username="reviewer", password=None)
        draft = save_details(self.user, self.council.pk, full_name="Council claimant")
        submit_registration(self.user, draft.pk)
        record_decision(reviewer, draft.pk, outcome=RegistrationStatus.NOT_APPROVED)
        self.assert_returning_claimant_redirects("registration-not-approved")
        draft.user_profile.delete()
        self.link.delete()
        self.assert_returning_claimant_redirects("registration-not-approved")

    def test_multiple_submitted_councils_use_the_status_overview(self):
        for council in (self.council, self.other):
            draft = save_details(self.user, council.pk, full_name="Council claimant")
            submit_registration(self.user, draft.pk)
        self.assert_returning_claimant_redirects("registration-status")

    def test_another_claimants_submission_does_not_block_first_registration(self):
        claimant = User.objects.create_user(username="another", email="another@example.gov.uk")
        draft = save_details(claimant, self.council.pk, full_name="Another claimant")
        submit_registration(claimant, draft.pk)
        self.assertRedirects(self.client.get(reverse("my-account")), self.start)
        self.assertRedirects(self.client.post(self.start), self.confirm)

    def test_active_access_to_another_council_takes_priority_over_registration(self):
        draft = save_details(self.user, self.council.pk, full_name="Council claimant")
        submit_registration(self.user, draft.pk)
        active = UserProfile.objects.create(
            user=self.user,
            organisation=self.other,
            role="organisation_user",
            access_status=UserProfile.AccessStatus.ACTIVE,
        )
        self.assertRedirects(self.client.get(self.start), reverse("my-account"))
        self.assertEqual(self.client.session["current_profile_id"], active.pk)

    def test_admin_and_signed_out_sessions_cannot_open_the_form(self):
        admin = Client()
        admin.force_login(self.user, backend="django.contrib.auth.backends.ModelBackend")
        for client in (Client(), admin):
            for url in (self.start, self.confirm, self.others):
                self.assertRedirects(
                    client.get(url), reverse("oidc_authentication_init"), fetch_redirect_response=False
                )

    @override_settings(COUNCIL_REGISTRATION_ENABLED=False)
    def test_disabled_journey_preserves_existing_landing_and_blocks_direct_access(self):
        self.assertEqual(self.client.get(reverse("my-account")).status_code, 403)
        self.assertEqual(self.client.get(self.start).status_code, 404)
        self.assertEqual(self.client.get(self.others).status_code, 404)
        self.assertEqual(self.answer_others("yes").status_code, 404)
        self.assertEqual(self.client.get(reverse("registration-status")).status_code, 404)
        self.assertEqual(self.answer("yes").status_code, 404)
        self.assertNotIn(CONFIRMED_COUNCIL, self.client.session)
