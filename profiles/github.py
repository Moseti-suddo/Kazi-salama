import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from urllib.parse import urlsplit


API_URL = "https://api.github.com/users/{}/repos?sort=updated&per_page=100"
TIMEOUT = 8
MAX_RESPONSE_BYTES = 1_000_000
USERNAME_RE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")


class GitHubFetchError(Exception):
    """A safe, user-facing error while fetching public repository metadata."""


def _repository_data(item, username):
    if not isinstance(item, dict):
        raise GitHubFetchError("GitHub returned repository data in an unexpected format.")

    repository_id = item.get("id")
    owner = item.get("owner")
    is_private = item.get("private")
    if (
        not isinstance(repository_id, int)
        or isinstance(repository_id, bool)
        or repository_id < 1
        or repository_id > 2**63 - 1
        or not isinstance(owner, dict)
        or not isinstance(owner.get("login"), str)
        or owner["login"].casefold() != username.casefold()
        or not isinstance(is_private, bool)
    ):
        raise GitHubFetchError("GitHub returned repository data in an unexpected format.")
    if is_private:
        return None

    name = item.get("name")
    full_name = item.get("full_name")
    html_url = item.get("html_url")
    if (
        not isinstance(name, str)
        or not name
        or len(name) > 100
        or not isinstance(full_name, str)
        or len(full_name) > 255
        or full_name.casefold() != f"{owner['login']}/{name}".casefold()
        or not isinstance(html_url, str)
    ):
        raise GitHubFetchError("GitHub returned repository data in an unexpected format.")

    try:
        parsed_url = urlsplit(html_url)
    except ValueError as exc:
        raise GitHubFetchError("GitHub returned an invalid repository link.") from exc
    if (
        parsed_url.scheme != "https"
        or parsed_url.netloc.casefold() != "github.com"
        or parsed_url.path.rstrip("/").casefold() != f"/{full_name}".casefold()
        or parsed_url.query
        or parsed_url.fragment
    ):
        raise GitHubFetchError("GitHub returned an invalid repository link.")

    description = item.get("description")
    language = item.get("language")
    stars = item.get("stargazers_count")
    forks = item.get("forks_count")
    pushed_at = item.get("pushed_at")
    is_fork = item.get("fork")
    if description is None:
        description = ""
    if language is None:
        language = ""
    if (
        not isinstance(description, str)
        or not isinstance(language, str)
        or len(language) > 100
        or not isinstance(stars, int)
        or isinstance(stars, bool)
        or stars < 0
        or stars > 2**31 - 1
        or not isinstance(forks, int)
        or isinstance(forks, bool)
        or forks < 0
        or forks > 2**31 - 1
        or not isinstance(is_fork, bool)
        or (pushed_at is not None and not isinstance(pushed_at, str))
    ):
        raise GitHubFetchError("GitHub returned repository data in an unexpected format.")

    if pushed_at:
        try:
            pushed_datetime = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
            if pushed_datetime.tzinfo is None:
                raise ValueError("Missing timezone")
            pushed_at = pushed_datetime.isoformat()
        except ValueError as exc:
            raise GitHubFetchError(
                "GitHub returned repository data in an unexpected format."
            ) from exc

    return {
        "repository_id": repository_id,
        "name": name,
        "full_name": full_name,
        "description": description,
        "html_url": html_url,
        "language": language,
        "stars": stars,
        "forks": forks,
        "is_fork": is_fork,
        "pushed_at": pushed_at or "",
    }


def fetch_public_repositories(username):
    """Fetch up to 100 of a username's latest public repositories without credentials."""
    if (
        not isinstance(username, str)
        or len(username) > 39
        or not USERNAME_RE.fullmatch(username)
    ):
        raise GitHubFetchError("Save a valid GitHub username on your profile first.")

    url = API_URL.format(urllib.parse.quote(username, safe=""))
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "KaziSalama/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise GitHubFetchError("GitHub could not find that username.") from exc
        if exc.code == 403 or exc.code == 429:
            raise GitHubFetchError(
                "GitHub's public API rate limit was reached. Try again later."
            ) from exc
        raise GitHubFetchError(
            f"GitHub's public API returned an HTTP error ({exc.code})."
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GitHubFetchError(
            "Could not reach GitHub's public API. Check your connection and try again."
        ) from exc

    if len(body) > MAX_RESPONSE_BYTES:
        raise GitHubFetchError("GitHub's repository response was larger than expected.")
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GitHubFetchError("GitHub returned an unreadable response.") from exc

    if not isinstance(payload, list) or len(payload) > 100:
        raise GitHubFetchError("GitHub returned repository data in an unexpected format.")

    repositories = []
    for item in payload:
        repository = _repository_data(item, username)
        if repository is not None:
            repositories.append(repository)
    return repositories
