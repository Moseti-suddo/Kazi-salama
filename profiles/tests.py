import io
import socket
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from . import fetch
from .fetch import FetchError, fetch_advert_text

from .models import (
    Achievement,
    Advert,
    CareerProfile,
    Certification,
    Education,
    Experience,
    Project,
    Skill,
)

from .matching import match_skills
from .tasks import screen_advert_task


def llm_result(**present):
    """A valid LLM result with the given signals present (key=quote), for task tests."""
    from .llm import SIGNALS
    signals = {k: {"present": False, "quote": None} for k in SIGNALS}
    for key, quote in present.items():
        signals[key] = {"present": True, "quote": quote}
    return {"ok": True, "signals": signals, "employer_website": "", "provider": "fake", "model_id": "fake-1",
            "raw": "{}", "prompt_version": "test", "attempts": []}


class MatchingTests(TestCase):
    def test_only_confirmed_skills_count(self):
        result = match_skills("Looking for Python, Django and SQL skills", ["Python", "SQL"])
        self.assertEqual(result["matched"], ["python", "sql"])
        self.assertEqual(result["missing"], ["django"])
        self.assertEqual(result["score"], 67)

    def test_no_required_skills(self):
        result = match_skills("A friendly team player wanted", [])
        self.assertEqual(result["score"], 0)

PASSWORD = "Kazi-Salama-2026!"


class ProfilePageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.url = reverse("profile_edit")
        self.confirm_url = reverse("profile_confirm")

    def valid_data(self, **overrides):
        data = {
            "full_name": "Amina Otieno",
            "email": "amina@example.com",
            "phone_number": "+254 712 345 678",
            "location": "Nairobi",
            "professional_summary": "Graduate developer.",
            "portfolio_url": "https://linkedin.com/in/amina",
            "github_username": "",
        }
        data.update(overrides)
        return data

    def make_profile(self, **overrides):
        fields = {k: v for k, v in self.valid_data().items() if k != "email"}
        fields.update(overrides)
        return CareerProfile.objects.create(user=self.user, **fields)

    def profile(self):
        return CareerProfile.objects.get(user=self.user)

    # --- access and creation ---

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_first_visit_creates_profile_once(self):
        self.assertFalse(CareerProfile.objects.filter(user=self.user).exists())
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "amina@example.com")
        self.client.get(self.url)
        self.assertEqual(CareerProfile.objects.filter(user=self.user).count(), 1)
        self.assertEqual(self.profile().full_name, "")
        self.assertContains(response, "GitHub username")

    # --- saving and validation ---

    def test_save_valid_profile(self):
        response = self.client.post(self.url, self.valid_data(), follow=True)
        self.assertRedirects(response, self.url)
        self.assertContains(response, "Profile saved.")
        profile = self.profile()
        self.assertEqual(profile.full_name, "Amina Otieno")
        self.assertEqual(profile.location, "Nairobi")
        self.assertFalse(profile.profile_confirmed)

    def test_full_name_required(self):
        for value in ["", "   "]:
            response = self.client.post(self.url, self.valid_data(full_name=value))
            self.assertEqual(response.status_code, 200)
            self.assertFormError(response.context["form"], "full_name", "This field is required.")
        self.assertEqual(self.profile().full_name, "")

    def test_invalid_url_rejected(self):
        response = self.client.post(self.url, self.valid_data(portfolio_url="not a url"))
        self.assertFormError(response.context["form"], "portfolio_url", "Enter a valid URL.")

    def test_url_without_scheme_gets_https(self):
        self.client.post(self.url, self.valid_data(portfolio_url="linkedin.com/in/amina"))
        self.assertEqual(self.profile().portfolio_url, "https://linkedin.com/in/amina")

    def test_github_username_is_trimmed_and_lowercased(self):
        self.client.post(self.url, self.valid_data(github_username="  Amina-Otieno  "))
        self.assertEqual(self.profile().github_username, "amina-otieno")

    def test_invalid_github_username_rejected(self):
        response = self.client.post(self.url, self.valid_data(github_username="amina--otieno"))
        self.assertFormError(
            response.context["form"],
            "github_username",
            "Enter a valid GitHub username using letters, numbers, and single hyphens.",
        )
        self.assertEqual(self.profile().github_username, "")

    def test_invalid_phone_rejected(self):
        response = self.client.post(self.url, self.valid_data(phone_number="abc"))
        self.assertFormError(
            response.context["form"], "phone_number",
            "Use only digits, spaces, +, - and brackets.",
        )
        response = self.client.post(self.url, self.valid_data(phone_number="12-34"))
        self.assertFormError(response.context["form"], "phone_number", "Enter at least 7 digits.")

    # --- email ---

    def test_email_required_and_nothing_saved(self):
        response = self.client.post(self.url, self.valid_data(email=""))
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response.context["email_form"], "email", "This field is required.")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "amina@example.com")
        self.assertEqual(self.profile().full_name, "")

    def test_email_lowercased(self):
        self.client.post(self.url, self.valid_data(email="New@Example.com"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "new@example.com")

    def test_duplicate_email_rejected_ignoring_case(self):
        User.objects.create_user("bob", "bob@example.com", PASSWORD)
        response = self.client.post(self.url, self.valid_data(email="BOB@example.com"))
        self.assertFormError(
            response.context["email_form"], "email",
            "An account with this email already exists.",
        )

    # --- confirmation reset on edit ---

    def test_edit_resets_confirmation(self):
        self.make_profile(profile_confirmed=True)
        response = self.client.post(self.url, self.valid_data(location="Mombasa"), follow=True)
        self.assertFalse(self.profile().profile_confirmed)
        self.assertContains(response, "please confirm them again")

    def test_changing_github_username_resets_confirmation(self):
        self.make_profile(profile_confirmed=True)
        self.client.post(self.url, self.valid_data(github_username="amina-otieno"))
        profile = self.profile()
        self.assertEqual(profile.github_username, "amina-otieno")
        self.assertFalse(profile.profile_confirmed)

    def test_unchanged_save_keeps_confirmation(self):
        self.make_profile(profile_confirmed=True)
        response = self.client.post(
            self.url, self.valid_data(email="AMINA@Example.com"), follow=True
        )
        self.assertTrue(self.profile().profile_confirmed)
        self.assertContains(response, "Profile saved.")

    # --- confirm toggle ---

    def test_confirm_requires_post(self):
        response = self.client.get(self.confirm_url)
        self.assertEqual(response.status_code, 405)

    def test_confirm_toggles(self):
        self.make_profile()
        self.client.post(self.confirm_url)
        self.assertTrue(self.profile().profile_confirmed)
        self.client.post(self.confirm_url)
        self.assertFalse(self.profile().profile_confirmed)

    def test_confirm_blocked_without_full_name(self):
        self.make_profile(full_name="")
        response = self.client.post(self.confirm_url, follow=True)
        self.assertFalse(self.profile().profile_confirmed)
        self.assertContains(response, "Add your full name and email")

    def test_confirm_blocked_without_email(self):
        self.user.email = ""
        self.user.save()
        self.make_profile()
        self.client.post(self.confirm_url)
        self.assertFalse(self.profile().profile_confirmed)

    def test_confirm_only_affects_own_profile(self):
        other = User.objects.create_user("bob", "bob@example.com", PASSWORD)
        other_profile = CareerProfile.objects.create(user=other, full_name="Bob")
        self.make_profile()
        self.client.post(self.confirm_url)
        other_profile.refresh_from_db()
        self.assertFalse(other_profile.profile_confirmed)
        self.assertTrue(self.profile().profile_confirmed)

   
class EducationPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")
        self.url = reverse("education_list")

    def valid_data(self, **overrides):
        data = {
            "institution": "University of Nairobi",
            "qualification": "BSc",
            "field_of_study": "Computer Science",
            "start_date": "2021-09-01",
            "end_date": "2025-07-31",
            "description": "Final-year project: job-scam detector.",
        }
        data.update(overrides)
        return data

    def make_entry(self, profile=None, **overrides):
        fields = {
            "institution": "University of Nairobi",
            "qualification": "BSc",
            "field_of_study": "Computer Science",
            "start_date": date(2021, 9, 1),
            "end_date": date(2025, 7, 31),
            "description": "Final-year project: job-scam detector.",
        }
        fields.update(overrides)
        return Education.objects.create(profile=profile or self.profile, **fields)

    def other_entry(self):
        other = User.objects.create_user("bob", "bob@example.com", PASSWORD)
        other_profile = CareerProfile.objects.create(user=other, full_name="Bob")
        return self.make_entry(profile=other_profile, qualification="Diploma")

    # --- access and adding ---

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_add_entry(self):
        response = self.client.post(self.url, self.valid_data())
        self.assertRedirects(response, self.url)
        entry = Education.objects.get()
        self.assertEqual(entry.profile, self.profile)
        self.assertEqual(entry.end_date, date(2025, 7, 31))
        self.assertFalse(entry.is_confirmed)

    def test_required_fields(self):
        for field in ["institution", "qualification", "field_of_study"]:
            with self.subTest(field=field):
                response = self.client.post(self.url, self.valid_data(**{field: ""}))
                self.assertEqual(response.status_code, 200)
                self.assertFormError(response.context["form"], field, "This field is required.")
        self.assertEqual(Education.objects.count(), 0)

    def test_dates_optional(self):
        self.client.post(self.url, self.valid_data(start_date="", end_date=""))
        entry = Education.objects.get()
        self.assertIsNone(entry.start_date)
        self.assertIsNone(entry.end_date)

    # --- date rule ---

    def test_end_before_start_rejected(self):
        response = self.client.post(
            self.url, self.valid_data(start_date="2025-09-01", end_date="2021-07-31")
        )
        self.assertEqual(response.status_code, 200)
        self.assertFormError(
            response.context["form"], "end_date", "End date cannot be before the start date."
        )
        self.assertEqual(Education.objects.count(), 0)

    def test_equal_dates_allowed(self):
        self.client.post(self.url, self.valid_data(start_date="2024-01-15", end_date="2024-01-15"))
        self.assertEqual(Education.objects.count(), 1)

    def test_future_end_date_shown_as_expected(self):
        future = timezone.localdate() + timedelta(days=365)
        self.make_entry(end_date=future)
        response = self.client.get(self.url)
        self.assertContains(response, "Expected")

    def test_past_end_date_not_shown_as_expected(self):
        self.make_entry()
        response = self.client.get(self.url)
        self.assertNotContains(response, "Expected ")

    # --- edit ---

    def test_edit_page_shows_saved_dates(self):
        entry = self.make_entry()
        response = self.client.get(reverse("education_edit", args=[entry.pk]))
        self.assertContains(response, 'value="2021-09-01"')
        self.assertContains(response, 'value="2025-07-31"')

    def test_edit_saves_changes(self):
        entry = self.make_entry()
        response = self.client.post(
            reverse("education_edit", args=[entry.pk]),
            self.valid_data(qualification="BSc (Hons)"),
        )
        self.assertRedirects(response, self.url)
        entry.refresh_from_db()
        self.assertEqual(entry.qualification, "BSc (Hons)")

    def test_edit_resets_confirmation(self):
        entry = self.make_entry(is_confirmed=True)
        response = self.client.post(
            reverse("education_edit", args=[entry.pk]),
            self.valid_data(qualification="BSc (Hons)"),
            follow=True,
        )
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)
        self.assertContains(response, "please confirm it again")

    def test_unchanged_save_keeps_confirmation(self):
        entry = self.make_entry(is_confirmed=True)
        self.client.post(reverse("education_edit", args=[entry.pk]), self.valid_data())
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)

    def test_edit_rejects_end_before_start(self):
        entry = self.make_entry()
        response = self.client.post(
            reverse("education_edit", args=[entry.pk]),
            self.valid_data(end_date="2020-01-01"),
        )
        self.assertFormError(
            response.context["form"], "end_date", "End date cannot be before the start date."
        )
        entry.refresh_from_db()
        self.assertEqual(entry.end_date, date(2025, 7, 31))

    def test_cannot_edit_other_users_entry(self):
        entry = self.other_entry()
        url = reverse("education_edit", args=[entry.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, self.valid_data()).status_code, 404)
        entry.refresh_from_db()
        self.assertEqual(entry.qualification, "Diploma")

    # --- remove ---

    def test_delete_requires_post(self):
        entry = self.make_entry()
        response = self.client.get(reverse("education_delete", args=[entry.pk]))
        self.assertEqual(response.status_code, 405)
        self.assertTrue(Education.objects.filter(pk=entry.pk).exists())

    def test_delete_own_entry(self):
        entry = self.make_entry()
        response = self.client.post(reverse("education_delete", args=[entry.pk]))
        self.assertRedirects(response, self.url)
        self.assertFalse(Education.objects.filter(pk=entry.pk).exists())

    def test_cannot_delete_other_users_entry(self):
        entry = self.other_entry()
        response = self.client.post(reverse("education_delete", args=[entry.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Education.objects.filter(pk=entry.pk).exists())

    # --- confirm ---

    def test_confirm_toggles(self):
        entry = self.make_entry()
        url = reverse("education_confirm", args=[entry.pk])
        self.client.post(url)
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)
        self.client.post(url)
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)

    def test_cannot_confirm_other_users_entry(self):
        entry = self.other_entry()
        response = self.client.post(reverse("education_confirm", args=[entry.pk]))
        self.assertEqual(response.status_code, 404)
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)

    # --- ordering ---

    def test_ordering(self):
        older = self.make_entry(end_date=date(2020, 7, 1))
        newer = self.make_entry(end_date=date(2024, 7, 1))
        no_dates = self.make_entry(start_date=None, end_date=None)
        self.assertEqual(
            list(Education.objects.filter(profile=self.profile)),
            [no_dates, newer, older],
        )

class ExperiencePageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")
        self.url = reverse("experience_list")

    def valid_data(self, **overrides):
        data = {
            "organisation": "Safaricom",
            "role": "Software Engineering Intern",
            "experience_type": "internship",
            "responsibilities": "Built internal Django dashboards.",
            "location": "Nairobi",
            "start_date": "2024-01-08",
            "end_date": "2024-06-28",
            "technologies": "Python, Django",
        }
        data.update(overrides)
        return data

    def make_entry(self, profile=None, **overrides):
        fields = {
            "organisation": "Safaricom",
            "role": "Software Engineering Intern",
            "experience_type": "internship",
            "responsibilities": "Built internal Django dashboards.",
            "location": "Nairobi",
            "start_date": date(2024, 1, 8),
            "end_date": date(2024, 6, 28),
            "technologies": "Python, Django",
        }
        fields.update(overrides)
        return Experience.objects.create(profile=profile or self.profile, **fields)

    def other_entry(self):
        other = User.objects.create_user("bob", "bob@example.com", PASSWORD)
        other_profile = CareerProfile.objects.create(user=other, full_name="Bob")
        return self.make_entry(profile=other_profile, role="Volunteer Tutor")

    # --- access and adding ---

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_add_entry(self):
        response = self.client.post(self.url, self.valid_data(), follow=True)
        self.assertRedirects(response, self.url)
        self.assertContains(response, "Experience added.")
        entry = Experience.objects.get()
        self.assertEqual(entry.profile, self.profile)
        self.assertEqual(entry.start_date, date(2024, 1, 8))
        self.assertFalse(entry.is_current)
        self.assertFalse(entry.is_confirmed)

    def test_required_fields(self):
        for field in ["organisation", "role", "experience_type", "responsibilities"]:
            with self.subTest(field=field):
                response = self.client.post(self.url, self.valid_data(**{field: ""}))
                self.assertEqual(response.status_code, 200)
                self.assertFormError(response.context["form"], field, "This field is required.")
        self.assertEqual(Experience.objects.count(), 0)

    def test_optional_fields_blank(self):
        self.client.post(
            self.url,
            self.valid_data(location="", start_date="", end_date="", technologies=""),
        )
        entry = Experience.objects.get()
        self.assertIsNone(entry.start_date)
        self.assertIsNone(entry.end_date)
        self.assertEqual(entry.location, "")

    def test_unknown_experience_type_rejected(self):
        response = self.client.post(self.url, self.valid_data(experience_type="freelance"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("experience_type", response.context["form"].errors)
        self.assertEqual(Experience.objects.count(), 0)

    # --- date rules ---

    def test_end_before_start_rejected(self):
        response = self.client.post(
            self.url, self.valid_data(start_date="2024-06-01", end_date="2024-01-01")
        )
        self.assertFormError(
            response.context["form"], "end_date", "End date cannot be before the start date."
        )
        self.assertEqual(Experience.objects.count(), 0)

    def test_equal_dates_allowed(self):
        self.client.post(self.url, self.valid_data(start_date="2024-03-01", end_date="2024-03-01"))
        self.assertEqual(Experience.objects.count(), 1)

    def test_current_with_end_date_rejected(self):
        response = self.client.post(self.url, self.valid_data(is_current="on"))
        self.assertFormError(
            response.context["form"],
            "end_date",
            "Leave the end date blank if you are still doing this.",
        )
        self.assertEqual(Experience.objects.count(), 0)

    def test_current_without_end_date_allowed(self):
        self.client.post(self.url, self.valid_data(is_current="on", end_date=""))
        entry = Experience.objects.get()
        self.assertTrue(entry.is_current)
        self.assertIsNone(entry.end_date)

    def test_current_shown_as_present(self):
        self.make_entry(is_current=True, end_date=None)
        response = self.client.get(self.url)
        self.assertContains(response, "Jan 2024")
        self.assertContains(response, "Present")

    # --- listing and ordering ---

    def test_only_own_entries_listed(self):
        self.other_entry()
        mine = self.make_entry()
        response = self.client.get(self.url)
        self.assertEqual(list(response.context["entries"]), [mine])

    def test_ordering_current_first_then_most_recent(self):
        older = self.make_entry(start_date=date(2019, 1, 1), end_date=date(2020, 1, 1))
        current = self.make_entry(start_date=date(2023, 1, 1), end_date=None, is_current=True)
        newer = self.make_entry(start_date=date(2021, 1, 1), end_date=date(2022, 12, 31))
        response = self.client.get(self.url)
        self.assertEqual(list(response.context["entries"]), [current, newer, older])

    # --- edit ---

    def test_edit_page_shows_saved_dates(self):
        entry = self.make_entry()
        response = self.client.get(reverse("experience_edit", args=[entry.pk]))
        self.assertContains(response, 'value="2024-01-08"')
        self.assertContains(response, 'value="2024-06-28"')

    def test_edit_saves_changes(self):
        entry = self.make_entry()
        response = self.client.post(
            reverse("experience_edit", args=[entry.pk]),
            self.valid_data(role="Junior Developer"),
        )
        self.assertRedirects(response, self.url)
        entry.refresh_from_db()
        self.assertEqual(entry.role, "Junior Developer")

    def test_edit_resets_confirmation(self):
        entry = self.make_entry(is_confirmed=True)
        response = self.client.post(
            reverse("experience_edit", args=[entry.pk]),
            self.valid_data(role="Junior Developer"),
            follow=True,
        )
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)
        self.assertContains(response, "please confirm it again")

    def test_unchanged_edit_keeps_confirmation(self):
        entry = self.make_entry(is_confirmed=True)
        self.client.post(reverse("experience_edit", args=[entry.pk]), self.valid_data())
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)

    def test_edit_with_bad_dates_not_saved(self):
        entry = self.make_entry()
        response = self.client.post(
            reverse("experience_edit", args=[entry.pk]),
            self.valid_data(end_date="2023-01-01"),
        )
        self.assertEqual(response.status_code, 200)
        entry.refresh_from_db()
        self.assertEqual(entry.end_date, date(2024, 6, 28))

    def test_cannot_edit_other_users_entry(self):
        entry = self.other_entry()
        response = self.client.get(reverse("experience_edit", args=[entry.pk]))
        self.assertEqual(response.status_code, 404)

    # --- remove ---

    def test_delete_removes_entry(self):
        entry = self.make_entry()
        response = self.client.post(reverse("experience_delete", args=[entry.pk]))
        self.assertRedirects(response, self.url)
        self.assertFalse(Experience.objects.filter(pk=entry.pk).exists())

    def test_delete_requires_post(self):
        entry = self.make_entry()
        response = self.client.get(reverse("experience_delete", args=[entry.pk]))
        self.assertEqual(response.status_code, 405)
        self.assertTrue(Experience.objects.filter(pk=entry.pk).exists())

    def test_cannot_delete_other_users_entry(self):
        entry = self.other_entry()
        response = self.client.post(reverse("experience_delete", args=[entry.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Experience.objects.filter(pk=entry.pk).exists())

    # --- confirm ---

    def test_confirm_toggles(self):
        entry = self.make_entry()
        url = reverse("experience_confirm", args=[entry.pk])
        self.client.post(url)
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)
        self.client.post(url)
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)

    def test_cannot_confirm_other_users_entry(self):
        entry = self.other_entry()
        response = self.client.post(reverse("experience_confirm", args=[entry.pk]))
        self.assertEqual(response.status_code, 404)
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)

class ProjectPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")
        self.url = reverse("project_list")

    def valid_data(self, **overrides):
        data = {
            "name": "Kazi Salama",
            "description": "Career profile and job-advert scam screening.",
            "role": "Sole developer",
            "technologies": "Python, Django, PostgreSQL",
            "outcomes": "Presented to the project panel.",
            "start_date": "2026-01-12",
            "end_date": "2026-11-30",
            "url": "https://github.com/amina/kazi",
        }
        data.update(overrides)
        return data

    def make_entry(self, profile=None, **overrides):
        fields = {
            "name": "Kazi Salama",
            "description": "Career profile and job-advert scam screening.",
            "role": "Sole developer",
            "technologies": "Python, Django, PostgreSQL",
            "outcomes": "Presented to the project panel.",
            "start_date": date(2026, 1, 12),
            "end_date": date(2026, 11, 30),
            "url": "https://github.com/amina/kazi",
        }
        fields.update(overrides)
        return Project.objects.create(profile=profile or self.profile, **fields)

    def other_entry(self):
        other = User.objects.create_user("bob", "bob@example.com", PASSWORD)
        other_profile = CareerProfile.objects.create(user=other, full_name="Bob")
        return self.make_entry(profile=other_profile, name="Bob's project")

    # --- access and adding ---

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_add_entry(self):
        response = self.client.post(self.url, self.valid_data(), follow=True)
        self.assertRedirects(response, self.url)
        self.assertContains(response, "Project added.")
        entry = Project.objects.get()
        self.assertEqual(entry.profile, self.profile)
        self.assertEqual(entry.start_date, date(2026, 1, 12))
        self.assertFalse(entry.is_current)
        self.assertFalse(entry.is_confirmed)

    def test_required_fields(self):
        for field in ["name", "description", "role", "technologies"]:
            with self.subTest(field=field):
                response = self.client.post(self.url, self.valid_data(**{field: ""}))
                self.assertEqual(response.status_code, 200)
                self.assertFormError(response.context["form"], field, "This field is required.")
        self.assertEqual(Project.objects.count(), 0)

    def test_optional_fields_blank(self):
        self.client.post(
            self.url,
            self.valid_data(outcomes="", start_date="", end_date="", url=""),
        )
        entry = Project.objects.get()
        self.assertIsNone(entry.start_date)
        self.assertIsNone(entry.end_date)
        self.assertEqual(entry.url, "")

    def test_url_without_scheme_gets_https(self):
        self.client.post(self.url, self.valid_data(url="github.com/amina/kazi"))
        self.assertEqual(Project.objects.get().url, "https://github.com/amina/kazi")

    def test_invalid_url_rejected(self):
        response = self.client.post(self.url, self.valid_data(url="not a url"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("url", response.context["form"].errors)
        self.assertEqual(Project.objects.count(), 0)

    # --- date rules ---

    def test_end_before_start_rejected(self):
        response = self.client.post(
            self.url, self.valid_data(start_date="2026-06-01", end_date="2026-01-01")
        )
        self.assertFormError(
            response.context["form"], "end_date", "End date cannot be before the start date."
        )
        self.assertEqual(Project.objects.count(), 0)

    def test_equal_dates_allowed(self):
        self.client.post(self.url, self.valid_data(start_date="2026-03-01", end_date="2026-03-01"))
        self.assertEqual(Project.objects.count(), 1)

    def test_current_with_end_date_rejected(self):
        response = self.client.post(self.url, self.valid_data(is_current="on"))
        self.assertFormError(
            response.context["form"],
            "end_date",
            "Leave the end date blank if you are still doing this.",
        )
        self.assertEqual(Project.objects.count(), 0)

    def test_current_without_end_date_allowed(self):
        self.client.post(self.url, self.valid_data(is_current="on", end_date=""))
        entry = Project.objects.get()
        self.assertTrue(entry.is_current)
        self.assertIsNone(entry.end_date)

    def test_current_shown_as_present(self):
        self.make_entry(is_current=True, end_date=None)
        response = self.client.get(self.url)
        self.assertContains(response, "Jan 2026")
        self.assertContains(response, "Present")

    # --- listing and ordering ---

    def test_only_own_entries_listed(self):
        self.other_entry()
        mine = self.make_entry()
        response = self.client.get(self.url)
        self.assertEqual(list(response.context["entries"]), [mine])

    def test_ordering_current_first_then_most_recent(self):
        older = self.make_entry(start_date=date(2023, 1, 1), end_date=date(2023, 6, 1))
        current = self.make_entry(start_date=date(2025, 1, 1), end_date=None, is_current=True)
        newer = self.make_entry(start_date=date(2024, 1, 1), end_date=date(2024, 12, 1))
        response = self.client.get(self.url)
        self.assertEqual(list(response.context["entries"]), [current, newer, older])

    def test_dashboard_links_to_projects(self):
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, f'href="{self.url}"')

    # --- edit ---

    def test_edit_page_shows_saved_dates(self):
        entry = self.make_entry()
        response = self.client.get(reverse("project_edit", args=[entry.pk]))
        self.assertContains(response, 'value="2026-01-12"')
        self.assertContains(response, 'value="2026-11-30"')

    def test_edit_saves_changes(self):
        entry = self.make_entry()
        response = self.client.post(
            reverse("project_edit", args=[entry.pk]),
            self.valid_data(role="Backend lead"),
        )
        self.assertRedirects(response, self.url)
        entry.refresh_from_db()
        self.assertEqual(entry.role, "Backend lead")

    def test_edit_resets_confirmation(self):
        entry = self.make_entry(is_confirmed=True)
        response = self.client.post(
            reverse("project_edit", args=[entry.pk]),
            self.valid_data(role="Backend lead"),
            follow=True,
        )
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)
        self.assertContains(response, "please confirm it again")

    def test_unchanged_edit_keeps_confirmation(self):
        entry = self.make_entry(is_confirmed=True)
        self.client.post(reverse("project_edit", args=[entry.pk]), self.valid_data())
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)

    def test_edit_with_bad_dates_not_saved(self):
        entry = self.make_entry()
        response = self.client.post(
            reverse("project_edit", args=[entry.pk]),
            self.valid_data(end_date="2025-01-01"),
        )
        self.assertEqual(response.status_code, 200)
        entry.refresh_from_db()
        self.assertEqual(entry.end_date, date(2026, 11, 30))

    def test_cannot_edit_other_users_entry(self):
        entry = self.other_entry()
        response = self.client.get(reverse("project_edit", args=[entry.pk]))
        self.assertEqual(response.status_code, 404)

    # --- remove ---

    def test_delete_removes_entry(self):
        entry = self.make_entry()
        response = self.client.post(reverse("project_delete", args=[entry.pk]))
        self.assertRedirects(response, self.url)
        self.assertFalse(Project.objects.filter(pk=entry.pk).exists())

    def test_delete_requires_post(self):
        entry = self.make_entry()
        response = self.client.get(reverse("project_delete", args=[entry.pk]))
        self.assertEqual(response.status_code, 405)
        self.assertTrue(Project.objects.filter(pk=entry.pk).exists())

    def test_cannot_delete_other_users_entry(self):
        entry = self.other_entry()
        response = self.client.post(reverse("project_delete", args=[entry.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Project.objects.filter(pk=entry.pk).exists())

    # --- confirm ---

    def test_confirm_toggles(self):
        entry = self.make_entry()
        url = reverse("project_confirm", args=[entry.pk])
        self.client.post(url)
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)
        self.client.post(url)
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)

    def test_cannot_confirm_other_users_entry(self):
        entry = self.other_entry()
        response = self.client.post(reverse("project_confirm", args=[entry.pk]))
        self.assertEqual(response.status_code, 404)
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)

class SkillPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")
        self.url = reverse("skill_list")

    def valid_data(self, **overrides):
        data = {
            "name": "Python",
            "category": Skill.Category.LANGUAGE,
            "proficiency": "",
            "notes": "",
        }
        data.update(overrides)
        return data

    def make_skill(self, profile=None, **overrides):
        fields = {"name": "Python", "category": Skill.Category.LANGUAGE}
        fields.update(overrides)
        return Skill.objects.create(profile=profile or self.profile, **fields)

    def make_education(self, profile=None, **overrides):
        fields = {"institution": "UoN", "qualification": "BSc", "field_of_study": "CS"}
        fields.update(overrides)
        return Education.objects.create(profile=profile or self.profile, **fields)

    def make_project(self, profile=None, **overrides):
        fields = {
            "name": "Kazi",
            "description": "d",
            "role": "r",
            "technologies": "Python",
        }
        fields.update(overrides)
        return Project.objects.create(profile=profile or self.profile, **fields)

    def other_profile(self):
        other = User.objects.create_user("bob", "bob@example.com", PASSWORD)
        return CareerProfile.objects.create(user=other, full_name="Bob")

    # --- access and adding ---

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_add_skill(self):
        response = self.client.post(self.url, self.valid_data(), follow=True)
        self.assertRedirects(response, self.url)
        self.assertContains(response, "Skill added.")
        skill = Skill.objects.get()
        self.assertEqual(skill.profile, self.profile)
        self.assertFalse(skill.is_confirmed)

    def test_required_fields(self):
        for field in ["name", "category"]:
            with self.subTest(field=field):
                response = self.client.post(self.url, self.valid_data(**{field: ""}))
                self.assertEqual(response.status_code, 200)
                self.assertFormError(response.context["form"], field, "This field is required.")
        self.assertEqual(Skill.objects.count(), 0)

    def test_name_is_trimmed(self):
        self.client.post(self.url, self.valid_data(name="  Python  "))
        self.assertEqual(Skill.objects.get().name, "Python")

    # --- duplicates ---

    def test_duplicate_name_rejected_ignoring_case(self):
        self.make_skill(name="Python")
        response = self.client.post(self.url, self.valid_data(name="python"))
        self.assertFormError(
            response.context["form"], "name", "You already have a skill with this name."
        )
        self.assertEqual(Skill.objects.count(), 1)

    def test_same_name_allowed_for_another_user(self):
        self.make_skill(profile=self.other_profile(), name="Python")
        self.client.post(self.url, self.valid_data(name="Python"))
        self.assertEqual(Skill.objects.filter(profile=self.profile).count(), 1)

    def test_edit_to_another_existing_name_rejected(self):
        self.make_skill(name="Python")
        skill = self.make_skill(name="Django", category=Skill.Category.FRAMEWORK)
        response = self.client.post(
            reverse("skill_edit", args=[skill.pk]),
            self.valid_data(name="PYTHON", category=Skill.Category.FRAMEWORK),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("name", response.context["form"].errors)
        skill.refresh_from_db()
        self.assertEqual(skill.name, "Django")

    def test_edit_keeping_own_name_is_not_a_duplicate(self):
        skill = self.make_skill(name="Python")
        response = self.client.post(
            reverse("skill_edit", args=[skill.pk]), self.valid_data(notes="Used daily")
        )
        self.assertRedirects(response, self.url)
        skill.refresh_from_db()
        self.assertEqual(skill.notes, "Used daily")

    # --- supporting evidence ---

    def test_add_with_supporting_entries(self):
        edu = self.make_education()
        proj = self.make_project()
        self.client.post(
            self.url,
            self.valid_data(supporting_education=[edu.pk], supporting_projects=[proj.pk]),
        )
        skill = Skill.objects.get()
        self.assertEqual(list(skill.supporting_education.all()), [edu])
        self.assertEqual(list(skill.supporting_projects.all()), [proj])

    def test_cannot_link_another_users_entry(self):
        other_edu = self.make_education(profile=self.other_profile())
        response = self.client.post(
            self.url, self.valid_data(supporting_education=[other_edu.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("supporting_education", response.context["form"].errors)
        self.assertEqual(Skill.objects.count(), 0)

    def test_claimed_without_links(self):
        self.assertFalse(self.make_skill().is_supported)

    def test_unconfirmed_link_does_not_support(self):
        skill = self.make_skill()
        skill.supporting_projects.add(self.make_project(is_confirmed=False))
        self.assertFalse(skill.is_supported)

    def test_confirmed_link_supports(self):
        skill = self.make_skill()
        skill.supporting_projects.add(self.make_project(is_confirmed=True))
        self.assertTrue(skill.is_supported)

    def test_list_shows_claimed_and_supported(self):
        self.make_skill(name="Claimed one", category=Skill.Category.TOOL)
        supported = self.make_skill(name="Supported one")
        supported.supporting_projects.add(self.make_project(is_confirmed=True))
        response = self.client.get(self.url)
        self.assertContains(response, "Claimed")
        self.assertContains(response, "Supported")

    # --- confirm, edit, remove ---

    def test_confirm_toggle(self):
        skill = self.make_skill()
        url = reverse("skill_confirm", args=[skill.pk])
        response = self.client.post(url, follow=True)
        self.assertContains(response, "Skill confirmed.")
        skill.refresh_from_db()
        self.assertTrue(skill.is_confirmed)
        response = self.client.post(url, follow=True)
        self.assertContains(response, "Skill marked unconfirmed.")

    def test_confirm_requires_post(self):
        skill = self.make_skill()
        response = self.client.get(reverse("skill_confirm", args=[skill.pk]))
        self.assertEqual(response.status_code, 405)

    def test_edit_form_shows_saved_values(self):
        skill = self.make_skill(proficiency=Skill.Proficiency.ADVANCED)
        response = self.client.get(reverse("skill_edit", args=[skill.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].initial["proficiency"], "advanced")

    def test_unchanged_save_keeps_confirmation(self):
        skill = self.make_skill(is_confirmed=True)
        response = self.client.post(
            reverse("skill_edit", args=[skill.pk]), self.valid_data(), follow=True
        )
        self.assertContains(response, "Skill updated.")
        skill.refresh_from_db()
        self.assertTrue(skill.is_confirmed)

    def test_changed_save_resets_confirmation(self):
        skill = self.make_skill(is_confirmed=True)
        response = self.client.post(
            reverse("skill_edit", args=[skill.pk]),
            self.valid_data(proficiency=Skill.Proficiency.EXPERT),
            follow=True,
        )
        self.assertContains(response, "please confirm it again")
        skill.refresh_from_db()
        self.assertFalse(skill.is_confirmed)

    def test_changing_only_links_resets_confirmation(self):
        skill = self.make_skill(is_confirmed=True)
        proj = self.make_project()
        self.client.post(
            reverse("skill_edit", args=[skill.pk]),
            self.valid_data(supporting_projects=[proj.pk]),
        )
        skill.refresh_from_db()
        self.assertFalse(skill.is_confirmed)
        self.assertEqual(list(skill.supporting_projects.all()), [proj])

    def test_delete_skill(self):
        skill = self.make_skill()
        response = self.client.post(reverse("skill_delete", args=[skill.pk]), follow=True)
        self.assertContains(response, "Skill removed.")
        self.assertEqual(Skill.objects.count(), 0)

    def test_delete_requires_post(self):
        skill = self.make_skill()
        response = self.client.get(reverse("skill_delete", args=[skill.pk]))
        self.assertEqual(response.status_code, 405)
        self.assertEqual(Skill.objects.count(), 1)

    def test_deleting_linked_entry_keeps_skill(self):
        skill = self.make_skill()
        proj = self.make_project(is_confirmed=True)
        skill.supporting_projects.add(proj)
        proj.delete()
        skill.refresh_from_db()
        self.assertFalse(skill.is_supported)

    def test_other_users_skill_is_404(self):
        skill = self.make_skill(profile=self.other_profile(), name="Secret")
        for name, method in [
            ("skill_edit", self.client.get),
            ("skill_edit", self.client.post),
            ("skill_confirm", self.client.post),
            ("skill_delete", self.client.post),
        ]:
            with self.subTest(view=name, method=method.__name__):
                self.assertEqual(method(reverse(name, args=[skill.pk])).status_code, 404)
        self.assertEqual(Skill.objects.count(), 1)


class CertificationPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")
        self.url = reverse("certification_list")

    def valid_data(self, **overrides):
        data = {
            "name": "Google Data Analytics",
            "provider": "Coursera",
            "issue_date": "2026-03-15",
            "expiry_date": "",
            "url": "https://coursera.org/verify/abc",
            "description": "SQL, R and Tableau.",
        }
        data.update(overrides)
        return data

    def make_entry(self, profile=None, **overrides):
        fields = {
            "name": "Google Data Analytics",
            "provider": "Coursera",
            "issue_date": date(2026, 3, 15),
        }
        fields.update(overrides)
        return Certification.objects.create(profile=profile or self.profile, **fields)

    def other_entry(self):
        other = User.objects.create_user("bob", "bob@example.com", PASSWORD)
        other_profile = CareerProfile.objects.create(user=other, full_name="Bob")
        return self.make_entry(profile=other_profile, name="Bob's cert")

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_add_entry(self):
        response = self.client.post(self.url, self.valid_data(), follow=True)
        self.assertRedirects(response, self.url)
        self.assertContains(response, "Certification added.")
        entry = Certification.objects.get()
        self.assertEqual(entry.profile, self.profile)
        self.assertEqual(entry.issue_date, date(2026, 3, 15))
        self.assertFalse(entry.is_confirmed)

    def test_required_fields(self):
        for field in ["name", "provider", "issue_date"]:
            with self.subTest(field=field):
                response = self.client.post(self.url, self.valid_data(**{field: ""}))
                self.assertEqual(response.status_code, 200)
                self.assertFormError(response.context["form"], field, "This field is required.")
        self.assertEqual(Certification.objects.count(), 0)

    def test_optional_fields_blank(self):
        self.client.post(self.url, self.valid_data(url="", description=""))
        entry = Certification.objects.get()
        self.assertIsNone(entry.expiry_date)
        self.assertEqual(entry.url, "")

    def test_invalid_url_rejected(self):
        response = self.client.post(self.url, self.valid_data(url="not a url"))
        self.assertIn("url", response.context["form"].errors)
        self.assertEqual(Certification.objects.count(), 0)

    def test_expiry_before_issue_rejected(self):
        response = self.client.post(
            self.url, self.valid_data(issue_date="2026-03-15", expiry_date="2026-01-01")
        )
        self.assertFormError(
            response.context["form"],
            "expiry_date",
            "Expiry date cannot be before the issue date.",
        )
        self.assertEqual(Certification.objects.count(), 0)

    def test_equal_issue_and_expiry_allowed(self):
        self.client.post(
            self.url, self.valid_data(issue_date="2026-03-15", expiry_date="2026-03-15")
        )
        self.assertEqual(Certification.objects.count(), 1)

    def test_newest_issue_date_first(self):
        self.make_entry(name="Old", issue_date=date(2024, 1, 1))
        self.make_entry(name="New", issue_date=date(2026, 1, 1))
        response = self.client.get(self.url)
        self.assertEqual([e.name for e in response.context["entries"]], ["New", "Old"])

    def test_list_shows_only_own_entries(self):
        self.make_entry(name="Mine")
        self.other_entry()
        response = self.client.get(self.url)
        self.assertContains(response, "Mine")
        self.assertNotContains(response, "Bob&#x27;s cert")

    def test_confirm_toggle(self):
        entry = self.make_entry()
        url = reverse("certification_confirm", args=[entry.pk])
        response = self.client.post(url, follow=True)
        self.assertContains(response, "Certification confirmed.")
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)
        response = self.client.post(url, follow=True)
        self.assertContains(response, "Certification marked unconfirmed.")

    def test_edit_form_shows_saved_dates(self):
        entry = self.make_entry(expiry_date=date(2029, 3, 15))
        response = self.client.get(reverse("certification_edit", args=[entry.pk]))
        self.assertContains(response, 'value="2026-03-15"')
        self.assertContains(response, 'value="2029-03-15"')

    def test_unchanged_save_keeps_confirmation(self):
        entry = self.make_entry(
            is_confirmed=True, url="https://coursera.org/verify/abc", description="SQL, R and Tableau."
        )
        self.client.post(reverse("certification_edit", args=[entry.pk]), self.valid_data())
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)

    def test_changed_save_resets_confirmation(self):
        entry = self.make_entry(is_confirmed=True)
        response = self.client.post(
            reverse("certification_edit", args=[entry.pk]),
            self.valid_data(provider="edX"),
            follow=True,
        )
        self.assertContains(response, "please confirm it again")
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)
        self.assertEqual(entry.provider, "edX")

    def test_delete_entry(self):
        entry = self.make_entry()
        response = self.client.post(reverse("certification_delete", args=[entry.pk]), follow=True)
        self.assertContains(response, "Certification removed.")
        self.assertEqual(Certification.objects.count(), 0)

    def test_delete_requires_post(self):
        entry = self.make_entry()
        response = self.client.get(reverse("certification_delete", args=[entry.pk]))
        self.assertEqual(response.status_code, 405)

    def test_other_users_entry_is_404(self):
        entry = self.other_entry()
        for name, method in [
            ("certification_edit", self.client.get),
            ("certification_edit", self.client.post),
            ("certification_confirm", self.client.post),
            ("certification_delete", self.client.post),
        ]:
            with self.subTest(view=name, method=method.__name__):
                self.assertEqual(method(reverse(name, args=[entry.pk])).status_code, 404)
        self.assertEqual(Certification.objects.count(), 1)

    def test_dashboard_links_to_page(self):
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, self.url)


class AchievementPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")
        self.url = reverse("achievement_list")

    def valid_data(self, **overrides):
        data = {
            "title": "Dean's List",
            "issuer": "University of Nairobi",
            "date": "2026-06-30",
            "description": "Top 5% of the class.",
            "url": "",
        }
        data.update(overrides)
        return data

    def make_entry(self, profile=None, **overrides):
        fields = {
            "title": "Dean's List",
            "issuer": "University of Nairobi",
            "date": date(2026, 6, 30),
        }
        fields.update(overrides)
        return Achievement.objects.create(profile=profile or self.profile, **fields)

    def other_entry(self):
        other = User.objects.create_user("bob", "bob@example.com", PASSWORD)
        other_profile = CareerProfile.objects.create(user=other, full_name="Bob")
        return self.make_entry(profile=other_profile, title="Bob's award")

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_add_entry(self):
        response = self.client.post(self.url, self.valid_data(), follow=True)
        self.assertRedirects(response, self.url)
        self.assertContains(response, "Achievement added.")
        entry = Achievement.objects.get()
        self.assertEqual(entry.profile, self.profile)
        self.assertEqual(entry.date, date(2026, 6, 30))
        self.assertFalse(entry.is_confirmed)

    def test_required_fields_including_date(self):
        for field in ["title", "issuer", "date"]:
            with self.subTest(field=field):
                response = self.client.post(self.url, self.valid_data(**{field: ""}))
                self.assertEqual(response.status_code, 200)
                self.assertFormError(response.context["form"], field, "This field is required.")
        self.assertEqual(Achievement.objects.count(), 0)

    def test_optional_fields_blank(self):
        self.client.post(self.url, self.valid_data(description="", url=""))
        entry = Achievement.objects.get()
        self.assertEqual(entry.description, "")
        self.assertEqual(entry.url, "")

    def test_invalid_url_rejected(self):
        response = self.client.post(self.url, self.valid_data(url="not a url"))
        self.assertIn("url", response.context["form"].errors)

    def test_newest_first_and_undated_last(self):
        self.make_entry(title="Old", date=date(2024, 1, 1))
        self.make_entry(title="Undated", date=None)
        self.make_entry(title="New", date=date(2026, 1, 1))
        response = self.client.get(self.url)
        self.assertEqual(
            [e.title for e in response.context["entries"]], ["New", "Old", "Undated"]
        )

    def test_confirm_toggle(self):
        entry = self.make_entry()
        url = reverse("achievement_confirm", args=[entry.pk])
        response = self.client.post(url, follow=True)
        self.assertContains(response, "Achievement confirmed.")
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)
        response = self.client.post(url, follow=True)
        self.assertContains(response, "Achievement marked unconfirmed.")

    def test_edit_form_shows_saved_date(self):
        entry = self.make_entry()
        response = self.client.get(reverse("achievement_edit", args=[entry.pk]))
        self.assertContains(response, 'value="2026-06-30"')

    def test_undated_entry_must_get_a_date_when_edited(self):
        entry = self.make_entry(date=None)
        response = self.client.post(
            reverse("achievement_edit", args=[entry.pk]), self.valid_data(date="")
        )
        self.assertFormError(response.context["form"], "date", "This field is required.")

    def test_unchanged_save_keeps_confirmation(self):
        entry = self.make_entry(is_confirmed=True, description="Top 5% of the class.")
        self.client.post(reverse("achievement_edit", args=[entry.pk]), self.valid_data())
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)

    def test_changed_save_resets_confirmation(self):
        entry = self.make_entry(is_confirmed=True)
        response = self.client.post(
            reverse("achievement_edit", args=[entry.pk]),
            self.valid_data(issuer="Strathmore"),
            follow=True,
        )
        self.assertContains(response, "please confirm it again")
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)

    def test_delete_entry(self):
        entry = self.make_entry()
        response = self.client.post(reverse("achievement_delete", args=[entry.pk]), follow=True)
        self.assertContains(response, "Achievement removed.")
        self.assertEqual(Achievement.objects.count(), 0)

    def test_delete_requires_post(self):
        entry = self.make_entry()
        response = self.client.get(reverse("achievement_delete", args=[entry.pk]))
        self.assertEqual(response.status_code, 405)

    def test_other_users_entry_is_404(self):
        entry = self.other_entry()
        for name, method in [
            ("achievement_edit", self.client.get),
            ("achievement_edit", self.client.post),
            ("achievement_confirm", self.client.post),
            ("achievement_delete", self.client.post),
        ]:
            with self.subTest(view=name, method=method.__name__):
                self.assertEqual(method(reverse(name, args=[entry.pk])).status_code, 404)
        self.assertEqual(Achievement.objects.count(), 1)

    def test_dashboard_links_to_page(self):
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, self.url)

class ResumePageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(
            user=self.user, full_name="Amina Otieno", profile_confirmed=True
        )
        self.advert = self.profile.adverts.create(
            title="Data Analyst",
            text="We need Python and SQL.",
            risk_level="Low",
            match_score=50,
        )
        self.url = reverse("advert_resume", args=[self.advert.pk])

    def test_resume_shows_name_when_details_confirmed(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Amina Otieno")

    def test_unconfirmed_details_redirect_to_profile_with_warning(self):
        self.profile.profile_confirmed = False
        self.profile.save()
        response = self.client.get(self.url, follow=True)
        self.assertRedirects(response, reverse("profile_edit"))
        self.assertContains(response, "confirm your personal details")

    def test_blank_name_redirects_even_if_confirmed(self):
        self.profile.full_name = ""
        self.profile.save()
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("profile_edit"))

    def test_unmatched_advert_still_redirects_to_detail(self):
        self.advert.match_score = None
        self.advert.save()
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("advert_detail", args=[self.advert.pk]))

    def test_project_shows_results_url_and_dates(self):
        self.profile.project_entries.create(
            name="Crop Tracker", description="Tracks crops.", role="Lead",
            technologies="Python", outcomes="Cut waste by 20%.",
            url="https://example.com/crops", start_date=date(2026, 1, 1),
            is_current=True, is_confirmed=True,
        )
        response = self.client.get(self.url)
        self.assertContains(response, "Cut waste by 20%.")
        self.assertContains(response, "https://example.com/crops")
        self.assertContains(response, "Jan 2026 - Present")

    def test_unconfirmed_project_left_out(self):
        self.profile.project_entries.create(
            name="Secret Project", description="x", role="y", technologies="z",
        )
        self.assertNotContains(self.client.get(self.url), "Secret Project")

    def test_expected_education_is_marked(self):
        future = timezone.localdate() + timedelta(days=400)
        self.profile.education_entries.create(
            institution="UoN", qualification="BSc", field_of_study="CS",
            end_date=future, is_confirmed=True,
        )
        self.assertContains(self.client.get(self.url), "Expected")

    def test_past_education_is_not_marked_expected(self):
        self.profile.education_entries.create(
            institution="UoN", qualification="BSc", field_of_study="CS",
            end_date=date(2020, 7, 1), is_confirmed=True,
        )
        response = self.client.get(self.url)
        self.assertContains(response, "Jul 2020")
        self.assertNotContains(response, "Expected")

    def test_confirmed_certification_and_achievement_shown(self):
        self.profile.certifications.create(
            name="Google Data Analytics", provider="Coursera",
            issue_date=date(2026, 3, 15), is_confirmed=True,
        )
        self.profile.achievements.create(
            title="Dean's List", issuer="UoN", date=date(2025, 6, 1), is_confirmed=True,
        )
        response = self.client.get(self.url)
        self.assertContains(response, "Google Data Analytics")
        self.assertContains(response, "Dean&#x27;s List")

    def test_unconfirmed_certification_and_achievement_left_out(self):
        self.profile.certifications.create(
            name="Hidden Cert", provider="X", issue_date=date(2026, 3, 15),
        )
        self.profile.achievements.create(title="Hidden Award", issuer="X", date=date(2025, 6, 1))
        response = self.client.get(self.url)
        self.assertNotContains(response, "Hidden Cert")
        self.assertNotContains(response, "Hidden Award")

    def test_expired_certification_marked_on_resume(self):
        self.profile.certifications.create(
            name="Old Cert", provider="X", issue_date=date(2020, 1, 1),
            expiry_date=date(2022, 1, 1), is_confirmed=True,
        )
        self.assertContains(self.client.get(self.url), "Expired Jan 2022")

    def test_only_certifications_counts_as_content(self):
        self.profile.certifications.create(
            name="Only Cert", provider="X", issue_date=date(2026, 3, 15), is_confirmed=True,
        )
        self.assertNotContains(self.client.get(self.url), "No confirmed entries yet")


class CertificationExpiryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")

    def make(self, expiry):
        return self.profile.certifications.create(
            name="Cert", provider="X", issue_date=date(2020, 1, 1), expiry_date=expiry,
        )

    def test_past_expiry_is_expired(self):
        self.assertTrue(self.make(timezone.localdate() - timedelta(days=1)).is_expired)

    def test_today_and_future_expiry_are_not_expired(self):
        self.assertFalse(self.make(timezone.localdate()).is_expired)
        self.assertFalse(self.make(timezone.localdate() + timedelta(days=30)).is_expired)

    def test_no_expiry_is_not_expired(self):
        self.assertFalse(self.make(None).is_expired)

    def test_list_shows_expired_badge(self):
        self.make(date(2022, 1, 1))
        response = self.client.get(reverse("certification_list"))
        self.assertContains(response, "badge warn\">Expired")

    def test_list_has_no_expired_badge_for_valid_certificate(self):
        self.make(timezone.localdate() + timedelta(days=365))
        response = self.client.get(reverse("certification_list"))
        self.assertNotContains(response, "badge warn\">Expired")

class ProfileWizardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")

    def make_education(self, profile=None, **overrides):
        fields = {
            "institution": "University of Nairobi",
            "qualification": "BSc Computer Science",
            "field_of_study": "Computer Science",
        }
        fields.update(overrides)
        return Education.objects.create(profile=profile or self.profile, **fields)

    def make_skill(self, **overrides):
        fields = {"name": "Python", "category": "language"}
        fields.update(overrides)
        return Skill.objects.create(profile=self.profile, **fields)

    def other_education(self):
        other = User.objects.create_user("bob", "bob@example.com", PASSWORD)
        other_profile = CareerProfile.objects.create(user=other, full_name="Bob")
        return self.make_education(profile=other_profile)

    # --- progress strip, Back and Next ---

    def test_strip_on_first_step_has_next_but_no_back(self):
        response = self.client.get(reverse("profile_edit"))
        self.assertContains(response, 'aria-label="Profile steps"')
        self.assertContains(response, "Next: Education")
        self.assertNotContains(response, "Back:")

    def test_strip_on_middle_step_has_back_and_next(self):
        response = self.client.get(reverse("education_list"))
        self.assertContains(response, "Back: Personal")
        self.assertContains(response, "Next: Experience")

    def test_skills_come_after_projects(self):
        response = self.client.get(reverse("skill_list"))
        self.assertContains(response, "Back: Projects")
        self.assertContains(response, "Next: Certifications")

    def test_edit_page_belongs_to_its_section_step(self):
        entry = self.make_education()
        response = self.client.get(reverse("education_edit", args=[entry.pk]))
        self.assertContains(response, 'aria-label="Profile steps"')
        self.assertContains(response, "Back: Personal")
        self.assertContains(response, "Next: Experience")

    def test_review_is_the_last_step(self):
        response = self.client.get(reverse("profile_review"))
        self.assertContains(response, "Back: Achievements")
        self.assertNotContains(response, "Next:")

    def test_no_strip_on_dashboard_or_adverts(self):
        for name in ("dashboard", "advert_list"):
            response = self.client.get(reverse(name))
            self.assertNotContains(response, 'aria-label="Profile steps"')

    # --- review page ---

    def test_review_requires_login(self):
        self.client.logout()
        url = reverse("profile_review")
        response = self.client.get(url)
        self.assertRedirects(response, f"{reverse('login')}?next={url}")

    def test_review_lists_entries_and_pending_count(self):
        self.make_education()
        self.make_skill()
        response = self.client.get(reverse("profile_review"))
        self.assertContains(response, "BSc Computer Science")
        self.assertContains(response, "Python")
        self.assertContains(response, "Confirm all (3)")

    def test_review_does_not_list_other_users_entries(self):
        self.other_education()
        response = self.client.get(reverse("profile_review"))
        self.assertNotContains(response, "BSc Computer Science")

    def test_review_says_everything_confirmed_when_nothing_pending(self):
        self.profile.profile_confirmed = True
        self.profile.save()
        self.make_education(is_confirmed=True)
        response = self.client.get(reverse("profile_review"))
        self.assertContains(response, "Everything is confirmed")
        self.assertNotContains(response, "Confirm all")

    # --- single toggle ---

    def test_toggle_confirms_then_unconfirms_and_returns_to_review(self):
        entry = self.make_education()
        url = reverse("review_toggle", args=["education", entry.pk])
        response = self.client.post(url)
        self.assertRedirects(response, reverse("profile_review"))
        entry.refresh_from_db()
        self.assertTrue(entry.is_confirmed)
        self.client.post(url)
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)

    def test_toggle_requires_post(self):
        entry = self.make_education()
        response = self.client.get(reverse("review_toggle", args=["education", entry.pk]))
        self.assertEqual(response.status_code, 405)

    def test_toggle_other_users_entry_is_404_and_unchanged(self):
        entry = self.other_education()
        response = self.client.post(reverse("review_toggle", args=["education", entry.pk]))
        self.assertEqual(response.status_code, 404)
        entry.refresh_from_db()
        self.assertFalse(entry.is_confirmed)

    def test_toggle_unknown_kind_is_404(self):
        entry = self.make_education()
        response = self.client.post(reverse("review_toggle", args=["advert", entry.pk]))
        self.assertEqual(response.status_code, 404)

    def test_toggle_personal_confirms_and_unconfirms(self):
        url = reverse("review_toggle_personal")
        self.client.post(url)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.profile_confirmed)
        self.client.post(url)
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.profile_confirmed)

    def test_toggle_personal_refused_without_name(self):
        self.profile.full_name = ""
        self.profile.save()
        response = self.client.post(reverse("review_toggle_personal"), follow=True)
        self.assertContains(response, "Add your full name and email")
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.profile_confirmed)

    # --- confirm all ---

    def test_confirm_all_confirms_everything_of_mine(self):
        education = self.make_education()
        skill = self.make_skill()
        response = self.client.post(reverse("review_confirm_all"), follow=True)
        self.assertContains(response, "Confirmed 3 item(s).")
        education.refresh_from_db()
        skill.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertTrue(education.is_confirmed)
        self.assertTrue(skill.is_confirmed)
        self.assertTrue(self.profile.profile_confirmed)

    def test_confirm_all_leaves_other_users_entries_alone(self):
        other = self.other_education()
        self.client.post(reverse("review_confirm_all"))
        other.refresh_from_db()
        self.assertFalse(other.is_confirmed)

    def test_confirm_all_skips_personal_details_without_name(self):
        self.profile.full_name = ""
        self.profile.save()
        education = self.make_education()
        response = self.client.post(reverse("review_confirm_all"), follow=True)
        self.assertContains(response, "Personal details were not confirmed")
        self.assertContains(response, "Confirmed 1 item(s).")
        education.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertTrue(education.is_confirmed)
        self.assertFalse(self.profile.profile_confirmed)

    def test_confirm_all_with_nothing_pending(self):
        self.profile.profile_confirmed = True
        self.profile.save()
        response = self.client.post(reverse("review_confirm_all"), follow=True)
        self.assertContains(response, "Nothing to confirm.")

    def test_confirm_all_requires_post(self):
        response = self.client.get(reverse("review_confirm_all"))
        self.assertEqual(response.status_code, 405)

