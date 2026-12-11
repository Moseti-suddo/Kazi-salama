# Kazi Salama — Project Context

## 1. Project

Kazi Salama is a final-year web application for Kenyan graduates and final-year students.

It should provide:

- A structured, reusable career profile
- Job-advert submission
- Scam-risk screening
- Skill matching and gap analysis
- Application tracking
- Later master-CV and tailored-CV generation (a limited deterministic tailored resume already exists)

The system must not:

- Submit applications automatically
- Send emails automatically
- Read a user's mailbox
- Claim that an employer is definitely fraudulent
- Invent career facts
- Use unconfirmed facts for matching or generated documents

## 2. Working Style

The user wants guided, educational help.

- Explain every step and why alternatives were rejected.
- Give exact commands or code.
- Let the user perform setup and coding.
- Do not make project changes automatically.
- Ask before automated changes.
- Wait for output when diagnosing a problem.
- Continue one focused step at a time.
- Use the project documentation as the source of truth.

During the rush before the presentation the user asked for fast, multi-step code drops. Return to one step at a time after the presentation.

## 3. MVP Workflow

1. Register and sign in.
2. Create a career profile in a guided wizard.
3. Save incomplete information as a draft.
4. Review and confirm profile entries individually.
5. Submit an advert by pasting text or providing a URL.
6. Screen the advert for scam-risk indicators.
7. Display a Low, Medium or High risk result.
8. High-risk adverts do not proceed to matching unless the user explicitly overrides.
9. Compare confirmed profile skills with advert requirements.
10. Display matched, missing and partially matched skills.
11. Display a match score, explanation and supporting profile evidence.
12. Save the advert.
13. Track the application externally.
14. Record status, deadlines, notes and next actions.

Built so far: step 1, step 2 (as section pages with a progress strip, Back and Next, not a single wizard form), step 3 (a saved but unconfirmed entry is the draft; no separate Save Draft), steps 4 (for personal details, Education, Experience, Projects, Skills, Certifications, Achievements, plus a Review and Confirm page with Confirm all), 5 (pasted text only), 6, 7, 8, 9, 10 (matched and missing only), 11 (score and explanation, no supporting evidence), 12, 13, and part of 14 (status and deadline).

Edit and remove exist for personal details (edit only), Education, Experience, Projects, Skills, Certifications and Achievements.

URL submission is built (`profiles/fetch.py`, SSRF-guarded; an advert can be submitted by link or by pasted text).

Not built: a separate Save Draft button or incomplete entries, partial matches, supporting profile evidence in match results (skills can be linked to supporting entries, but matching does not use the links yet), notes form, next action, reminder date, status history.

## 4. Career Profile Sections

### Personal details

Required:

- Full name
- Email

Optional:

- Phone number
- Location
- Professional summary
- Portfolio or LinkedIn link

### Education

Required:

- Institution
- Qualification
- Field of study

Optional:

- Start date
- End date or expected completion
- Coursework or description

### Experience

Required:

- Organisation
- Role title
- Experience type
- Responsibilities and achievements

Optional:

- Location or remote status
- Start date
- End date or present
- Technologies or skills used

### Projects

Required:

- Project name
- Description
- User's role or contribution
- Technologies and tools

Optional:

- Results or achievements
- Start date
- End date or present
- Repository, demo or project URL

### Skills

Required:

- Skill name
- Category

Optional:

- Self-assessed proficiency
- Supporting profile-entry links
- Notes

Each skill should be one of:

- Claimed: entered without supporting profile evidence
- Supported: linked to education, experience or projects

Supported means the profile contains evidence, not that the user is an expert.

Built: a skill links to Education, Experience and Project entries through three ManyToMany fields. It shows Supported only while at least one linked entry is confirmed, otherwise Claimed.

### Certifications and courses

Required:

- Name
- Provider
- Issue or completion date

Optional:

- Expiry date
- Verification URL
- Description or topics

### Achievements and awards

Required:

- Title
- Issuing organisation
- Date

Optional:

- Description
- Evidence URL

## 5. Profile Behavior

