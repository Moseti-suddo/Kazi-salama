WIZARD_STEPS = [
    ("Personal", "profile_edit", {"profile_edit"}),
    ("Education", "education_list", {"education_list", "education_edit"}),
    ("Experience", "experience_list", {"experience_list", "experience_edit"}),
    ("Projects", "project_list", {"project_list", "project_edit"}),
    ("Skills", "skill_list", {"skill_list", "skill_edit"}),
    ("Certifications", "certification_list", {"certification_list", "certification_edit"}),
    ("Achievements", "achievement_list", {"achievement_list", "achievement_edit"}),
    ("Review", "profile_review", {"profile_review"}),
]


def wizard(request):
    match = request.resolver_match
    if match is None or not request.user.is_authenticated:
        return {}

    current = None
    for index, (_, _, url_names) in enumerate(WIZARD_STEPS):
        if match.url_name in url_names:
            current = index
            break
    if current is None:
        return {}

    steps = [
        {
            "number": index + 1,
            "label": label,
            "url_name": url_name,
            "is_current": index == current,
        }
        for index, (label, url_name, _) in enumerate(WIZARD_STEPS)
    ]
    return {
        "wizard": {
            "steps": steps,
            "prev": steps[current - 1] if current > 0 else None,
            "next": steps[current + 1] if current < len(steps) - 1 else None,
        }
    }