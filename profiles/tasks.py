from django.tasks import task

from .fetch import FetchError, fetch_advert_text
from .matching import apply_match
from .models import Advert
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
        risk = screen_advert(advert.text)
        advert.risk_level = risk["level"]
        advert.risk_score = risk["score"]
        advert.indicators = risk["indicators"]
        if risk["level"] != "High":
            apply_match(advert)
        advert.screening_status = Advert.ScreeningStatus.DONE
        advert.screening_error = ""
        advert.save()
    except FetchError as exc:
        advert.screening_status = Advert.ScreeningStatus.FAILED
        advert.screening_error = str(exc)[:300]
        advert.save(update_fields=FAILED_FIELDS)
    except Exception:
        advert.screening_status = Advert.ScreeningStatus.FAILED
        advert.screening_error = "Screening failed unexpectedly. Please try again."
        advert.save(update_fields=FAILED_FIELDS)
        raise