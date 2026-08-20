# AI Facilitator Experiment Platform

[日本語](README.md)

This repository contains the web-based group discussion experiment platform developed for the graduation research project, "Effects of AI Facilitator Behavior on Group Communication."

## Overview

The platform was used to compare human-only discussions with discussions supported by an AI facilitator in goal-oriented communication tasks. Participants join through a browser as A, B, or C and complete two linked rounds consisting of an initial opinion, real-time chat, a shared final answer, a post-discussion opinion, and a questionnaire.

In the AI condition, the same large language model performs two separate roles:

1. The `Intervention Judge` decides whether to respond, who to address, and which intervention type to use.
2. The `Response Generator` creates the messages displayed by AI participant C.

## Main Features

- Experiment groups with two linked rounds
- Separate invitation codes and consent confirmation for A, B, and C
- Real-time chat using WebSocket
- Human-only and AI-facilitator conditions
- Shared final answers with participant confirmation
- Recording of initial opinions, post-discussion opinions, and questionnaires
- Administrator monitor and live AI log
- Automatic JSON, CSV, and summary JSON exports
- Separate `test` and `main` data classifications with counterbalancing

## Technology Stack

- Frontend: React, TypeScript, Vite
- Backend: Python, FastAPI
- Real-time communication: WebSocket
- Database: SQLite
- AI API: OpenAI API

## Requirements

- Python 3.10 or later
- Node.js 20 or later
- npm
- OpenAI API key

## Setup

### 1. Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

From the repository root, run the following script to configure the OpenAI API key and administrator account:

```powershell
.\configure-openai.ps1
```

Alternatively, create `backend/.env` by using `backend/.env.example` as a reference.

### 2. Frontend

```powershell
cd frontend
npm install
```

## Running the Platform

For local development, run the following command from the repository root:

```powershell
.\start-dev.bat
```

- Frontend: `http://localhost:5173`
- Backend: `http://localhost:8100`

To make the platform available on a local network, run:

```powershell
.\start-lan.bat
```

## Tests

```powershell
cd backend
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

```powershell
cd frontend
npm test
npm run lint
npm run build
```

## Research Data and Secrets

This repository does not contain participant data, chat logs, questionnaire responses, databases, exported datasets, or API keys. The runtime directories `backend/data/` and `data/`, as well as `backend/.env`, are excluded from Git.

## Note

This repository publishes the source code of the experiment platform used in the study. Collected research data are not publicly available.
