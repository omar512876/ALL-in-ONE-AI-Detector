# ALL in ONE AI-detector

## Description

This is a small web app I built with Python and Flask. You paste a piece of text, and it tells you how likely it is that the text was written by an AI. It does this with two different detectors and shows you a separate score from each one, for example "72% likely AI". The score is green when it's low, orange in the middle and red when it's high.

## The two detectors

**Perplexity (GPT-2).** Perplexity is basically a measure of how surprised a language model is by a text. Text written by an AI is usually very predictable for a language model, so its perplexity is low. Human writing is messier and less predictable, so the perplexity is higher.
In my code I give the text to GPT-2, get the average loss, and turn it into perplexity with `exp(loss)`. Then I convert it to a score from 0 to 100: a perplexity of 15 or lower gives 100, 80 or higher gives 0, and anything in between is scaled in a straight line.
 I chose those two numbers by hand, so this score is more of a rough indicator than something precise.

**DistilBERT classifier.** The second detector is a DistilBERT model that was already trained to tell AI text from human text (on Hugging Face). The probability of the "AI" class times 100 is the score.

## Files

**app.py** has the Flask routes. `/` is the home page. `/analyze` shows the form with GET, and with POST it checks the input, runs every detector and shows the results.
The detectors are created once when the app starts and put in a list, so adding a third detector would only mean adding it to that list.

**helpers.py** has the `apology()` function that shows an error page with a message and a status code. I took the idea from the Finance problem set.

**detectors/base.py** has a `Detector` base class, so every detector gives back its result in the same format (name, source, score, error). It has three methods:
- `analyze()` is empty on purpose. Each detector has to replace it, and if one doesn't, it raises `NotImplementedError` so I notice right away.
- `result()` builds the result dictionary.
- `safe_analyze()` runs `analyze()` inside a try/except. If one detector fails, the page still works and just says that detector is unavailable, so the user still gets the other score.

I did it this way because the two detectors are very different inside, but the results page shouldn't have to care about that.

**detectors/perplexity.py** is the GPT-2 detector. It cuts the text at 512 tokens and refuses anything under 20 tokens, because a score from a few words wouldn't mean anything.

**detectors/bert_classifier.py** is the DistilBERT detector. It downloads the model's config file to get the max length, the temperature and the label mapping, so I didn't have to hard-code those values. It also uses the 20 token minimum.

