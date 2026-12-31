from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest import skipUnless

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, connections, transaction
from django.test import TestCase, TransactionTestCase

from webcaf.webcaf.models import Organisation, OrgRegistration, UserProfile, UserRole
from webcaf.webcaf.models import RegistrationStatus as Status
from webcaf.webcaf.utils.lg_permissions import LGPermissionUtil
from webcaf.webcaf.utils.permission import PermissionUtil
from webcaf.webcaf.utils.registration import (
    JoinRequired,
    complete_registration,
    record_decision,
    registration_for,
    save_details,
    submit_registration,
)
from webcaf.webcaf.utils.role_assignments import grant_role
from webcaf.webcaf.utils.session import SessionUtil


class RegistrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.actor = User.objects.create_superuser(username="reviewer", password=None)
        cls.user = User.objects.create_user(username="claimant")
        cls.other = User.objects.create_user(username="other")
        cls.council = Organisation.objects.create(name="First", organisation_type="council", gss_code="E06000001")
        cls.second = Organisation.objects.create(name="Second", organisation_type="council", gss_code="E06000002")
        cls.draft = save_details(cls.user, cls.council.pk, full_name=" Zoë 李 ", job_title=" Head of IT ")

    def test_sensitive_registration_data(self):
        import logging

        from webcaf.logging_filters import ExcludeRegistrationQueriesFilter
        from webcaf.sentry_scrubbing import scrub_feedback_event

        for table in ("webcaf_userprofile", "webcaf_orgregistration"):
            record = logging.makeLogRecord({"msg": f"INSERT INTO {table} VALUES ('private')"})
            self.assertFalse(ExcludeRegistrationQueriesFilter().filter(record))
        event = {"request": {"data": {"full_name": "private"}}, "breadcrumbs": [{"message": "private"}]}
        self.assertNotIn("private", str(scrub_feedback_event(event, {})))
        frame = {"module": "webcaf.webcaf.utils.registration", "vars": {"comment": "private"}}
        event = {"exception": {"values": [{"value": "private", "stacktrace": {"frames": [frame]}}]}}
        self.assertNotIn("private", str(scrub_feedback_event(event, {})))

    def test_registration_urls_and_non_service_exceptions_are_scrubbed(self):
        from webcaf.sentry_scrubbing import scrub_feedback_event, scrub_feedback_span

        url = "https://example.test/registration/details?other=private"
        referrer = "https://example.test/previous?job_title=private"
        event = {"request": {"url": url, "headers": {"Referer": referrer}}, "message": "private"}
        self.assertNotIn("private", str(scrub_feedback_event(event, {})))
        event = {"exception": {"values": [{"stacktrace": {"frames": [{"vars": {"decision_comment": "private"}}]}}]}}
        self.assertNotIn("private", str(scrub_feedback_event(event, {})))
        span = {
            "attributes": {"url.full": url, "url.query": "other=private", "http.request.header.referer": [referrer]}
        }
        self.assertNotIn("private", str(scrub_feedback_span(span)))
        self.assertNotIn("private", str(scrub_feedback_span({"attributes": {"http.query": "full_name=private"}})))
        ordinary = {"attributes": {"url.full": "https://example.test/docs?page=2"}}
        self.assertEqual(scrub_feedback_span(ordinary)["attributes"]["url.full"], "https://example.test/docs?page=2")

    def test_unprovisioned_profile_is_pending_by_default(self):
        profile = UserProfile.objects.create(user=self.other, organisation=self.council, role="organisation_lead")
        self.assertFalse(profile.has_access)
        self.assertFalse(PermissionUtil.current_user_can_view_assessments(profile))

    def test_save_and_change(self):
        self.assertEqual(self.draft.user_profile.full_name, "Zoë 李")
        self.assertEqual(self.draft.user_profile.job_title, "Head of IT")
        self.assertFalse(self.draft.user_profile.has_access)
        edited = save_details(self.user, self.council.pk, full_name="New name")
        self.assertEqual(self.draft.pk, edited.pk)
        self.assertEqual(edited.user_profile.full_name, "New name")
        for name in ("  ", "x" * 302):
            with self.assertRaises(ValidationError):
                save_details(self.user, self.second.pk, full_name=name)
        self.assertFalse(UserProfile.objects.filter(organisation=self.second).exists())

    def test_access_is_independent_of_approval_and_completion(self):
        pk = self.draft.pk
        self.assertEqual(submit_registration(self.user, pk), (pk, True))
        self.assertFalse(submit_registration(self.user, pk)[1])
        with self.assertRaises(ValidationError):
            save_details(self.user, self.council.pk, full_name="Changed")
        with self.assertRaises(ValidationError):
            complete_registration(self.actor, pk)
        self.assertTrue(record_decision(self.actor, pk, outcome=Status.APPROVED, comment="Reviewed")[1])
        self.assertFalse(record_decision(self.actor, pk, outcome=Status.APPROVED)[1])
        with self.assertRaises(ValidationError):
            record_decision(self.actor, pk, outcome=Status.NOT_APPROVED)
        finished = complete_registration(self.actor, pk)
        self.assertEqual(submit_registration(self.user, pk), (pk, False))
        self.assertEqual(finished.status, Status.COMPLETED)
        self.assertTrue(finished.submitted_at and finished.decided_at and finished.completed_at)
        self.assertEqual(finished.decision_comment, "Reviewed")
        self.assertFalse(finished.user_profile.has_access)
        self.assertNotIn("decision_comment", registration_for(self.user, self.council.pk))

    def test_ownership_and_decision_authority(self):
        self.assertIsNone(registration_for(self.other, self.council.pk))
        with self.assertRaises(OrgRegistration.DoesNotExist):
            submit_registration(self.other, self.draft.pk)
        with self.assertRaises(ValidationError):
            record_decision(self.actor, self.draft.pk, outcome=Status.APPROVED)
        submit_registration(self.user, self.draft.pk)
        with self.assertRaises(PermissionDenied):
            record_decision(self.other, self.draft.pk, outcome=Status.APPROVED)
        with self.assertRaises(PermissionDenied):
            complete_registration(self.user, self.draft.pk)

    def test_pending_excluded_even_with_roles_and_stale_session(self):
        profile = self.draft.user_profile
        profile.role = "organisation_lead"
        profile.save()
        grant_role(profile.pk, UserRole.objects.get(code="caf_lead").pk, self.actor)
        self.assertFalse(PermissionUtil.current_user_can_view_assessments(profile))
        self.assertFalse(LGPermissionUtil.has_role(self.user, profile, self.council, "caf_lead"))
        existing = UserProfile.objects.create(
            access_status=UserProfile.AccessStatus.ACTIVE,
            user=self.user,
            organisation=self.second,
            role="organisation_user",
        )
        request = SimpleNamespace(
            user=self.user, session={"current_profile_id": profile.pk}, COOKIES={"last_org": str(profile.pk)}
        )
        self.assertIsNone(SessionUtil.get_current_user_profile(request))
        self.assertEqual(SessionUtil.resolve_current_user_profile(request), existing)
        self.assertEqual(request.session["profile_count"], 1)
        with self.assertRaises(ValidationError):
            save_details(self.user, self.second.pk, full_name="Overwrite")
        existing.refresh_from_db()
        self.assertTrue(existing.has_access)

    def test_waiting_registration_cannot_lose_claimant(self):
        from django.db.models import ProtectedError

        submit_registration(self.user, self.draft.pk)
        with self.assertRaises(ProtectedError):
            self.draft.user_profile.delete()

    def test_removal_preserves_rejection(self):
        submit_registration(self.user, self.draft.pk)
        rejected, _ = record_decision(self.actor, self.draft.pk, outcome=Status.NOT_APPROVED, comment="Offline review")
        self.assertFalse(rejected.user_profile.has_access)
        rejected.user_profile.delete()
        rejected.refresh_from_db()
        self.assertIsNone(rejected.user_profile_id)
        self.assertEqual(rejected.organisation, self.council)
        self.assertEqual(rejected.decided_by, self.actor)
        self.assertEqual(rejected.decision_comment, "Offline review")
        self.assertEqual(rejected.status, Status.NOT_APPROVED)
        self.assertEqual(rejected.claimant_id, self.user.pk)
        state = registration_for(self.user, self.council.pk)
        self.assertEqual(state["status"], Status.NOT_APPROVED)
        self.assertNotIn("decision_comment", state)
        with self.assertRaises(ValidationError):
            save_details(self.user, self.council.pk, full_name="Retry")
        self.assertFalse(UserProfile.objects.filter(user=self.user, organisation=self.council).exists())
        other = save_details(self.other, self.council.pk, full_name="Other")
        self.assertTrue(submit_registration(self.other, other.pk)[1])
        save_details(self.user, self.second.pk, full_name="Another council")

    def test_rejection_blocks_submission_of_a_replacement_draft(self):
        submit_registration(self.user, self.draft.pk)
        rejected, _ = record_decision(self.actor, self.draft.pk, outcome=Status.NOT_APPROVED)
        rejected.user_profile.delete()
        profile = UserProfile.objects.create(user=self.user, organisation=self.council)
        replacement = OrgRegistration.objects.create(
            claimant=self.user, user_profile=profile, organisation=self.council
        )
        with self.assertRaises(ValidationError):
            submit_registration(self.user, replacement.pk)
        replacement.refresh_from_db()
        self.assertIsNone(replacement.submitted_at)
        self.assertEqual(registration_for(self.user, self.council.pk)["status"], Status.NOT_APPROVED)

    def test_competing_claimant_and_unique_constraint(self):
        other = save_details(self.other, self.council.pk, full_name="Other")
        submit_registration(self.user, self.draft.pk)
        with self.assertRaises(JoinRequired):
            submit_registration(self.other, other.pk)
        with self.assertRaises(IntegrityError), transaction.atomic():
            OrgRegistration.objects.filter(pk=other.pk).update(status=Status.WAITING)

    @skipUnless(connection.vendor == "postgresql", "PostgreSQL composite FK")
    def test_database_rejects_cross_council_profile(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            OrgRegistration.objects.filter(pk=self.draft.pk).update(organisation=self.second)


@skipUnless(connection.vendor == "postgresql", "Requires row locks")
class ConcurrentRegistrationTests(TransactionTestCase):
    def test_one_submission_wins(self):
        council = Organisation.objects.create(name="First", organisation_type="council", gss_code="E06000001")
        users = [User.objects.create_user(username=name) for name in ("first", "second")]
        drafts = [save_details(user, council.pk, full_name=user.username) for user in users]
        barrier = Barrier(2)

        def submit(user, draft):
            try:
                barrier.wait(timeout=10)
                return submit_registration(user, draft.pk)[1]
            except JoinRequired:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(submit, users, drafts), [True, False])
        self.assertEqual(OrgRegistration.objects.filter(status=Status.WAITING).count(), 1)


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL migrations")
class RegistrationMigrationTests(TransactionTestCase):
    def test_existing_profile_and_grant_survive_upgrade(self):
        from django.db.migrations.executor import MigrationExecutor

        def migrate(targets):
            executor = MigrationExecutor(connection)
            executor.migrate(targets)
            return executor.loader.project_state(targets).apps

        latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
        self.addCleanup(migrate, latest)
        old = migrate([("webcaf", "0048_feedback")])
        user = old.get_model("auth", "User").objects.create(username="existing")
        council = old.get_model("webcaf", "Organisation").objects.create(
            name="Existing", organisation_type="council", gss_code="E06000001"
        )
        profile = old.get_model("webcaf", "UserProfile").objects.create(
            user=user, organisation=council, role="organisation_lead"
        )
        role, _ = old.get_model("webcaf", "UserRole").objects.get_or_create(
            code="caf_lead", defaults={"role_name": "CAF Lead", "group": "council"}
        )
        grant = old.get_model("webcaf", "UserProfileRole").objects.create(
            user_profile=profile, organisation=council, user_role=role
        )

        def legacy_profile(username, legacy_role):
            owner = old.get_model("auth", "User").objects.create(username=username)
            return old.get_model("webcaf", "UserProfile").objects.create(
                user=owner, organisation=council, role=legacy_role
            )

        legacy = legacy_profile("legacy", "organisation_user")
        assigned = legacy_profile("assigned", None)
        old.get_model("webcaf", "UserProfileRole").objects.create(
            user_profile=assigned, organisation=council, user_role=role
        )
        unassigned = [legacy_profile("null", None), legacy_profile("empty", ""), legacy_profile("unknown", "unknown")]
        interim = migrate([("webcaf", "0050_pending_profile_default")])
        pending_owner = interim.get_model("auth", "User").objects.create(username="pending")
        pending_profile = interim.get_model("webcaf", "UserProfile").objects.create(
            user=pending_owner, organisation_id=council.pk, role="organisation_user"
        )
        interim.get_model("webcaf", "UserProfileRole").objects.create(
            user_profile=pending_profile, organisation_id=council.pk, user_role_id=role.pk
        )
        registration = interim.get_model("webcaf", "OrgRegistration").objects.create(
            user_profile_id=unassigned[0].pk, organisation_id=council.pk, status="not_approved"
        )
        upgraded = migrate([("webcaf", "0051_registration_claimant_and_access")])
        self.assertEqual(
            upgraded.get_model("webcaf", "OrgRegistration").objects.get(pk=registration.pk).claimant_id,
            unassigned[0].user_id,
        )
        statuses = dict(upgraded.get_model("webcaf", "UserProfile").objects.values_list("pk", "access_status"))
        for granted in (legacy, assigned):
            self.assertEqual(statuses[granted.pk], "active")
        for pending in [*unassigned, pending_profile]:
            self.assertEqual(statuses[pending.pk], "pending")
        updated = upgraded.get_model("webcaf", "UserProfile").objects.get(pk=profile.pk)
        self.assertEqual(updated.access_status, "active")
        self.assertEqual(updated.role, "organisation_lead")
        self.assertTrue(
            upgraded.get_model("webcaf", "UserProfileRole")
            .objects.filter(pk=grant.pk, user_profile_id=profile.pk, organisation_id=council.pk, user_role_id=role.pk)
            .exists()
        )
