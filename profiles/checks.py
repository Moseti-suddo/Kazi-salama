"""External checks run by Python (never by the LLM).

Each check returns a dict:
    {"name": str, "status": "found" | "not_found" | "unknown", "detail": str, "data": dict}

"unknown" means the check could not run or gave no usable answer. It never counts as safe.
Only fixed, trusted hosts are contacted (rdap.org and the NEA API). Values taken from an advert
are validated and sent only as a path segment or a JSON field, never as a host.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone

RDAP_URL = "https://rdap.org/domain/{}"
NEA_URL = "https://api.neaims.go.ke/api/v1/agencies/public/list"
TIMEOUT = 8
MAX_BYTES = 1_000_000

FREE_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "hotmail.com",
    "outlook.com", "live.com", "icloud.com", "aol.com", "proton.me", "protonmail.com",
    "mail.com", "ymail.com",
}
# Second-level public suffixes used in Kenya, where the registrable domain has three labels.
KE_SECOND_LEVEL = {"co", "or", "ac", "go", "ne", "sc", "me", "info", "mobi"}
HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def _result(name, status, detail, **data):
    return {"name": name, "status": status, "detail": detail, "data": data}


def _get_json(url, data=None):
    headers = {"Accept": "application/json", "User-Agent": "KaziSalama/1.0"}
    if data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.loads(response.read(MAX_BYTES))


def candidate_domains(host):
    """Hosts to look up, longest first, never shorter than the registrable domain."""
    host = (host or "").lower().strip(".")
    if not HOST_RE.match(host):
        return []
    labels = host.split(".")
    minimum = 3 if len(labels) >= 3 and labels[-1] == "ke" and labels[-2] in KE_SECOND_LEVEL else 2
    return [".".join(labels[i:]) for i in range(0, len(labels) - minimum + 1)]


def _registration_date(payload):
    for event in payload.get("events", []):
        if event.get("eventAction") == "registration":
            try:
                return datetime.fromisoformat(event["eventDate"].replace("Z", "+00:00")).date()
            except (KeyError, ValueError):
                return None
    return None


def check_domain_age(host, label="Website"):
    name = "domain_age"
    candidates = candidate_domains(host)
    if not candidates:
        return _result(name, "unknown", f"{label}: no valid domain to look up.", subject=host or "")
    for domain in candidates:
        try:
            payload = _get_json(RDAP_URL.format(urllib.parse.quote(domain, safe="")))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            return _result(name, "unknown", f"{label}: the registry did not answer ({exc.code}).", subject=domain)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return _result(name, "unknown", f"{label}: the registry could not be reached.", subject=domain)
        registered = _registration_date(payload)
        if registered is None:
            return _result(name, "unknown", f"{label}: {domain} has no public registration date.", subject=domain)
        days = (date.today() - registered).days
        years, months = divmod(days, 365)
        age = f"{years} year(s)" if years else f"{days // 30} month(s)"
        return _result(
            name, "found", f"{label}: {domain} was registered on {registered:%d %b %Y} ({age} ago).",
            subject=domain, registered=registered.isoformat(), age_days=days,
        )
    return _result(name, "not_found", f"{label}: no registration record found for {host}.", subject=host)


def extract_emails(text):
    seen, emails = set(), []
    for match in EMAIL_RE.finditer(text or ""):
        address = match.group(0).lower()
        if address not in seen:
            seen.add(address)
            emails.append(address)
    return emails[:5]


def check_contact_email(text):
    name = "contact_email"
    emails = extract_emails(text)
    if not emails:
        return _result(name, "unknown", "No contact email address found in the advert.", emails=[])
    free = [e for e in emails if e.rsplit("@", 1)[1] in FREE_EMAIL_DOMAINS]
    own = [e for e in emails if e not in free]
    if own and not free:
        status, detail = "found", f"Contact email uses its own domain ({own[0].rsplit('@', 1)[1]})."
    elif free and not own:
        status, detail = "found", f"Contact email is a free provider address ({free[0].rsplit('@', 1)[1]})."
    else:
        status, detail = "found", "Contact emails include both free provider and own-domain addresses."
    return _result(name, status, detail, emails=emails, free_provider=bool(free), own_domain=bool(own))


def _normalise(name):
    name = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    name = re.sub(r"\b(limited|ltd|llc|inc|company|co|the|and|kenya|k)\b", " ", name)
    return " ".join(name.split())


def check_nea(company):
    name = "nea_licence"
    company = (company or "").strip()
    if len(_normalise(company)) < 3:
        return _result(name, "unknown", "No employer name to look up on the NEA list.", subject=company)
    try:
        payload = _get_json(NEA_URL, {"page": 1, "size": 10, "search": company[:100], "verifiedOnly": None})
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return _result(name, "unknown", "The NEA list could not be reached.", subject=company)
    if not payload.get("success") or not isinstance(payload.get("data"), list):
        return _result(name, "unknown", "The NEA list gave an unexpected answer.", subject=company)
    wanted = _normalise(company)
    for row in payload["data"]:
        if _normalise(row.get("instName")) == wanted:
            status = row.get("instStatus") or "UNKNOWN"
            expiry = row.get("instExpiryDate") or ""
            active = status == "LICENSE_PAID" and (not expiry or expiry >= date.today().isoformat())
            detail = (
                f"{row.get('instName')} is on the NEA agency list with a current licence (expires {expiry})."
                if active else
                f"{row.get('instName')} is on the NEA agency list but the licence is not current "
                f"(status {status}, expiry {expiry or 'not shown'})."
            )
            return _result(name, "found", detail, subject=company, licence_current=active,
                           licence_status=status, expiry=expiry)
    return _result(
        name, "not_found",
        f"No exact match for '{company}' on the NEA agency list. This is normal for employers that are not recruitment agencies.",
        subject=company,
    )


def run_checks(advert):
    """Run every check for an advert. Never raises: a failing check becomes 'unknown'."""
    checks = []
    jobs = []
    if advert.source_url:
        host = urllib.parse.urlsplit(advert.source_url).hostname
        jobs.append(lambda: check_domain_age(host, "Advert website"))
    email_check = check_contact_email(advert.text)
    checks.append(email_check)
    for address in email_check["data"].get("emails", []):
        domain = address.rsplit("@", 1)[1]
        if domain not in FREE_EMAIL_DOMAINS:
            jobs.append(lambda d=domain: check_domain_age(d, "Email domain"))
            break
    jobs.append(lambda: check_nea(advert.company))
    for job in jobs:
        try:
            checks.append(job())
        except Exception:  # a check must never break screening
            checks.append(_result("check_error", "unknown", "A check failed to run."))
    return checks


def normalise_host(value):
    """Turn "https://www.Acme.co.ke/careers" or "acme.co.ke" into "acme.co.ke", or "" if invalid."""
    value = (value or "").strip().lower()
    if not value:
        return ""
    if "//" not in value:
        value = "//" + value
    try:
        host = urllib.parse.urlsplit(value).hostname or ""
    except ValueError:
        return ""
    host = host.removeprefix("www.")
    return host if HOST_RE.match(host) else ""


def registrable(host):
    domains = candidate_domains(host)
    return domains[-1] if domains else ""


def check_email_vs_website(text, website_host):
    """Does an own-domain contact email belong to the employer's website?"""
    name = "email_vs_website"
    site = registrable(website_host)
    if not site:
        return _result(name, "unknown", "No employer website to compare the contact email with.")
    own = [e for e in extract_emails(text) if e.rsplit("@", 1)[1] not in FREE_EMAIL_DOMAINS]
    if not own:
        return _result(name, "unknown", "No own-domain contact email to compare with the employer website.", website=site)
    mails = {registrable(e.rsplit("@", 1)[1]) for e in own}
    if mails == {site}:
        return _result(name, "found", f"Contact email domain matches the employer website ({site}).",
                       matches=True, website=site, email_domains=sorted(mails))
    return _result(
        name, "found",
        f"Contact email domain ({', '.join(sorted(mails))}) differs from the employer website ({site}).",
        matches=False, website=site, email_domains=sorted(mails),
    )


def run_website_checks(advert, website_host, already_checked_host=""):
    """Checks that need the employer website. Never raises."""
    if not website_host:
        return []
    results = []
    jobs = [lambda: check_email_vs_website(advert.text, website_host)]
    if registrable(website_host) != registrable(already_checked_host):
        jobs.append(lambda: check_domain_age(website_host, "Employer website"))
    for job in jobs:
        try:
            results.append(job())
        except Exception:
            results.append(_result("check_error", "unknown", "A check failed to run."))
    return results
