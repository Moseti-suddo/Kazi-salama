from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.views.decorators.http import require_GET
from django.utils.dateparse import parse_datetime

from accounts.forms import AccountEmailForm
from django.http import Http404 
from django.utils import timezone

from .forms import (
    AchievementForm,
    AdvertForm,
    CareerProfileForm,
    CertificationForm,
    EducationForm,
    ExperienceForm,
    ProjectForm,
    SkillForm,
    AdvertRetryForm,
    ScamFeedbackForm,
    StatusChangeForm,
    TrackerForm,
)
from .github import GitHubFetchError, fetch_public_repositories
from .matching import match_skills, _found, apply_match
from .models import (
    Achievement,
    Advert,
    CareerProfile,
    Certification,
    Education,
    Experience,
    GitHubRepositoryEvidence,
    Project,
    ScamFeedback,
    Skill,
    StatusChange,
)

from django.http import HttpResponse
from .tasks import screen_advert_task


def get_profile(user):
    profile, _ = CareerProfile.objects.get_or_create(
        user=user,
        defaults={"full_name": user.get_full_name()},
    )
    return profile


@login_required
def profile_edit(request):
    profile = get_profile(request.user)
    was_confirmed = profile.profile_confirmed
    old_email = request.user.email
    old_github_username = profile.github_username

    if request.method == "POST":
        form = CareerProfileForm(request.POST, instance=profile)
        email_form = AccountEmailForm(request.POST, instance=request.user)
        profile_ok = form.is_valid()
        email_ok = email_form.is_valid()
        if profile_ok and email_ok:
            github_username_changed = (
                form.cleaned_data["github_username"] != old_github_username
            )
            changed = (
                form.has_changed()
                or email_form.cleaned_data["email"] != old_email
            )
            with transaction.atomic():
                profile = form.save(commit=False)
                if changed:
                    profile.profile_confirmed = False
                profile.save()
                if github_username_changed:
                    profile.github_repositories.filter(is_confirmed=True).update(
                        is_confirmed=False,
                        updated_at=timezone.now(),
                    )
                email_form.save()
            if changed and was_confirmed:
                messages.warning(
                    request,
                    "Profile saved. Your details changed, so please confirm them again.",
                )
            else:
                messages.success(request, "Profile saved.")
            return redirect("profile_edit")
    else:
        form = CareerProfileForm(instance=profile)
        email_form = AccountEmailForm(instance=request.user)

    return render(
        request,
        "profiles/profile_edit.html",
        {"form": form, "email_form": email_form, "profile": profile},
    )


@login_required
@require_GET
def github_evidence(request):
    profile = get_profile(request.user)
    if request.session.get("github_candidates_username") != profile.github_username:
        request.session.pop("github_candidates_username", None)
        request.session.pop("github_repository_candidates", None)
    return render(
        request,
        "profiles/github_evidence.html",
        {
            "profile": profile,
            "repositories": profile.github_repositories.all(),
            "candidates": request.session.get("github_repository_candidates", []),
        },
    )


@login_required
@require_POST
def github_repository_fetch(request):
    profile = get_profile(request.user)
    if not profile.github_username:
        messages.error(request, "Save a GitHub username on your profile first.")
        return redirect("github_evidence")

    try:
        repositories = fetch_public_repositories(profile.github_username)
    except GitHubFetchError as exc:
        messages.error(request, str(exc))
        return redirect("github_evidence")

    request.session["github_candidates_username"] = profile.github_username
    request.session["github_repository_candidates"] = repositories
    if repositories:
        messages.success(
            request,
            f"Found {len(repositories)} public repositories. Select which ones to save.",
        )
    else:
        messages.info(request, "No public repositories were found for that username.")
    return redirect("github_evidence")


