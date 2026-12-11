from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Advert, CareerProfile, StatusChange

PASSWORD = "S3cure-pass-phrase"


class TrackerBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")

    def make_advert(self, profile=None, **overrides):
        fields = {"profile": profile or self.profile, "title": "Junior Developer", "text": "Python role."}
        fields.update(overrides)
        return Advert.objects.create(**fields)

    def set_status(self, advert, status, note=""):
        return self.client.post(
            reverse("advert_status", args=[advert.pk]), {"status": status, "note": note}
        )


class StatusHistoryTests(TrackerBase):
    def test_change_is_recorded_with_note(self):
        advert = self.make_advert()
        response = self.set_status(advert, "interview", "Call with HR on Friday")
        self.assertRedirects(response, reverse("advert_detail", args=[advert.pk]))
        advert.refresh_from_db()
        self.assertEqual(advert.status, "interview")
        change = advert.status_changes.get()
        self.assertEqual((change.from_status, change.to_status), ("saved", "interview"))
        self.assertEqual(change.note, "Call with HR on Friday")

    def test_same_status_records_nothing(self):
        advert = self.make_advert()
        self.set_status(advert, "saved")
        self.assertEqual(StatusChange.objects.count(), 0)

    def test_invalid_status_is_ignored(self):
        advert = self.make_advert()
        self.set_status(advert, "hired")
        advert.refresh_from_db()
        self.assertEqual(advert.status, "saved")
        self.assertEqual(StatusChange.objects.count(), 0)

    def test_history_is_newest_first_and_shown(self):
        advert = self.make_advert()
        self.set_status(advert, "preparing")
        self.set_status(advert, "submitted", "Applied on the company portal")
        self.assertEqual(
            [c.to_status for c in advert.status_changes.all()], ["submitted", "preparing"]
        )
        page = self.client.get(reverse("advert_detail", args=[advert.pk]))
        self.assertContains(page, "Applied on the company portal")
        self.assertContains(page, "Advert added")

    def test_note_is_escaped(self):
        advert = self.make_advert()
        self.set_status(advert, "preparing", "<script>alert(1)</script>")
        page = self.client.get(reverse("advert_detail", args=[advert.pk]))
        self.assertNotContains(page, "<script>alert(1)</script>")

    def test_status_requires_post_and_owner(self):
        advert = self.make_advert()
        self.assertEqual(self.client.get(reverse("advert_status", args=[advert.pk])).status_code, 405)
        other = User.objects.create_user("juma", "juma@example.com", PASSWORD)
        other_profile = CareerProfile.objects.create(user=other, full_name="Juma")
        theirs = self.make_advert(profile=other_profile)
        self.assertEqual(self.set_status(theirs, "submitted").status_code, 404)
        theirs.refresh_from_db()
        self.assertEqual(theirs.status, "saved")

    def test_nothing_is_marked_submitted_automatically(self):
        advert = self.make_advert()
        self.client.post(reverse("advert_override", args=[advert.pk]))
        self.client.get(reverse("advert_resume", args=[advert.pk]))
        advert.refresh_from_db()
        self.assertEqual(advert.status, "saved")


class TrackingDetailsTests(TrackerBase):
    def post_details(self, advert, **data):
        fields = {"deadline": "", "next_action": "", "reminder_date": "", "notes": ""}
        fields.update(data)
        return self.client.post(reverse("advert_tracker_save", args=[advert.pk]), fields)

    def test_details_saved(self):
        advert = self.make_advert()
        response = self.post_details(
            advert, deadline="2027-01-31", next_action="Send CV", reminder_date="2027-01-20", notes="Ask Wanjiru"
        )
        self.assertRedirects(response, reverse("advert_detail", args=[advert.pk]))
        advert.refresh_from_db()
        self.assertEqual(advert.next_action, "Send CV")
        self.assertEqual(str(advert.deadline), "2027-01-31")
        self.assertEqual(str(advert.reminder_date), "2027-01-20")
        self.assertEqual(advert.notes, "Ask Wanjiru")

    def test_details_can_be_cleared(self):
        advert = self.make_advert(next_action="x", reminder_date=timezone.localdate(), notes="n")
        self.post_details(advert)
        advert.refresh_from_db()
        self.assertEqual((advert.next_action, advert.reminder_date, advert.notes), ("", None, ""))

    def test_bad_date_shows_error_and_saves_nothing(self):
        advert = self.make_advert()
        response = self.post_details(advert, reminder_date="not a date", next_action="Send CV")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid date")
        advert.refresh_from_db()
        self.assertEqual(advert.next_action, "")

    def test_saved_dates_show_in_the_form(self):
        advert = self.make_advert(deadline=timezone.localdate() + timedelta(days=3))
        page = self.client.get(reverse("advert_detail", args=[advert.pk]))
        self.assertContains(page, f'value="{advert.deadline:%Y-%m-%d}"')

    def test_saving_does_not_change_status_or_history(self):
        advert = self.make_advert(status="preparing")
        self.post_details(advert, notes="x")
        advert.refresh_from_db()
        self.assertEqual(advert.status, "preparing")
        self.assertEqual(StatusChange.objects.count(), 0)

    def test_other_users_advert_is_404(self):
        other = User.objects.create_user("juma", "juma@example.com", PASSWORD)
        theirs = self.make_advert(profile=CareerProfile.objects.create(user=other, full_name="Juma"))
        self.assertEqual(self.post_details(theirs, notes="x").status_code, 404)

    def test_requires_login(self):
        advert = self.make_advert()
        self.client.logout()
        response = self.post_details(advert, notes="x")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])


