# Brand Guardian AI — Video Compliance QA Pipeline

Upload a video and get a **PASS / FAIL compliance report**. Brand Guardian AI transcribes the speech, reads the on-screen text, retrieves the relevant advertising rules, and asks an LLM to audit the content against them.

## Contents

- [Features](#features)
- [Architecture](#architecture)
- [Azure services used](#azure-services-used)
- [Tech stack](#tech-stack)
- [Project structure](#project-structure)
- [Getting started](#getting-started)
- [How to use](#how-to-use)
- [API reference](#api-reference)
- [Configuration](#configuration)
- [Limitations](#limitations)
- [Troubleshooting](#troubleshooting)

## Features

- Video upload (or a YouTube link when running locally)
- Speech-to-text and OCR with Azure Video Indexer
- Retrieval-augmented auditing against rule documents (PDF)
- Structured findings with category, severity and description
- Background jobs with polling, so long audits do not hit HTTP timeouts
- Rate limits, upload validation and video length caps for public hosting
- React web UI, REST API and a command-line runner

## Architecture

```mermaid
flowchart LR
    user([User])

    subgraph azure[Microsoft Azure]
        swa[Static Web Apps<br/>React UI]

        subgraph aca[Container Apps]
            api[FastAPI<br/>job queue and rate limits]
            graphflow[LangGraph workflow<br/>Indexer then Auditor]
        end

        vi[Video Indexer<br/>transcript and OCR]
        search[(AI Search<br/>rule vectors)]
        aoai[Azure OpenAI<br/>embeddings and chat]
        blob[(Blob Storage<br/>daily audit counter)]
        insights[Application Insights]
        acr[Container Registry]
        entra[Managed Identity]
    end

    user -->|opens| swa
    user -->|upload video, poll result| api
    swa -.->|serves UI| user
    api --> graphflow
    api --> blob
    graphflow -->|video file| vi
    graphflow -->|embed query, audit| aoai
    graphflow -->|find rules| search
    entra -.->|authorizes| vi
    acr -.->|image| aca
    api -.->|telemetry| insights
```

### Audit flow

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as FastAPI
    participant V as Video Indexer
    participant S as AI Search
    participant O as Azure OpenAI

    U->>A: POST /audit/upload (video file)
    A->>A: validate file, apply rate limits
    A-->>U: 202 job_id
    A->>V: upload video
    loop every 30 s
        A->>V: processing status
    end
    V-->>A: transcript and on-screen text
    A->>O: embed transcript and OCR text
    A->>S: similarity search (top 3 rule chunks)
    S-->>A: matching rules
    A->>O: audit content against rules
    O-->>A: JSON findings
    loop every 5 s
        U->>A: GET /audit/{job_id}
    end
    A-->>U: PASS or FAIL report
```

### Knowledge base indexing (one-time)

```mermaid
flowchart LR
    pdf[Rule PDFs<br/>backend/data] --> split[Split into chunks<br/>1000 chars, 200 overlap] --> embed[Azure OpenAI<br/>embeddings] --> idx[(AI Search index)]
```

## Azure services used

| Service | Role in this project |
|---|---|
| **Azure Video Indexer** | Speech-to-text and OCR on the video |
| **Azure OpenAI** (Azure AI Foundry) | Chat model for the audit; `text-embedding-3-small` for embeddings |
| **Azure AI Search** | Vector store holding the rule document chunks |
| **Azure Blob Storage** | Persists the daily audit counter; a storage account is also used by Video Indexer |
| **Azure Container Apps** | Hosts the FastAPI backend (0–1 replicas) |
| **Azure Container Registry** | Stores and builds the backend Docker image |
| **Azure Static Web Apps** | Hosts the React frontend |
| **Microsoft Entra ID (managed identity)** | Lets the backend call Video Indexer without stored credentials |
| **Application Insights** | Request tracing and telemetry |
| **Log Analytics** | Container logs |
| **Cost Management budgets** | Spending alerts |

Non-Azure: **LangSmith** (optional LLM tracing).

## Tech stack

- **Backend:** Python 3.11, FastAPI, LangGraph, LangChain, [uv](https://docs.astral.sh/uv/)
- **Frontend:** React 18, Vite
- **Media:** ffmpeg / ffprobe, yt-dlp
- **Packaging:** Docker

## Project structure

```
backend/
  src/api/server.py          FastAPI app and job queue
  src/api/uploads.py         Upload streaming and video validation
  src/api/limits.py          URL validation and rate limiting
  src/api/telemetry.py       Application Insights setup
  src/graph/                 LangGraph workflow, nodes and state
  src/services/video_indexer.py
  scripts/index_documents.py Index rule PDFs into AI Search
  data/                      Rule PDFs
frontend/                    React UI
main.py                      Command-line runner
Dockerfile                   Backend image
.env.example                 Configuration template
```

## Getting started

### Prerequisites

- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- Node.js 18+
- [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli)
- ffmpeg (provides `ffprobe`, used to validate uploads)
- An Azure subscription with:
  - Azure OpenAI with a chat deployment and a `text-embedding-3-small` deployment
  - Azure AI Search (the Free tier is enough for a demo)
  - Azure Video Indexer account
  - Storage account

### Setup

```bash
git clone <your-repo-url>
cd <repo-folder>

cp .env.example .env        # then fill in your values
az login                    # local Azure authentication
uv sync

# Build the knowledge base (run once, or after changing the PDFs)
uv run python backend/scripts/index_documents.py
```

### Run

```bash
# Terminal 1: backend on http://localhost:8000 (API docs at /docs)
uv run uvicorn backend.src.api.server:app --reload

# Terminal 2: frontend on http://localhost:5173
cd frontend
npm install
npm run dev
```

The Vite dev server proxies `/api/*` to the backend.

## How to use

### Web UI

1. Open the app.
2. Choose a video file (up to 100 MB and 10 minutes). When running locally you can paste a YouTube link instead.
3. Click **Run Audit** and wait. Processing usually takes a few minutes.
4. Read the status badge, the list of violations and the final summary.

### Command line

Edit the `video_url` in `main.py`, then:

```bash
uv run python main.py
```

### Custom rules

Put your own PDF rule documents in `backend/data/` and run the indexing script again. Re-running adds to the existing index, so delete the index first if you want to replace the rules.

## API reference

| Method | Path | Body | Description |
|---|---|---|---|
| `POST` | `/audit/upload` | raw video file | Start an audit of an uploaded video |
| `POST` | `/audit` | `{"video_url": "..."}` | Start an audit of a YouTube video |
| `GET` | `/audit/{job_id}` | | Job state and result |
| `GET` | `/health` | | Health check |

```bash
curl -X POST http://localhost:8000/audit/upload \
  -H "Content-Type: video/mp4" --data-binary @ad.mp4

curl http://localhost:8000/audit/<job_id>
```

Example result:

```json
{
  "job_id": "…",
  "state": "done",
  "result": {
    "session_id": "…",
    "video_id": "vid_1a2b3c4d",
    "status": "FAIL",
    "final_report": "The video contains unsubstantiated claims…",
    "compliance_results": [
      {
        "category": "Claim Validation",
        "severity": "CRITICAL",
        "description": "Absolute guarantee that the product cures acne overnight."
      }
    ]
  },
  "error": null
}
```

`state` is `queued`, `running`, `done` or `error`.

## Configuration

Required values are listed in [`.env.example`](.env.example). Optional settings:

| Variable | Default | Meaning |
|---|---|---|
| `ALLOWED_ORIGINS` | empty | Comma-separated web origins allowed to call the API |
| `RATE_LIMIT_PER_IP_PER_HOUR` | 3 | Audits per IP address per hour |
| `RATE_LIMIT_PER_DAY` | 20 | Total audits per day |
| `MAX_UPLOAD_MB` | 100 | Largest upload (also change `MAX_UPLOAD_MB` in `frontend/src/App.jsx`) |
| `MAX_VIDEO_SECONDS` | 600 | Longest video |
| `VITE_API_URL` | `/api` | Backend URL, set when building the frontend |

## Limitations

- **YouTube links do not work from the cloud.** YouTube blocks downloads from datacenter IPs, so the deployed UI offers upload only.
- **No user authentication.** A public deployment is protected only by rate limits, so anyone with the URL can use the quota.
- **Jobs are kept in memory** and are lost if the app restarts or scales down.
- **Videos without speech are not audited**, even if they contain on-screen text.
- **Uploads must finish within about 4 minutes.**
- Uploaded videos remain in your Video Indexer account until you delete them.
- Results are AI-generated and need human review. They are not legal advice.

## Troubleshooting

| Problem | Fix |
|---|---|
| `Failed to invoke the Azure CLI` | Retry; if it persists, run `az login` again |
| `Audit skipped … (No Transcript)` | Video processing failed or the video has no speech; check the backend logs |
| `Sign in to confirm you're not a bot` | YouTube blocked the download; upload the file instead |
| `Requested format is not available` | Retry, or `uv lock --upgrade-package yt-dlp` |
| Browser shows a CORS error | Add the UI origin to `ALLOWED_ORIGINS` |
| HTTP 429 | Rate limit reached or server busy |
