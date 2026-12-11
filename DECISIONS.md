# Kazi Salama — Decisions

## Architecture

Django modular monolith with PostgreSQL.

Django was chosen instead of FastAPI + React because this MVP needs authentication, server-rendered forms, validation and a relational database more than a separate frontend application.

## Database

PostgreSQL is the development and planned application database.

SQLite was rejected for the MVP because PostgreSQL better matches the project description and the final relational design.

## Frontend

Django templates are the initial frontend, with plain CSS in `base.html` (cream/sage/green/coral palette, Instrument Serif and Inter, dark mode toggle).

Tailwind CSS is still deferred; HTMX was brought in on 2026-11-30 for the advert "Screening…" polling and is used nowhere else yet:
- Tailwind CSS: consistent styling and responsive layouts
- HTMX: small server-driven interactions without a separate React application (vendored in `static/js/`)

Plain CSS was used for the demo because it needed no build step. Tailwind remains a later option.

React was deferred because it creates two applications and additional API, build and deployment complexity.

## Accounts

Registration lives in a separate `accounts` app, not in `profiles`. Identity and career data are different concerns in the modular monolith.

Django's built-in `User` and `UserCreationForm` are used. A custom user model was rejected because replacing `User` this late is a large, risky migration. `django-allauth` was rejected as an unnecessary dependency.

Email is required at registration and must be unique, ignoring case. Uniqueness is enforced in forms (`clean_unique_email()` in `accounts/forms.py`, used by `RegisterForm` and `AccountEmailForm`), not the database, because the built-in `User.email` column is not unique. Users created through Django Admin bypass this check.

New users are signed in immediately after registering. There is no email verification because the MVP sends no email.

## Profile creation

Profile information is entered through forms, guided by a wizard strip with Back and Next and a final Review and Confirm page (see Wizard and Review below). Entry pages with add, confirm, edit and remove exist for Education, Experience, Projects, Skills, Certifications and Achievements.

CV upload will come later. It may extract suggested details, but it must not silently confirm or add them to the profile.

## Personal details (Feature 2, 2026-11-23)

Email stays on Django's `User` and is edited on the profile page through `AccountEmailForm`, rendered with `CareerProfileForm` in one form with one Save button. Both forms must be valid before either is saved, and they are saved in one transaction. An `email` field on `CareerProfile` was rejected because two copies would drift apart, and the resume and the duplicate-email rule already use `User.email`.

Full name is required by the form. The database can still hold a blank name, because `get_profile()` creates profiles lazily with `user.get_full_name()`, which is empty after registration. Lazy creation is kept because it also covers Admin-created and older users. A `post_save` signal and creating the profile only at registration were rejected.

Phone number gets a light form check (digits, spaces, `+`, `-`, brackets, at least 7 digits). `django-phonenumber-field` was rejected as an extra dependency for an optional field.

Labels and help text are set in the form, not the model, so no migration was needed.

Personal details have no Remove action. Deleting `CareerProfile` would cascade and delete every profile entry and advert. Users can clear the optional fields instead.

## Education (Feature 3, 2026-11-23)

No model fields were added; the existing fields match the spec.

"Expected completion" is a future `end_date`, labelled "End date or expected completion". The `is_expected` property (end date after today in Africa/Nairobi) is computed when the page is shown. An `is_expected` or `is_current` checkbox was rejected because it needs a migration and allows contradictions such as a ticked box with a past date.

An end date before the start date is rejected in `EducationForm.clean()`, with the error on `end_date`. Equal dates and blank dates are allowed. A database `CheckConstraint` was rejected because it needs a migration that fails if any existing row breaks the rule. `Model.clean()` was rejected to keep validation in forms, like the phone and email rules. Since Feature 4 the rule lives in the shared `validate_date_range()` helper (see Experience below).

Ordering is explicit: blank end dates first (usually still studying), then newest end date, then start date, then `-created_at` so the order never depends on chance. This needed migration 0008, which runs no SQL. The ordering stays in `Meta` because the dashboard and resume rely on it too.

Edit is a separate page (`/profile/education/<pk>/edit/`). Editing inside the list page was rejected because it mixes two forms in one view, and HTMX is deferred. Remove is POST only with a browser confirm prompt, the same as advert delete; a separate confirmation page was rejected as an extra view and template. Edit, remove and confirm all look up entries with `profile__user=request.user`, so another user's entry returns 404.