**templates/** `layout.html` has the header and footer and the other pages extend it. `results.html` loops over the results, so a new detector shows up on its own  . `apology.html` has `role="alert"` so a screen reader reads the error out immediately.

**static/styles.css** is a small stylesheet I wrote with a little help of AI(claude). It uses CSS variables for the colors, works on small screens, and keeps a visible outline on focused elements for keyboard users.

## How to run it

1. create and activate a virtual environment (Optional) .
2. Install the requirements: `pip install -r requirements.txt`
3. Generate a strong Flask secret with `python -c "import secrets; print(secrets.token_hex(32))"`.
4. Generate a Fernet key with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
5. Copy `.env.example` to `.env` and set the generated `SECRET_KEY`, `DETECTOR_SECRET_KEY`, `DATABASE_URL`, `SUPABASE_URL`, `APP_BASE_URL`, `SUPABASE_AUTH_REDIRECT_URL`, and either `SUPABASE_ANON_KEY` or `SUPABASE_PUBLISHABLE_KEY`. The app rejects a missing or invalid detector key, rejects Flask secrets shorter than 32 bytes, and runs with debug disabled.
6. From the project folder, run `flask --app app run` and open the link.

## Authentication

Registration, login, and password reset use Supabase Auth's email/password API with the project URL and a public anon/publishable key. Get both from the Supabase project's API settings. Set `APP_BASE_URL` to this app's origin: use `http://127.0.0.1:5000` for local development, or the public HTTPS origin when deployed. Add both the password-reset callback URL (`APP_BASE_URL/password-reset`) and `SUPABASE_AUTH_REDIRECT_URL` to the Supabase redirect allowlist. For confirmation emails, set `SUPABASE_AUTH_REDIRECT_URL` to the desired login URL. The example environment file is configured for local development; replace both values with your public HTTPS URLs when deploying.

In Supabase's Reset Password email template, link directly to the token-hash callback: `<a href="{{ .RedirectTo }}?token_hash={{ .TokenHash }}&amp;type=recovery">Reset password</a>`. The app verifies the one-time token and updates the password server-side; the temporary access token is never stored in the browser session.

Account deletion uses Supabase's Auth Admin API. Configure `SUPABASE_SERVICE_ROLE_KEY` as a server-side deployment secret to enable it. This key is optional for other features, must never be committed or exposed to the browser, and must only be available to the Flask server. Without it, account deletion returns an explicit configuration error.

Enable **Confirm email** in the Supabase project's Auth settings before allowing registrations. The app does not create a session unless Supabase returns an email-confirmed timestamp for the authenticated user. Keep confirmation enabled in Supabase; the application cannot change that project-level setting.

Set `SUPABASE_AUTH_REDIRECT_URL` to the public login page where users should land after confirming (for example, `https://your-domain.example/login`). Add that exact URL to **Authentication → URL Configuration → Redirect URLs** in Supabase, and set the **Site URL** to your public app URL instead of localhost. The signup request passes the configured redirect to Supabase, so confirmation emails no longer use the project's localhost fallback. For local development, use a localhost URL that is also allowlisted in Supabase.

The existing `teachers.id` remains the bigint referenced by `classrooms.teacher_id`. Add a nullable unique UUID column for the Supabase identity before deploying this version:

```sql
ALTER TABLE teachers ADD COLUMN IF NOT EXISTS supabase_user_id UUID;
CREATE UNIQUE INDEX IF NOT EXISTS teachers_supabase_user_id_key
    ON teachers (supabase_user_id);
```

The app links profiles only by `supabase_user_id`, never by email. Before deploying, have an administrator verify each existing teacher's Supabase account and confirmed email, then link that account to the intended existing teacher row using its UUID from Supabase Auth:

```sql
UPDATE teachers
SET supabase_user_id = '<verified-supabase-user-uuid>'
WHERE id = <existing-teacher-id> AND supabase_user_id IS NULL;
```

Do not bulk-link legacy profiles by matching email. Existing accounts created with the old local password flow do not automatically exist in Supabase Auth, and their password hashes are not migrated. Verify and link each account through the controlled migration above; otherwise, create a new teacher profile only when no legacy profile conflicts with its email. The legacy `teachers.password_hash` column remains required by the existing schema but is no longer used for authentication; new profiles receive a non-password marker, while existing hashes are left unchanged.

Profile settings are available at `/profile`. Password-reset email and account deletion actions are CSRF-protected POSTs. Deletion requires explicit confirmation, removes the Supabase Auth user, and then removes the teacher's local students, classrooms, and teacher profile. Logging out is also a CSRF-protected POST.

### Student data and photos

The app stores student names and confirmed assignment text in the configured database. Assignment images are validated and processed by the locally installed Tesseract OCR engine using request-scoped temporary data; they are not saved to the database or a persistent storage service. Request upload streams are closed after OCR, including when processing fails. Only page text is temporarily stored while the teacher reviews it; after confirmation, that page-level staging data is removed and the single confirmed transcript is retained with the detection results. No third-party OCR service receives student work. Review applicable student-data protection requirements before collecting children's work.

### Custom detector APIs

Apply `migrations/002_api_detectors.sql` after the `teachers` table and `001_assignments.sql`. This API migration is separate from `002_temporary_ocr.sql`; both files have the `002_` prefix and can be applied independently. It creates teacher-owned tables with row-level security enabled and a database trigger that enforces the five-detector limit.

Set `DETECTOR_SECRET_KEY` in `.env` to the URL-safe Fernet key generated above. Authentication values are encrypted before storage and are never shown in the settings pages. If the key is rotated, previously saved values cannot be decrypted; edit each affected detector and re-enter its key. The app displays this state without failing to start.

Open **Your detectors** to save an HTTPS endpoint, authentication method, request format, text-field name, optional static JSON fields, response score path, score scale, and whether to invert the score. A path such as `result.ai_probability` reads nested JSON keys; `scores[0].ai` reads the first array item. Paths accept keys and numeric array indexes only. Scores are validated and converted to 0-100.

Custom APIs are not called unless selected on **Quick check**. Selection is unchecked by default; each selected API receives one request with at most its configured first `max_chars` characters. Built-in detectors remain chunked and determine the overall verdict whenever they return a usable score. Custom results are shown separately and do not affect that verdict unless all built-in detectors fail to score.

On **New assignment**, teachers can also opt in to enabled custom detectors. The selection applies to that assignment's confirmed submissions; leaving every option unchecked sends no assignment text to a custom API. Disabling a detector prevents later assignment analysis from calling it. Each stored submission result snapshots the detector name and API host, so past reports remain understandable after its settings are changed or it is deleted.

**Privacy:** text is sent to the configured API host whenever a teacher tests a connection or selects that detector for Quick check or an assignment. The settings, Quick check, and assignment pages show the destination host and remind teachers not to send student work unless their school allows it. The connection test sends a fixed, non-student 200-word sample.

The HTTP client accepts HTTPS on port 443, validates DNS answers and connects to the validated IP while retaining the original host and TLS SNI. It blocks private/reserved destinations, Supabase and database hosts, credentials in URLs, and redirects; proxy environment variables are ignored. `ALLOW_INSECURE_DETECTOR_URLS=1` permits HTTP and nonstandard ports only for `localhost` during local development. Responses are limited to 1 MB, requests time out after at most 30 seconds, and a process-local sliding-window limit allows 10 test/analyze API calls per teacher per minute. This counter resets on restart and applies separately in each application worker.

Run the API migration on every deployment before enabling this feature. The migration is idempotent and can be run again safely.

The first time you start it, it downloads GPT-2 and DistilBERT from Hugging Face. That takes a few minutes and a few hundred MB, so you need internet for the first run. After that it uses the cached files. It also takes a few seconds to start because both models are loaded into memory.

## Quick check and assignments

**Quick check** (`/analyze`) is a free, standalone check for any passage. It is not tied to a classroom or a student, and nothing you paste is saved.

**Assignments** (`/assignments`) are for checking a whole class's work:

1. Give the assignment a title, choose the classrooms, and optionally select enabled custom detectors. Only selected APIs receive each student's confirmed transcript.
2. Upload or take JPEG, PNG, or WebP photos (up to 5 MB each), or type or paste the text. Images are OCR-processed immediately and then discarded.
3. Review the extracted text in upload order. Correct mistakes, remove or replace pages as needed, and confirm the transcript.
4. Press *Analyze* to run the built-ins and selected APIs; each custom API gets one capped request per submission.
5. Read the class report (overall result, who is worth a closer look, a table per classroom) and open any student for details, their other assignments, and the text that was analyzed. If OCR misread something, fix the text and re-analyze.

Results are shown as bands (*Nothing stood out*, *Inconclusive*, *Worth a closer look*) with a confidence level, not as a probability. Confidence goes down for short text, for detectors that disagree, for text that does not look like English, and for photos that were hard to read.

Long texts are checked in chunks (up to about 12,000 characters) instead of only the first 512 tokens.

**Where the data goes.** The app does not create photo files or image records. It stores OCR text temporarily by page for review, then retains only the confirmed transcript, confidence supplied by Tesseract (when available), and existing detector results. Database migrations must be applied before deploying this version; on startup, the app also removes legacy app-generated JPEGs under `instance/uploads/`.

### OCR installation

`pytesseract` is installed by `requirements.txt`; the Tesseract executable and English language data must also be installed on the application host. On Debian/Ubuntu hosts, install `tesseract-ocr` (and the relevant `tesseract-ocr-<language>` package for additional languages). On Windows, install Tesseract and make sure `tesseract.exe` is on `PATH`. For Azure, include the executable and language data in the app image or deployment setup; no OCR artifacts are written to persistent local paths. `OCR_LANG` selects Tesseract languages and defaults to `eng`.

For an existing deployment, run `migrations/002_temporary_ocr.sql` after `001_assignments.sql` and before serving requests with this release. The migration removes old page filename references and unconfirmed photo submissions; application startup deletes legacy random-name JPEG files from its old `instance/uploads/` tree.

## Limitations

AI detection is not reliable, and I don't want to pretend this project fixes that.

- Very long texts are cut after about 12,000 characters.
- Both detectors were built for English. Text in other languages is flagged as low confidence.
- OCR works well on printed or typed pages and poorly on handwriting. Always check the text it read.
- Analysis runs inside the web request, so a large class can take a while. For many students, a background job queue would be the next step.
- Low perplexity doesn't prove a text is AI. Simple or formal writing can have low perplexity too, and so can writing by people who are not native English speakers.
- The classifier can be wrong, and how well it works depends on the style, length and topic of the text and on the data it was trained on.

## Technologies

Python, Flask, PyTorch, Hugging Face Transformers, HTML,CSS..