@login_required
@require_POST
def github_repository_save(request):
    profile = get_profile(request.user)
    username = request.session.get("github_candidates_username")
    candidates = request.session.get("github_repository_candidates")
    if (
        not profile.github_username
        or username != profile.github_username
        or not isinstance(candidates, list)
        or not candidates
    ):
        messages.error(request, "Fetch the public repositories again before saving selections.")
        return redirect("github_evidence")

    candidate_map = {
        str(item.get("repository_id")): item
        for item in candidates
        if isinstance(item, dict) and "repository_id" in item
    }
    selected_ids = list(dict.fromkeys(request.POST.getlist("repository_ids")))
    if (
        not selected_ids
        or len(selected_ids) > 100
        or any(repository_id not in candidate_map for repository_id in selected_ids)
    ):
        messages.error(request, "Select one or more repositories from the fetched list.")
        return redirect("github_evidence")

    selected_repositories = []
    for repository_id in selected_ids:
        repository = candidate_map[repository_id]
        pushed_at = repository.get("pushed_at") or None
        if pushed_at:
            pushed_at = parse_datetime(pushed_at)
            if pushed_at is None:
                messages.error(request, "One repository had an invalid update date. Fetch again.")
                return redirect("github_evidence")
        selected_repositories.append((repository, pushed_at))

    with transaction.atomic():
        for repository, pushed_at in selected_repositories:
            GitHubRepositoryEvidence.objects.update_or_create(
                profile=profile,
                repository_id=repository["repository_id"],
                defaults={
                    "name": repository["name"],
                    "full_name": repository["full_name"],
                    "description": repository["description"],
                    "html_url": repository["html_url"],
                    "language": repository["language"],
                    "stars": repository["stars"],
                    "forks": repository["forks"],
                    "is_fork": repository["is_fork"],
                    "pushed_at": pushed_at,
                    "is_confirmed": False,
                },
            )

    request.session.pop("github_candidates_username", None)
    request.session.pop("github_repository_candidates", None)
    messages.success(
        request,
        f"Saved {len(selected_ids)} repository item(s) as unconfirmed evidence. Review them before use.",
    )
    return redirect("github_evidence")


@login_required
@require_POST
def github_repository_remove(request, pk):
    repository = get_object_or_404(
        GitHubRepositoryEvidence,
        pk=pk,
        profile__user=request.user,
    )
    repository.delete()
    messages.success(request, "Repository evidence removed.")
    return redirect("github_evidence")


@login_required
@require_POST
def profile_confirm(request):
    profile = get_profile(request.user)
    if not profile.profile_confirmed and not (profile.full_name and request.user.email):
        messages.error(
            request,
            "Add your full name and email before confirming your details.",
        )
        return redirect("profile_edit")
    profile.profile_confirmed = not profile.profile_confirmed
    profile.save(update_fields=["profile_confirmed", "updated_at"])
    return redirect("profile_edit")


@login_required
def education_list(request):
    profile = get_profile(request.user)
    education_entries = Education.objects.filter(profile=profile)

    if request.method == "POST":
        form = EducationForm(request.POST)
        if form.is_valid():
            education = form.save(commit=False)
            education.profile = profile
            education.save()
            messages.success(request, "Education added.")
            return redirect("education_list")
    else:
        form = EducationForm()

    return render(
        request,
        "profiles/education_list.html",
        {"education_entries": education_entries, "form": form},
    )


@login_required
@require_POST
def education_confirm(request, pk):
    entry = get_object_or_404(Education, pk=pk, profile__user=request.user)
    entry.is_confirmed = not entry.is_confirmed
    entry.save(update_fields=["is_confirmed", "updated_at"])
    if entry.is_confirmed:
        messages.success(request, "Education entry confirmed.")
    else:
        messages.info(request, "Education entry marked unconfirmed.")
    return redirect("education_list")


@login_required
def education_edit(request, pk):
    entry = get_object_or_404(Education, pk=pk, profile__user=request.user)
    was_confirmed = entry.is_confirmed

    if request.method == "POST":
        form = EducationForm(request.POST, instance=entry)
        if form.is_valid():
            changed = form.has_changed()
            entry = form.save(commit=False)
            if changed:
                entry.is_confirmed = False
            entry.save()
            if changed and was_confirmed:
                messages.warning(
                    request,
                    "Education updated. It changed, so please confirm it again.",
                )
            else:
                messages.success(request, "Education updated.")
            return redirect("education_list")
    else:
        form = EducationForm(instance=entry)

    return render(
        request,
        "profiles/education_edit.html",
        {"form": form, "entry": entry},
    )


@login_required
@require_POST
def education_delete(request, pk):
    entry = get_object_or_404(Education, pk=pk, profile__user=request.user)
    entry.delete()
    messages.success(request, "Education entry removed.")
    return redirect("education_list")