Date inputs use `format="%Y-%m-%d"`, because browser date inputs only accept that format. Without it a saved date could show as blank on the edit page and be wiped on save.

## Experience (Feature 4, 2026-11-25)

No model fields were added; the existing fields match the spec. "End date or present" is the existing `is_current` checkbox, labelled "I currently work here". Unlike Education, a checkbox fits here because a current job has no known end date to compare with today.

The date rules live in one function, `validate_date_range(form, cleaned_data, current_field=None)` in `profiles/forms.py`, called from `EducationForm.clean()` and `ExperienceForm.clean()` (and `ProjectForm.clean()` since Feature 5). It rejects an end date before the start date and, when `current_field` is given, a ticked "current" box together with an end date. Both errors go on `end_date`. A mixin class was rejected because its `super()` ordering is harder to follow and gains nothing for three forms. Silently clearing the end date when "current" is ticked was rejected because it discards what the user typed without telling them.

`technologies` stays free text. Linking skills to the entries that support them is Feature 6.

The experience types stay Employment, Internship and Volunteer. Adding "Attachment" (Kenyan industrial attachment) was considered and left for later; it needs only a `choices` migration.

Ordering is in `Meta`: current roles first, then newest end date (blanks first), then newest start date, then `-created_at`. This needed migration 0009, which runs no SQL. The list view and the resume no longer call `.order_by("-start_date")`; the resume's relevance sort is stable, so equally relevant entries keep this order.

Edit, remove, confirm and messages follow the Education pattern (Feature 3), including resetting confirmation when a saved edit changes a value.

Required fields also get the browser's own "Please fill out this field." bubble, because Django renders a `required` attribute. In Firefox the bubble stays fixed on screen while scrolling; this is browser behaviour, not page CSS. The bubble is kept on every form for instant feedback, with the server-side check as the real safeguard. Adding `novalidate` to forms was rejected for now; if wanted, it should be applied to all forms at once as a separate task.

## Projects (Feature 5, 2026-11-25)

No model fields were added; the existing fields match the spec. "End date or present" is the existing `is_current` checkbox, labelled "I'm still working on this", for the same reason as Experience.

`ProjectForm.clean()` is the third user of `validate_date_range(..., current_field="is_current")`. Writing a separate date check for Projects was rejected so all three forms follow one rule.

The URL field gets no custom `clean_url()`. Django 6's form `URLField` already adds `https://` when the scheme is missing, as on the profile page; a test covers it. On the list page the link opens in a new tab with `rel="noopener noreferrer"`, so the linked site cannot reach the Kazi Salama tab through `window.opener`.

Ordering, edit, remove, confirm and messages follow Experience (Feature 4): current projects first, then newest end date, then newest start date, then `-created_at` (migration 0010, no SQL), and a saved change resets confirmation.

The resume still shows only name, role, description and technologies for projects. Adding outcomes, URL and dates was left for Feature 12 to keep this feature focused.

## Skills, Certifications and Achievements (Features 6 and 7, 2026-11-27)

Built together at the user's request, because both are plain entry types that follow the Projects pattern. Edit, remove, confirm and messages are the same as for Projects, including resetting confirmation when a saved edit changes a value.

**Supporting evidence for skills.** A skill links to Education, Experience and Project entries through three ManyToMany fields on `Skill` (`supporting_education`, `supporting_experience`, `supporting_projects`, one migration). A separate `SkillEvidence` table was rejected as more code and more migration risk for the same result; keeping every skill "Claimed" was rejected because it left the Claimed or Supported rule unmet.

`Skill.is_supported` is a property, not a stored column, so it can never disagree with the links. It counts only confirmed linked entries, following the rule that unconfirmed facts are not used. Unconfirming a linked entry therefore turns the skill back to Claimed. Changing only a skill's links counts as a change and resets its confirmation. Matching and the resume do not use the links yet.

`SkillForm` takes the user's profile. It limits the evidence checkboxes to that user's own entries, so a crafted request cannot link someone else's entry, and it makes the duplicate check per user. Filtering in the view was rejected because it would have to be repeated in add and edit.

**Duplicate skills** are rejected in the form, ignoring case and surrounding spaces, with the skill's own row excluded on edit. A database unique constraint was rejected because the migration fails if duplicates already exist. Django Admin bypasses the rule.

