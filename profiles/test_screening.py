import json
import urllib.error
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from . import checks, llm
from .models import Advert, CareerProfile, ScreeningResult
from .tasks import screen_advert_task

PASSWORD = "a-long-test-password-123"
ADVERT = "Hiring cashiers. Pay a registration fee of KES 500 to start. Contact us on WhatsApp only."


def good_reply(present=None):
    present = present or {}
    signals = {k: {"present": False, "quote": None} for k in llm.SIGNALS}
    for key, quote in present.items():
        signals[key] = {"present": True, "quote": quote}
    return json.dumps({"signals": signals})


class FakeProvider:
    def __init__(self, name="fake", reply=None, error=None):
        self.name, self.model_id, self.reply, self.error = name, f"{name}-model", reply, error

    def complete(self, system, user):
        if self.error:
            raise self.error
        return self.reply


class ParseReplyTests(SimpleTestCase):
    def test_valid_reply_with_quote(self):
        out = llm.parse_reply(good_reply({"asks_fee": "Pay a registration fee of KES 500"}), ADVERT)
        self.assertTrue(out["asks_fee"]["present"])
        self.assertFalse(out["urgency_pressure"]["present"])

    def test_quote_match_ignores_case_and_spacing(self):
        reply = good_reply({"asks_fee": "pay a  REGISTRATION fee"})
        self.assertTrue(llm.parse_reply(reply, ADVERT)["asks_fee"]["present"])

    def test_fenced_json_is_accepted(self):
        out = llm.parse_reply("```json\n" + good_reply() + "\n```", ADVERT)
        self.assertEqual(set(out), set(llm.SIGNALS))

    def test_invented_quote_rejected(self):
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply(good_reply({"asks_fee": "Send us KES 9000 today"}), ADVERT)

    def test_present_without_quote_rejected(self):
        data = json.loads(good_reply())
        data["signals"]["asks_fee"] = {"present": True, "quote": None}
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply(json.dumps(data), ADVERT)

    def test_absent_with_quote_rejected(self):
        data = json.loads(good_reply())
        data["signals"]["asks_fee"] = {"present": False, "quote": "registration fee"}
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply(json.dumps(data), ADVERT)

    def test_missing_unknown_or_extra_keys_rejected(self):
        data = json.loads(good_reply())
        del data["signals"]["asks_fee"]
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply(json.dumps(data), ADVERT)
        data = json.loads(good_reply())
        data["signals"]["made_up"] = {"present": False, "quote": None}
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply(json.dumps(data), ADVERT)
        data = json.loads(good_reply())
        data["risk_level"] = "High"
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply(json.dumps(data), ADVERT)

    def test_non_boolean_present_rejected(self):
        data = json.loads(good_reply())
        data["signals"]["asks_fee"] = {"present": "yes", "quote": None}
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply(json.dumps(data), ADVERT)

    def test_not_json_rejected(self):
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply("This looks like a scam.", ADVERT)


class ExtractSignalsTests(SimpleTestCase):
    def run_with(self, providers):
        with mock.patch("profiles.llm.get_providers", return_value=providers):
            return llm.extract_signals(ADVERT, [])

    def test_no_provider_configured(self):
        out = self.run_with([])
        self.assertFalse(out["ok"])
        self.assertEqual(out["signals"], {})

    def test_first_valid_provider_wins(self):
        out = self.run_with([FakeProvider("a", reply=good_reply()), FakeProvider("b", reply=good_reply())])
        self.assertTrue(out["ok"])
        self.assertEqual(out["provider"], "a")
        self.assertEqual(len(out["attempts"]), 1)

    def test_provider_error_falls_through_to_next(self):
        out = self.run_with([FakeProvider("a", error=llm.ProviderError("Timeout")), FakeProvider("b", reply=good_reply())])
        self.assertTrue(out["ok"])
        self.assertEqual(out["provider"], "b")
        self.assertIn("Provider error", out["attempts"][0]["error"])

    def test_invalid_reply_falls_through_to_next(self):
        out = self.run_with([FakeProvider("a", reply="not json"), FakeProvider("b", reply=good_reply())])
        self.assertEqual(out["provider"], "b")
        self.assertIn("Invalid reply", out["attempts"][0]["error"])

    def test_all_providers_failing(self):
        out = self.run_with([FakeProvider("a", reply="x"), FakeProvider("b", error=llm.ProviderError("Boom"))])
        self.assertFalse(out["ok"])
        self.assertEqual(len(out["attempts"]), 2)

    def test_prompt_marks_advert_as_data_and_has_no_checks_leak(self):
        message = llm.build_user_message("Pay now", [{"name": "x", "status": "unknown", "detail": "d"}])
        self.assertIn("<<<ADVERT\nPay now\nADVERT>>>", message)
        self.assertIn("x (unknown): d", message)

    @override_settings(SCREENING_PROVIDERS=["bedrock", "nonsense"])
    def test_get_providers_ignores_unknown_names(self):
        self.assertEqual([p.name for p in llm.get_providers()], ["bedrock"])

    @override_settings(BEDROCK_MODEL_ID="", AWS_REGION="")
    def test_bedrock_without_settings_is_a_provider_error(self):
        with self.assertRaises(llm.ProviderError):
            llm.BedrockProvider().complete("s", "u")


