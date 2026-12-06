from django.conf import settings
from django.db import transaction
from django.tasks import task

from .checks import run_checks
from .fetch import FetchError, fetch_advert_text
from .llm import extract_signals
from .matching import apply_match
from .models import Advert, ScreeningResult
from .scam import screen_advert

FAILED_FIELDS = ["screening_status", "screening_error", "updated_at"]


@task
def screen_advert_task(advert_id):
    advert = Advert.objects.filter(pk=advert_id).first()
    if advert is None or advert.screening_status != Advert.ScreeningStatus.SCREENING:
        return
    try:
        if not advert.text:
            advert.text = fetch_advert_text(advert.source_url)
        checks = run_checks(advert) if settings.SCREENING_CHECKS_ENABLED else []
        llm = extract_signals(advert.text, checks)
        # The regex rules still set the risk level until the Python scoring step replaces them.
        risk = screen_advert(advert.text)
        advert.risk_level = risk["level"]
        advert.risk_score = risk["score"]
        advert.indicators = risk["indicators"]
        if risk["level"] != "High":
            apply_match(advert)
        advert.screening_status = Advert.ScreeningStatus.DONE
        advert.screening_error = ""
        with transaction.atomic():
            advert.save()
            ScreeningResult.objects.create(
                advert=advert, checks=checks, signals=llm["signals"], llm_ok=llm["ok"],
                provider=llm["provider"], model_id=llm["model_id"],
                prompt_version=llm["prompt_version"], raw_reply=llm["raw"], attempts=llm["attempts"],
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