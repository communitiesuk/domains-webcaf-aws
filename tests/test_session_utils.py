# tests/test_session_utils.py
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from webcaf.webcaf.models import UserProfile
from webcaf.webcaf.utils.session import SessionUtil


class SessionUtilTests(SimpleTestCase):
    def test_get_current_user_profile_returns_profile(self):
        user = SimpleNamespace(is_authenticated=True)
        request = SimpleNamespace(session={"current_profile_id": 42}, user=user)
        fake_profile = MagicMock()

        with patch("webcaf.webcaf.models.UserProfile.objects.select_related") as mock_select_related:
            mock_get = mock_select_related.return_value.get
            mock_get.return_value = fake_profile
            result = SessionUtil.get_current_user_profile(request)

        self.assertIs(result, fake_profile)
        mock_get.assert_called_once_with(id=42, user=user, access_status=UserProfile.AccessStatus.ACTIVE)
        self.assertIs(request.current_profile, fake_profile)

    def test_get_current_user_profile_rejects_foreign_or_stale_profile(self):
        user = SimpleNamespace(is_authenticated=True)
        request = SimpleNamespace(session={"current_profile_id": 99}, user=user)

        with patch("webcaf.webcaf.models.UserProfile.objects.select_related") as mock_select_related:
            mock_select_related.return_value.get.side_effect = UserProfile.DoesNotExist
            with self.assertLogs("SessionUtil", level="WARN") as cm:
                result = SessionUtil.get_current_user_profile(request)

        self.assertIsNone(result)
        self.assertNotIn("current_profile_id", request.session)
        self.assertTrue(any("Unable to retrieve user profile with id 99" in m for m in cm.output))

    def test_get_current_user_profile_returns_none_for_unauthenticated_user(self):
        request = SimpleNamespace(
            session={"current_profile_id": 42},
            user=SimpleNamespace(is_authenticated=False),
        )

        with patch("webcaf.webcaf.models.UserProfile.objects.select_related") as mock_select_related:
            result = SessionUtil.get_current_user_profile(request)

        self.assertIsNone(result)
        mock_select_related.assert_not_called()

    def test_get_current_user_profile_uses_validated_request_profile(self):
        fake_profile = MagicMock()
        request = SimpleNamespace(current_profile=fake_profile)

        with patch("webcaf.webcaf.models.UserProfile.objects.select_related") as mock_select_related:
            result = SessionUtil.get_current_user_profile(request)

        self.assertIs(result, fake_profile)
        mock_select_related.assert_not_called()

    def test_get_current_assessment_returns_assessment_when_found(self):
        request = SimpleNamespace(session={"draft_assessment": {"assessment_id": 7}})

        # Fake user profile with organisation.id
        fake_org = SimpleNamespace(id=123)
        fake_profile = SimpleNamespace(organisation=fake_org)
        fake_assessment = MagicMock()

        with (
            patch.object(SessionUtil, "get_current_user_profile", return_value=fake_profile) as mock_get_profile,
            patch("webcaf.webcaf.models.Assessment.objects.get", return_value=fake_assessment) as mock_get_assessment,
        ):
            result = SessionUtil.get_current_assessment(request)

        self.assertIs(result, fake_assessment)
        mock_get_profile.assert_called_once_with(request)
        mock_get_assessment.assert_called_once_with(
            status="draft",
            id=7,
            system__organisation_id=123,
        )

    def test_get_current_assessment_logs_and_returns_none_on_exception(self):
        request = SimpleNamespace(session={"draft_assessment": {"assessment_id": 55}}, user=MagicMock(username="test"))
        fake_org = SimpleNamespace(id=456)
        fake_profile = SimpleNamespace(organisation=fake_org)

        with (
            patch.object(SessionUtil, "get_current_user_profile", return_value=fake_profile),
            patch("webcaf.webcaf.models.Assessment.objects.get", side_effect=Exception("not found")),
        ):
            with self.assertLogs("SessionUtil", level="WARN") as cm:
                result = SessionUtil.get_current_assessment(request)

        self.assertIsNone(result)
        self.assertTrue(any("Unable to retrieve assessment with id 55" in m for m in cm.output))

    def test_get_current_assessment_returns_none_when_no_user_profile(self):
        request = SimpleNamespace(session={"draft_assessment": {"assessment_id": 77}})

        with (
            patch.object(SessionUtil, "get_current_user_profile", return_value=None) as mock_get_profile,
            patch("webcaf.webcaf.models.Assessment.objects.get") as mock_get_assessment,
        ):
            result = SessionUtil.get_current_assessment(request)

        self.assertIsNone(result)
        mock_get_profile.assert_called_once_with(request)
        mock_get_assessment.assert_not_called()
