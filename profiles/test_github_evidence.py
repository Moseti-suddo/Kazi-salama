import io
import json
import urllib.error
from unittest import mock

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .github import GitHubFetchError, fetch_public_repositories
from .models import CareerProfile, GitHubRepositoryEvidence


def api_repository(**overrides):
    repository = {
        "id": 123,
        "name": "sample-project",
        "full_name": "octocat/sample-project",
        "description": "A public example project.",
        "html_url": "https://github.com/octocat/sample-project",
        "language": "Python",
        "stargazers_count": 7,
        "forks_count": 2,
        "fork": False,
        "pushed_at": "2026-12-01T10:00:00Z",
        "private": False,
        "owner": {"login": "octocat"},
    }
    repository.update(overrides)
    return repository


def staged_repository(**overrides):
    repository = {
        "repository_id": 123,
        "name": "sample-project",
        "full_name": "octocat/sample-project",
        "description": "A public example project.",
        "html_url": "https://github.com/octocat/sample-project",
        "language": "Python",
        "stars": 7,
        "forks": 2,
        "is_fork": False,
        "pushed_at": "2026-12-01T10:00:00+00:00",
    }
    repository.update(overrides)
    return repository


class FetchPublicRepositoriesTests(SimpleTestCase):
    @mock.patch("profiles.github.urllib.request.urlopen")
    def test_fetches_and_normalizes_public_repository_metadata(self, urlopen):
        urlopen.return_value = io.BytesIO(json.dumps([api_repository()]).encode())

        repositories = fetch_public_repositories("octocat")

        self.assertEqual(
            repositories,
            [
                {
                    "repository_id": 123,
                    "name": "sample-project",
                    "full_name": "octocat/sample-project",
                    "description": "A public example project.",
                    "html_url": "https://github.com/octocat/sample-project",
                    "language": "Python",
                    "stars": 7,
                    "forks": 2,
                    "is_fork": False,
                    "pushed_at": "2026-12-01T10:00:00+00:00",
                }
            ],
        )
        request = urlopen.call_args.args[0]
        timeout = urlopen.call_args.kwargs["timeout"]
        self.assertEqual(request.full_url, (
            "https://api.github.com/users/octocat/repos?sort=updated&per_page=100"
        ))
        self.assertEqual(request.get_header("User-agent"), "KaziSalama/1.0")
        self.assertIsNone(request.get_header("Authorization"))
        self.assertEqual(timeout, 8)

    @mock.patch("profiles.github.urllib.request.urlopen")
    def test_private_repositories_are_not_returned(self, urlopen):
        urlopen.return_value = io.BytesIO(json.dumps([api_repository(private=True)]).encode())
        self.assertEqual(fetch_public_repositories("octocat"), [])

    @mock.patch("profiles.github.urllib.request.urlopen")
    def test_invalid_private_flag_is_rejected(self, urlopen):
        urlopen.return_value = io.BytesIO(json.dumps([api_repository(private=0)]).encode())
        with self.assertRaisesMessage(GitHubFetchError, "unexpected format"):
            fetch_public_repositories("octocat")

    @mock.patch("profiles.github.urllib.request.urlopen")
    def test_invalid_username_is_rejected_without_a_request(self, urlopen):
        with self.assertRaises(GitHubFetchError):
            fetch_public_repositories("octocat/../../private")
        urlopen.assert_not_called()

    @mock.patch(
        "profiles.github.urllib.request.urlopen",
        side_effect=urllib.error.HTTPError("url", 403, "rate limited", {}, None),
    )
    def test_rate_limit_has_a_clear_error(self, _urlopen):
        with self.assertRaisesMessage(GitHubFetchError, "rate limit"):
            fetch_public_repositories("octocat")

    @mock.patch("profiles.github.urllib.request.urlopen")
    def test_invalid_api_payload_is_rejected(self, urlopen):
        urlopen.return_value = io.BytesIO(json.dumps({"repositories": []}).encode())
        with self.assertRaisesMessage(GitHubFetchError, "unexpected format"):
            fetch_public_repositories("octocat")

    @mock.patch("profiles.github.urllib.request.urlopen")
    def test_untrusted_repository_link_is_rejected(self, urlopen):
        urlopen.return_value = io.BytesIO(
            json.dumps([api_repository(html_url="https://example.com/fake")]).encode()
        )
        with self.assertRaisesMessage(GitHubFetchError, "invalid repository link"):
            fetch_public_repositories("octocat")

    @mock.patch(
        "profiles.github.urllib.request.urlopen",
        side_effect=urllib.error.URLError("offline"),
    )
    def test_network_failure_has_a_clear_error(self, _urlopen):
        with self.assertRaisesMessage(GitHubFetchError, "Could not reach GitHub"):
            fetch_public_repositories("octocat")


class GitHubRepositoryEvidenceViewsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", "test-password-123")
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(
            user=self.user, full_name="Amina Otieno", github_username="octocat"
        )
        self.page_url = reverse("github_evidence")
        self.candidate = staged_repository()

    def stage_candidates(self, *repositories):
        session = self.client.session
        session["github_candidates_username"] = self.profile.github_username
        session["github_repository_candidates"] = list(repositories)
        session.save()

    @mock.patch("profiles.views.fetch_public_repositories")
    def test_fetch_stages_candidates_without_saving_them(self, fetch):
        fetch.return_value = [self.candidate]

        response = self.client.post(reverse("github_repository_fetch"), follow=True)

        fetch.assert_called_once_with("octocat")
        self.assertContains(response, "octocat/sample-project")
        self.assertFalse(GitHubRepositoryEvidence.objects.exists())
        self.assertEqual(
            self.client.session["github_repository_candidates"],
            [self.candidate],
        )

    def test_saving_selected_repositories_creates_unconfirmed_evidence(self):
        self.stage_candidates(self.candidate)

        response = self.client.post(
            reverse("github_repository_save"),
            {"repository_ids": ["123"]},
            follow=True,
        )

        self.assertContains(response, "Saved 1 repository item(s) as unconfirmed evidence")
        evidence = GitHubRepositoryEvidence.objects.get(profile=self.profile)
        self.assertEqual(evidence.full_name, "octocat/sample-project")
        self.assertFalse(evidence.is_confirmed)
        self.assertNotIn("github_repository_candidates", self.client.session)

    def test_repository_evidence_appears_in_review_and_can_be_confirmed(self):
        evidence = GitHubRepositoryEvidence.objects.create(
            profile=self.profile,
            repository_id=123,
            name="sample-project",
            full_name="octocat/sample-project",
            html_url="https://github.com/octocat/sample-project",
        )

        page = self.client.get(reverse("profile_review"))
        self.assertContains(page, "GitHub repository evidence")
        self.assertContains(page, "octocat/sample-project")
        self.client.post(
            reverse("review_toggle", args=["github_evidence", evidence.pk])
        )

        evidence.refresh_from_db()
        self.assertTrue(evidence.is_confirmed)

    def test_confirm_all_includes_repository_evidence(self):
        evidence = GitHubRepositoryEvidence.objects.create(
            profile=self.profile,
            repository_id=123,
            name="sample-project",
            full_name="octocat/sample-project",
            html_url="https://github.com/octocat/sample-project",
        )

        self.client.post(reverse("review_confirm_all"))

        evidence.refresh_from_db()
        self.assertTrue(evidence.is_confirmed)

    def test_unselected_or_forged_ids_are_not_saved(self):
        self.stage_candidates(self.candidate)

        response = self.client.post(
            reverse("github_repository_save"),
            {"repository_ids": ["999"]},
            follow=True,
        )

        self.assertContains(response, "Select one or more repositories from the fetched list.")
        self.assertFalse(GitHubRepositoryEvidence.objects.exists())

    def test_invalid_candidate_date_prevents_all_records_from_being_saved(self):
        self.stage_candidates(
            self.candidate,
            staged_repository(repository_id=456, full_name="octocat/other", pushed_at="not-a-date"),
        )

        response = self.client.post(
            reverse("github_repository_save"),
            {"repository_ids": ["123", "456"]},
            follow=True,
        )

        self.assertContains(response, "One repository had an invalid update date.")
        self.assertFalse(GitHubRepositoryEvidence.objects.exists())

    def test_changed_username_invalidates_staged_candidates(self):
        self.stage_candidates(self.candidate)
        self.profile.github_username = "different-user"
        self.profile.save(update_fields=["github_username"])

        response = self.client.get(self.page_url)

        self.assertNotContains(response, "octocat/sample-project")
        self.assertNotIn("github_repository_candidates", self.client.session)

    def test_remove_is_owner_scoped(self):
        other_user = User.objects.create_user("bob", "bob@example.com", "test-password-456")
        other_profile = CareerProfile.objects.create(user=other_user, full_name="Bob")
        evidence = GitHubRepositoryEvidence.objects.create(
            profile=other_profile,
            repository_id=456,
            name="other-project",
            full_name="bob/other-project",
            html_url="https://github.com/bob/other-project",
        )

        response = self.client.post(
            reverse("github_repository_remove", args=[evidence.pk])
        )

        self.assertEqual(response.status_code, 404)
        self.assertTrue(GitHubRepositoryEvidence.objects.filter(pk=evidence.pk).exists())

    @mock.patch("profiles.views.fetch_public_repositories")
    def test_fetch_requires_a_saved_username(self, fetch):
        self.profile.github_username = ""
        self.profile.save(update_fields=["github_username"])

        response = self.client.post(reverse("github_repository_fetch"), follow=True)

        fetch.assert_not_called()
        self.assertContains(response, "Save a GitHub username on your profile first.")

    def test_changing_username_unconfirms_existing_repository_evidence(self):
        evidence = GitHubRepositoryEvidence.objects.create(
            profile=self.profile,
            repository_id=123,
            name="sample-project",
            full_name="octocat/sample-project",
            html_url="https://github.com/octocat/sample-project",
            is_confirmed=True,
        )

        self.client.post(
            reverse("profile_edit"),
            {
                "full_name": "Amina Otieno",
                "email": "amina@example.com",
                "phone_number": "",
                "location": "",
                "professional_summary": "",
                "portfolio_url": "",
                "github_username": "new-username",
            },
        )

        evidence.refresh_from_db()
        self.assertFalse(evidence.is_confirmed)
