
from django.db import models
from django.db.models import F
from django.utils import timezone

from django.conf import settings


class CareerProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="career_profile",
    )
    full_name = models.CharField(max_length=200)
    phone_number = models.CharField(max_length=30, blank=True)
    location = models.CharField(max_length=150, blank=True)
    professional_summary = models.TextField(blank=True)
    portfolio_url = models.URLField(blank=True)
    github_username = models.CharField(max_length=39, blank=True)
    profile_confirmed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.full_name


class GitHubRepositoryEvidence(models.Model):
    profile = models.ForeignKey(
        CareerProfile,
        on_delete=models.CASCADE,
        related_name="github_repositories",
    )
    repository_id = models.PositiveBigIntegerField()
    name = models.CharField(max_length=100)
    full_name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    html_url = models.URLField(max_length=500)
    language = models.CharField(max_length=100, blank=True)
    stars = models.PositiveIntegerField(default=0)
    forks = models.PositiveIntegerField(default=0)
    is_fork = models.BooleanField(default=False)
    pushed_at = models.DateTimeField(blank=True, null=True)
    is_confirmed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["full_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["profile", "repository_id"],
                name="unique_profile_github_repository",
            ),
        ]

    def __str__(self):
        return self.full_name


class Education(models.Model):
    profile = models.ForeignKey(
        CareerProfile,
        on_delete=models.CASCADE,
        related_name="education_entries",
    )
    institution = models.CharField(max_length=200)
    qualification = models.CharField(max_length=200)
    field_of_study = models.CharField(max_length=200)
    start_date = models.DateField(blank=True, null=True)
    end_date = models.DateField(blank=True, null=True)
    description = models.TextField(blank=True)
    is_confirmed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [
            F("end_date").desc(nulls_first=True),
            F("start_date").desc(nulls_first=True),
            "-created_at",
        ]

    def __str__(self):
        return f"{self.qualification} — {self.institution}"

    @property
    def is_expected(self):
        return self.end_date is not None and self.end_date > timezone.localdate()


class Experience(models.Model):
    class ExperienceType(models.TextChoices):
        EMPLOYMENT = "employment", "Employment"
        INTERNSHIP = "internship", "Internship"
        VOLUNTEER = "volunteer", "Volunteer"

    profile = models.ForeignKey(
        CareerProfile,
        on_delete=models.CASCADE,
        related_name="experience_entries",
    )
    organisation = models.CharField(max_length=200)
    role = models.CharField(max_length=200)
    experience_type = models.CharField(
        max_length=20,
        choices=ExperienceType.choices,
    )
    location = models.CharField(max_length=150, blank=True)
    start_date = models.DateField(blank=True, null=True)
    end_date = models.DateField(blank=True, null=True)
    is_current = models.BooleanField(default=False)
    responsibilities = models.TextField()
    technologies = models.CharField(max_length=500, blank=True)
    is_confirmed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [
            "-is_current",
            F("end_date").desc(nulls_first=True),
            F("start_date").desc(nulls_first=True),
            "-created_at",
        ]

    def __str__(self):
        return f"{self.role} — {self.organisation}"


class Project(models.Model):
    profile = models.ForeignKey(
        CareerProfile,
        on_delete=models.CASCADE,
        related_name="project_entries",
    )
    name = models.CharField(max_length=200)
    description = models.TextField()
    role = models.CharField(max_length=200)
    technologies = models.CharField(max_length=500)
    outcomes = models.TextField(blank=True)
    start_date = models.DateField(blank=True, null=True)
    end_date = models.DateField(blank=True, null=True)
    is_current = models.BooleanField(default=False)
    url = models.URLField(blank=True)
    is_confirmed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [
            "-is_current",
            F("end_date").desc(nulls_first=True),
            F("start_date").desc(nulls_first=True),
            "-created_at",
        ]

    def __str__(self):
        return self.name

class Skill(models.Model):
    class Category(models.TextChoices):
        LANGUAGE = "language", "Language"
        FRAMEWORK = "framework", "Framework"
        DATABASE = "database", "Database"
        TOOL = "tool", "Tool"
        SOFT_SKILL = "soft_skill", "Soft skill"

    class Proficiency(models.TextChoices):
        BEGINNER = "beginner", "Beginner"
        INTERMEDIATE = "intermediate", "Intermediate"
        ADVANCED = "advanced", "Advanced"
        EXPERT = "expert", "Expert"

    profile = models.ForeignKey(
        CareerProfile,
        on_delete=models.CASCADE,
        related_name="skills",
    )
    name = models.CharField(max_length=150)
    category = models.CharField(max_length=20, choices=Category.choices)
    proficiency = models.CharField(
        max_length=20,
        choices=Proficiency.choices,
        blank=True,
    )
    notes = models.TextField(blank=True)
    supporting_education = models.ManyToManyField(
        "Education", blank=True, related_name="supported_skills"
    )
    supporting_experience = models.ManyToManyField(
        "Experience", blank=True, related_name="supported_skills"
    )
    supporting_projects = models.ManyToManyField(
        "Project", blank=True, related_name="supported_skills"
    )
    is_confirmed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name

    @property
    def is_supported(self):
        return (
            self.supporting_education.filter(is_confirmed=True).exists()
            or self.supporting_experience.filter(is_confirmed=True).exists()
            or self.supporting_projects.filter(is_confirmed=True).exists()
        )

class Certification(models.Model):
    profile = models.ForeignKey(
        CareerProfile,
        on_delete=models.CASCADE,
        related_name="certifications",
    )
    name = models.CharField(max_length=200)
    provider = models.CharField(max_length=200)
    issue_date = models.DateField()
    expiry_date = models.DateField(blank=True, null=True)
    url = models.URLField(blank=True)
    description = models.TextField(blank=True)
    is_confirmed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-issue_date", "-created_at"]

    def __str__(self):
        return self.name

    @property
    def is_expired(self):
        return self.expiry_date is not None and self.expiry_date < timezone.localdate()