@login_required
def dashboard(request):
    profile = get_profile(request.user)
    sections = [
        ("Education", profile.education_entries, "education_list"),
        ("Experience", profile.experience_entries, "experience_list"),
        ("Projects", profile.project_entries, "project_list"),
        ("Skills", profile.skills, "skill_list"),
        ("Certifications", profile.certifications, "certification_list"),
        ("Achievements", profile.achievements, "achievement_list"),
    ]
    
    cards = []
    for name, manager, url_name in sections:
        total = manager.count()
        confirmed = manager.filter(is_confirmed=True).count()
        cards.append({
            "name": name,
            "total": total,
            "confirmed": confirmed,
            "unconfirmed": total - confirmed,
            "url_name": url_name,
        })

    adverts = profile.adverts.all()
    cards.append({
        "name": "Adverts",
        "total": adverts.count(),
        "high_risk": adverts.filter(risk_level="High").count(),
        "url_name": "advert_list",
        "is_advert": True,
    })

    return render(request, "profiles/dashboard.html", {"profile": profile, "cards": cards})


@login_required
def skill_list(request):
    profile = get_profile(request.user)
    skills = Skill.objects.filter(profile=profile).order_by("name")

    if request.method == "POST":
        form = SkillForm(request.POST, profile=profile)
        if form.is_valid():
            skill = form.save(commit=False)
            skill.profile = profile
            skill.save()
            form.save_m2m()
            messages.success(request, "Skill added.")
            return redirect("skill_list")
    else:
        form = SkillForm(profile=profile)

    return render(
        request,
        "profiles/skill_list.html",
        {"skills": skills, "form": form},
    )


@login_required
@require_POST
def skill_confirm(request, pk):
    skill = get_object_or_404(Skill, pk=pk, profile__user=request.user)
    skill.is_confirmed = not skill.is_confirmed
    skill.save(update_fields=["is_confirmed", "updated_at"])
    if skill.is_confirmed:
        messages.success(request, "Skill confirmed.")
    else:
        messages.info(request, "Skill marked unconfirmed.")
    return redirect("skill_list")


@login_required
def skill_edit(request, pk):
    skill = get_object_or_404(Skill, pk=pk, profile__user=request.user)
    was_confirmed = skill.is_confirmed

    if request.method == "POST":
        form = SkillForm(request.POST, instance=skill, profile=skill.profile)
        if form.is_valid():
            changed = form.has_changed()
            skill = form.save(commit=False)
            if changed:
                skill.is_confirmed = False
            skill.save()
            form.save_m2m()
            if changed and was_confirmed:
                messages.warning(
                    request,
                    "Skill updated. It changed, so please confirm it again.",
                )
            else:
                messages.success(request, "Skill updated.")
            return redirect("skill_list")
    else:
        form = SkillForm(instance=skill, profile=skill.profile)

    return render(
        request,
        "profiles/skill_edit.html",
        {"form": form, "entry": skill},
    )


@login_required
@require_POST
def skill_delete(request, pk):
    skill = get_object_or_404(Skill, pk=pk, profile__user=request.user)
    skill.delete()
    messages.success(request, "Skill removed.")
    return redirect("skill_list")

@login_required
def experience_list(request):
    profile = get_profile(request.user)
    entries = Experience.objects.filter(profile=profile)

    if request.method == "POST":
        form = ExperienceForm(request.POST)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.profile = profile
            entry.save()
            messages.success(request, "Experience added.")
            return redirect("experience_list")
    else:
        form = ExperienceForm()

    return render(
        request,
        "profiles/experience_list.html",
        {"entries": entries, "form": form},
    )


@login_required
@require_POST
def experience_confirm(request, pk):
    entry = get_object_or_404(Experience, pk=pk, profile__user=request.user)
    entry.is_confirmed = not entry.is_confirmed
    entry.save(update_fields=["is_confirmed", "updated_at"])
    if entry.is_confirmed:
        messages.success(request, "Experience entry confirmed.")
    else:
        messages.info(request, "Experience entry marked unconfirmed.")
    return redirect("experience_list")


@login_required
def experience_edit(request, pk):
    entry = get_object_or_404(Experience, pk=pk, profile__user=request.user)
    was_confirmed = entry.is_confirmed

    if request.method == "POST":
        form = ExperienceForm(request.POST, instance=entry)
        if form.is_valid():
            changed = form.has_changed()
            entry = form.save(commit=False)
            if changed:
                entry.is_confirmed = False
            entry.save()
            if changed and was_confirmed:
                messages.warning(
                    request,
                    "Experience updated. It changed, so please confirm it again.",
                )
            else:
                messages.success(request, "Experience updated.")
            return redirect("experience_list")
    else:
        form = ExperienceForm(instance=entry)

    return render(
        request,
        "profiles/experience_edit.html",
        {"form": form, "entry": entry},
    )