class DateFlagTests(TrackerBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()

    def test_reminder_due_today_or_past(self):
        self.assertTrue(self.make_advert(reminder_date=self.today).reminder_due)
        self.assertTrue(self.make_advert(reminder_date=self.today - timedelta(days=2)).reminder_due)
        self.assertFalse(self.make_advert(reminder_date=self.today + timedelta(days=1)).reminder_due)
        self.assertFalse(self.make_advert().reminder_due)

    def test_no_reminder_once_closed(self):
        for status in ("rejected", "withdrawn"):
            advert = self.make_advert(reminder_date=self.today, status=status)
            self.assertFalse(advert.reminder_due)

    def test_deadline_passed_only_before_submitting(self):
        past = self.today - timedelta(days=1)
        self.assertTrue(self.make_advert(deadline=past, status="saved").deadline_passed)
        self.assertTrue(self.make_advert(deadline=past, status="preparing").deadline_passed)
        self.assertFalse(self.make_advert(deadline=past, status="submitted").deadline_passed)
        self.assertFalse(self.make_advert(deadline=self.today, status="saved").deadline_passed)
        self.assertFalse(self.make_advert(status="saved").deadline_passed)


class TrackerPageTests(TrackerBase):
    def test_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse("tracker"))
        self.assertEqual(response.status_code, 302)

    def test_empty_state(self):
        page = self.client.get(reverse("tracker"))
        self.assertContains(page, "No applications in progress")

    def test_open_and_closed_sections(self):
        self.make_advert(title="Open Role", status="interview")
        self.make_advert(title="Done Role", status="rejected")
        page = self.client.get(reverse("tracker"))
        self.assertEqual([a.title for a in page.context["open_adverts"]], ["Open Role"])
        self.assertEqual([a.title for a in page.context["closed_adverts"]], ["Done Role"])

    def test_ordering_due_reminder_then_deadline_then_undated(self):
        today = timezone.localdate()
        self.make_advert(title="Undated")
        self.make_advert(title="Late deadline", deadline=today + timedelta(days=30))
        self.make_advert(title="Soon deadline", deadline=today + timedelta(days=2))
        self.make_advert(title="Reminder", reminder_date=today)
        page = self.client.get(reverse("tracker"))
        self.assertEqual(
            [a.title for a in page.context["open_adverts"]],
            ["Reminder", "Soon deadline", "Late deadline", "Undated"],
        )
        self.assertEqual(page.context["due_count"], 1)
        self.assertContains(page, "1 reminder due")

    def test_shows_next_action_and_flags(self):
        today = timezone.localdate()
        self.make_advert(next_action="Call the recruiter", reminder_date=today, deadline=today - timedelta(days=1))
        page = self.client.get(reverse("tracker"))
        self.assertContains(page, "Call the recruiter")
        self.assertContains(page, "Reminder due")
        self.assertContains(page, "Deadline passed")

    def test_only_own_adverts(self):
        other = User.objects.create_user("juma", "juma@example.com", PASSWORD)
        self.make_advert(profile=CareerProfile.objects.create(user=other, full_name="Juma"), title="Theirs")
        page = self.client.get(reverse("tracker"))
        self.assertNotContains(page, "Theirs")

    def test_sidebar_link(self):
        page = self.client.get(reverse("tracker"))
        self.assertContains(page, f'href="{reverse("tracker")}"')
