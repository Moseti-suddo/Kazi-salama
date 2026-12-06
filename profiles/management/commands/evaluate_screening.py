import json
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from profiles.checks import normalise_host, run_checks, run_website_checks
from profiles.llm import PROMPT_VERSION, extract_signals, get_providers
from profiles.scoring import score_screening


def ratio(numerator, denominator):
    return f"{numerator / denominator:.0%}" if denominator else "n/a"


def summarise(rows, flagged_levels):
    tp = sum(1 for r in rows if r["label"] == "scam" and r["level"] in flagged_levels)
    fn = sum(1 for r in rows if r["label"] == "scam" and r["level"] not in flagged_levels)
    fp = sum(1 for r in rows if r["label"] == "genuine" and r["level"] in flagged_levels)
    tn = sum(1 for r in rows if r["label"] == "genuine" and r["level"] not in flagged_levels)
    return {"tp": tp, "fn": fn, "fp": fp, "tn": tn,
            "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn)}


class Command(BaseCommand):
    help = "Score the hand-labelled advert set with the current prompt and model, and report precision and recall."

    def add_arguments(self, parser):
        parser.add_argument("--file", default=str(Path(settings.BASE_DIR) / "evaluation" / "adverts.jsonl"))
        parser.add_argument("--checks", action="store_true", help="also run the live RDAP and NEA checks")

    def handle(self, *args, **options):
        if not get_providers():
            raise CommandError("No LLM provider is configured (SCREENING_PROVIDERS).")
        path = Path(options["file"])
        if not path.exists():
            raise CommandError(f"{path} not found.")
        adverts = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        for ad in adverts:
            if ad.get("label") not in ("scam", "genuine"):
                raise CommandError(f"Advert {ad.get('id')}: label must be 'scam' or 'genuine'.")

        rows, unassessed = [], []
        for ad in adverts:
            fake = SimpleNamespace(source_url="", text=ad["text"], company=ad.get("company", ""))
            checks = run_checks(fake) if options["checks"] else []
            llm = extract_signals(ad["text"], checks)
            if options["checks"] and llm["ok"]:
                checks += run_website_checks(fake, llm["employer_website"])
            risk = score_screening(llm["signals"], checks, llm["ok"])
            if not llm["ok"]:
                unassessed.append(ad["id"])
                continue
            rows.append({"id": ad["id"], "label": ad["label"], "level": risk["level"], "score": risk["score"],
                         "why": [b["label"] for b in risk["breakdown"]]})
            self.stdout.write(f"{ad['id']:5} {ad['label']:8} -> {risk['level']:6} {risk['score']:3}")

        self.stdout.write(f"\nPrompt {PROMPT_VERSION}, {len(rows)} assessed, {len(unassessed)} not assessed {unassessed or ''}")
        for name, levels in (("Medium or High", {"Medium", "High"}), ("High only", {"High"})):
            s = summarise(rows, levels)
            self.stdout.write(
                f"\nFlagged = {name}\n  caught scams {s['tp']}, missed scams {s['fn']}, "
                f"genuine flagged {s['fp']}, genuine passed {s['tn']}\n"
                f"  precision {s['precision']}  recall {s['recall']}"
            )
        wrong = [r for r in rows if (r["label"] == "scam") != (r["level"] in ("Medium", "High"))]
        if wrong:
            self.stdout.write("\nDisagreements at the Medium-or-High cut-off:")
            for r in wrong:
                self.stdout.write(f"  {r['id']} ({r['label']}) scored {r['level']} {r['score']}: {r['why'] or 'no points'}")
