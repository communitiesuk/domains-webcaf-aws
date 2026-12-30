from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class MembershipConstraintMigrationTest(TransactionTestCase):
    before = [("webcaf", "0045_alter_organisation_type_required")]
    after = [("webcaf", "0046_user_profile_roles")]

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        # Use the model definitions for the schema under test, before registration fields existed.
        apps = executor.loader.project_state(targets).apps
        self.User = apps.get_model("auth", "User")
        self.Organisation = apps.get_model("webcaf", "Organisation")
        self.UserProfile = apps.get_model("webcaf", "UserProfile")
        self.HistoricalProfile = apps.get_model("webcaf", "HistoricalUserProfile")

    def setUp(self):
        super().setUp()
        self.latest_targets = MigrationExecutor(connection).loader.graph.leaf_nodes()
        self.addCleanup(self.restore_schema)
        self.migrate(self.before)
        self.user = self.User.objects.create(username="membership-migration-member")
        self.organisation = self.Organisation.objects.create(
            name="Membership migration organisation", organisation_type="mhclg"
        )

    def restore_schema(self):
        # Invalid fixtures are removed only from the disposable test database.
        if "webcaf_userprofilerole" in connection.introspection.table_names():
            apps = MigrationExecutor(connection).loader.project_state(self.after).apps
            apps.get_model("webcaf", "UserProfileRole").objects.all().delete()
        old_apps = MigrationExecutor(connection).loader.project_state(self.before).apps
        old_apps.get_model("webcaf", "UserProfile").objects.all().delete()
        self.migrate(self.latest_targets)

    def test_preflight_refuses_missing_organisations_without_modifying_data(self):
        profile = self.UserProfile.objects.create(user=self.user, role="reviewer")
        before = list(self.UserProfile.objects.values())
        # Migration-state models have no simple-history signal handlers.
        self.HistoricalProfile.objects.create(**before[0], history_type="+", history_date=timezone.now())
        history = list(self.HistoricalProfile.objects.filter(id=profile.pk).values())

        with self.assertRaisesMessage(RuntimeError, "1 profiles without an organisation"):
            self.migrate(self.after)

        self.assertEqual(list(self.UserProfile.objects.values()), before)
        self.assertEqual(list(self.HistoricalProfile.objects.filter(id=profile.pk).values()), history)
        self.assertNotIn("webcaf_userrole", connection.introspection.table_names())

    def test_preflight_refuses_duplicate_memberships_without_merging_or_deleting(self):
        for role in ["organisation_user", "organisation_lead"]:
            self.UserProfile.objects.create(user=self.user, organisation=self.organisation, role=role)
        before = list(self.UserProfile.objects.order_by("pk").values())

        with self.assertRaisesMessage(RuntimeError, "1 duplicate user/organisation groups"):
            self.migrate(self.after)

        self.assertEqual(list(self.UserProfile.objects.order_by("pk").values()), before)
        self.assertNotIn("webcaf_userrole", connection.introspection.table_names())

    def test_valid_data_is_preserved_and_both_database_constraints_are_applied(self):
        profile = self.UserProfile.objects.create(
            user=self.user, organisation=self.organisation, role="organisation_user"
        )
        before = self.UserProfile.objects.values().get(pk=profile.pk)

        self.migrate(self.after)

        self.assertEqual(self.UserProfile.objects.values().get(pk=profile.pk), before)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.UserProfile.objects.create(user_id=self.user.pk, role="reviewer")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.UserProfile.objects.create(user_id=self.user.pk, organisation_id=self.organisation.pk, role="reviewer")
        other_org = self.Organisation.objects.create(name="Other membership organisation", organisation_type="mhclg")
        self.UserProfile.objects.create(user_id=self.user.pk, organisation=other_org)
        other_user = self.User.objects.create(username="other-membership-member")
        self.UserProfile.objects.create(user=other_user, organisation_id=self.organisation.pk)

    def test_historical_profiles_can_still_represent_a_missing_organisation(self):
        self.migrate(self.after)
        row = self.HistoricalProfile.objects.create(
            id=9876,
            user_id=self.user.pk,
            organisation_id=None,
            role="reviewer",
            history_type="+",
            history_date=timezone.now(),
        )
        self.assertIsNone(row.organisation_id)
