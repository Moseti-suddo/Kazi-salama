import re
from django import forms
from .models import (
    Achievement,
    Advert,
    CareerProfile,
    Certification,
    Education,
    Experience,
    Project,
    ScamFeedback,
    Skill,
)

def validate_date_range(form, cleaned_data, current_field=None):
    start = cleaned_data.get("start_date")
    end = cleaned_data.get("end_date")
    if start and end and end < start:
        form.add_error("end_date", "End date cannot be before the start date.")
    if current_field and cleaned_data.get(current_field) and end:
        form.add_error("end_date", "Leave the end date blank if you are still doing this.")

class CareerProfileForm(forms.ModelForm):
    class Meta:
        model = CareerProfile
        fields = [
            "full_name",
            "phone_number",
            "location",
            "professional_summary",
            "portfolio_url",
            "github_username",
        ]
        labels = {
            "portfolio_url": "Portfolio or LinkedIn link",
            "github_username": "GitHub username",
        }
        help_texts = {
            "phone_number": "Optional. Digits, spaces, +, - and brackets, e.g. +254 712 345 678.",
            "portfolio_url": "Optional. e.g. https://linkedin.com/in/your-name",
            "github_username": "Optional. Used to find public repositories; no password or token is needed.",
        }
        widgets = {
            "professional_summary": forms.Textarea(
                attrs={"rows": 5}
            ),
        }

    def clean_phone_number(self):
        phone = self.cleaned_data["phone_number"]
        if not phone:
            return phone
        if not re.fullmatch(r"[0-9+()\- ]+", phone):
            raise forms.ValidationError("Use only digits, spaces, +, - and brackets.")
        if sum(ch.isdigit() for ch in phone) < 7:
            raise forms.ValidationError("Enter at least 7 digits.")
        return phone

    def clean_github_username(self):
        username = self.cleaned_data["github_username"].strip()
        if username and not re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", username):
            raise forms.ValidationError(
                "Enter a valid GitHub username using letters, numbers, and single hyphens."
            )
        return username.lower()


class EducationForm(forms.ModelForm):
    class Meta:
        model = Education
        fields = [
            "institution",
            "qualification",
            "field_of_study",
            "start_date",
            "end_date",
            "description",
        ]
        labels = {
            "end_date": "End date or expected completion",
            "description": "Coursework or description",
        }
        help_texts = {
            "start_date": "Optional.",
            "end_date": "Optional. Still studying? Enter your expected completion date.",
            "description": "Optional. e.g. relevant units, final-year project, honours.",
        }
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "description": forms.Textarea(attrs={"rows": 4}),
        }

    def clean(self):
        cleaned_data = super().clean()
        validate_date_range(self, cleaned_data)
        return cleaned_data

class SkillForm(forms.ModelForm):
    supporting_education = forms.ModelMultipleChoiceField(
        queryset=Education.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Supporting education",
    )
    supporting_experience = forms.ModelMultipleChoiceField(
        queryset=Experience.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Supporting experience",
    )
    supporting_projects = forms.ModelMultipleChoiceField(
        queryset=Project.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Supporting projects",
    )

    class Meta:
        model = Skill
        fields = [
            "name",
            "category",
            "proficiency",
            "supporting_education",
            "supporting_experience",
            "supporting_projects",
            "notes",
        ]
        labels = {
            "name": "Skill name",
            "proficiency": "Self-assessed proficiency",
        }
        help_texts = {
            "name": "e.g. Python, Django, Teamwork.",
            "proficiency": "Optional. Your own view of your level.",
            "notes": "Optional.",
        }
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, profile, **kwargs):
        super().__init__(*args, **kwargs)
        self.profile = profile
        self.fields["supporting_education"].queryset = profile.education_entries.all()
        self.fields["supporting_experience"].queryset = profile.experience_entries.all()
        self.fields["supporting_projects"].queryset = profile.project_entries.all()
    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        duplicates = self.profile.skills.filter(name__iexact=name)
        if self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise forms.ValidationError("You already have a skill with this name.")
        return name

class ExperienceForm(forms.ModelForm):
    class Meta:
        model = Experience
        fields = [
            "organisation",
            "role",
            "experience_type",
            "responsibilities",
            "location",
            "start_date",
            "end_date",
            "is_current",
            "technologies",
        ]
        labels = {
            "role": "Role title",
            "responsibilities": "Responsibilities and achievements",
            "location": "Location or remote status",
            "is_current": "I currently work here",
            "technologies": "Technologies or skills used",
        }
        help_texts = {
            "responsibilities": "What you did and what changed because of it.",
            "location": "Optional. e.g. Nairobi, or Remote.",
            "start_date": "Optional.",
            "end_date": "Optional. Leave blank if you still work here.",
            "technologies": "Optional. Separate with commas, e.g. Python, Django, PostgreSQL.",
        }
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "responsibilities": forms.Textarea(attrs={"rows": 4}),
        }

    def clean(self):
        cleaned_data = super().clean()
        validate_date_range(self, cleaned_data, current_field="is_current")
        return cleaned_data