LONG_TEXT = "Junior Python and Django developer wanted in Nairobi. " * 6


def fake_dns(mapping):
    def getaddrinfo(host, port, *args, **kwargs):
        if host not in mapping:
            raise socket.gaierror("not found")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in mapping[host]]
    return getaddrinfo


def html_page(text=LONG_TEXT):
    return (200, None, "text/html; charset=utf-8", f"<p>{text}</p>".encode())


class FakeResponse:
    def __init__(self, body, length=None):
        self._body = io.BytesIO(body)
        self._length = length

    def getheader(self, name, default=None):
        return self._length if name == "Content-Length" else default

    def read(self, size):
        return self._body.read(size)


class FetchGuardTests(SimpleTestCase):
    def assert_refused(self, url, dns=None):
        dns = dns or {}
        with mock.patch.object(fetch.socket, "getaddrinfo", fake_dns(dns)), \
                mock.patch.object(fetch, "_request") as request:
            with self.assertRaises(FetchError):
                fetch_advert_text(url)
            request.assert_not_called()

    def test_refuses_other_schemes(self):
        self.assert_refused("file:///etc/passwd")
        self.assert_refused("ftp://example.com/advert")

    def test_refuses_credentials_in_url(self):
        self.assert_refused("http://user:pass@jobs.example.com/", {"jobs.example.com": ["93.184.216.34"]})

    def test_refuses_non_standard_port(self):
        self.assert_refused("http://jobs.example.com:8080/", {"jobs.example.com": ["93.184.216.34"]})

    def test_refuses_private_and_internal_addresses(self):
        for ip in ["127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.1", "169.254.169.254",
                   "100.64.0.1", "0.0.0.0", "::1", "::ffff:127.0.0.1", "fe80::1"]:
            with self.subTest(ip=ip):
                self.assert_refused("http://jobs.example.com/", {"jobs.example.com": [ip]})

    def test_refuses_when_any_resolved_address_is_private(self):
        self.assert_refused(
            "http://jobs.example.com/", {"jobs.example.com": ["93.184.216.34", "127.0.0.1"]}
        )

    def test_unknown_host(self):
        self.assert_refused("http://no-such-host.example/")

    def test_connects_to_the_checked_ip(self):
        dns = {"jobs.example.com": ["93.184.216.34"]}
        with mock.patch.object(fetch.socket, "getaddrinfo", fake_dns(dns)), \
                mock.patch.object(fetch, "_request", return_value=html_page()) as request:
            text = fetch_advert_text("https://jobs.example.com/job/1?ref=a")
        scheme, host, ip, port, target, _ = request.call_args.args
        self.assertEqual((scheme, host, ip, port, target),
                         ("https", "jobs.example.com", "93.184.216.34", 443, "/job/1?ref=a"))
        self.assertIn("Junior Python and Django developer", text)

    def test_redirect_to_private_address_is_refused(self):
        dns = {"jobs.example.com": ["93.184.216.34"], "internal.example.com": ["10.0.0.5"]}
        redirect = (302, "http://internal.example.com/admin", "", b"")
        with mock.patch.object(fetch.socket, "getaddrinfo", fake_dns(dns)), \
                mock.patch.object(fetch, "_request", return_value=redirect) as request:
            with self.assertRaises(FetchError):
                fetch_advert_text("http://jobs.example.com/")
        self.assertEqual(request.call_count, 1)

    def test_relative_redirect_is_followed(self):
        dns = {"jobs.example.com": ["93.184.216.34"]}
        replies = [(301, "/job/42", "", b""), html_page()]
        with mock.patch.object(fetch.socket, "getaddrinfo", fake_dns(dns)), \
                mock.patch.object(fetch, "_request", side_effect=replies) as request:
            fetch_advert_text("http://jobs.example.com/old")
        self.assertEqual(request.call_args.args[4], "/job/42")

    def test_too_many_redirects(self):
        dns = {"jobs.example.com": ["93.184.216.34"]}
        loop = (302, "http://jobs.example.com/again", "", b"")
        with mock.patch.object(fetch.socket, "getaddrinfo", fake_dns(dns)), \
                mock.patch.object(fetch, "_request", return_value=loop) as request:
            with self.assertRaises(FetchError):
                fetch_advert_text("http://jobs.example.com/")
        self.assertEqual(request.call_count, fetch.MAX_REDIRECTS + 1)

    def test_error_status(self):
        dns = {"jobs.example.com": ["93.184.216.34"]}
        with mock.patch.object(fetch.socket, "getaddrinfo", fake_dns(dns)), \
                mock.patch.object(fetch, "_request", return_value=(404, None, "text/html", b"")):
            with self.assertRaises(FetchError):
                fetch_advert_text("http://jobs.example.com/")

    def test_rejects_non_html(self):
        with self.assertRaises(FetchError):
            fetch._page_text(b"%PDF-1.7", "application/pdf")
        with self.assertRaises(FetchError):
            fetch._page_text(LONG_TEXT.encode(), "")

    def test_rejects_too_little_text(self):
        with self.assertRaises(FetchError):
            fetch._page_text(b"<p>Please sign in</p>", "text/html")

    def test_html_to_text_drops_scripts_and_decodes_entities(self):
        html = (
            "<html><head><style>p{color:red}</style><script>alert(1)</script></head>"
            f"<body><h1>Data Analyst</h1><p>Tea &amp; coffee provided.</p><p>{LONG_TEXT}</p></body></html>"
        )
        text = fetch._page_text(html.encode(), "text/html")
        self.assertIn("Data Analyst\nTea & coffee provided.", text)
        self.assertNotIn("alert", text)
        self.assertNotIn("color:red", text)

    def test_charset_is_respected(self):
        body = f"<p>Café attendant. {LONG_TEXT}</p>".encode("latin-1")
        self.assertIn("Café", fetch._page_text(body, "text/html; charset=ISO-8859-1"))

    def test_text_is_truncated(self):
        text = fetch._page_text(("x" * 30_000).encode(), "text/plain")
        self.assertEqual(len(text), fetch.MAX_TEXT)

    def test_size_limit_from_content_length(self):
        with mock.patch.object(fetch, "MAX_BYTES", 10):
            with self.assertRaises(FetchError):
                fetch._read_limited(FakeResponse(b"small", length="11"), deadline=float("inf"))

    def test_size_limit_while_reading(self):
        with mock.patch.object(fetch, "MAX_BYTES", 10):
            with self.assertRaises(FetchError):
                fetch._read_limited(FakeResponse(b"x" * 11), deadline=float("inf"))


class AdvertUrlSubmitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")
        self.url = reverse("advert_list")

    def post(self, **data):
        fields = {"title": "Junior Developer", "company": "", "source_url": "", "text": "", "deadline": ""}
        fields.update(data)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url, fields)
        return response

    def detail(self, advert):
        return self.client.get(reverse("advert_detail", args=[advert.pk]))

    @mock.patch("profiles.tasks.fetch_advert_text", return_value=LONG_TEXT)
    def test_link_only_fetches_and_saves_text(self, fetch_mock):
        self.post(source_url="https://jobs.example.com/1")
        fetch_mock.assert_called_once_with("https://jobs.example.com/1")
        advert = self.profile.adverts.get()
        self.assertEqual(advert.text, LONG_TEXT)
        self.assertEqual(advert.source_url, "https://jobs.example.com/1")
        self.assertEqual(advert.screening_status, Advert.ScreeningStatus.DONE)
        self.assertContains(self.detail(advert), "Screened text")

    @mock.patch("profiles.tasks.fetch_advert_text", side_effect=FetchError("The site could not be found."))
    def test_failed_fetch_shows_error_and_retry_form(self, fetch_mock):
        self.post(source_url="https://jobs.example.com/1")
        advert = self.profile.adverts.get()
        self.assertEqual(advert.screening_status, Advert.ScreeningStatus.FAILED)
        response = self.detail(advert)
        self.assertContains(response, "The site could not be found.")
        self.assertContains(response, reverse("advert_retry", args=[advert.pk]))

    @mock.patch("profiles.tasks.fetch_advert_text")
    def test_pasted_text_wins_and_link_is_not_fetched(self, fetch_mock):
        self.post(source_url="https://jobs.example.com/1", text="Pasted advert for a Python role.")
        fetch_mock.assert_not_called()
        self.assertEqual(self.profile.adverts.get().text, "Pasted advert for a Python role.")

    @mock.patch("profiles.tasks.fetch_advert_text")
    def test_needs_text_or_link(self, fetch_mock):
        response = self.post()
        fetch_mock.assert_not_called()
        self.assertEqual(self.profile.adverts.count(), 0)
        self.assertContains(response, "Paste the advert text or give its link.")

class ScreeningTaskTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")

    def make_advert(self, **overrides):
        fields = {
            "profile": self.profile,
            "title": "Junior Developer",
            "text": "We need a Python developer who knows Django.",
            "screening_status": Advert.ScreeningStatus.SCREENING,
        }
        fields.update(overrides)
        return Advert.objects.create(**fields)

    @mock.patch("profiles.tasks.extract_signals", return_value=llm_result())
    def test_pasted_text_is_screened_and_matched(self, llm_mock):
        advert = self.make_advert()
        screen_advert_task.call(advert.pk)
        advert.refresh_from_db()
        self.assertEqual(advert.screening_status, Advert.ScreeningStatus.DONE)
        self.assertEqual(advert.risk_level, "Low")
        self.assertEqual(advert.missing, ["django", "python"])
        self.assertEqual(advert.match_score, 0)

    @mock.patch("profiles.tasks.fetch_advert_text", return_value=LONG_TEXT)
    def test_link_only_fetches_text(self, fetch_mock):
        advert = self.make_advert(text="", source_url="https://jobs.example.com/1")
        screen_advert_task.call(advert.pk)
        fetch_mock.assert_called_once_with("https://jobs.example.com/1")
        advert.refresh_from_db()
        self.assertEqual(advert.text, LONG_TEXT)
        self.assertEqual(advert.screening_status, Advert.ScreeningStatus.DONE)

    @mock.patch("profiles.tasks.fetch_advert_text", side_effect=FetchError("The site could not be found."))
    def test_fetch_error_marks_failed_with_message(self, fetch_mock):
        advert = self.make_advert(text="", source_url="https://jobs.example.com/1")
        screen_advert_task.call(advert.pk)
        advert.refresh_from_db()
        self.assertEqual(advert.screening_status, Advert.ScreeningStatus.FAILED)
        self.assertEqual(advert.screening_error, "The site could not be found.")
        self.assertEqual(advert.text, "")

    @mock.patch("profiles.tasks.score_screening", side_effect=RuntimeError("secret internal detail"))
    def test_unexpected_error_is_hidden_and_reraised(self, screen_mock):
        advert = self.make_advert()
        with self.assertRaises(RuntimeError):
            screen_advert_task.call(advert.pk)
        advert.refresh_from_db()
        self.assertEqual(advert.screening_status, Advert.ScreeningStatus.FAILED)
        self.assertNotIn("secret", advert.screening_error)
        self.assertIn("failed unexpectedly", advert.screening_error)

    def test_finished_advert_is_not_screened_again(self):
        advert = self.make_advert(screening_status=Advert.ScreeningStatus.DONE, risk_level="Medium")
        screen_advert_task.call(advert.pk)
        advert.refresh_from_db()
        self.assertEqual(advert.risk_level, "Medium")

    def test_deleted_advert_is_ignored(self):
        advert = self.make_advert()
        pk = advert.pk
        advert.delete()
        screen_advert_task.call(pk)

    @mock.patch("profiles.tasks.extract_signals", return_value=llm_result(
        asks_fee="Pay a KES 5,000 registration fee",
        asks_sensitive_details="send your ID copy",
    ))
    def test_high_risk_skips_matching(self, llm_mock):
        advert = self.make_advert(
            text=(
                "URGENT! Guaranteed job in Dubai, no interview. Pay a KES 5,000 "
                "registration fee and send your ID copy to jobs@gmail.com or WhatsApp us only. Python."
            )
        )
        screen_advert_task.call(advert.pk)
        advert.refresh_from_db()
        self.assertEqual(advert.risk_level, "High")
        self.assertIsNone(advert.match_score)

    def test_override_button_runs_matching(self):
        self.client.force_login(self.user)
        advert = self.make_advert(
            screening_status=Advert.ScreeningStatus.DONE, risk_level="High", text="Python and Django needed."
        )
        response = self.client.post(reverse("advert_override", args=[advert.pk]))
        self.assertEqual(response.status_code, 302)
        advert.refresh_from_db()
        self.assertEqual(advert.missing, ["django", "python"])
        self.assertEqual(advert.match_score, 0)

class AdvertScreeningPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")

    def make_advert(self, **overrides):
        fields = {
            "profile": self.profile,
            "title": "Junior Developer",
            "text": "We need a Python developer who knows Django.",
            "screening_status": Advert.ScreeningStatus.SCREENING,
        }
        fields.update(overrides)
        return Advert.objects.create(**fields)

    def test_submit_queues_task_and_shows_screening(self):
        with self.captureOnCommitCallbacks() as callbacks:
            response = self.client.post(
                reverse("advert_list"),
                {"title": "Dev", "company": "", "source_url": "", "text": "Python role.", "deadline": ""},
            )
        advert = self.profile.adverts.get()
        self.assertRedirects(response, reverse("advert_detail", args=[advert.pk]))
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(advert.screening_status, Advert.ScreeningStatus.SCREENING)
        page = self.client.get(reverse("advert_detail", args=[advert.pk]))
        self.assertContains(page, "Screening…")
        self.assertContains(page, reverse("advert_screening", args=[advert.pk]))
        self.assertNotContains(page, "Match score")

    def test_poll_while_screening_keeps_polling(self):
        advert = self.make_advert()
        response = self.client.get(reverse("advert_screening", args=[advert.pk]))
        self.assertContains(response, 'hx-trigger="every 2s"')
        self.assertFalse(response.has_header("HX-Refresh"))

    def test_poll_after_done_asks_for_refresh(self):
        advert = self.make_advert(screening_status=Advert.ScreeningStatus.DONE, risk_level="Low")
        response = self.client.get(reverse("advert_screening", args=[advert.pk]))
        self.assertEqual(response["HX-Refresh"], "true")
        self.assertNotContains(response, "hx-trigger")

    def test_poll_other_users_advert_is_404(self):
        other = User.objects.create_user("baraka", "baraka@example.com", PASSWORD)
        other_profile = CareerProfile.objects.create(user=other, full_name="Baraka")
        advert = self.make_advert(profile=other_profile)
        response = self.client.get(reverse("advert_screening", args=[advert.pk]))
        self.assertEqual(response.status_code, 404)

    def test_retry_screens_pasted_text(self):
        advert = self.make_advert(
            text="", source_url="https://jobs.example.com/1",
            screening_status=Advert.ScreeningStatus.FAILED, screening_error="Blocked.",
        )
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("advert_retry", args=[advert.pk]), {"text": "Pasted Python advert."}
            )
        self.assertRedirects(response, reverse("advert_detail", args=[advert.pk]))
        advert.refresh_from_db()
        self.assertEqual(advert.text, "Pasted Python advert.")
        self.assertEqual(advert.screening_status, Advert.ScreeningStatus.DONE)
        self.assertEqual(advert.screening_error, "")
        self.assertEqual(advert.source_url, "https://jobs.example.com/1")

    def test_retry_with_empty_text_shows_error(self):
        advert = self.make_advert(text="", screening_status=Advert.ScreeningStatus.FAILED)
        response = self.client.post(reverse("advert_retry", args=[advert.pk]), {"text": "   "})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This field is required.")
        advert.refresh_from_db()
        self.assertEqual(advert.screening_status, Advert.ScreeningStatus.FAILED)

    def test_retry_ignored_unless_failed(self):
        advert = self.make_advert(screening_status=Advert.ScreeningStatus.DONE, risk_level="Low")
        self.client.post(reverse("advert_retry", args=[advert.pk]), {"text": "Something else."})
        advert.refresh_from_db()
        self.assertEqual(advert.text, "We need a Python developer who knows Django.")

    def test_override_refused_while_screening(self):
        advert = self.make_advert()
        self.client.post(reverse("advert_override", args=[advert.pk]))
        advert.refresh_from_db()
        self.assertIsNone(advert.match_score)

    def test_list_shows_screening_and_failed_badges(self):
        self.make_advert(title="Queued")
        self.make_advert(title="Broken", screening_status=Advert.ScreeningStatus.FAILED)
        response = self.client.get(reverse("advert_list"))
        self.assertContains(response, "Screening…")
        self.assertContains(response, "Screening failed")