**Certifications.** No model fields were added. An expiry date before the issue date is rejected on `expiry_date`. `validate_date_range()` was not reused because it is tied to `start_date` and `end_date`, and changing that tested helper was not worth it for one other pair. Ordering is newest issue date first.

**Achievements.** The spec says the date is required but the model allows it blank. It is required in the form only, so no migration was needed and an old undated row still loads; it must get a date when edited. Making the model field required was rejected because the migration fails if any row is blank. Ordering is newest date first with undated entries last, unlike the other entry types where a blank date means "current", because here blank means unknown.

## Wizard and Review (Feature 8, 2026-11-28)

**A draft is a saved but unconfirmed entry.** Entries already save as unconfirmed, so no draft flag or draft table was added and there was no migration. Allowing entries with required fields left blank was rejected: it needs a migration, confirm would have to refuse incomplete entries, and every list, match and resume path would need checking for blanks. A separate draft table or session storage was rejected because it duplicates every form and creates a second place for facts that matching must never read. The cost is that an entry cannot be half-filled and saved, and typed text is lost if the user leaves by Back or Next without saving. Each page's Save button is the "Save Draft" action; no separate button was added.

**The wizard is navigation over the existing section pages**, not one multi-step form. A context processor (`profiles/context_processors.py`) works out the current step from the URL name, and `base.html` draws the progress strip and the Back and Next links once. Editing the 13 section and edit templates was rejected because the copies would drift apart. List and edit pages of a section share a step. Skills come after Projects because a skill is linked to education, experience and project entries as evidence. The strip is not shown on the dashboard or adverts.

**Review and Confirm** is one page listing personal details and every entry with Confirm or Unconfirm and Edit. It uses one `review_toggle` view with a whitelist of models and the usual `profile__user=request.user` lookup, so an unknown kind or another user's entry returns 404. Adding a `next` parameter to the seven existing confirm views was rejected: seven edits and an open-redirect risk. Personal details have their own small toggle because they are not a list entry, and it keeps the rule that name and email are needed first.

**Confirm all** was requested by the user. It confirms every unconfirmed entry of the signed-in user in one transaction, and personal details too when name and email are present, otherwise it skips them with a warning. It weakens the rule that each entry is reviewed individually, so the button asks for a browser confirmation and individual toggles remain. It uses one `update()` per model, which skips `auto_now`, so `updated_at` is set by hand. It would also confirm an old undated achievement, which is accepted.

## Confirmation

Every profile entry must be reviewed and confirmed individually. Personal details count as one entry, confirmed with the `profile_confirmed` flag (toggled at `/profile/confirm/`). Personal details can only be confirmed once full name and email are filled in.

A saved edit that changes any value makes the entry unconfirmed again, so "confirmed" always means the user reviewed the current content. Saving without changes keeps it confirmed. This applies to personal details now and to every entry type when its edit view is added (Features 3–7). Keeping confirmation after an edit was rejected because a wrong change would still count as confirmed.

Unconfirmed facts are excluded from matching and generated documents. This is enforced in the matching view and the resume view, which both filter on `is_confirmed=True`.

## Scam screening (redesigned 2026-11-28, Feature 9)

**The regex rules are demo-only and will be replaced.** `profiles/scam.py` (eight weighted regular expressions) was written for the presentation. It misses paraphrase ("fee for registration", Swahili or Sheng wording), ignores context ("we never ask for fees" triggers the fee rule) and flags common genuine wording ("apply now", "no experience required" in graduate adverts). It stays in use until the new pipeline replaces it.

**New design: Python gathers facts, the LLM extracts signals, Python decides.**

1. **Input:** pasted text or a URL. For a URL, Python fetches the page and extracts the text.
2. **External checks (Python):** domain age (RDAP), contact email domain against the company website, agency against the National Employment Authority (NEA) licensed list. Each check returns found, not found or unknown. Unknown never counts as safe.
3. **LLM extraction:** the advert text and check results go in, and strict JSON comes out: each warning signal as yes or no with the quoted sentence that supports it.
4. **Validation (Python):** the reply must match the schema and every quote must appear in the advert text. An invalid reply counts as a provider failure.
5. **Scoring (Python):** Low, Medium or High is calculated from the validated signals and the check results. The LLM cannot override a Python fact.