class CheckHelperTests(SimpleTestCase):
    def test_candidate_domains(self):
        self.assertEqual(checks.candidate_domains("www.x.co.ke"), ["www.x.co.ke", "x.co.ke"])
        self.assertEqual(checks.candidate_domains("a.b.example.com"), ["a.b.example.com", "b.example.com", "example.com"])
        self.assertEqual(checks.candidate_domains("example.co.ke"), ["example.co.ke"])

    def test_candidate_domains_rejects_junk(self):
        for bad in ["", None, "127.0.0.1", "localhost", "a/b.com", "exa mple.com", "-x.com"]:
            self.assertEqual(checks.candidate_domains(bad), [], bad)

    def test_extract_emails(self):
        self.assertEqual(checks.extract_emails("Mail HR@Acme.co.ke or hr@acme.co.ke"), ["hr@acme.co.ke"])

    def test_contact_email_free_own_none(self):
        self.assertTrue(checks.check_contact_email("x@gmail.com")["data"]["free_provider"])
        own = checks.check_contact_email("x@acme.co.ke")
        self.assertTrue(own["data"]["own_domain"])
        self.assertEqual(checks.check_contact_email("no address")["status"], "unknown")


class DomainAgeTests(SimpleTestCase):
    def rdap(self, registered):
        return {"events": [{"eventAction": "registration", "eventDate": f"{registered}T00:00:00Z"}]}

    def test_found_with_age(self):
        old = (date.today() - timedelta(days=800)).isoformat()
        with mock.patch("profiles.checks._get_json", return_value=self.rdap(old)):
            out = checks.check_domain_age("acme.co.ke")
        self.assertEqual(out["status"], "found")
        self.assertEqual(out["data"]["age_days"], 800)

    def test_not_found_tries_parent_then_gives_not_found(self):
        err = urllib.error.HTTPError("u", 404, "nf", {}, None)
        with mock.patch("profiles.checks._get_json", side_effect=err) as call:
            out = checks.check_domain_age("www.acme.co.ke")
        self.assertEqual(out["status"], "not_found")
        self.assertEqual(call.call_count, 2)

    def test_server_error_and_network_error_are_unknown(self):
        with mock.patch("profiles.checks._get_json", side_effect=urllib.error.HTTPError("u", 500, "e", {}, None)):
            self.assertEqual(checks.check_domain_age("acme.com")["status"], "unknown")
        with mock.patch("profiles.checks._get_json", side_effect=urllib.error.URLError("down")):
            self.assertEqual(checks.check_domain_age("acme.com")["status"], "unknown")

    def test_no_registration_event_is_unknown(self):
        with mock.patch("profiles.checks._get_json", return_value={"events": []}):
            self.assertEqual(checks.check_domain_age("acme.com")["status"], "unknown")

    def test_invalid_host_makes_no_request(self):
        with mock.patch("profiles.checks._get_json") as call:
            self.assertEqual(checks.check_domain_age("127.0.0.1")["status"], "unknown")
        call.assert_not_called()


class NeaTests(SimpleTestCase):
    def payload(self, **row):
        base = {"instName": "ABSIN RECRUITMENT AGENCY LIMITED", "instStatus": "LICENSE_PAID", "instExpiryDate": "2999-01-01"}
        base.update(row)
        return {"success": True, "data": [base]}

    def test_current_licence(self):
        with mock.patch("profiles.checks._get_json", return_value=self.payload()):
            out = checks.check_nea("Absin Recruitment Agency Ltd")
        self.assertEqual(out["status"], "found")
        self.assertTrue(out["data"]["licence_current"])

    def test_expired_licence_found_but_not_current(self):
        with mock.patch("profiles.checks._get_json", return_value=self.payload(instStatus="LICENSE_EXPIRED", instExpiryDate="2024-01-01")):
            out = checks.check_nea("Absin Recruitment Agency")
        self.assertEqual(out["status"], "found")
        self.assertFalse(out["data"]["licence_current"])

    def test_paid_status_with_past_expiry_is_not_current(self):
        with mock.patch("profiles.checks._get_json", return_value=self.payload(instExpiryDate="2020-01-01")):
            self.assertFalse(checks.check_nea("Absin Recruitment Agency")["data"]["licence_current"])

    def test_partial_name_is_not_a_match(self):
        with mock.patch("profiles.checks._get_json", return_value=self.payload()):
            self.assertEqual(checks.check_nea("Absin")["status"], "not_found")

    def test_empty_company_makes_no_request(self):
        with mock.patch("profiles.checks._get_json") as call:
            self.assertEqual(checks.check_nea("  ")["status"], "unknown")
        call.assert_not_called()

    def test_network_failure_and_bad_payload_are_unknown(self):
        with mock.patch("profiles.checks._get_json", side_effect=urllib.error.URLError("x")):
            self.assertEqual(checks.check_nea("Acme Staffing")["status"], "unknown")
        with mock.patch("profiles.checks._get_json", return_value={"success": False}):
            self.assertEqual(checks.check_nea("Acme Staffing")["status"], "unknown")


