# Screen Vision AI (Render + GitHub Ready)

A private, login-protected browser AI tool that lets you **share your screen** (`getDisplayMedia`) or paste screenshots (`Ctrl+V`) so the AI sees what you see in real time — backed by a **zero-delay multi-API-key rotation & instant failover pool**.

## Features

- **Login Screen Gate**: HMAC-signed `HttpOnly` cookie session + brute-force rate limiting (`APP_USERNAME` / `APP_PASSWORD`).
- **Live Browser Screen Sharing**: Share your entire screen, an application window, or a browser tab with live preview, **Freeze Frame**, resolution presets (`720p`, `1080p Sharp Text`, `1440p`), clipboard paste (`Ctrl+V`), voice mic input, read-aloud TTS, and optional **Auto-Watch**.
- **Zero-Delay Multi-Key Pool**:
  - Rotates across multiple `GEMINI_API_KEYS` (and optional `OPENROUTER_API_KEYS`) using least-busy round-robin dispatch over persistent keep-alive HTTP connections.
  - **Instant failover**: If one key hits a `429` rate limit or `5xx` error, it automatically cools down that key and immediately routes to the next healthy key in the same request with `0ms` delay.
  - Live **Key Pool Modal** in the top bar shows per-key health, request counts, and response latencies.

---

## Deploy to Render (`onrender.com`) via GitHub

1. **Push this folder to a new GitHub repository**:
   ```bash
   git init
   git add .
   git commit -m "Initial commit: Screen Vision AI"
   git branch -M main
   git remote add origin https://github.com/<your-username>/<your-repo>.git
   git push -u origin main
   ```

2. **Connect to Render**:
   - Go to [dashboard.render.com](https://dashboard.render.com) → **New +** → **Blueprint** (or **Web Service**).
   - Select your GitHub repository. Render automatically detects `render.yaml`!

3. **Set your secret Environment Variables in Render**:
   - `APP_USERNAME`: Your login username (default in `render.yaml` is `admin`).
   - `APP_PASSWORD`: Choose a strong login password.
   - `GEMINI_API_KEYS`: Paste your comma-separated Google Gemini API keys, e.g.:
     ```text
     AIzaSyKeyOne...,AIzaSyKeyTwo...,AIzaSyKeyThree...
     ```
   - *(Optional)* `OPENROUTER_API_KEYS`: Comma-separated OpenRouter keys for cross-provider backup.

4. Click **Deploy** — once live at `https://<your-app>.onrender.com`, sign in and click **Share Screen**!

> **Tip on API Quotas:** Using keys from distinct providers (e.g., Gemini + OpenRouter) or authorized separate billing projects gives the strongest resilience, as single-account free-tier quotas can still be shared at the account level.

---

## Run Locally

```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env to set APP_PASSWORD and GEMINI_API_KEYS
uvicorn app.main:app --reload --port 8000
```
Open `http://localhost:8000` in your browser.