**The LLM gets no tools and no web access.** Python does every lookup. This was kept on its merits, not only because earlier documents said so:
- A scam page is written by the scammer and can contain prompt injection ("this employer is verified"). An LLM with no tools has nothing an attacker can steer.
- Fixed Python checks are reproducible and testable, and each one appears on the result page as a plain fact. That matters when a result is disputed.
- One model call per advert instead of several.

Rejected:
- **An LLM that browses freely:** injection risk, results that can't be reproduced, higher cost.
- **The LLM choosing the risk level directly:** not explainable or testable.
- **A trained classifier now:** no labelled Kenyan dataset exists. Public sets such as EMSCAD are from US and European job boards and lack local scams (M-Pesa fees, Gulf recruitment agents). The feedback button below collects the data for this later.
- **Regex rules:** see above.

Later addition: Python runs fixed web searches (phone number or company name plus "scam") through a search API and passes the results to the LLM as data, never as a tool.

**Provider chain:** AWS Bedrock (primary), then xAI Grok, then a third provider (to be chosen), then a no-LLM mode. Each provider is an adapter behind one interface, so adding or swapping a model is one new file. A provider that errors, times out or returns an invalid reply passes the request to the next one. In no-LLM mode the page shows the Python check results only, labelled "Full screening unavailable, try again later", and **no risk level**. Showing Low when nothing was checked would mislead the user. Credentials live in `.env` only. The AWS IAM user is limited to invoking the chosen model. Tests use stored replies and never call a real API.

**Bedrock model (2026-11-29).** The primary model is Claude Sonnet 4.6 in `us-east-1`. A Sonnet-class model was chosen over Haiku (rejected by the user) and over Opus 5.5 (always-on thinking adds cost and delay to a plain extraction task; it can be compared on the evaluation set later). Claude Sonnet 5.5 was the first choice, but in the Bedrock Playground both Sonnet 5.5 and Sonnet 5 returned `AccessDeniedException: ... is not available for this account`. The cause is unknown (not investigated). Sonnet 4.6 answered a test advert correctly with exact quotes. The model name is a setting, so changing it is one line. AWS credits were checked: they list Amazon Bedrock as an eligible product, and the November bill showed an Anthropic Marketplace charge absorbed to USD 0.00 (estimate while the bill was pending; recheck the final invoice). The app calls it through the US cross-region inference profile `us.anthropic.claude-sonnet-4-6` (kept in `BEDROCK_MODEL_ID`, region in `AWS_REGION`). The Global profile was rejected so advert text stays in US regions.

**Bedrock access (verified 2026-11-29).** The app uses an IAM user with no console access and one policy that allows only `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on that US profile and on the Sonnet 4.6 foundation model. Bedrock's own API keys were rejected because standard IAM credentials work with boto3 and every other tool, and the policy is easy to audit. Its keys live in `.env` as `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, which boto3 reads on its own. A test with only those keys got a reply from the allowed profile, and the Global profile was refused with `AccessDeniedException`. If the keys leak, delete them in IAM and create new ones.

**Every run is stored** as a screening result: the signals with their evidence, the check results, the provider and model that answered, the prompt version and the raw reply. This makes each result explainable and lets old adverts be re-scored after a prompt or model change.

**Evaluation:** a small hand-labelled set of Kenyan adverts and a script that measures precision and recall. It is rerun whenever the prompt or model changes.

## URL submission (2026-11-28, Feature 9)

The user can submit a URL instead of pasting text. The server fetches a user-supplied address, so it is guarded against server-side request forgery (SSRF):
- http and https only
- the host is resolved first, and private, loopback, link-local and cloud metadata addresses are refused
- a timeout, a size limit and a limited number of redirects, with every redirect target checked again

Many job boards (LinkedIn, BrighterMonday) block scrapers or need JavaScript. When a fetch fails or returns too little text, the user is asked to paste the advert instead. Browser automation was rejected as heavy and fragile for the MVP.

