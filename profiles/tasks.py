import urllib.parse

from django.conf import settings
from django.db import transaction
from django.tasks import task

from .checks import normalise_host, run_checks, run_website_checks
from .fetch import FetchError, fetch_advert_text
from .llm import extract_signals
from .matching import apply_match
from .models import Advert, ScreeningResult
from .scoring import score_screening

FAILED_FIELDS = ["screening_status", "screening_error", "updated_at"]


@task
def screen_advert_task(advert_id):
    advert = Advert.objects.filter(pk=advert_id).first()
    if advert is None or advert.screening_status != Advert.ScreeningStatus.SCREENING:
        return
    try:
        if not advert.text:
            advert.text = fetch_advert_text(advert.source_url)

        live = settings.SCREENING_CHECKS_ENABLED
        checks = run_checks(advert) if live else []
        llm = extract_signals(advert.text, checks)

        # The employer website the user typed wins over one the model read from the advert.
        user_site = normalise_host(advert.company_website)
        website = user_site or llm["employer_website"]
        if live:
            source_host = urllib.parse.urlsplit(advert.source_url).hostname or "" if advert.source_url else ""
            checks = checks + run_website_checks(advert, website, source_host)

        # Python decides the level. With no valid LLM reply there is no level at all.
        risk = score_screening(llm["signals"], checks, llm["ok"])
        advert.risk_level = risk["level"]
        advert.risk_score = risk["score"]
        advert.indicators = risk["indicators"]
        if risk["level"] in ("Low", "Medium"):
            # A fresh screening always re-reads the advert's skills.
            advert.requirements, advert.match_method = [], ""
            apply_match(advert)
        advert.screening_status = Advert.ScreeningStatus.DONE
        advert.screening_error = ""
        with transaction.atomic():
            advert.save()
            ScreeningResult.objects.create(
                advert=advert, checks=checks, signals=llm["signals"], llm_ok=llm["ok"],
                provider=llm["provider"], model_id=llm["model_id"],
                prompt_version=llm["prompt_version"], raw_reply=llm["raw"], attempts=llm["attempts"],
                extracted_website=llm["employer_website"], score_breakdown=risk["breakdown"],
            )
    except FetchError as exc:
        advert.screening_status = Advert.ScreeningStatus.FAILED
        advert.screening_error = str(exc)[:300]
        advert.save(update_fields=FAILED_FIELDS)
    except Exception:
        advert.screening_status = Advert.ScreeningStatus.FAILED
        advert.screening_error = "Screening failed unexpectedly. Please try again."
        advert.save(update_fields=FAILED_FIELDS)
        raise
