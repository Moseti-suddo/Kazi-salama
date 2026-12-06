import json
from unittest import mock

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from . import matching, skill_extraction
from .llm import InvalidReply
from .models import Advert, CareerProfile, Experience, Project, Skill
from .tasks import screen_advert_task
from .tests import llm_result

PASSWORD = "a-long-test-password-123"
ADVERT = ("We need a developer. Must know SQL and Python. Knowledge of Docker is an added advantage. "
          "Good communication skills are essential.")


def req(skill, importance="required", quote=None, related=()):
    return {"skill": skill, "importance": importance, "quote": quote or skill, "related": list(related)}


def reply(*items):
    return json.dumps({"requirements": list(items)})


class NormaliseTests(SimpleTestCase):
    def test_aliases_and_spacing(self):
        self.assertEqual(matching.normalise_skill("  JS "), "javascript")
        self.assertEqual(matching.normalise_skill("Postgres"), "postgresql")
        self.assertEqual(matching.normalise_skill("Microsoft  Excel."), "excel")
        self.assertEqual(matching.normalise_skill("Python"), "python")

    def test_related_skills_are_not_aliases(self):
        self.assertNotEqual(matching.normalise_skill("SQL"), matching.normalise_skill("PostgreSQL"))


class ParseRequirementsTests(SimpleTestCase):
    def parse(self, raw):
        return skill_extraction.parse_requirements(raw, ADVERT)

    def test_valid_reply(self):
        out = self.parse(reply(req("SQL", quote="Must know SQL and Python", related=["MySQL", "PostgreSQL"]),
                               req("Docker", "preferred", "Docker is an added advantage")))
        self.assertEqual([r["skill"] for r in out], ["SQL", "Docker"])
        self.assertEqual(out[0]["related"], ["MySQL", "PostgreSQL"])

    def test_empty_list_is_valid(self):
        self.assertEqual(self.parse(reply()), [])

    def test_fenced_json(self):
        self.assertEqual(len(self.parse("```json\n" + reply(req("SQL")) + "\n```")), 1)

    def test_quote_must_be_in_the_advert(self):
        with self.assertRaises(InvalidReply):
            self.parse(reply(req("Kubernetes", quote="Kubernetes experience required")))

    def test_quote_ignores_case_and_spacing(self):
        self.assertEqual(len(self.parse(reply(req("SQL", quote="MUST  know sql")))), 1)

    def test_bad_importance_extra_keys_and_types_rejected(self):
        bad = [
            reply(req("SQL", importance="critical")),
            reply({**req("SQL"), "level": "expert"}),
            reply({"skill": "SQL", "importance": "required", "quote": "SQL"}),
            reply({**req("SQL"), "related": "MySQL"}),
            reply({**req("SQL"), "skill": 5}),
            reply({**req("SQL"), "skill": ""}),
            reply({**req("SQL"), "skill": "x" * 61}),
            json.dumps({"requirements": [], "extra": 1}),
            json.dumps([]),
            "not json",
        ]
        for raw in bad:
            with self.assertRaises(InvalidReply, msg=raw):
                self.parse(raw)

    def test_too_many_requirements_or_related_rejected(self):
        with self.assertRaises(InvalidReply):
            self.parse(reply(*[req("SQL")] * 31))
        with self.assertRaises(InvalidReply):
            self.parse(reply(req("SQL", related=list("abcdef"))))

    def test_duplicates_collapse_and_related_drops_the_skill_itself(self):
        out = self.parse(reply(req("SQL", related=["sql", "MySQL", "mysql"]), req("Sql")))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["related"], ["MySQL"])

    def test_prompt_contains_only_the_advert(self):
        message = skill_extraction.build_user_message("Pay now")
        self.assertIn("<<<ADVERT\nPay now\nADVERT>>>", message)


class MatchRequirementsTests(SimpleTestCase):
    def test_matched_partial_missing(self):
        out = matching.match_requirements(
            [req("SQL", related=["PostgreSQL"]), req("Python"), req("Docker", "preferred")],
            ["postgres", "Python"],
        )
        statuses = {d["skill"]: (d["status"], d["via"]) for d in out["details"]}
        self.assertEqual(statuses["SQL"], ("partial", "postgres"))
        self.assertEqual(statuses["Python"], ("matched", "Python"))
        self.assertEqual(statuses["Docker"], ("missing", ""))
        self.assertEqual((out["matched"], out["partial"], out["missing"]), (["Python"], ["SQL"], ["Docker"]))

    def test_score_weights_required_double_and_partial_half(self):
        # required SQL partial (2 * 0.5) + required Python matched (2) + preferred Docker missing (0) = 3 of 5
        out = matching.match_requirements(
            [req("SQL", related=["MySQL"]), req("Python"), req("Docker", "preferred")], ["MySQL", "Python"])
        self.assertEqual(out["score"], 60)

    def test_alias_counts_as_a_full_match(self):
        out = matching.match_requirements([req("JavaScript")], ["JS"])
        self.assertEqual(out["details"][0]["status"], "matched")
        self.assertEqual(out["score"], 100)

    def test_exact_beats_related(self):
        out = matching.match_requirements([req("SQL", related=["MySQL"])], ["MySQL", "SQL"])
        self.assertEqual(out["details"][0]["status"], "matched")

    def test_no_requirements_scores_zero(self):
        self.assertEqual(matching.match_requirements([], ["Python"])["score"], 0)

    def test_no_skills_means_everything_missing(self):
        out = matching.match_requirements([req("SQL"), req("Python")], [])
        self.assertEqual((out["score"], out["missing"]), (0, ["Python", "SQL"]))