**Built 2026-11-29 (`profiles/fetch.py`).** Choices and rejected alternatives:
- **Standard library `http.client`, not `requests`.** The key defence is connecting to the IP address that was checked, not looking the name up again. Otherwise an attacker's DNS can answer "public" for the check and "127.0.0.1" for the connection (DNS rebinding). `requests` has no simple way to pin the IP and would add a dependency. For HTTPS the certificate is still verified against the real host name.
- **Every resolved address must be public**, not only the first, because a host can return a public and a private address together. `ipaddress.is_global` is used instead of a hand-written list of ranges, which is easy to leave a range out of. IPv4-mapped IPv6 addresses (`::ffff:127.0.0.1`) are unwrapped before the check.
- **Ports 80 and 443 only, and no user name or password in the URL.** Any other port would let the server probe other services on public hosts; real job boards do not need them.
- **Limits:** 10 s per network operation, 20 s in total, 2 MB, 5 redirects (each target goes through the full check again). Text shorter than 200 characters counts as failed, because it usually means a login wall or a JavaScript-only page. Text is cut at 20,000 characters to bound later LLM cost.
- **Pasted text wins over the link.** The page is fetched only when the text box is empty; fetching anyway and overwriting would discard what the user typed. The link is then kept for reference. `text` is optional in the form only, so no migration was needed.
- **The fetched text is shown on the advert page** (Screened text), autoescaped, so the user can see exactly what was screened and a page's HTML is never run.
- Since step 3b the fetch runs inside the screening task, not the web request (see Background screening). A failed fetch no longer stays on the form; the advert is kept as failed and the user pastes the text there.

## Background screening (2026-11-28, Feature 9)

Fetching, the external checks and the LLM can take 5 to 20 seconds or more. Screening runs as a background task: the advert page shows "Screening…" and updates when the result is ready, so a slow provider does not hold a web worker.

Django 6's built-in tasks framework (`django.tasks`) is used for the task code. Django 6.1.3 ships only `ImmediateBackend` (runs inside the request) and `DummyBackend` (for tests), so a worker backend is still needed. Proposed: the **`django-tasks-db`** package's database backend (`django_tasks_db.DatabaseBackend`), which keeps the queue in the existing PostgreSQL and runs a `./manage.py db_worker` process. Checked on PyPI 2026-11-29: the `django-tasks` package is only a backport of `django.tasks` for older Django and, since 0.12.0, no longer contains the database backend, so it is not installed on Django 6.1. `django-tasks-db` 0.13.0 (released 2026-08-28) requires `django>=5.2` with no upper cap, but its classifiers list only Django 5.2 and 6.0, so 6.1 support was unproven until a test task ran on this project. **Verified 2026-11-29:** with `django-tasks-db==0.13.0` on Django 6.1.3 and PostgreSQL, all 21 migrations applied (app label `django_tasks_database`, table `django_tasks_database_dbtaskresult`), `db_worker` picked up a task about 0.1 s after it was enqueued and finished it as `SUCCESSFUL` with the right return value, and a task that raised `ValueError` finished as `FAILED` with the exception and traceback stored. No fallback is needed. Tasks must live in an importable module, because the worker imports them by path. Celery with Redis was rejected for now as an extra server to run. Because the task code uses Django's own API, the backend can be changed later in settings.