@login_required
@require_POST
def experience_delete(request, pk):
    entry = get_object_or_404(Experience, pk=pk, profile__user=request.user)
    entry.delete()
    messages.success(request, "Experience entry removed.")
    return redirect("experience_list")

@login_required
def project_list(request):
    profile = get_profile(request.user)
    entries = Project.objects.filter(profile=profile)

    if request.method == "POST":
        form = ProjectForm(request.POST)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.profile = profile
            entry.save()
            messages.success(request, "Project added.")
            return redirect("project_list")
    else:
        form = ProjectForm()

    return render(
        request,
        "profiles/project_list.html",
        {"entries": entries, "form": form},
    )


@login_required
@require_POST
def project_confirm(request, pk):
    entry = get_object_or_404(Project, pk=pk, profile__user=request.user)
    entry.is_confirmed = not entry.is_confirmed
    entry.save(update_fields=["is_confirmed", "updated_at"])
    if entry.is_confirmed:
        messages.success(request, "Project confirmed.")
    else:
        messages.info(request, "Project marked unconfirmed.")
    return redirect("project_list")


@login_required
def project_edit(request, pk):
    entry = get_object_or_404(Project, pk=pk, profile__user=request.user)
    was_confirmed = entry.is_confirmed

    if request.method == "POST":
        form = ProjectForm(request.POST, instance=entry)
        if form.is_valid():
            changed = form.has_changed()
            entry = form.save(commit=False)
            if changed:
                entry.is_confirmed = False
            entry.save()
            if changed and was_confirmed:
                messages.warning(
                    request,
                    "Project updated. It changed, so please confirm it again.",
                )
            else:
                messages.success(request, "Project updated.")
            return redirect("project_list")
    else:
        form = ProjectForm(instance=entry)

    return render(
        request,
        "profiles/project_edit.html",
        {"form": form, "entry": entry},
    )


@login_required
@require_POST
def project_delete(request, pk):
    entry = get_object_or_404(Project, pk=pk, profile__user=request.user)
    entry.delete()
    messages.success(request, "Project removed.")
    return redirect("project_list")

@login_required
def certification_list(request):
    profile = get_profile(request.user)
    entries = Certification.objects.filter(profile=profile)

    if request.method == "POST":
        form = CertificationForm(request.POST)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.profile = profile
            entry.save()
            messages.success(request, "Certification added.")
            return redirect("certification_list")
    else:
        form = CertificationForm()

    return render(
        request,
        "profiles/certification_list.html",
        {"entries": entries, "form": form},
    )


@login_required
@require_POST
def certification_confirm(request, pk):
    entry = get_object_or_404(Certification, pk=pk, profile__user=request.user)
    entry.is_confirmed = not entry.is_confirmed
    entry.save(update_fields=["is_confirmed", "updated_at"])
    if entry.is_confirmed:
        messages.success(request, "Certification confirmed.")
    else:
        messages.info(request, "Certification marked unconfirmed.")
    return redirect("certification_list")


@login_required
def certification_edit(request, pk):
    entry = get_object_or_404(Certification, pk=pk, profile__user=request.user)
    was_confirmed = entry.is_confirmed

    if request.method == "POST":
        form = CertificationForm(request.POST, instance=entry)
        if form.is_valid():
            changed = form.has_changed()
            entry = form.save(commit=False)
            if changed:
                entry.is_confirmed = False
            entry.save()
            if changed and was_confirmed:
                messages.warning(
                    request,
                    "Certification updated. It changed, so please confirm it again.",
                )
            else:
                messages.success(request, "Certification updated.")
            return redirect("certification_list")
    else:
        form = CertificationForm(instance=entry)

    return render(
        request,
        "profiles/certification_edit.html",
        {"form": form, "entry": entry},
    )


@login_required
@require_POST
def certification_delete(request, pk):
    entry = get_object_or_404(Certification, pk=pk, profile__user=request.user)
    entry.delete()
    messages.success(request, "Certification removed.")
    return redirect("certification_list")


