import re

KNOWN_SKILLS = [
    "python", "django", "flask", "java", "javascript", "typescript", "react",
    "node.js", "php", "laravel", "c++", "c#", "sql", "postgresql", "mysql",
    "mongodb", "html", "css", "git", "docker", "linux", "aws", "azure",
    "machine learning", "networking", "cybersecurity", "excel", "communication",
    "teamwork", "problem solving", "rest api", "tailwind", "htmx",
]

# Different spellings of the same skill. Only true synonyms belong here; related skills
# (SQL and PostgreSQL) are partial matches, not aliases.
ALIASES = {
    "js": "javascript", "ts": "typescript", "node": "node.js", "nodejs": "node.js",
    "postgres": "postgresql", "react.js": "react", "reactjs": "react",
    "ms excel": "excel", "microsoft excel": "excel", "cpp": "c++", "c sharp": "c#",
    "ml": "machine learning", "rest apis": "rest api", "restful api": "rest api",
    "restful apis": "rest api", "amazon web services": "aws", "golang": "go",
    "problem-solving": "problem solving", "team work": "teamwork",
}

# A required skill is worth twice a preferred one. A partial match earns half a point.
WEIGHTS = {"required": 2, "preferred": 1}
PARTIAL_CREDIT = 0.5


def _found(skill, text):
    return re.search(r"(?<![\w+#])" + re.escape(skill) + r"(?![\w+#])", text, re.IGNORECASE)


def normalise_skill(name):
    name = " ".join((name or "").lower().split()).strip(" .,;:")
    return ALIASES.get(name, name)


def match_skills(text, confirmed_names):
    """Rule-based matching against a fixed skill list. Used when the AI is unavailable."""
    confirmed = {n.strip().lower() for n in confirmed_names}
    required = {s for s in KNOWN_SKILLS if _found(s, text)}
    required |= {c for c in confirmed if _found(c, text)}
    matched = sorted(required & confirmed)
    missing = sorted(required - confirmed)
    score = round(100 * len(matched) / len(required)) if required else 0
    return {"matched": matched, "missing": missing, "score": score}


def rule_requirements(text, confirmed_names):
    """The same requirement list the old rule-based matcher used, in the new shape."""
    names = {n.strip().lower() for n in confirmed_names}
    found = {s for s in KNOWN_SKILLS if _found(s, text)} | {n for n in names if _found(n, text)}
    return [{"skill": s, "importance": "required", "quote": "", "related": []} for s in sorted(found)]


def match_requirements(requirements, confirmed_names):
    """Compare requirements with the user's confirmed skill names.

    Returns {"details", "matched", "partial", "missing", "score"}. Each detail has skill,
    importance, quote, status (matched, partial, missing) and via (the user's own skill that
    satisfied it, or "").
    """
    owned = {}
    for name in confirmed_names:
        owned.setdefault(normalise_skill(name), name.strip())
    details, earned, total = [], 0.0, 0
    for req in requirements:
        weight = WEIGHTS.get(req["importance"], 1)
        total += weight
        key = normalise_skill(req["skill"])
        status, via = "missing", ""
        if key in owned:
            status, via = "matched", owned[key]
            earned += weight
        else:
            for related in req.get("related", []):
                if normalise_skill(related) in owned:
                    status, via = "partial", owned[normalise_skill(related)]
                    earned += weight * PARTIAL_CREDIT
                    break
        details.append({
            "skill": req["skill"], "importance": req["importance"], "quote": req.get("quote", ""),
            "status": status, "via": via,
        })
    names = lambda status: sorted(d["skill"] for d in details if d["status"] == status)
    score = round(100 * earned / total) if total else 0
    return {"details": details, "matched": names("matched"), "partial": names("partial"),
            "missing": names("missing"), "score": score}


def skill_evidence(skill):
    """Confirmed profile entries linked to a skill, as short labels."""
    labels = [f"Education: {e.qualification}, {e.institution}"
              for e in skill.supporting_education.filter(is_confirmed=True)]
    labels += [f"Experience: {e.role}, {e.organisation}"
               for e in skill.supporting_experience.filter(is_confirmed=True)]
    labels += [f"Project: {p.name}" for p in skill.supporting_projects.filter(is_confirmed=True)]
    return labels


def apply_match(advert, use_llm=True):
    """Match the advert against the owner's confirmed skills and store the result on it.

    Requirements come from the AI when it is available (and are kept on the advert, so a
    later re-match needs no new AI call). Otherwise the fixed skill list is used.
    """
    from .skill_extraction import extract_requirements

    skills = list(advert.profile.skills.filter(is_confirmed=True))
    names = [s.name for s in skills]

    if use_llm and advert.match_method in ("", "rules"):
        extracted = extract_requirements(advert.text)
        if extracted["ok"]:
            advert.requirements = extracted["requirements"]
            advert.match_method = extracted["model_id"]
        else:
            advert.requirements = []
            advert.match_method = "rules"
    if advert.match_method in ("", "rules"):
        advert.match_method = "rules"
        requirements = rule_requirements(advert.text, names)
    else:
        requirements = advert.requirements

    result = match_requirements(requirements, names)
    by_name = {s.name.strip().lower(): s for s in skills}
    for detail in result["details"]:
        skill = by_name.get(detail["via"].lower()) if detail["via"] else None
        detail["evidence"] = skill_evidence(skill) if skill else []
    advert.match_details = result["details"]
    advert.matched = result["matched"]
    advert.partial = result["partial"]
    advert.missing = result["missing"]
    advert.match_score = result["score"]