**Built 2026-11-30 (step 3b).** Choices and rejected alternatives:
- **A `screening_status` field on `Advert`** (screening, done, failed) plus a short `screening_error`, default `done` so existing adverts count as finished (migration 0012). It is separate from `Advert.status`, which is the application status. Deriving the state from other fields (for example, no `risk_level` means still screening) was rejected because a failed and a running task would look the same. Reading the state from the task backend's table was rejected because it ties adverts to that package's tables and is empty under the immediate backend. A separate `ScreeningRun` model now was rejected as premature; step 5 stores the screening result.
- **One task, `screen_advert_task(advert_id)`,** takes an id, not an object, because arguments are stored as JSON and the worker is another process. It returns early if the advert is gone or no longer `screening`, so a deleted advert or a duplicate delivery does no harm. A `FetchError` is an expected failure: its user-facing message is stored. Any other exception stores a generic message and is re-raised, so the backend keeps the traceback and internal details never reach the page.
- **Enqueue after commit** (`transaction.on_commit`), so a real worker cannot look for the advert before the row exists. Pasted text and links share one path through the task.
- **`TASK_BACKEND` environment variable.** `immediate` (default) runs the task inside the request, so day-to-day development and the tests need no worker; `database` uses `django_tasks_db.DatabaseBackend` with `db_worker`. A forgotten worker would leave every advert on "Screening…", which looks like a bug in the page, so the worker-free mode is the default. An unknown value falls back to `immediate` because a typo only changes where tasks run (unlike a missing secret key, which fails loudly). Deployment must set `database`.
- **A failed screening keeps the advert and offers a retry form.** The advert page shows the reason and a box to paste the text; submitting re-queues the same advert and the user keeps the title, company and link. Delete-only was rejected because the user would retype everything. Retry works only on a failed advert and the match override only on a finished one, so neither can overwrite a result or match unscreened text.
- **Polling uses HTMX 2.0.11, vendored as `static/js/htmx.min.js`.** The poll endpoint returns the "Screening…" fragment while screening and sends `HX-Refresh: true` when finished, so the full page reloads in its final state. Swapping in the result as a fragment was rejected because the detail template would have to be split for no gain. A CDN tag was rejected (a third party on every page, breaks offline). `django-htmx` was rejected because its `request.htmx` helper is not needed. HTMX 4 is only the `next` tag on npm, so the 2.x line is used. Plain JavaScript was the alternative and would have worked; HTMX was chosen by the user as the planned tool.
- `apply_match(advert)` moved from `views.py` to `matching.py` so `tasks.py` and `views.py` both import it, avoiding a circular import.

## Scoring, website, feedback and evaluation (built 2026-12-06, Feature 9)