- Use a multi-step wizard. (Built as a progress strip over the section pages; see DECISIONS.md.)
- Include Next, Back and Save Draft controls. (Next and Back built; each page's Save button saves an unconfirmed draft.)
- Allow incomplete drafts. (Only whole entries; required fields cannot be left blank.)
- Use a final Review and Confirm screen. (Built at `/profile/review/`, with Confirm all.)
- Confirm entries individually.
- Allow edit, remove and confirm actions.
- Exclude unconfirmed entries from matching.
- Keep the main profile separate from tailored application data.

## 6. Scam and Matching Behavior

The MVP uses a hybrid approach:

- LLM: structured extraction of scam signals and advert skill requirements (built in `profiles/llm.py` and `profiles/skill_extraction.py`)
- Python scoring: scam-risk calculation from the validated signals and checks (built, `profiles/scoring.py`)
- Python scoring: skill match and missing skill calculation (built, `profiles/matching.py`)

The LLM must not:

- Make the final scam-risk decision
- Make the final fit decision
- Receive tools or database access
- Return free-form output that is directly accepted as a result

Scam output:

- Low, Medium or High
- Detected indicators
- Plain-language explanation
- Recommendation
- Disclaimer that this is not proof of fraud

Match output:

- Matched skills
- Partially matched skills
- Missing skills
- Match score
- Calculation explanation
- Supporting evidence from confirmed linked profile entries

Current thresholds: Low below 30, Medium 30 to 59, High 60 or more. Weights are starting values, not validated against real adverts.
Feature 10 implements matched, partial and missing results plus confirmed supporting evidence. Evidence is stored with the match and may be stale until the user matches again. Browser verification and tuning against real adverts remain open.

## 7. Application Tracker

Statuses:

- Saved
- Preparing application
- Submitted externally
- Interview
- Offer received
- Rejected
- Withdrawn

Store:

- Deadline
- Status history with timestamps
- Notes
- Next action
- Reminder date

The system never marks an application as submitted unless the user confirms it.

Built (Feature 11): status with a timestamped history and optional note (`StatusChange`), deadline, notes, next action and reminder date on the Advert record, and a tracker page at `/tracker/`. Reminders are highlights only; nothing is sent.

## 8. Technology Decisions

- Language: Python 3.14 (3.14.10 seen on the development machine; earlier notes said 3.14.8)
- Web framework: Django 6.1.3 (pinned in requirements.txt; the venv must be active, because system Django 5.2.17 was used by mistake once)
- Database: PostgreSQL 18.6
- PostgreSQL Python driver: psycopg 3.3.9
- Frontend: Django templates with plain CSS in `templates/base.html`
- Styling: Tailwind CSS, to be added later
- Interactivity: HTMX 2.0.11, vendored in `static/js/htmx.min.js`, used only for the advert screening poll so far
- Background tasks: Django `django.tasks` with the `TASK_BACKEND` environment variable (`immediate` by default; `database` uses `django-tasks-db` and `python manage.py db_worker`)
- Node.js: 24.21.0
- npm: 12.2.0
- Git: 2.53.0
- Project timezone: Africa/Nairobi
- Architecture: Django modular monolith

Django was selected because it provides authentication, forms, validation, templates and ORM support in one framework. It avoids the extra complexity of separate React and API projects during the MVP.

PostgreSQL was selected for structured relationships, foreign keys and application-history records.

Tailwind and HTMX will be added after core Django structure is working.

## 9. Current Environment

Project folder: `/home/mosetea/Projects/kazi-salama`

Virtual environment: `/home/mosetea/Projects/kazi-salama/.venv`

Activate it with:

```bash
cd ~/Projects/kazi-salama
source .venv/bin/activate
```

Secret key: Django reads `DJANGO_SECRET_KEY` from the environment. It is stored in `.env` in the project root (gitignored, never commit it) and loaded by a block at the end of `.venv/bin/activate`. That block is not in git, so it must be re-added if the venv is recreated. If Django fails with `KeyError: 'DJANGO_SECRET_KEY'`, see Known issues in PROJECT_STATUS.md for the fix.

PostgreSQL database:

- Database: `kazi_salama`
- Local role: `mosetea`
- Authentication: local Unix socket

Running the tests may need the role to create a test database:

```bash
sudo -u postgres psql -c "ALTER ROLE mosetea CREATEDB;"
```

Django files:

- `config/settings.py`
- `config/urls.py`
- `config/asgi.py`
- `config/wsgi.py`
- `manage.py`
- `requirements.txt`
- `.gitignore`

Accounts app files:

- `accounts/forms.py` (`clean_unique_email`, `RegisterForm`, `AccountEmailForm`), `views.py` (`register`), `urls.py`, `tests.py` (10 tests)
- `templates/registration/register.html`

Profiles app files:

- `profiles/models.py`, `forms.py`, `views.py`, `urls.py`, `admin.py`
- `profiles/context_processors.py` (`wizard`: progress strip, Back and Next)
- `profiles/test_screening.py` (77 tests for checks, model replies, scoring, feedback, evaluation)
- `profiles/matching.py` (skill matching)
- `profiles/fetch.py` (SSRF-guarded fetching of an advert page and text extraction)
- `profiles/tasks.py` (`screen_advert_task`: fetch if needed, run checks, ask the model for signals, score, match, store the result)
- `profiles/checks.py` (RDAP domain age, contact email, NEA licence, email versus website), `profiles/llm.py` (prompt, strict JSON validation, Bedrock provider chain), `profiles/scoring.py` (weights, Low/Medium/High), `profiles/skill_extraction.py` (AI-read advert skills), `profiles/matching.py` (matched, partial, missing, evidence), `profiles/management/commands/evaluate_screening.py`, `evaluation/` (synthetic seed adverts)
- `profiles/tests.py` (223 tests when written; 307 across the project on 2026-12-06: 5 scam/matching, 17 profile page, 20 education page, 23 experience page, 25 project page, 24 skill page, 17 certification page, 15 achievement page, 12 resume page, 5 certification expiry, 21 wizard and review, 18 fetch guard, 4 advert URL submit, 8 screening task, 9 advert screening page; 233 with the 10 accounts tests)
- `profiles/migrations/0001` to `0011` (0008, 0009 and 0010 change Education, Experience and Project ordering only and run no SQL; 0011 adds the three skill-evidence join tables and sets Certification and Achievement ordering)

Templates (Django searches both folders: `DIRS` and `APP_DIRS`):

- `templates/base.html`
- `templates/registration/login.html`
- `templates/profiles/profile_edit.html`, `dashboard.html`, `education_list.html`, `education_edit.html`, `skill_list.html`, `skill_edit.html`, `experience_list.html`, `experience_edit.html`, `project_list.html`, `project_edit.html`, `certification_list.html`, `certification_edit.html`, `achievement_list.html`, `achievement_edit.html`, `profile_review.html`
- `templates/profiles/advert_list.html`, `advert_detail.html`, `resume.html`
- All templates now live under `templates/`. `profile_edit.html` was moved there from `profiles/templates/profiles/` in Feature 2.
- `base.html` shows Django messages (success, info, warning, error) above every page's content.

Django settings currently configure:

- PostgreSQL backend
- Database name `kazi_salama`
- Local user `mosetea`
- Timezone `Africa/Nairobi`
- `LOGIN_REDIRECT_URL = "profile_edit"`, `LOGOUT_REDIRECT_URL = "login"`

Django dependencies in `requirements.txt`:

```
Django==6.1.3
psycopg[binary]==3.3.9
```

## 10. Setup Completed

- Created project folder
- Created `.venv`
- Installed Django
- Installed psycopg
- Started PostgreSQL
- Created PostgreSQL role `mosetea`
- Created database `kazi_salama`
- Created Django project
- Refreshed PostgreSQL collation versions
- Ran Django system check successfully
- Applied Django built-in migrations successfully
- Added requirements and .gitignore
- Confirmed Django returned HTTP 200 locally
- Configured Django to use PostgreSQL
- Created private GitHub repository: https://github.com/Moseti-suddo/Kazi-salama.git
- Created and registered the Django `profiles` app
- Created the `CareerProfile` model
- Applied migration `profiles.0001_initial`
- Verified PostgreSQL table `profiles_careerprofile`
- Registered `CareerProfile` in Django Admin
- Committed checkpoint `e3356ac`
- Pushed the checkpoint to GitHub
- Created and applied migrations for all basic profile models
- Built login, profile, education, skills and experience pages with confirm toggles
- Built the shared layout and dashboard
- Built the advert model, scam rules, matching, advert pages and status tracking
- Built the tailored resume page

## 11. Current Position

The Django environment is working and the core demo flow runs: confirm skills, paste an advert, see the scam-risk result and indicators, see the skill match against confirmed skills only, update the application status, and generate a tailored resume.

CareerProfile contains:

- One-to-one ownership by Django's built-in User
- Full name
- Phone number
- Location
- Professional summary
- Portfolio URL
- Whole-profile confirmation state
- Creation and update timestamps

Email is not a CareerProfile field. It stays on the Django user, is edited on `/profile/` (required, lowercased, unique ignoring case), and is what the resume reads.

Database tables:

- `profiles_careerprofile`
- `profiles_education`
- `profiles_experience`
- `profiles_project`
- `profiles_skill`
- `profiles_certification`
- `profiles_achievement`
- `profiles_advert`

Working browser routes:

- `/accounts/register/` — create an account (signed in automatically, then `/profile/`)
- `/accounts/login/` — sign in
- `/` — dashboard
- `/profile/` — create and edit personal details (CareerProfile plus account email)
- `/profile/github/` — fetch public repositories, select saved evidence, and remove saved items (browser verification pending)
- `/profile/github/fetch/` — POST, fetch up to 100 recently updated public repositories without authentication
- `/profile/github/save/` — POST, persist selected repositories as unconfirmed evidence
- `/profile/github/<id>/delete/` — POST, remove saved evidence
- `/profile/confirm/` — POST, confirm or unconfirm personal details
- `/profile/education/` — list, add and confirm education
- `/profile/education/<id>/edit/` — edit an education entry (a change makes it unconfirmed)
- `/profile/education/<id>/delete/` — POST, remove an education entry
- `/profile/skills/` — list, add and confirm skills
- `/profile/skills/<id>/edit/` — edit a skill and its supporting links (a change makes it unconfirmed)
- `/profile/skills/<id>/delete/` — POST, remove a skill
- `/profile/certifications/` — list, add and confirm certifications; `<id>/confirm/`, `<id>/edit/`, `<id>/delete/` as for projects
- `/profile/achievements/` — list, add and confirm achievements; `<id>/confirm/`, `<id>/edit/`, `<id>/delete/` as for projects
- `/profile/experience/` — list, add and confirm experience
- `/profile/experience/<id>/edit/` — edit an experience entry (a change makes it unconfirmed)
- `/profile/experience/<id>/delete/` — POST, remove an experience entry
- `/profile/projects/` — list, add and confirm projects
- `/profile/projects/<id>/edit/` — edit a project (a change makes it unconfirmed)
- `/profile/projects/<id>/delete/` — POST, remove a project
- `/profile/review/` — Review and Confirm page (last wizard step)
- `/profile/review/<kind>/<id>/toggle/` — POST, confirm or unconfirm one entry (including GitHub repository evidence)
- `/profile/review/personal/toggle/` — POST, confirm or unconfirm personal details
- `/profile/review/confirm-all/` — POST, confirm everything pending
- `/adverts/` — list adverts and screen a new one
- `/adverts/<id>/` — risk result, match result, status update, resume link, delete
- `/adverts/<id>/screening/` — poll endpoint (HTMX): "Screening…" fragment, or a page refresh once finished
- `/adverts/<id>/retry/` — POST, paste text to re-screen a failed advert
- `/adverts/<id>/override/` — POST, match a High-risk advert anyway
- `/adverts/<id>/status/` — POST, update application status (records history)
- `/adverts/<id>/tracker/` — POST, save deadline, next action, reminder date and notes
- `/tracker/` — applications by what needs attention first
- `/adverts/<id>/delete/` — POST, delete advert
- `/adverts/<id>/resume/` — tailored resume (only after matching)

Provided but not yet verified in the browser: delete advert, sidebar restyle and dark mode, resume page.


The next implementation step is in PROJECT_STATUS.md.

## 12. Deferred Features

Do not begin these features until the core MVP works:

- Referees
- CV/PDF upload
- CV text extraction
- Master CV
- AI-written or LLM-drafted CV content
- Cover-letter generation
- Application email drafting
- Automated job collection
- Daily job agent
- LinkedIn integration
- Mailbox integration
- Automatic job submission
- WhatsApp integration
- Scikit-learn models
- Advanced LLM chat or drafting
- External cloud deployment

GitHub evidence is in progress. The saved username is used only for unauthenticated public-repository lookup; up to 100 recent repositories are staged in the session, and only user-selected repository metadata is persisted as unconfirmed `GitHubRepositoryEvidence`. Records can be confirmed in Review and Confirm, but are not yet used by matching or the resume. No OAuth, password, token, source code, issue, pull-request, or private-repository access is used. User applied migration `0018_githubrepositoryevidence` on 2026-12-09; browser verification is pending.

The deterministic tailored resume (confirmed entries only, no AI) was built early for the presentation. See DECISIONS.md.

## 13. Documentation Files

- Chapters 4 and 5 PDF: `/home/mosetea/Downloads/Kazi_Salama_Chapters_4_5.pdf`
- Editable Chapters 4 and 5 Word document: `/home/mosetea/Downloads/Kazi_Salama_Chapters_4_5.docx`
- Chapters 4 and 5 HTML source: `/home/mosetea/Downloads/Kazi_Salama_Chapters_4_5.html`
- Task 2 profile PDF: `/home/mosetea/Downloads/Kazi_Salama_Task_2_Career_Profile.pdf`
- Supplied project guidelines: `/home/mosetea/Downloads/Undergraduate Project Paper Guidelines March 20172.pdf`

## 14. PostgreSQL Troubleshooting

If Django reports that PostgreSQL socket `/var/run/postgresql/.s.PGSQL.5432` is unavailable:

```bash
sudo systemctl start postgresql
systemctl is-active postgresql
psql -d kazi_salama -c 'SELECT current_database(), current_user;'
```

## 15. Instructions for the Next AI

Before answering or changing files:

1. Read this entire document.
2. Preserve the established MVP scope and technology stack.
3. Follow the user's request to perform setup and coding themselves.
4. Explain concepts and choices clearly.
5. Give commands or code one step at a time.
6. Do not make changes automatically.
7. Ask before using tools or automation.
8. Update `PROJECT_STATUS.md` after meaningful progress.
9. Never store passwords, API keys or personal data in project documentation.
10. Do not claim a feature works until the user has shown its output. Check the "not yet verified" list in PROJECT_STATUS.md first.
11. Check that the virtual environment is active before any Django command.
