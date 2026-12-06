import json
import urllib.error
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from . import checks, llm
from .models import Advert, CareerProfile, ScamFeedback, ScreeningResult
from .scoring import score_screening
from .tasks import screen_advert_task

PASSWORD = "a-long-test-password-123"
ADVERT = "Hiring cashiers. Pay a registration fee of KES 500 to start. Contact us on WhatsApp only."


def good_reply(present=None, website=None):
    present = present or {}
    signals = {k: {"present": False, "quote": None} for k in llm.SIGNALS}
    for key, quote in present.items():
        signals[key] = {"present": True, "quote": quote}
    return json.dumps({"signals": signals, "employer_website": website})


class FakeProvider:
    def __init__(self, name="fake", reply=None, error=None):
        self.name, self.model_id, self.reply, self.error = name, f"{name}-model", reply, error

    def complete(self, system, user):
        if self.error:
            raise self.error
        return self.reply


class ParseReplyTests(SimpleTestCase):
    def test_valid_reply_with_quote(self):
        out = llm.parse_reply(good_reply({"asks_fee": "Pay a registration fee of KES 500"}), ADVERT)["signals"]
        self.assertTrue(out["asks_fee"]["present"])
        self.assertFalse(out["urgency_pressure"]["present"])

    def test_quote_match_ignores_case_and_spacing(self):
        reply = good_reply({"asks_fee": "pay a  REGISTRATION fee"})
        self.assertTrue(llm.parse_reply(reply, ADVERT)["signals"]["asks_fee"]["present"])

    def test_fenced_json_is_accepted(self):
        out = llm.parse_reply("```json\n" + good_reply() + "\n```", ADVERT)
        self.assertEqual(set(out["signals"]), set(llm.SIGNALS))

    def test_employer_website_is_normalised_when_in_the_advert(self):
        advert = ADVERT + " Visit https://www.Acme.co.ke/jobs for details."
        out = llm.parse_reply(good_reply(website="https://www.Acme.co.ke/jobs"), advert)
        self.assertEqual(out["employer_website"], "acme.co.ke")

    def test_invented_employer_website_rejected(self):
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply(good_reply(website="acme.co.ke"), ADVERT)

    def test_invalid_website_value_is_dropped_not_fatal(self):
        out = llm.parse_reply(good_reply(website="not a website"), ADVERT)
        self.assertEqual(out["employer_website"], "")

    def test_website_must_be_text_or_null_and_key_is_required(self):
        data = json.loads(good_reply())
        data["employer_website"] = 5
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply(json.dumps(data), ADVERT)
        del data["employer_website"]
        with self.assertRaises(llm.InvalidReply):
            llm.parse_reply(json.dumps(data), ADVERT)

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
        self.assertEqual(result.score_breakdown[0]["key"], "asks_fee")
        self.advert.refresh_from_db()
        self.assertEqual(self.advert.risk_level, "Medium")
        self.assertEqual(self.advert.risk_score, 40)
        self.assertIsNotNone(self.advert.match_score)

    def test_no_provider_finishes_with_no_risk_level_and_no_matching(self):
        screen_advert_task.call(self.advert.pk)
        self.advert.refresh_from_db()
        self.assertEqual(self.advert.screening_status, Advert.ScreeningStatus.DONE)
        self.assertEqual(self.advert.risk_level, "")
        self.assertEqual(self.advert.risk_score, 0)
        self.assertEqual(self.advert.indicators, [])
        self.assertIsNone(self.advert.match_score)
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


def sig(**present):
    out = {k: {"present": False, "quote": None} for k in llm.SIGNALS}
    for key, quote in present.items():
        out[key] = {"present": True, "quote": quote}
    return out


def check(name, status, detail="detail", **data):
    return {"name": name, "status": status, "detail": detail, "data": data}