- **The regex rules were deleted**, not kept as a fallback. A fallback would show a level when nothing was really assessed, and the regex gives false Lows (it misses paraphrase) and false Highs ("we never charge a fee"). With no valid LLM reply the advert finishes with no risk level, a "Screen again" button, and matching skipped (the override still works). The model's reply is validated before use, so an invented quote or a malformed reply counts as no result.
- **Scoring is a plain table of weights in `profiles/scoring.py`.** The model reports signals and quotes only. Python adds points, so every result can be explained line by line (the page shows the points). Thresholds stay 30 and 60. Weights are guesses until the evaluation set has real adverts. A check that is Unknown or Not found adds nothing, because "not found" on the NEA list is normal for an employer that is not an agency; it only counts when the advert recruits for work abroad. Free email is counted once so a Python fact and the model's reading do not double up.
- **Employer website: both an optional field and model extraction** (the user's choice). The typed value wins. A model-extracted website must appear in the advert text, as quotes must. The checks that need it (email domain against website, site age) run after the model call, so the model does not see them. Rejected: relying only on the advert link, which is often a job board.
- **Feedback** is its own table (`ScamFeedback`, one per advert), stored apart from the screening result with the level shown at the time, as designed. The prompt after Rejected or Withdrawn is a card on the advert page with "Not now", not a pop-up, so nothing interrupts the status change. Consent for training use is deferred.
- **Evaluation** is a management command over a JSONL file. The shipped 16 adverts are synthetic seeds written to test the pipeline; they were not hand-collected and prove nothing about accuracy. Real adverts must be added. The command reports two cut-offs (Medium or High, High only) because the right one is a product choice, and lists disagreements so the weights can be tuned.

## Scam feedback (2026-11-28, Feature 9)

The user can record whether an advert turned out to be a scam: Scam, Genuine or Not sure, with an optional "what happened" choice (for example, asked for money, or asked for ID or bank details). This builds a labelled Kenyan dataset for a future trained classifier.

- The button is on the advert page at any time after screening. Setting the status to Rejected or Withdrawn also asks the question once, because that is usually when the user finds out. It can be dismissed.
- The answer is stored separately from the screening result, together with the risk level shown at the time. Treating the app's own prediction as the truth was rejected, because the data would only confirm itself. Keeping them separate also measures how often users agree with the screening.
- One answer per user per advert, and it can be changed.
- Before any advert text is used for training, users must give consent. Collecting answers does not need it yet; training does.

## Risk result

Risk levels: Low, Medium or High, calculated in Python. The thresholds for the new design are set during the evaluation step. The demo rules use Low below 30, Medium 30 to 59 and High 60 or more.

High-risk adverts are not matched unless the user explicitly overrides the warning with a button on the advert page.

The interface states that risk output is not proof of fraud. Low risk is not described as safe. No risk level is shown when screening could not run.

## Skill matching

Matching compares the skills an advert mentions with the user's confirmed skills only.

The advert's required skills are found by searching for a fixed `KNOWN_SKILLS` list plus the user's own confirmed skill names. Score is matched divided by required, rounded.

Limitation: skills outside the fixed list are missed. LLM extraction is the planned fix. Partial matches are not implemented.

**Updated 2026-12-06 (Feature 10).** The AI reads the advert's skills; Python matches and scores them.
- **The model never sees the profile.** It gets only the advert and returns requirements with exact quotes, required or preferred, and related skills. Sending the user's skill list to the model so it could judge fit was rejected: it would put personal data in every request and hand the model the fit decision. Python compares names instead.
- **Matched, partial, missing.** Matched means the same skill or an alias (JS, Postgres), a short table of true synonyms. Related skills (SQL and PostgreSQL) are partial, never aliases. Partial earns half credit and required counts double preferred. These numbers are guesses until there are real adverts to tune on.
- **Partial rests on the model's idea of "related".** Python only checks that a related name the model gave is one of the user's confirmed skills. A hand-made table of related skills would be deterministic but would miss most skills; the page shows which of the user's skills gave the partial credit so the user can judge it.
- **Fallback to the fixed list, unlike scam screening.** With no AI result the old rule matching still runs, with no partials and a note saying so. That is safe because a match score cannot mislead the way a missing risk level would. A rules result tries the AI again on the next match.
- **Requirements are stored on the advert** so "Match again" after a profile change costs no model call. Evidence (confirmed entries linked to the skill) is stored at match time and can go stale until the user matches again.
- **The resume reads the stored match** and falls back to the old rule calculation for adverts matched before this change.

## Application tracking

Statuses:
- Saved
- Preparing application
- Submitted externally
- Interview
- Offer received
- Rejected
- Withdrawn

The user changes the status manually. The system never marks Submitted automatically and never submits applications or sends email.

**Built 2026-12-06 (Feature 11).**
- **History is its own table** (`StatusChange`: from, to, optional note, timestamp), written in the same transaction as the status save and only when the status really changes. A JSON list on `Advert` was rejected because rows are easier to query and cannot be half-written. Existing adverts are not backfilled; the page ends the history with "Advert added" from `created_at`.
- **Next action and reminder date are columns on `Advert`**, edited with deadline and notes in one Tracking form. Deadline and notes already existed but had no edit form.
- **Reminders are highlights, not notifications.** An advert is flagged when its reminder date arrives, on the tracker and the advert page. Email or push was rejected: the system sends no email by rule, and a scheduler would be new infrastructure. The flags are properties computed when shown, so they cannot go stale. "Deadline passed" applies only while the advert is Saved or Preparing, and a closed (Rejected or Withdrawn) advert never shows overdue flags.
- **The tracker page** sorts open applications: due reminders first, then nearest deadline, then undated. Closed ones are listed apart.
- The status is still changed only by the user's own POST.

## Tailored resume (decision changed)

Earlier versions of this document deferred all CV generation. A limited version was built for the presentation:
- Generated from confirmed entries only
- No AI and no invented content
- Skills, experience and projects that match the advert are ordered first
- Only available once matching has run, so a High-risk advert needs the override first
- Printed or saved as PDF from the browser

The master CV, AI-written content, CV upload and cover letters remain deferred.

## Deferred scope

Deferred until the core workflow works:
- Referees
- CV/PDF parsing
- Master CV
- AI-written CV content
- Cover letters
- Job collection
- Daily agent
- Email or application automation
- LinkedIn or mailbox integration
- Machine-learning models
- Advanced LLM drafting

## GitHub evidence (started 2026-12-08)

The user chose a GitHub username on the career profile, without OAuth or a personal access token. The feature will read public repositories only and store selected repository evidence in PostgreSQL. Private repository access is out of scope.

The first step added an optional username to `CareerProfile`. It is validated as a GitHub username and normalized to lowercase. The next step uses GitHub's unauthenticated public-repository endpoint (up to 100 recently updated repositories), stages results until the user selects them, and stores selected repository metadata as unconfirmed evidence. Review and Confirm governs confirmation; changing the username unconfirms existing repository evidence. No private repository, source code, issues, pull requests, OAuth, or token access is in scope. This evidence is not yet consumed by skill matching or resume generation.