class Achievement(models.Model):
    profile = models.ForeignKey(
        CareerProfile,
        on_delete=models.CASCADE,
        related_name="achievements",
    )
    title = models.CharField(max_length=200)
    issuer = models.CharField(max_length=200)
    date = models.DateField(blank=True, null=True)
    description = models.TextField(blank=True)
    url = models.URLField(blank=True)
    is_confirmed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [models.F("date").desc(nulls_last=True), "-created_at"]
    def __str__(self):
        return self.title

class Advert(models.Model):
    class Status(models.TextChoices):
        SAVED = "saved", "Saved"
        PREPARING = "preparing", "Preparing application"
        SUBMITTED = "submitted", "Submitted externally"
        INTERVIEW = "interview", "Interview"
        OFFER = "offer", "Offer received"
        REJECTED = "rejected", "Rejected"
        WITHDRAWN = "withdrawn", "Withdrawn"
    class ScreeningStatus(models.TextChoices):
        SCREENING = "screening", "Screening"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    profile = models.ForeignKey(CareerProfile, on_delete=models.CASCADE, related_name="adverts")
    title = models.CharField(max_length=200)
    company = models.CharField(max_length=200, blank=True)
    source_url = models.URLField(blank=True)
    company_website = models.URLField(blank=True)
    text = models.TextField()
    risk_level = models.CharField(max_length=10, blank=True)
    risk_score = models.PositiveIntegerField(default=0)
    indicators = models.JSONField(default=list)
    matched = models.JSONField(default=list)
    missing = models.JSONField(default=list)
    partial = models.JSONField(default=list)
    match_details = models.JSONField(default=list)
    requirements = models.JSONField(default=list)
    match_method = models.CharField(max_length=120, blank=True)
    match_score = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SAVED)
    screening_status = models.CharField(
        max_length=20, choices=ScreeningStatus.choices, default=ScreeningStatus.DONE
    )
    screening_error = models.CharField(max_length=300, blank=True)
    feedback_dismissed = models.BooleanField(default=False)
    deadline = models.DateField(blank=True, null=True)
    notes = models.TextField(blank=True)
    next_action = models.CharField(max_length=200, blank=True)
    reminder_date = models.DateField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    @property
    def is_closed(self):
        """Rejected or withdrawn: nothing left to chase, so no overdue warnings."""
        return self.status in (self.Status.REJECTED, self.Status.WITHDRAWN)

    @property
    def deadline_passed(self):
        return bool(
            self.deadline
            and self.deadline < timezone.localdate()
            and self.status in (self.Status.SAVED, self.Status.PREPARING)
        )

    @property
    def reminder_due(self):
        return bool(
            self.reminder_date and self.reminder_date <= timezone.localdate() and not self.is_closed
        )

    @property
    def latest_screening(self):
        return self.screenings.first()

    @property
    def match_keywords(self):
        """Lower-case names of the user's confirmed skills that matched or partly matched."""
        return sorted({d["via"].lower() for d in self.match_details if d.get("via")})


class ScreeningResult(models.Model):
    """One screening run of an advert: external checks, LLM signals and what produced them."""

    advert = models.ForeignKey(Advert, on_delete=models.CASCADE, related_name="screenings")
    checks = models.JSONField(default=list)
    signals = models.JSONField(default=dict)
    llm_ok = models.BooleanField(default=False)
    provider = models.CharField(max_length=40, blank=True)
    model_id = models.CharField(max_length=120, blank=True)
    prompt_version = models.CharField(max_length=20, blank=True)
    raw_reply = models.TextField(blank=True)
    attempts = models.JSONField(default=list)
    extracted_website = models.CharField(max_length=253, blank=True)
    score_breakdown = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"Screening of advert {self.advert_id} at {self.created_at:%Y-%m-%d %H:%M}"

    @property
    def check_rows(self):
        return [
            {"status": c.get("status", "unknown").replace("_", " ").capitalize(), "detail": c.get("detail", "")}
            for c in self.checks
        ]

    @property
    def present_signals(self):
        return [
            {"label": key.replace("_", " ").capitalize(), "quote": item.get("quote", "")}
            for key, item in self.signals.items() if item.get("present")
        ]


class ScamFeedback(models.Model):
    """The user's own answer to "Was this a scam?", stored apart from the screening result."""

    class Verdict(models.TextChoices):
        SCAM = "scam", "It was a scam"
        GENUINE = "genuine", "It was genuine"
        UNSURE = "unsure", "Not sure"

    class Happened(models.TextChoices):
        ASKED_MONEY = "asked_money", "They asked me for money"
        ASKED_DETAILS = "asked_details", "They asked for ID or bank details"
        NO_REPLY = "no_reply", "They never replied"
        OTHER = "other", "Something else"

    advert = models.OneToOneField(Advert, on_delete=models.CASCADE, related_name="feedback")
    verdict = models.CharField(max_length=10, choices=Verdict.choices)
    what_happened = models.CharField(max_length=20, choices=Happened.choices, blank=True)
    shown_risk_level = models.CharField(max_length=10, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.get_verdict_display()} (advert {self.advert_id})"


class StatusChange(models.Model):
    """One change of an advert's application status, recorded when the user makes it."""

    advert = models.ForeignKey(Advert, on_delete=models.CASCADE, related_name="status_changes")
    from_status = models.CharField(max_length=20, choices=Advert.Status.choices)
    to_status = models.CharField(max_length=20, choices=Advert.Status.choices)
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.from_status} -> {self.to_status} (advert {self.advert_id})"
