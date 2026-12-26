# 🛡️ Rakshak AI

**Live demo:** https://rakshak-ai-five.vercel.app (API: https://rakshak-api-5p79.onrender.com/api/v1/health)

**AI-powered legal contract analysis for India.**

Rakshak AI reads an Indian legal document, flags clauses that are unfair, unenforceable, or
void under **Indian law**, explains each one in plain English, and — crucially — suggests a
corrected clause you can actually use instead.

Every finding is grounded in Indian statute and precedent: the Indian Contract Act 1872,
Consumer Protection Act 2019, DPDP Act 2023, Arbitration & Conciliation Act 1996, MSMED Act
2006, GFR 2017, and Supreme Court authority such as *Percept D'Mark v. Zaheer Khan* and
*Fateh Chand v. Balkishan Das*.

> Rakshak AI provides **legal information, not legal advice**. Consult a practising advocate
> before acting on any analysis.

---

## Features

- Reads PDFs, scans and phone photos (PNG, JPG, WEBP), with OCR in English and Hindi.
- Flags the most serious clauses, with a fairness score, the Indian law behind each finding and a suggested replacement.
- Highlights every flagged clause on the document itself.
- Answers questions about the uploaded document.
- Works without an account. Files are deleted automatically after 24 hours.

On the free AI plan, only the longest sections of a long contract are analysed, and the
summary says when that happens. The findings are written by an AI model and can be wrong.

---

## How it works

1. **Choose your mode** — Personal, Enterprise, or Govt. Each applies a different lens.
2. **Upload a PDF, scan or photo** — rental agreement, offer letter, MSA, tender document.
3. **AI analyses it** — clause by clause, against Indian law, producing a fairness score.
4. **Review the findings** — risky clauses are highlighted **directly on the document**,
   colour-coded by severity, with the offending statute cited.
5. **Get the fix** — each flagged clause comes with a suggested fair replacement, ready to copy.
6. **Ask questions** — the built-in legal assistant answers anything about your document,
   citing the specific clause and the governing Indian provision.

### The three modes

| Mode | For | Focuses on |
|------|-----|-----------|
| **Personal** | Citizens, tenants, employees | Excessive deposits, arbitrary eviction, unenforceable non-competes, forfeiture of dues, waived consumer remedies |
| **Enterprise** | Businesses | Uncapped indemnity, unlimited liability, IP overreach, MSMED 45-day payment breaches, invalid arbitrator appointment, DPDP gaps |
| **Govt** | Officials, auditors | GFR 2017 and CVC violations, restrictive eligibility, collusion indicators under the Competition Act 2002, Article 14 arbitrariness |

### Severity levels

- 🔴 **Fraud Risk** — void or unenforceable under Indian law (e.g. a blanket non-compete under s.27).
- 🟠 **Alert** — heavily one-sided and likely challengeable.
- 🔵 **Caution** — lawful, but worth negotiating.

---

## Tech Stack

**Frontend** — React 19, Vite, TailwindCSS, Framer Motion, Zustand, react-pdf-highlighter
**Backend** — Python, FastAPI, SQLAlchemy, PyMuPDF, Tesseract OCR
**AI** — Groq API (`openai/gpt-oss-120b`)
**Database** — SQLite locally, PostgreSQL in production

---

## Running locally

### Prerequisites
- Node.js 18+
- Python 3.11+
- [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html) with the `eng`, `hin` and `osd`
  data, only needed for scans and photos
- A free Groq API key from [console.groq.com](https://console.groq.com)

### 1. Backend

```bash
cd backend
python -m venv .venv

# Windows
.\.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env        # then add your GROQ_API_KEY
uvicorn app.main:app --reload
```

API runs at `http://127.0.0.1:8000` — interactive docs at `/docs`.

To run the tests, `pip install -r requirements-dev.txt` and then `pytest`. The OCR tests are
skipped if Tesseract is not installed.

### 2. Frontend

```bash
cd frontend
npm install
cp .env.example .env        # defaults to http://localhost:8000
npm run dev
```

App runs at `http://localhost:5173`.

---

## Configuration

### Backend (`backend/.env`)

| Variable | Required | Default | Purpose |
|----------|----------|---------|---------|
| `GROQ_API_KEY` | **Yes** | — | Groq API key for analysis and chat |
| `GROQ_MODEL` | No | `openai/gpt-oss-120b` | Model to use |
| `ALLOWED_ORIGINS` | No | localhost dev ports | Comma-separated CORS origins |
| `DATABASE_URL` | No | local SQLite | Postgres URL in production |
| `ENABLE_DOCS` | No | `false` | Serve the API docs at `/docs` |

The rest are listed in [`backend/.env.example`](backend/.env.example).

### Frontend (`frontend/.env`)

| Variable | Default | Purpose |
|----------|---------|---------|
| `VITE_API_URL` | `http://localhost:8000` | Backend base URL |

---

## Deploy for free

1. **Neon:** create a project and copy its connection string.
2. **Render:** New > Blueprint, pick this repo, and set `DATABASE_URL` (from Neon), `GROQ_API_KEY`
   (from Groq) and `ALLOWED_ORIGINS` (your Vercel URL).
3. **Vercel:** import the repo with `frontend` as the root directory, and set `VITE_API_URL` to the
   Render URL.

The first request after 15 idle minutes takes about a minute, because the free server has to wake up.

Full steps, limits and security notes are in [DEPLOY.md](DEPLOY.md).

---

## API

| Method | Endpoint | Purpose |
|--------|----------|---------|
| `GET` | `/api/v1/health` | Health check, with a list of missing settings |
| `POST` | `/api/v1/analyze` | Upload a file (`file`, `mode`) → `202` with `doc_id` |
| `GET` | `/api/v1/status/{doc_id}` | Poll analysis; returns clauses when `COMPLETED` |
| `GET` | `/api/v1/file/{doc_id}` | The stored PDF |
| `POST` | `/api/v1/chat/{doc_id}` | Ask a question about the document |
| `DELETE` | `/api/v1/document/{doc_id}` | Delete a document and its results |

Analysis runs in the background: `/analyze` returns immediately with `202`, then the client
polls `/status` until `COMPLETED` or `FAILED`. Failures carry a human-readable `error`.

---

## Project structure

```
RakshakAI/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI routes and the analysis task
│   │   ├── config.py            # env-driven configuration
│   │   ├── database.py          # engine and migrations
│   │   ├── models.py            # Document & Clause models
│   │   ├── security.py          # size limits, rate limits, headers
│   │   ├── worker.py            # reads untrusted files in its own process
│   │   └── services/
│   │       ├── indian_law.py    # Indian statutes + prompt construction
│   │       ├── clause_analyzer.py
│   │       ├── llm.py           # Groq calls
│   │       ├── pdf_extractor.py # text + bounding boxes
│   │       ├── ocr.py           # Tesseract
│   │       └── sandbox.py       # starts the worker with a time limit
│   ├── tests/
│   └── Dockerfile
├── frontend/
│   ├── public/samples/          # sample contracts for the demo
│   └── src/
├── DEPLOY.md
└── render.yaml
```

## License

Proprietary — built for demonstration and specialised legal AI analysis in India.