class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = [
            "name",
            "description",
            "role",
            "technologies",
            "outcomes",
            "start_date",
            "end_date",
            "is_current",
            "url",
        ]
        labels = {
            "name": "Project name",
            "role": "Your role or contribution",
            "technologies": "Technologies and tools",
            "outcomes": "Results or achievements",
            "is_current": "I'm still working on this",
            "url": "Repository, demo or project URL",
        }
        help_texts = {
            "description": "What the project does and the problem it solves.",
            "role": "e.g. Sole developer, or Backend lead in a team of four.",
            "technologies": "Separate with commas, e.g. Python, Django, PostgreSQL.",
            "outcomes": "Optional. e.g. Used by 200 students, or Won the faculty innovation prize.",
            "start_date": "Optional.",
            "end_date": "Optional. Leave blank if you are still working on it.",
            "url": "Optional. e.g. https://github.com/your-name/project",
        }
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "description": forms.Textarea(attrs={"rows": 4}),
            "outcomes": forms.Textarea(attrs={"rows": 3}),
        }

    def clean(self):
        cleaned_data = super().clean()
        validate_date_range(self, cleaned_data, current_field="is_current")
        return cleaned_data

class CertificationForm(forms.ModelForm):
    class Meta:
        model = Certification
        fields = [
            "name",
            "provider",
            "issue_date",
            "expiry_date",
            "url",
            "description",
        ]
        labels = {
            "name": "Certification or course name",
            "issue_date": "Issue or completion date",
            "url": "Verification URL",
            "description": "Description or topics",
        }
        help_texts = {
            "provider": "e.g. Coursera, Cisco, Google.",
            "expiry_date": "Optional. Leave blank if it does not expire.",
            "url": "Optional. A link where someone can verify it.",
            "description": "Optional. Topics covered.",
        }
        widgets = {
            "issue_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "expiry_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def clean(self):
        cleaned_data = super().clean()
        issued = cleaned_data.get("issue_date")
        expiry = cleaned_data.get("expiry_date")
        if issued and expiry and expiry < issued:
            self.add_error("expiry_date", "Expiry date cannot be before the issue date.")
        return cleaned_data


class AchievementForm(forms.ModelForm):
    class Meta:
        model = Achievement
        fields = ["title", "issuer", "date", "description", "url"]
        labels = {
            "issuer": "Issuing organisation",
            "url": "Evidence URL",
        }
        help_texts = {
            "issuer": "Who gave you the award or recognition.",
            "description": "Optional.",
            "url": "Optional. A link to evidence, e.g. a certificate or news article.",
        }
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["date"].required = True


class AdvertForm(forms.ModelForm):
    class Meta:
        model = Advert
        fields = ["title", "company", "company_website", "source_url", "text", "deadline"]
        labels = {"source_url": "Advert link", "text": "Advert text", "company_website": "Employer website"}
        help_texts = {
            "company_website": "Optional. The employer's own website, if you know it. "
            "It is used to check the contact email and how old the site is.",
            "source_url": "Give the link and leave the text empty to fetch the page. "
            "Some sites, such as LinkedIn, block this; paste the text instead.",
            "text": "Paste the full advert. If you fill this in, the link is kept "
            "for reference and not fetched.",
        }
        widgets = {
            "text": forms.Textarea(attrs={"rows": 10}),
            "deadline": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["text"].required = False

    def clean(self):
        cleaned = super().clean()
        if (
            not cleaned.get("text")
            and not cleaned.get("source_url")
            and "source_url" not in self.errors
        ):
            raise forms.ValidationError("Paste the advert text or give its link.")
        return cleaned


class AdvertRetryForm(forms.Form):
    text = forms.CharField(
        label="Advert text",
        widget=forms.Textarea(attrs={"rows": 10}),
        help_text="Paste the full advert, then screen it again.",
    )


class ScamFeedbackForm(forms.ModelForm):
    class Meta:
        model = ScamFeedback
        fields = ["verdict", "what_happened"]
        labels = {"verdict": "Was this a scam?", "what_happened": "What happened? (optional)"}
        widgets = {"verdict": forms.RadioSelect}


class StatusChangeForm(forms.Form):
    status = forms.ChoiceField(choices=Advert.Status.choices, label="Status")
    note = forms.CharField(
        max_length=300, required=False, label="Note (optional)",
        help_text="For example, who you spoke to or when the interview is.",
    )


class TrackerForm(forms.ModelForm):
    class Meta:
        model = Advert
        fields = ["deadline", "next_action", "reminder_date", "notes"]
        labels = {"deadline": "Application deadline", "next_action": "Next action",
                  "reminder_date": "Reminder date", "notes": "Notes"}
        help_texts = {
            "next_action": "For example, send the application or follow up by phone.",
            "reminder_date": "The tracker highlights the advert from this date. Nothing is sent.",
        }
        widgets = {
            "deadline": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "reminder_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "notes": forms.Textarea(attrs={"rows": 4}),
        }

