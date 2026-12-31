from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from webcaf.webcaf.utils.role_combinations import SUPPORTED_ROLE_CODES

# Expected AC2 data is independent from the migration's frozen seed definition.
EXPECTED_ROLES = {
    "caf_lead": ("CAF Lead", "council"),
    "deputy_caf_lead": ("Deputy CAF Lead", "council"),
    "collaborator": ("Collaborator", "council"),
    "systems_mapper": ("Systems Mapper", "council"),
    "approver": ("Approver", "council"),
    "quality_assurer": ("Quality Assurer", "council"),
    "independent_assurer_lead": ("Independent Assurer Lead", "assurer"),
    "independent_assurer": ("Independent Assurer", "assurer"),
    "independent_assurer_qa": ("Independent Assurer QA", "assurer"),
    "mhclg_super_user": ("MHCLG Super User", "mhclg"),
    "mhclg_assurance_lead": ("MHCLG Assurance Lead", "mhclg"),
}


class SeedUserRolesMigrationTest(TransactionTestCase):
    migrate_from = [("webcaf", "0046_user_profile_roles")]
    migrate_to = [("webcaf", "0047_seed_user_roles")]

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        # Use the model definitions for the schema under test, before registration fields existed.
        apps = executor.loader.project_state(targets).apps
        self.User = apps.get_model("auth", "User")
        self.Organisation = apps.get_model("webcaf", "Organisation")
        self.UserProfile = apps.get_model("webcaf", "UserProfile")
        self.HistoricalProfile = apps.get_model("webcaf", "HistoricalUserProfile")
        self.UserRole = apps.get_model("webcaf", "UserRole")
        self.UserProfileRole = apps.get_model("webcaf", "UserProfileRole")
        self.HistoricalAssignment = apps.get_model("webcaf", "HistoricalUserProfileRole")

    def setUp(self):
        super().setUp()
        latest_targets = MigrationExecutor(connection).loader.graph.leaf_nodes()
        self.addCleanup(self.migrate, latest_targets)
        self.migrate(self.migrate_from)
        # The data-only reverse intentionally preserves roles. Clear only the
        # disposable test database's catalogue to simulate an unseeded environment.
        self.UserRole.objects.all().delete()

    def create_assignment(self, role):
        user = self.User.objects.create(username="seed-test-member")
        organisation = self.Organisation.objects.create(name="Seed test organisation")
        profile = self.UserProfile.objects.create(user=user, organisation=organisation, role="organisation_user")
        assignment = self.UserProfileRole.objects.create(
            user_profile=profile, user_role=role, organisation=organisation, granted_by=user
        )

        # Historical models do not emit simple-history signals. Seed a real row to compare.
        self.HistoricalAssignment.objects.create(
            **self.UserProfileRole.objects.values().get(pk=assignment.pk), history_type="+", history_date=timezone.now()
        )
        return assignment

    def test_seeds_exactly_the_eleven_agreed_entries_with_expected_names_and_groups(self):
        self.migrate(self.migrate_to)

        actual = {
            code: (name, group) for code, name, group in self.UserRole.objects.values_list("code", "role_name", "group")
        }
        self.assertEqual(self.UserRole.objects.count(), 11)
        self.assertEqual(actual, EXPECTED_ROLES)
        self.assertEqual(set(actual), SUPPORTED_ROLE_CODES)
        self.assertNotIn("council_claimant", actual)

    def test_database_rejects_duplicate_codes_for_each_seeded_role(self):
        self.migrate(self.migrate_to)

        for code, (name, group) in EXPECTED_ROLES.items():
            with self.subTest(code=code):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self.UserRole.objects.create(code=code, role_name=name, group=group)

    def test_reapplying_seed_does_not_duplicate_roles_or_change_their_ids(self):
        self.migrate(self.migrate_to)
        expected = list(self.UserRole.objects.order_by("pk").values())

        self.migrate(self.migrate_from)
        self.migrate(self.migrate_to)

        self.assertEqual(list(self.UserRole.objects.order_by("pk").values()), expected)
        # Automatically allocated IDs remain safe for subsequent catalogue inserts.
        extra_role = self.UserRole.objects.create(code="additional-role", role_name="Additional role", group="council")
        self.assertNotIn(extra_role.pk, [role["id"] for role in expected])

    def test_existing_codes_keep_their_ids_assignments_history_and_unrelated_entries(self):
        unrelated = self.UserRole.objects.create(code="unrelated-role", role_name="Existing custom role", group="mhclg")
        role = self.UserRole.objects.create(code="caf_lead", role_name="Pre-seed label", group="council")
        role_id = role.pk
        assignment = self.create_assignment(role)
        expected_assignment = self.UserProfileRole.objects.values().get(pk=assignment.pk)
        expected_history = list(
            self.HistoricalAssignment.objects.filter(id=assignment.pk).order_by("history_id").values()
        )

        self.migrate(self.migrate_to)

        role.refresh_from_db()
        unrelated.refresh_from_db()
        self.assertEqual(role.pk, role_id)
        self.assertEqual(role.code, "caf_lead")
        self.assertEqual(role.role_name, "CAF Lead")
        self.assertEqual(role.group, "council")
        self.assertEqual(self.UserRole.objects.count(), 12)
        self.assertEqual(unrelated.role_name, "Existing custom role")
        self.assertEqual(self.UserProfileRole.objects.values().get(pk=assignment.pk), expected_assignment)
        self.assertEqual(
            list(self.HistoricalAssignment.objects.filter(id=assignment.pk).order_by("history_id").values()),
            expected_history,
        )

    def test_data_only_reverse_preserves_catalogue_assignments_and_history(self):
        self.migrate(self.migrate_to)
        assignment = self.create_assignment(self.UserRole.objects.get(code="caf_lead"))
        expected_roles = list(self.UserRole.objects.order_by("pk").values())
        expected_assignment = self.UserProfileRole.objects.values().get(pk=assignment.pk)
        expected_history = list(
            self.HistoricalAssignment.objects.filter(id=assignment.pk).order_by("history_id").values()
        )

        self.migrate(self.migrate_from)

        self.assertEqual(list(self.UserRole.objects.order_by("pk").values()), expected_roles)
        self.assertEqual(self.UserProfileRole.objects.values().get(pk=assignment.pk), expected_assignment)
        self.assertEqual(
            list(self.HistoricalAssignment.objects.filter(id=assignment.pk).order_by("history_id").values()),
            expected_history,
        )

    def test_seeding_does_not_rewrite_legacy_profiles_or_create_assignments(self):
        user = self.User.objects.create(username="legacy-seed-test-member")
        organisation = self.Organisation.objects.create(name="Legacy seed organisation", organisation_type="mhclg")
        profile = self.UserProfile.objects.create(user=user, organisation=organisation, role="reviewer")
        expected_profile = self.UserProfile.objects.values().get(pk=profile.pk)
        self.HistoricalProfile.objects.create(**expected_profile, history_type="+", history_date=timezone.now())
        expected_history = list(self.HistoricalProfile.objects.filter(id=profile.pk).order_by("history_id").values())

        self.migrate(self.migrate_to)

        self.assertEqual(self.UserProfile.objects.values().get(pk=profile.pk), expected_profile)
        self.assertEqual(
            list(self.HistoricalProfile.objects.filter(id=profile.pk).order_by("history_id").values()), expected_history
        )
        self.assertFalse(self.UserProfileRole.objects.exists())
        self.assertFalse(self.HistoricalAssignment.objects.exists())
