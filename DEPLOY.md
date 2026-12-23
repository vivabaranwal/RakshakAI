# Deploying Rakshak AI

Everything here runs on free plans.

## 1. Architecture

1. **Vercel** serves the React frontend as static files.
2. The browser calls the FastAPI backend, a Docker container on **Render**.
3. The backend checks each upload, extracts the text (Tesseract OCR for scans and photos), and sends it to **Groq** for analysis.
4. Documents, extracted text and results are stored in **Neon** Postgres. Nothing is kept on Render's disk.
5. Documents are deleted 24 hours after upload.

## 2. Accounts to create

| Service | Used for | Sign up |
|---|---|---|
| Groq | AI model | https://console.groq.com |
| Neon | Postgres database | https://neon.com |
| Render | Backend | https://render.com |
| Vercel | Frontend | https://vercel.com |

Signing in to Render and Vercel with GitHub lets them see this repository.

## 3. Environment variables

**Render (backend)**

| Variable | Value |
|---|---|
| `GROQ_API_KEY` | Groq console > API Keys > Create API Key |
| `DATABASE_URL` | Neon dashboard > Connect > connection string. Keep `?sslmode=require` at the end |
| `ALLOWED_ORIGINS` | Your Vercel URL, for example `https://rakshak-ai-five.vercel.app` |
| `TRUST_PROXY_HEADERS` | `true`, already set by `render.yaml` |

**Vercel (frontend)**

| Variable | Value |
|---|---|
| `VITE_API_URL` | The Render URL, for example `https://rakshak-api.onrender.com` |

Optional backend settings are listed in [`backend/.env.example`](backend/.env.example).

## 4. Deploy steps

Merge the `deploy-ready` pull request into `main` first, then:

**Groq**
1. Open https://console.groq.com/keys, click **Create API Key** and copy it.

**Neon**
1. Click **New Project**, name it `rakshak`, and pick a region close to your Render region.
2. Click **Connect** and copy the connection string. The tables are created on first start.

**Render**
1. Click **New > Blueprint** and select this repository. Render reads `render.yaml`.
2. Fill in `GROQ_API_KEY`, `DATABASE_URL` and `ALLOWED_ORIGINS`, then click **Apply**.
3. Wait for the Docker build and copy the service URL.

**Vercel**
1. Open the existing project (or **Add New > Project** and import this repository).
2. In **Settings**, set **Root Directory** to `frontend`. The framework preset is Vite.
3. In **Settings > Environment Variables**, add `VITE_API_URL` with the Render URL.
4. In **Deployments**, redeploy the latest deployment. Vite reads the variable at build time, so a change always needs a redeploy.

If the Vercel URL is different from what you put in `ALLOWED_ORIGINS`, update it on Render.

## 5. Check that it works

- `https://<render-url>/api/v1/health` should show `"database_ready": true`, `"llm_configured": true` and an empty `problems` list. Anything missing is named there.
- `https://<vercel-url>/personal` should load. The "Waking up the server" banner clears within about a minute.

Smoke test:
1. Click **Try a sample contract**. Several clauses should be highlighted on the PDF within about 30 seconds.
2. Open the chat and ask "Can I leave early?". The answer should refer to the lock-in clause.
3. Click **New document**, then **Try a scanned contract**. The result should show "OCR used on 1 page".

## 6. Decisions

- **Docker instead of Render's Python runtime**, because Tesseract has to be installed in the image.
- **Files are parsed in a separate process** with a time limit and a memory limit, and without the server's secrets. A file that hangs or crashes the parser cannot take the server down.
- **One document is read at a time**, because two OCR jobs may not fit in 512 MB. At most 5 can be queued.
- **Long documents are only partly analysed.** Groq's free plan allows about 8,000 tokens a minute, so a request carries at most 12,000 characters. The longest sections go first, and the summary says how many were checked. Chat sees the first 12,000 characters plus the flagged risks. On a paid plan, raise `MAX_ANALYSIS_CHARS` and `MAX_CHAT_CHARS`.
- **When Groq's quota runs out**, the server waits up to 45 seconds and retries once, then shows "The free AI quota is busy".
- **The default model is `openai/gpt-oss-120b`**, since Groq has retired Llama 3.3 70B. Change it with `GROQ_MODEL`.
- **Rotated pages are saved upright**, because pdf.js misplaces highlights on pages with a rotation flag.
- **Images are stored as PDF**, scaled to A4 at 300 DPI.
- **Interrupted documents** are marked failed when the server restarts, so nobody waits on them.
- **`/health` does not query the database**, so health checks do not use up Neon's compute hours.
- **`canvas` is overridden in `package.json`.** It is an optional, Node-only dependency of pdf.js, and the old version pulled in a vulnerable `tar`.

## 7. Free-tier limits

| Service | Limit |
|---|---|
| Render | Sleeps after 15 minutes idle and takes about a minute to wake. 0.1 CPU, 512 MB RAM, 750 hours a month |
| Neon | 1 GB storage, 100 compute hours and 5 GB transfer a month. Sleeps after 5 minutes idle |
| Groq | About 8,000 tokens a minute and 200,000 a day for this model, so roughly 30 analyses a day. See https://console.groq.com/docs/rate-limits |
| This app | 15 MB and 30 pages per file, 10 uploads an hour and 10 chat questions a minute per visitor |

OCR takes about 40 seconds a page at 0.1 CPU, so a long scan takes several minutes. The page being read is shown while you wait. Uploads are refused once 400 MB is stored.

## 8. Security

**Protected**

- **Documents:** reachable only through a random 128-bit id. Deleted after 24 hours.
- **Uploads:** the type is checked from the file's bytes. Size, page count and image pixels are capped. Encrypted and corrupt files are refused.
- **Abuse:** body size is capped before parsing, and uploads, chat and deletes are rate limited per IP.
- **Prompt injection:** document text is sent as marked data that the model is told not to obey. Model output is only ever shown as text, never run or rendered as HTML.
- **Browser:** CORS allows only the configured origins and `rakshak-ai-*.vercel.app`. A Content-Security-Policy and the usual security headers are set. There are no cookies.
- **Errors:** responses never contain stack traces, and the API docs are off unless `ENABLE_DOCS=true`.
- **Dependencies:** `npm audit` reports nothing. `pip-audit` reports one Pillow issue without a fix (CVE-2026-137940), which needs a TIFF file and `ImageMath`. This app accepts no TIFFs and does not use `ImageMath`.

**Not protected**

- There are no accounts. Anyone who has a document's id can open it until it is deleted.
- Documents are not encrypted by the app, and their text is sent to Groq.
- Rate limits live in memory, so they reset on restart. Someone with many IP addresses can still use up the free quotas.
- Anyone can create a Vercel project named `rakshak-ai-something`, and its pages may call this API. They cannot read other people's documents without the ids.
- A cleverly written contract may still influence the AI's opinion of it.
- The body size limit runs in the app server, as Render has no setting for it.