class RuleFallbackTests(SimpleTestCase):
    def test_rule_requirements_match_the_old_matcher(self):
        names = ["Python", "Zig"]
        text = "Python, Django and Zig and SQL wanted"
        old = matching.match_skills(text, names)
        new = matching.match_requirements(matching.rule_requirements(text, names), names)
        self.assertEqual(new["matched"], old["matched"])
        self.assertEqual(new["missing"], old["missing"])
        self.assertEqual(new["score"], old["score"])


class ApplyMatchTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.profile = CareerProfile.objects.create(user=self.user, full_name="Amina Otieno")
        self.advert = Advert.objects.create(
            profile=self.profile, title="Dev", text=ADVERT, screening_status=Advert.ScreeningStatus.DONE,
            risk_level="Low",
        )

    def ai(self, *requirements, ok=True):
        return {"ok": ok, "requirements": list(requirements) if ok else [], "provider": "fake",
                "model_id": "fake-1", "raw": "", "attempts": []}

    def skill(self, name, confirmed=True):
        return Skill.objects.create(profile=self.profile, name=name, category="language", is_confirmed=confirmed)

    def test_ai_requirements_are_matched_and_stored(self):
        self.skill("PostgreSQL")
        self.skill("Python")
        reqs = [req("SQL", related=["PostgreSQL"]), req("Python")]
        with mock.patch("profiles.skill_extraction.extract_requirements", return_value=self.ai(*reqs)):
            matching.apply_match(self.advert)
        self.assertEqual(self.advert.match_method, "fake-1")
        self.assertEqual(self.advert.requirements, reqs)
        self.assertEqual(self.advert.matched, ["Python"])
        self.assertEqual(self.advert.partial, ["SQL"])
        self.assertEqual(self.advert.match_score, 75)  # (1 + 2) of 4
        self.assertEqual(self.advert.match_keywords, ["postgresql", "python"])

    def test_unconfirmed_skills_are_never_used(self):
        self.skill("Python", confirmed=False)
        with mock.patch("profiles.skill_extraction.extract_requirements", return_value=self.ai(req("Python"))):
            matching.apply_match(self.advert)
        self.assertEqual(self.advert.missing, ["Python"])
        self.assertEqual(self.advert.match_score, 0)

    def test_only_confirmed_supporting_entries_are_shown_as_evidence(self):
        skill = self.skill("Python")
        good = Project.objects.create(profile=self.profile, name="Shop", description="d", role="r",
                                      technologies="t", is_confirmed=True)
        bad = Project.objects.create(profile=self.profile, name="Draft", description="d", role="r",
                                     technologies="t", is_confirmed=False)
        job = Experience.objects.create(profile=self.profile, organisation="Acme", role="Intern",
                                        experience_type="internship", responsibilities="r", is_confirmed=True)
        skill.supporting_projects.set([good, bad])
        skill.supporting_experience.set([job])
        with mock.patch("profiles.skill_extraction.extract_requirements", return_value=self.ai(req("Python"))):
            matching.apply_match(self.advert)
        evidence = self.advert.match_details[0]["evidence"]
        self.assertEqual(evidence, ["Experience: Intern, Acme", "Project: Shop"])

    def test_ai_unavailable_falls_back_to_rules(self):
        self.skill("Python")
        with mock.patch("profiles.skill_extraction.extract_requirements", return_value=self.ai(ok=False)):
            matching.apply_match(self.advert)
        self.assertEqual(self.advert.match_method, "rules")
        self.assertEqual(self.advert.matched, ["python"])
        self.assertEqual(self.advert.partial, [])

    def test_stored_requirements_are_reused_without_a_new_ai_call(self):
        self.skill("Python")
        with mock.patch("profiles.skill_extraction.extract_requirements", return_value=self.ai(req("Python"))):
            matching.apply_match(self.advert)
        self.skill("Docker")
        with mock.patch("profiles.skill_extraction.extract_requirements") as again:
            matching.apply_match(self.advert)
        again.assert_not_called()

    def test_a_rules_result_retries_the_ai_next_time(self):
        self.skill("Python")
        with mock.patch("profiles.skill_extraction.extract_requirements", return_value=self.ai(ok=False)):
            matching.apply_match(self.advert)
        with mock.patch("profiles.skill_extraction.extract_requirements", return_value=self.ai(req("Python"))) as retry:
            matching.apply_match(self.advert)
        retry.assert_called_once()
        self.assertEqual(self.advert.match_method, "fake-1")

    def test_ai_finding_no_skills_is_kept_not_replaced_by_rules(self):
        with mock.patch("profiles.skill_extraction.extract_requirements", return_value=self.ai()):
            matching.apply_match(self.advert)
        self.assertEqual((self.advert.match_method, self.advert.match_score, self.advert.match_details),
                         ("fake-1", 0, []))

    def test_screening_task_rereads_requirements(self):
        self.advert.screening_status = Advert.ScreeningStatus.SCREENING
        self.advert.requirements = [req("Stale")]
        self.advert.match_method = "old-model"
        self.advert.save()
        with mock.patch("profiles.tasks.extract_signals", return_value=llm_result()), \
                mock.patch("profiles.skill_extraction.extract_requirements", return_value=self.ai(req("Python"))) as call:
            screen_advert_task.call(self.advert.pk)
        call.assert_called_once()
        self.advert.refresh_from_db()
        self.assertEqual([r["skill"] for r in self.advert.requirements], ["Python"])


class MatchPagesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("amina", "amina@example.com", PASSWORD)
        self.other = User.objects.create_user("bob", "bob@example.com", PASSWORD)
        self.client.force_login(self.user)
        self.profile = CareerProfile.objects.create(
            user=self.user, full_name="Amina Otieno", profile_confirmed=True)
        self.advert = Advert.objects.create(
            profile=self.profile, title="Dev", text=ADVERT, screening_status=Advert.ScreeningStatus.DONE,
            risk_level="Low", match_score=60, match_method="fake-1",
            requirements=[req("SQL", related=["MySQL"], quote="Must know SQL")],
            match_details=[{"skill": "SQL", "importance": "required", "quote": "Must know <b>SQL</b>",
                            "status": "partial", "via": "MySQL", "evidence": ["Project: Shop"]}],
            partial=["SQL"],
        )

    def test_page_shows_partial_evidence_quote_and_method(self):
        page = self.client.get(reverse("advert_detail", args=[self.advert.pk]))
        self.assertContains(page, "Partial")
        self.assertContains(page, "You have MySQL, which is related")
        self.assertContains(page, "Project: Shop")
        self.assertContains(page, "Must know &lt;b&gt;SQL&lt;/b&gt;")
        self.assertContains(page, "never sees your profile")
        self.assertContains(page, "Match again")

    def test_rules_method_says_no_partials(self):
        self.advert.match_method = "rules"
        self.advert.save()
        page = self.client.get(reverse("advert_detail", args=[self.advert.pk]))
        self.assertContains(page, "fixed skill list")

    def test_old_advert_without_details_still_shows_lists(self):
        self.advert.match_details, self.advert.match_method = [], ""
        self.advert.matched, self.advert.missing = ["python"], ["django"]
        self.advert.save()
        page = self.client.get(reverse("advert_detail", args=[self.advert.pk]))
        self.assertContains(page, "<li>python</li>")
        self.assertContains(page, "<li>django</li>")

    def test_rematch_uses_current_skills_and_no_ai_call(self):
        Skill.objects.create(profile=self.profile, name="MySQL", category="database", is_confirmed=True)
        with mock.patch("profiles.skill_extraction.extract_requirements") as call:
            response = self.client.post(reverse("advert_rematch", args=[self.advert.pk]))
        self.assertEqual(response.status_code, 302)
        call.assert_not_called()
        self.advert.refresh_from_db()
        self.assertEqual(self.advert.match_details[0]["via"], "MySQL")
        self.assertEqual(self.advert.match_score, 50)

    def test_rematch_does_nothing_without_an_existing_match(self):
        self.advert.match_score = None
        self.advert.save()
        self.client.post(reverse("advert_rematch", args=[self.advert.pk]))
        self.advert.refresh_from_db()
        self.assertIsNone(self.advert.match_score)

    def test_rematch_is_owner_only_and_post_only(self):
        url = reverse("advert_rematch", args=[self.advert.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url).status_code, 404)

    def test_resume_orders_skills_by_the_stored_match(self):
        Skill.objects.create(profile=self.profile, name="Aardvark", category="tool", is_confirmed=True)
        Skill.objects.create(profile=self.profile, name="MySQL", category="database", is_confirmed=True)
        page = self.client.get(reverse("advert_resume", args=[self.advert.pk]))
        body = page.content.decode()
        self.assertLess(body.index("MySQL"), body.index("Aardvark"))
