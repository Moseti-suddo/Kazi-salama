"""Python scoring: the only place that decides Low, Medium or High.

Inputs are the validated LLM signals and the results of Python's checks. The LLM never
chooses a level. If the LLM did not produce a valid reply there is no level at all: showing
"Low" when nothing was assessed would mislead the user.

Weights and thresholds are starting values. They are tuned with the evaluation set
(`python manage.py evaluate_screening`).
"""

SIGNAL_RULES = {
    # key: (label, points)
    "asks_fee": ("Asks for a fee or deposit", 40),
    "payment_by_advance_equipment": ("Asks you to pay or buy something before you are paid", 35),
    "asks_sensitive_details": ("Asks for sensitive details (ID, bank, PIN, password)", 30),
    "guaranteed_job": ("Guaranteed job or no interview", 15),
    "unrealistic_pay": ("Unrealistic pay claims", 15),
    "off_platform_contact": ("Contact only through WhatsApp, Telegram or a personal number", 15),
    "overseas_recruitment": ("Recruits for work abroad through an agent", 10),
    "urgency_pressure": ("Urgency or pressure language", 10),
    "vague_employer": ("Employer cannot be identified", 10),
}
FREE_EMAIL_POINTS = 10
NEW_DOMAIN_DAYS = (90, 20), (365, 10)  # (younger than this many days, points)
NEA_EXPIRED_POINTS = 20
ABROAD_NOT_LICENSED_POINTS = 20
EMAIL_MISMATCH_POINTS = 15
MEDIUM_FROM = 30
HIGH_FROM = 60


def level_for(score):
    return "High" if score >= HIGH_FROM else "Medium" if score >= MEDIUM_FROM else "Low"


def _checks_named(checks, name):
    return [c for c in checks if c.get("name") == name]


def score_screening(signals, checks, llm_ok):
    """Return {"level", "score", "indicators", "breakdown"}. level is "" when not assessed."""
    if not llm_ok:
        return {"level": "", "score": 0, "indicators": [], "breakdown": []}

    breakdown = []

    def add(key, label, points, evidence):
        breakdown.append({"key": key, "label": label, "points": points, "evidence": evidence})

    present = {key: item for key, item in signals.items() if item.get("present")}
    for key, (label, points) in SIGNAL_RULES.items():
        if key in present:
            add(key, label, points, present[key]["quote"])

    # Free email: a Python fact about the addresses in the advert, or the model's reading of it.
    # Counted once.
    emails = _checks_named(checks, "contact_email")
    free_fact = any(c["data"].get("free_provider") for c in emails)
    if free_fact or "free_email_contact" in present:
        evidence = emails[0]["detail"] if free_fact else present["free_email_contact"]["quote"]
        add("free_email_contact", "Free email address used as employer contact", FREE_EMAIL_POINTS, evidence)

    for check in _checks_named(checks, "domain_age"):
        if check["status"] != "found":
            continue
        days = check["data"].get("age_days", 0)
        for limit, points in NEW_DOMAIN_DAYS:
            if days < limit:
                add("new_domain", "Website or email domain was registered recently", points, check["detail"])
                break

    nea = _checks_named(checks, "nea_licence")
    for check in nea:
        if check["status"] == "found" and not check["data"].get("licence_current"):
            add("nea_not_current", "Recruitment agency licence is not current", NEA_EXPIRED_POINTS, check["detail"])
        elif check["status"] == "not_found" and "overseas_recruitment" in present:
            add("abroad_unlicensed", "Recruits for work abroad but is not on the NEA agency list",
                ABROAD_NOT_LICENSED_POINTS, check["detail"])

    for check in _checks_named(checks, "email_vs_website"):
        if check["status"] == "found" and check["data"].get("matches") is False:
            add("email_mismatch", "Contact email domain differs from the employer's website",
                EMAIL_MISMATCH_POINTS, check["detail"])

    score = min(sum(item["points"] for item in breakdown), 100)
    indicators = [
        f"{item['label']}: “{item['evidence']}”" if item["key"] in present and item["key"] != "free_email_contact" and item["evidence"]
        else item["label"]
        for item in breakdown
    ]
    return {"level": level_for(score), "score": score, "indicators": indicators, "breakdown": breakdown}