@login_required
def achievement_list(request):
    profile = get_profile(request.user)
    entries = Achievement.objects.filter(profile=profile)

    if request.method == "POST":
        form = AchievementForm(request.POST)
        if form.is_valid():
            entry = form.save(commit=False)
            entry.profile = profile
            entry.save()
            messages.success(request, "Achievement added.")
            return redirect("achievement_list")
    else:
        form = AchievementForm()

    return render(
        request,
        "profiles/achievement_list.html",
        {"entries": entries, "form": form},
    )


@login_required
@require_POST
def achievement_confirm(request, pk):
    entry = get_object_or_404(Achievement, pk=pk, profile__user=request.user)
    entry.is_confirmed = not entry.is_confirmed
    entry.save(update_fields=["is_confirmed", "updated_at"])
    if entry.is_confirmed:
        messages.success(request, "Achievement confirmed.")
    else:
        messages.info(request, "Achievement marked unconfirmed.")
    return redirect("achievement_list")


@login_required
def achievement_edit(request, pk):
    entry = get_object_or_404(Achievement, pk=pk, profile__user=request.user)
    was_confirmed = entry.is_confirmed

    if request.method == "POST":
        form = AchievementForm(request.POST, instance=entry)
        if form.is_valid():
            changed = form.has_changed()
            entry = form.save(commit=False)
            if changed:
                entry.is_confirmed = False
            entry.save()
            if changed and was_confirmed:
                messages.warning(
                    request,
                    "Achievement updated. It changed, so please confirm it again.",
                )
            else:
                messages.success(request, "Achievement updated.")
            return redirect("achievement_list")
    else:
        form = AchievementForm(instance=entry)

    return render(
        request,
        "profiles/achievement_edit.html",
        {"form": form, "entry": entry},
    )


@login_required
@require_POST
def achievement_delete(request, pk):
    entry = get_object_or_404(Achievement, pk=pk, profile__user=request.user)
    entry.delete()
    messages.success(request, "Achievement removed.")
    return redirect("achievement_list")


def _start_screening(advert):
    advert.screening_status = Advert.ScreeningStatus.SCREENING
    advert.screening_error = ""
    advert.save()
    advert_id = advert.pk
    transaction.on_commit(lambda: screen_advert_task.enqueue(advert_id))


def _detail_context(advert, retry_form=None, tracker_form=None):
    if retry_form is None and advert.screening_status == Advert.ScreeningStatus.FAILED:
        retry_form = AdvertRetryForm(initial={"text": advert.text})
    feedback = ScamFeedback.objects.filter(advert=advert).first()
    ask_feedback = (
        feedback is None
        and not advert.feedback_dismissed
        and advert.status in (Advert.Status.REJECTED, Advert.Status.WITHDRAWN)
    )
    return {
        "advert": advert,
        "statuses": Advert.Status.choices,
        "tracker_form": tracker_form or TrackerForm(instance=advert),
        "history": advert.status_changes.all(),
        "retry_form": retry_form,
        "feedback": feedback,
        "feedback_form": ScamFeedbackForm(instance=feedback),
        "ask_feedback": ask_feedback,
    }


@login_required
def advert_list(request):
    profile = get_profile(request.user)
    if request.method == "POST":
        form = AdvertForm(request.POST)
        if form.is_valid():
            advert = form.save(commit=False)
            advert.profile = profile
            _start_screening(advert)
            return redirect("advert_detail", pk=advert.pk)
    else:
        form = AdvertForm()
    return render(
        request,
        "profiles/advert_list.html",
        {"adverts": Advert.objects.filter(profile=profile), "form": form},
    )