class RunChecksTests(SimpleTestCase):
    def test_a_crashing_check_becomes_unknown(self):
        advert = SimpleNamespace(source_url="", text="no email", company="Acme Staffing")
        with mock.patch("profiles.checks.check_nea", side_effect=RuntimeError("boom")):
            results = checks.run_checks(advert)
        self.assertEqual(results[-1]["status"], "unknown")

    def test_free_email_domain_is_not_age_checked(self):
        advert = SimpleNamespace(source_url="", text="x@gmail.com", company="")
        with mock.patch("profiles.checks.check_domain_age") as age, mock.patch("profiles.checks.check_nea", return_value={}):
            checks.run_checks(advert)
        age.assert_not_called()


class ScreeningStorageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")
        self.advert = Advert.objects.create(
            profile=self.profile, title="Cashier", company="Acme", text=ADVERT,
            screening_status=Advert.ScreeningStatus.SCREENING,
        )

    def test_run_is_stored_with_signals_and_checks(self):
        reply = good_reply({"asks_fee": "Pay a registration fee of KES 500"})
        fake = [{"name": "nea_licence", "status": "not_found", "detail": "none", "data": {}}]
        with override_settings(SCREENING_CHECKS_ENABLED=True), \
                mock.patch("profiles.tasks.run_checks", return_value=fake), \
                mock.patch("profiles.llm.get_providers", return_value=[FakeProvider("fake", reply=reply)]):
            screen_advert_task.call(self.advert.pk)
        result = ScreeningResult.objects.get(advert=self.advert)
        self.assertTrue(result.llm_ok)
        self.assertEqual(result.provider, "fake")
        self.assertEqual(result.checks, fake)
        self.assertEqual(result.prompt_version, llm.PROMPT_VERSION)
        self.assertEqual(result.raw_reply, reply)
        self.assertEqual([s["label"] for s in result.present_signals], ["Asks fee"])
        self.assertEqual(result.check_rows[0]["status"], "Not found")

    def test_no_provider_still_finishes_with_rule_result_and_a_stored_run(self):
        screen_advert_task.call(self.advert.pk)
        self.advert.refresh_from_db()
        self.assertEqual(self.advert.screening_status, Advert.ScreeningStatus.DONE)
        self.assertTrue(self.advert.risk_level)
        result = ScreeningResult.objects.get(advert=self.advert)
        self.assertFalse(result.llm_ok)
        self.assertEqual(result.signals, {})

    def test_checks_are_skipped_when_disabled(self):
        with mock.patch("profiles.tasks.run_checks") as run:
            screen_advert_task.call(self.advert.pk)
        run.assert_not_called()

    def test_detail_page_shows_checks_signals_and_unavailable_notice(self):
        self.client.login(username="amina", password=PASSWORD)
        self.advert.screening_status = Advert.ScreeningStatus.DONE
        self.advert.risk_level = "Low"
        self.advert.save()
        ScreeningResult.objects.create(
            advert=self.advert, llm_ok=True, model_id="m1",
            checks=[{"name": "nea_licence", "status": "not_found", "detail": "No match here", "data": {}}],
            signals={"asks_fee": {"present": True, "quote": "Pay a <b>fee</b>"}},
        )
        page = self.client.get(reverse("advert_detail", args=[self.advert.pk]))
        self.assertContains(page, "No match here")
        self.assertContains(page, "Asks fee")
        self.assertContains(page, "Pay a &lt;b&gt;fee&lt;/b&gt;")
        ScreeningResult.objects.create(advert=self.advert, llm_ok=False)
        page = self.client.get(reverse("advert_detail", args=[self.advert.pk]))
        self.assertContains(page, "AI screening was not available")
