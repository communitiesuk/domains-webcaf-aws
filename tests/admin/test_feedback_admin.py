"""CS-940: permissioned, read-only feedback administration."""

import logging
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Group, Permission, User
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from webcaf.logging_filters import ScrubFeedbackAdminRequestFilter
from webcaf.sentry_scrubbing import scrub_feedback_event, scrub_feedback_span
from webcaf.webcaf.admin import FeedbackAdmin
from webcaf.webcaf.models import Feedback

TEXT = "Please help with the save button."
EMAIL = "feedback-person@example.gov.uk"
LOCAL_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(DEBUG=False, CACHES=LOCAL_CACHE)
class FeedbackAdminTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.viewer = User.objects.create_user(username="feedback-viewer", is_staff=True)
        group = Group.objects.create(name="Feedback support")
        group.permissions.add(Permission.objects.get(content_type__app_label="webcaf", codename="view_feedback"))
        cls.viewer.groups.add(group)
        cls.staff = User.objects.create_user(username="other-staff", is_staff=True)
        cls.change_only = User.objects.create_user(username="change-only", is_staff=True)
        cls.change_only.user_permissions.add(
            Permission.objects.get(content_type__app_label="webcaf", codename="change_feedback")
        )
        cls.non_staff = User.objects.create_user(username="non-staff")
        cls.non_staff.groups.add(group)
        cls.superuser = User.objects.create_superuser(username="feedback-superuser", password=None)
        cls.failed = Feedback.objects.create(
            text=TEXT,
            email=EMAIL,
            notification_status=Feedback.NotificationStatus.FAILED,
            notification_failure="server_error",
            notification_attempted_at=timezone.now(),
        )
        cls.accepted = Feedback.objects.create(
            text="Accepted feedback",
            notification_status=Feedback.NotificationStatus.ACCEPTED,
            notification_attempted_at=timezone.now(),
            notified_at=timezone.now(),
        )
        cls.not_attempted = Feedback.objects.create(text="Not attempted feedback")
        cls.unresolved = Feedback.objects.create(
            text="Unresolved feedback",
            notification_status=Feedback.NotificationStatus.UNRESOLVED,
            notification_failure="invalid_response",
            notification_attempted_at=timezone.now(),
        )

    def setUp(self):
        cache.clear()
        self.list_url = reverse("admin:webcaf_feedback_changelist")
        self.detail_url = self.detail(self.failed)
        self.add_url = reverse("admin:webcaf_feedback_add")
        self.delete_url = reverse("admin:webcaf_feedback_delete", args=[self.failed.pk])

    def detail(self, feedback):
        return reverse("admin:webcaf_feedback_change", args=[feedback.pk])

    def test_group_view_permission_exposes_list_and_read_only_detail(self):
        self.client.force_login(self.viewer)
        self.assertContains(self.client.get(reverse("admin:index")), self.list_url)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["cl"].result_list), [self.unresolved, self.not_attempted, self.accepted, self.failed]
        )
        self.assertNotContains(response, TEXT)
        self.assertNotContains(response, EMAIL)
        response = self.client.get(self.detail_url)
        for value in (TEXT, EMAIL, "Failed", "server_error"):
            self.assertContains(response, value)
        self.assertEqual(response.context["adminform"].form.fields, {})
        for field in ("created_at", "notification_attempted_at", "notified_at"):
            self.assertContains(response, f"field-{field}")
        for name in ("_save", "_continue", "_addanother", "_saveasnew"):
            self.assertNotContains(response, f'name="{name}"')
        self.assertNotContains(response, self.delete_url)
        self.assertNotContains(self.client.get(self.list_url), self.add_url)
        self.assertIsNone(response.context["adminform"].form.instance.notified_at)
        self.assertEqual(LogEntry.objects.filter(content_type__model="feedback").count(), 0)

    def test_missing_acceptance_filter_preserves_all_unaccepted_outcomes(self):
        self.client.force_login(self.viewer)
        response = self.client.get(self.list_url, {"notified_at__isempty": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.context["cl"].result_list, [self.failed, self.not_attempted, self.unresolved])
        for feedback in (self.failed, self.not_attempted, self.unresolved, self.accepted):
            with self.subTest(status=feedback.notification_status):
                response = self.client.get(self.detail(feedback))
                self.assertContains(response, feedback.text)
                self.assertContains(response, feedback.get_notification_status_display())
        self.assertContains(self.client.get(self.detail(self.accepted)), "Accepted by GOV.UK Notify")

    def test_operational_filters_and_read_only_attempt_metadata(self):
        self.client.force_login(self.viewer)
        Feedback.objects.filter(pk=self.failed.pk).update(
            notification_review_reason="exhausted", notification_attempt_count=3
        )
        token = uuid4()
        Feedback.objects.filter(pk=self.unresolved.pk).update(
            notification_claim_token=token, notification_claimed_at=timezone.now() - timedelta(hours=1)
        )
        for filters, row in [
            ({"notification_review_reason__exact": "exhausted"}, self.failed),
            ({"review": "stale"}, self.unresolved),
        ]:
            response = self.client.get(self.list_url, filters)
            self.assertEqual(list(response.context["cl"].result_list), [row])
            self.assertNotContains(response, TEXT)
            self.assertNotContains(response, EMAIL)
        response = self.client.get(self.list_url, {"review": "required"})
        self.assertCountEqual(response.context["cl"].result_list, [self.failed, self.unresolved, self.not_attempted])
        detail = self.client.get(self.detail(self.unresolved))
        self.assertNotContains(detail, str(token))
        for field in ("notification_attempt_count", "notification_next_retry_at", "notification_claimed_at"):
            self.assertContains(detail, f"field-{field}")
        self.assertContains(self.client.get(self.detail_url), "Attempt limit reached")

    def test_review_includes_historical_not_attempted_without_a_review_reason(self):
        self.client.force_login(self.viewer)
        response = self.client.get(self.list_url, {"review": "required", "notification_status__exact": "not_attempted"})
        self.assertEqual(list(response.context["cl"].result_list), [self.not_attempted])
        self.assertNotContains(response, self.not_attempted.text)

    def test_staff_without_view_permission_cannot_see_navigation_or_direct_urls(self):
        for user in (self.staff, self.change_only):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertNotContains(self.client.get(reverse("admin:index")), self.list_url)
                for url in (self.list_url, self.detail_url, self.add_url, self.delete_url):
                    response = self.client.get(url)
                    self.assertNotContains(response, TEXT, status_code=403)
                    self.assertNotContains(response, EMAIL, status_code=403)
                self.client.logout()

    def test_non_staff_and_anonymous_are_redirected_to_admin_login(self):
        for user in (None, self.non_staff):
            with self.subTest(user=user):
                if user:
                    self.client.force_login(user)
                response = self.client.get(self.detail_url)
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response.url.startswith(reverse("admin:login")))
                self.client.logout()

    def test_no_admin_writes_even_for_superusers(self):
        before = list(Feedback.objects.order_by("id").values())
        for user in (self.viewer, self.superuser):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertEqual(self.client.get(self.add_url).status_code, 403)
                self.assertEqual(self.client.get(self.delete_url).status_code, 403)
                for url, data in (
                    (self.add_url, {"text": "New feedback", "email": "new@example.gov.uk"}),
                    (self.detail_url, {"text": "Modified", "email": "changed@example.gov.uk", "_save": "Save"}),
                    (self.detail_url, {"text": "Copied", "_saveasnew": "Save as new"}),
                    (self.delete_url, {"post": "yes"}),
                ):
                    self.assertEqual(self.client.post(url, data).status_code, 403)
                self.client.post(
                    self.list_url, {"action": "delete_selected", "_selected_action": self.failed.pk, "post": "yes"}
                )
                self.assertEqual(list(Feedback.objects.order_by("id").values()), before)
                self.assertEqual(LogEntry.objects.filter(content_type__model="feedback").count(), 0)
                self.client.logout()

    def test_personal_data_is_plain_text_not_markup_and_analytics_are_absent(self):
        self.client.force_login(self.viewer)
        feedback = Feedback.objects.create(text="<script>alert(1)</script>\nSecond line", email=EMAIL)
        with patch.dict("os.environ", {"GOOGLE_ANALYTICS_ID": "G-ADMINTEST"}):
            response = self.client.get(self.detail(feedback))
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertContains(response, "Second line")
        self.assertContains(response, EMAIL)
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertNotContains(response, "G-ADMINTEST")
        self.assertNotContains(response, "googletagmanager.com")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertNotContains(self.client.get(self.list_url), 'name="q"')
        for field in ("email", "text"):
            self.assertEqual(self.client.get(self.list_url, {f"{field}__contains": "example"}).status_code, 400)

    def test_sentry_redacts_admin_feedback_events_and_span_urls(self):
        for path in (self.list_url, self.list_url.rstrip("/"), self.detail_url):
            with self.subTest(path=path):
                url = f"https://webcaf.example.gov.uk{path}?text={TEXT}&email={EMAIL}"
                event = {
                    "request": {"url": url, "query_string": EMAIL, "data": {"text": TEXT}},
                    "exception": {
                        "values": [
                            {
                                "type": "RuntimeError",
                                "value": TEXT,
                                "stacktrace": {"frames": [{"vars": {"email": EMAIL}}]},
                            }
                        ]
                    },
                    "breadcrumbs": {"values": [{"message": TEXT}]},
                    "extra": {"feedback": TEXT},
                    "logentry": {"message": EMAIL},
                }
                scrubbed = scrub_feedback_event(event, {})
                self.assertNotIn(TEXT, str(scrubbed))
                self.assertNotIn(EMAIL, str(scrubbed))
                self.assertEqual(scrubbed["exception"]["values"][0]["type"], "RuntimeError")
                span = scrub_feedback_span({"attributes": {"url.full": url, "url.query": EMAIL}})
                self.assertNotIn(TEXT, str(span))
                self.assertNotIn(EMAIL, str(span))
                referer_span = scrub_feedback_span({"attributes": {"http.request.header.referer": [url]}})
                self.assertNotIn(TEXT, str(referer_span))
                self.assertNotIn(EMAIL, str(referer_span))
                referer_event = scrub_feedback_event(
                    {"request": {"url": "https://webcaf.example.gov.uk/admin/", "headers": {"Referer": url}}}, {}
                )
                self.assertNotIn(TEXT, str(referer_event))
                self.assertNotIn(EMAIL, str(referer_event))

    def test_django_request_error_log_is_scrubbed(self):
        request = RequestFactory().get(self.detail_url)
        record = logging.LogRecord("django.request", logging.ERROR, __file__, 1, TEXT, (), None)
        record.request = request
        record.status_code = 500
        record.exc_text = EMAIL
        self.assertTrue(ScrubFeedbackAdminRequestFilter().filter(record))
        self.assertEqual(record.getMessage(), "Feedback admin request: status 500")
        self.assertIsNone(record.exc_text)
        self.assertIsNone(record.exc_info)

    def test_unexpected_detail_error_does_not_log_feedback(self):
        client = Client(raise_request_exception=False)
        client.force_login(self.viewer)
        with (
            patch.object(FeedbackAdmin, "get_object", side_effect=RuntimeError(f"{TEXT} {EMAIL}")),
            self.assertLogs("django.request", level="ERROR") as logs,
        ):
            response = client.get(self.detail_url)
        self.assertNotContains(response, TEXT, status_code=500)
        self.assertNotContains(response, EMAIL, status_code=500)
        self.assertEqual(logs.output, ["ERROR:django.request:Feedback admin request: status 500"])