@login_required
def advert_detail(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    return render(request, "profiles/advert_detail.html", _detail_context(advert))


@login_required
def advert_screening(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    if advert.screening_status == Advert.ScreeningStatus.SCREENING:
        return render(request, "profiles/_screening.html", {"advert": advert})
    response = render(request, "profiles/_screening.html", {"advert": advert, "finished": True})
    response["HX-Refresh"] = "true"
    return response


@login_required
@require_POST
def advert_retry(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    if advert.screening_status != Advert.ScreeningStatus.FAILED:
        return redirect("advert_detail", pk=pk)
    form = AdvertRetryForm(request.POST)
    if not form.is_valid():
        return render(request, "profiles/advert_detail.html", _detail_context(advert, form))
    advert.text = form.cleaned_data["text"]
    _start_screening(advert)
    return redirect("advert_detail", pk=pk)


@login_required
@require_POST
def advert_rescreen(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    # Only for an advert that finished without a risk level (no AI result). A finished
    # result is never silently replaced.
    if advert.screening_status == Advert.ScreeningStatus.DONE and not advert.risk_level:
        _start_screening(advert)
    return redirect("advert_detail", pk=pk)


@login_required
@require_POST
def advert_rematch(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    # Only for an advert that already has a match; the stored requirements are reused, so
    # this needs no new AI call. Matching a High-risk advert still goes through the override.
    if advert.screening_status == Advert.ScreeningStatus.DONE and advert.match_score is not None:
        apply_match(advert)
        advert.save()
        messages.success(request, "Matched again using your current confirmed skills.")
    return redirect("advert_detail", pk=pk)


@login_required
@require_POST
def advert_feedback(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    if advert.screening_status != Advert.ScreeningStatus.DONE:
        return redirect("advert_detail", pk=pk)
    feedback = ScamFeedback.objects.filter(advert=advert).first()
    form = ScamFeedbackForm(request.POST, instance=feedback)
    if form.is_valid():
        saved = form.save(commit=False)
        saved.advert = advert
        saved.shown_risk_level = advert.risk_level
        saved.save()
        messages.success(request, "Thank you. Your answer was saved.")
        return redirect("advert_detail", pk=pk)
    context = _detail_context(advert)
    context["feedback_form"] = form
    return render(request, "profiles/advert_detail.html", context)


@login_required
@require_POST
def advert_feedback_dismiss(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    advert.feedback_dismissed = True
    advert.save(update_fields=["feedback_dismissed", "updated_at"])
    return redirect("advert_detail", pk=pk)


@login_required
@require_POST
def advert_override(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    if advert.screening_status != Advert.ScreeningStatus.DONE:
        return redirect("advert_detail", pk=pk)
    apply_match(advert)
    advert.save()
    return redirect("advert_detail", pk=pk)

@login_required
@require_POST
def advert_status(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    form = StatusChangeForm(request.POST)
    if form.is_valid():
        new = form.cleaned_data["status"]
        # Only a real change is recorded. The user always makes the change; the system
        # never moves an application to Submitted on its own.
        if new != advert.status:
            with transaction.atomic():
                StatusChange.objects.create(
                    advert=advert, from_status=advert.status, to_status=new,
                    note=form.cleaned_data["note"].strip(),
                )
                advert.status = new
                advert.save(update_fields=["status", "updated_at"])
            messages.success(request, f"Status changed to {advert.get_status_display().lower()}.")
    return redirect("advert_detail", pk=pk)


@login_required
@require_POST
def advert_tracker_save(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    form = TrackerForm(request.POST, instance=advert)
    if form.is_valid():
        form.save()
        messages.success(request, "Tracking details saved.")
        return redirect("advert_detail", pk=pk)
    return render(
        request, "profiles/advert_detail.html", _detail_context(advert, tracker_form=form)
    )


@login_required
def tracker(request):
    adverts = list(get_profile(request.user).adverts.all())
    open_ = [a for a in adverts if not a.is_closed]
    # Reminders due first, then nearest deadline, then undated.
    open_.sort(key=lambda a: (
        not a.reminder_due,
        a.deadline is None,
        a.deadline or timezone.localdate(),
    ))
    closed = [a for a in adverts if a.is_closed]
    return render(request, "profiles/tracker.html", {
        "open_adverts": open_,
        "closed_adverts": closed,
        "due_count": sum(1 for a in open_ if a.reminder_due),
    })


@login_required
@require_POST
def advert_delete(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    advert.delete()
    return redirect("advert_list")

def _relevance(text, keywords):
    return sum(1 for k in keywords if _found(k, text))


@login_required
def advert_resume(request, pk):
    advert = get_object_or_404(Advert, pk=pk, profile__user=request.user)
    if advert.match_score is None:
        return redirect("advert_detail", pk=pk)

    profile = advert.profile
    if not profile.profile_confirmed or not profile.full_name.strip():
        messages.warning(
            request,
            "Add your full name and confirm your personal details before generating a resume.",
        )
        return redirect("profile_edit")

    confirmed_skills = list(profile.skills.filter(is_confirmed=True))
    # Skills the stored match used. Adverts matched before partial matching existed have no
    # stored details, so they fall back to the rule-based calculation.
    keywords = advert.match_keywords or match_skills(advert.text, [s.name for s in confirmed_skills])["matched"]

    skills = sorted(confirmed_skills, key=lambda s: (s.name.lower() not in keywords, s.name.lower()))
    experience = sorted(
        profile.experience_entries.filter(is_confirmed=True),
        key=lambda e: -_relevance(f"{e.technologies} {e.responsibilities}", keywords),
    )
    projects = sorted(
        profile.project_entries.filter(is_confirmed=True),
        key=lambda p: -_relevance(f"{p.technologies} {p.description}", keywords),
    )
    education = profile.education_entries.filter(is_confirmed=True)
    certifications = profile.certifications.filter(is_confirmed=True)
    achievements = profile.achievements.filter(is_confirmed=True)

    return render(request, "profiles/resume.html", {
        "advert": advert,
        "profile": profile,
        "email": request.user.email,
        "skills": skills,
        "experience": experience,
        "projects": projects,
        "education": education,
        "certifications": certifications,
        "achievements": achievements,
        "keywords": keywords,
        "has_content": bool(
            skills or experience or projects or education or certifications or achievements
        ),
    })

REVIEW_MODELS = {
    "education": Education,
    "experience": Experience,
    "project": Project,
    "skill": Skill,
    "certification": Certification,
    "achievement": Achievement,
    "github_evidence": GitHubRepositoryEvidence,
}


@login_required
def profile_review(request):
    profile = get_profile(request.user)
    sections = [
        {"name": "Education", "kind": "education", "entries": list(profile.education_entries.all()), "url_name": "education_list"},
        {"name": "Experience", "kind": "experience", "entries": list(profile.experience_entries.all()), "url_name": "experience_list"},
        {"name": "Projects", "kind": "project", "entries": list(profile.project_entries.all()), "url_name": "project_list"},
        {"name": "GitHub repository evidence", "kind": "github_evidence", "entries": list(profile.github_repositories.all()), "url_name": "github_evidence"},
        {"name": "Skills", "kind": "skill", "entries": list(profile.skills.all()), "url_name": "skill_list"},
        {"name": "Certifications", "kind": "certification", "entries": list(profile.certifications.all()), "url_name": "certification_list"},
        {"name": "Achievements", "kind": "achievement", "entries": list(profile.achievements.all()), "url_name": "achievement_list"},
    ]
    pending = int(not profile.profile_confirmed) + sum(
        1 for section in sections for entry in section["entries"] if not entry.is_confirmed
    )
    return render(
        request,
        "profiles/profile_review.html",
        {"profile": profile, "sections": sections, "pending": pending},
    )


@login_required
@require_POST
def review_toggle(request, kind, pk):
    model = REVIEW_MODELS.get(kind)
    if model is None:
        raise Http404
    entry = get_object_or_404(model, pk=pk, profile__user=request.user)
    entry.is_confirmed = not entry.is_confirmed
    entry.save(update_fields=["is_confirmed", "updated_at"])
    return redirect("profile_review")


@login_required
@require_POST
def review_toggle_personal(request):
    profile = get_profile(request.user)
    if not profile.profile_confirmed and not (profile.full_name and request.user.email):
        messages.error(request, "Add your full name and email before confirming your details.")
    else:
        profile.profile_confirmed = not profile.profile_confirmed
        profile.save(update_fields=["profile_confirmed", "updated_at"])
    return redirect("profile_review")


@login_required
@require_POST
def review_confirm_all(request):
    profile = get_profile(request.user)
    now = timezone.now()
    count = 0
    with transaction.atomic():
        for model in REVIEW_MODELS.values():
            count += model.objects.filter(profile=profile, is_confirmed=False).update(
                is_confirmed=True, updated_at=now
            )
        if not profile.profile_confirmed:
            if profile.full_name and request.user.email:
                profile.profile_confirmed = True
                profile.save(update_fields=["profile_confirmed", "updated_at"])
                count += 1
            else:
                messages.warning(
                    request,
                    "Personal details were not confirmed. Add your full name and email first.",
                )
    if count:
        messages.success(request, f"Confirmed {count} item(s).")
    else:
        messages.info(request, "Nothing to confirm.")
    return redirect("profile_review")