class ScoringTests(SimpleTestCase):
    def test_no_llm_result_means_no_level(self):
        out = score_screening({}, [check("domain_age", "found", age_days=1)], llm_ok=False)
        self.assertEqual((out["level"], out["score"], out["indicators"]), ("", 0, []))

    def test_nothing_present_is_low_zero(self):
        out = score_screening(sig(), [], True)
        self.assertEqual((out["level"], out["score"]), ("Low", 0))

    def test_fee_alone_is_medium(self):
        out = score_screening(sig(asks_fee="pay a fee"), [], True)
        self.assertEqual((out["level"], out["score"]), ("Medium", 40))
        self.assertIn("\u201cpay a fee\u201d", out["indicators"][0])

    def test_fee_plus_sensitive_details_is_high(self):
        out = score_screening(sig(asks_fee="a", asks_sensitive_details="b"), [], True)
        self.assertEqual((out["level"], out["score"]), ("High", 70))

    def test_score_is_capped_at_100(self):
        everything = {k: "q" for k in llm.SIGNALS if k != "free_email_contact"}
        self.assertEqual(score_screening(sig(**everything), [], True)["score"], 100)

    def test_thresholds(self):
        from .scoring import level_for
        self.assertEqual([level_for(n) for n in (0, 29, 30, 59, 60, 100)],
                         ["Low", "Low", "Medium", "Medium", "High", "High"])

    def test_free_email_counts_once_even_if_fact_and_signal_agree(self):
        mail = check("contact_email", "found", free_provider=True)
        out = score_screening(sig(free_email_contact="x@gmail.com"), [mail], True)
        self.assertEqual(out["score"], 10)
        self.assertEqual(len(out["breakdown"]), 1)

    def test_python_fact_free_email_counts_without_the_model_signal(self):
        mail = check("contact_email", "found", free_provider=True)
        self.assertEqual(score_screening(sig(), [mail], True)["score"], 10)

    def test_new_domain_points(self):
        for days, points in ((30, 20), (200, 10), (400, 0)):
            out = score_screening(sig(), [check("domain_age", "found", age_days=days)], True)
            self.assertEqual(out["score"], points, days)

    def test_unknown_and_not_found_checks_add_nothing(self):
        checks_ = [check("domain_age", "unknown"), check("domain_age", "not_found"), check("nea_licence", "unknown")]
        self.assertEqual(score_screening(sig(), checks_, True)["score"], 0)

    def test_expired_nea_licence_adds_points(self):
        out = score_screening(sig(), [check("nea_licence", "found", licence_current=False)], True)
        self.assertEqual(out["score"], 20)

    def test_current_nea_licence_adds_nothing(self):
        self.assertEqual(score_screening(sig(), [check("nea_licence", "found", licence_current=True)], True)["score"], 0)

    def test_abroad_recruitment_without_nea_listing(self):
        out = score_screening(sig(overseas_recruitment="jobs in Qatar"), [check("nea_licence", "not_found")], True)
        self.assertEqual(out["score"], 30)
        out = score_screening(sig(), [check("nea_licence", "not_found")], True)
        self.assertEqual(out["score"], 0)

    def test_email_website_mismatch(self):
        mismatch = check("email_vs_website", "found", matches=False)
        self.assertEqual(score_screening(sig(), [mismatch], True)["score"], 15)
        match = check("email_vs_website", "found", matches=True)
        self.assertEqual(score_screening(sig(), [match], True)["score"], 0)


class WebsiteCheckTests(SimpleTestCase):
    def test_normalise_host(self):
        self.assertEqual(checks.normalise_host("https://www.Acme.co.ke/jobs"), "acme.co.ke")
        self.assertEqual(checks.normalise_host("acme.co.ke"), "acme.co.ke")
        for bad in ["", None, "javascript:alert(1)", "10.0.0.1", "not a site"]:
            self.assertEqual(checks.normalise_host(bad), "", bad)

    def test_email_matches_website_including_subdomain(self):
        out = checks.check_email_vs_website("hr@jobs.acme.co.ke", "acme.co.ke")
        self.assertTrue(out["data"]["matches"])

    def test_email_differs_from_website(self):
        out = checks.check_email_vs_website("hr@acme-careers.com", "acme.co.ke")
        self.assertIs(out["data"]["matches"], False)

    def test_free_or_missing_email_or_site_is_unknown(self):
        self.assertEqual(checks.check_email_vs_website("a@gmail.com", "acme.co.ke")["status"], "unknown")
        self.assertEqual(checks.check_email_vs_website("no email", "acme.co.ke")["status"], "unknown")
        self.assertEqual(checks.check_email_vs_website("hr@acme.co.ke", "")["status"], "unknown")

    def test_no_website_runs_nothing(self):
        self.assertEqual(checks.run_website_checks(SimpleNamespace(text="x"), ""), [])

    def test_same_site_as_advert_link_is_not_age_checked_twice(self):
        with mock.patch("profiles.checks.check_domain_age") as age:
            checks.run_website_checks(SimpleNamespace(text="x"), "acme.co.ke", already_checked_host="www.acme.co.ke")
        age.assert_not_called()


class WebsiteInTaskTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")

    def run_task(self, advert, extracted="", ):
        from .tests import llm_result
        result = llm_result()
        result["employer_website"] = extracted
        with override_settings(SCREENING_CHECKS_ENABLED=True), \
                mock.patch("profiles.tasks.run_checks", return_value=[]), \
                mock.patch("profiles.tasks.extract_signals", return_value=result), \
                mock.patch("profiles.tasks.run_website_checks", return_value=[]) as website_checks:
            screen_advert_task.call(advert.pk)
        return website_checks

    def make(self, **kw):
        return Advert.objects.create(profile=self.profile, title="t", text=ADVERT,
                                     screening_status=Advert.ScreeningStatus.SCREENING, **kw)

    def test_user_website_wins_over_extracted(self):
        advert = self.make(company_website="https://www.acme.co.ke")
        website_checks = self.run_task(advert, extracted="other.com")
        self.assertEqual(website_checks.call_args.args[1], "acme.co.ke")

    def test_extracted_website_used_when_user_gave_none(self):
        advert = self.make()
        website_checks = self.run_task(advert, extracted="other.com")
        self.assertEqual(website_checks.call_args.args[1], "other.com")
        self.assertEqual(ScreeningResult.objects.get(advert=advert).extracted_website, "other.com")


class RescreenAndFeedbackTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.other = User.objects.create_user("bob", "bob@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")
        self.advert = Advert.objects.create(
            profile=self.profile, title="Cashier", text=ADVERT, risk_level="Medium",
            screening_status=Advert.ScreeningStatus.DONE,
        )

    def post(self, name, **data):
        return self.client.post(reverse(name, args=[self.advert.pk]), data)

    def test_page_without_risk_level_says_so_and_offers_rescreen(self):
        self.advert.risk_level = ""
        self.advert.save()
        page = self.client.get(reverse("advert_detail", args=[self.advert.pk]))
        self.assertContains(page, "No risk level")
        self.assertContains(page, "Screen again")
        self.assertContains(page, "Matching was skipped because the advert has no risk level")
        self.assertNotContains(page, "Low risk")

    def test_rescreen_restarts_only_an_advert_with_no_level(self):
        self.post("advert_rescreen")
        self.advert.refresh_from_db()
        self.assertEqual(self.advert.risk_level, "Medium")  # finished result is not replaced
        self.advert.risk_level = ""
        self.advert.save()
        self.post("advert_rescreen")
        self.advert.refresh_from_db()
        self.assertNotEqual(self.advert.screening_status, "failed")
        self.assertEqual(self.advert.risk_level, "")  # no provider in tests: still no level

    def test_other_users_cannot_use_the_endpoints(self):
        self.client.force_login(self.other)
        for name in ("advert_rescreen", "advert_feedback", "advert_feedback_dismiss"):
            self.assertEqual(self.post(name, verdict="scam").status_code, 404, name)

    def test_feedback_is_saved_with_the_shown_level_and_can_change(self):
        self.post("advert_feedback", verdict="scam", what_happened="asked_money")
        fb = ScamFeedback.objects.get(advert=self.advert)
        self.assertEqual((fb.verdict, fb.what_happened, fb.shown_risk_level), ("scam", "asked_money", "Medium"))
        self.post("advert_feedback", verdict="genuine", what_happened="")
        self.assertEqual(ScamFeedback.objects.filter(advert=self.advert).count(), 1)
        self.assertEqual(ScamFeedback.objects.get(advert=self.advert).verdict, "genuine")

    def test_invalid_feedback_is_rejected_and_nothing_saved(self):
        response = self.post("advert_feedback", verdict="maybe")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ScamFeedback.objects.exists())

    def test_feedback_not_accepted_while_screening(self):
        self.advert.screening_status = Advert.ScreeningStatus.SCREENING
        self.advert.save()
        self.post("advert_feedback", verdict="scam")
        self.assertFalse(ScamFeedback.objects.exists())

    def test_prompt_appears_for_rejected_until_dismissed_or_answered(self):
        url = reverse("advert_detail", args=[self.advert.pk])
        self.assertNotContains(self.client.get(url), "Did you find out whether")
        self.advert.status = Advert.Status.REJECTED
        self.advert.save()
        self.assertContains(self.client.get(url), "Did you find out whether")
        self.post("advert_feedback_dismiss")
        self.assertNotContains(self.client.get(url), "Did you find out whether")
        self.advert.refresh_from_db()
        self.assertTrue(self.advert.feedback_dismissed)

    def test_prompt_hidden_once_answered(self):
        self.advert.status = Advert.Status.WITHDRAWN
        self.advert.save()
        self.post("advert_feedback", verdict="unsure")
        page = self.client.get(reverse("advert_detail", args=[self.advert.pk]))
        self.assertNotContains(page, "Did you find out whether")
        self.assertContains(page, "Your answer: <strong>Not sure</strong>")

    def test_feedback_is_removed_with_the_advert(self):
        self.post("advert_feedback", verdict="scam")
        self.advert.delete()
        self.assertFalse(ScamFeedback.objects.exists())

    def test_employer_website_field_on_the_form(self):
        from .forms import AdvertForm
        form = AdvertForm({"title": "t", "text": ADVERT, "company_website": "acme.co.ke"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["company_website"], "https://acme.co.ke")
        bad = AdvertForm({"title": "t", "text": ADVERT, "company_website": "not a url"})
        self.assertFalse(bad.is_valid())


class EvaluateCommandTests(SimpleTestCase):
    def run_command(self, lines, results):
        import tempfile
        from io import StringIO
        from django.core.management import call_command
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as fh:
            fh.write("\n".join(json.dumps(line) for line in lines))
        out = StringIO()
        with mock.patch("profiles.management.commands.evaluate_screening.get_providers", return_value=[object()]), \
                mock.patch("profiles.management.commands.evaluate_screening.extract_signals", side_effect=results):
            call_command("evaluate_screening", file=fh.name, stdout=out)
        return out.getvalue()

    def test_reports_precision_recall_and_disagreements(self):
        from .tests import llm_result
        lines = [
            {"id": "a", "label": "scam", "text": "x"},
            {"id": "b", "label": "scam", "text": "x"},
            {"id": "c", "label": "genuine", "text": "x"},
            {"id": "d", "label": "genuine", "text": "x"},
            {"id": "e", "label": "genuine", "text": "x"},
        ]
        failed = llm_result()
        failed["ok"] = False
        results = [llm_result(asks_fee="q", asks_sensitive_details="q"), llm_result(),
                   llm_result(asks_fee="q"), llm_result(), failed]
        text = self.run_command(lines, results)
        self.assertIn("4 assessed, 1 not assessed", text)
        self.assertIn("caught scams 1, missed scams 1, genuine flagged 1, genuine passed 1", text)
        self.assertIn("precision 50%  recall 50%", text)
        self.assertIn("b (scam) scored Low", text)
        self.assertIn("c (genuine) scored Medium", text)

    def test_bad_label_is_an_error(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            self.run_command([{"id": "a", "label": "maybe", "text": "x"}], [])

    def test_shipped_dataset_is_valid(self):
        from pathlib import Path
        from django.conf import settings
        rows = [json.loads(line) for line in (Path(settings.BASE_DIR) / "evaluation" / "adverts.jsonl").read_text().splitlines()]
        self.assertGreaterEqual(len(rows), 16)
        self.assertEqual(len({r["id"] for r in rows}), len(rows))
        self.assertTrue(all(r["label"] in ("scam", "genuine") and r["text"] for r in rows))
