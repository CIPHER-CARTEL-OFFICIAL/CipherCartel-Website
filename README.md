# Cipher Cartel — Official Website

Official website for **Cipher Cartel**, a student-run security collective focused on CTFs, hackathons, and security/engineering projects.

> *Curiosity, in formation.*

---

## Features

- **Multi-view Single Page App** — Hash-routed navigation (`#home`, `#about`, `#events`, `#results`, `#writeups`, `#projects`, `#team`, `#contact`) with responsive desktop and mobile menus.
- **In-Person Event Timeline (`#events`)** — Scroll-driven 3-item timeline viewport highlighting in-person CTF finishes with animated progress spine and active-node states.
- **Live CTFtime Sync (`#results`)** — Same-origin `/api/ctftime` endpoint on `server.py` fetches team profile and season results for CTFtime team `445511`, refreshes every 5 minutes while active, caches responses for 5 minutes, and merges live online results with team-submitted in-person entries.
- **Sortable & Searchable Scoreboard** — Instant filtering and sorting by best place, CTF points, or rating points.
- **Contact Form (`#contact`)** — Posts to `/api/contact` with validation, rate limiting, honeypot spam filtering, SMTP SSL/STARTTLS email delivery, and a direct-email fallback when SMTP is not configured.

---

## Project Structure

```text
.
├── api/
│   ├── _core.py            # Shared CTFtime & contact SMTP handlers (private on Vercel)
│   ├── _visitors.py        # Admin-only visitor IP logging backend (private on Vercel)
│   ├── admin/
│   │   └── visitors.py     # Vercel admin-only endpoint for GET/DELETE /api/admin/visitors
│   ├── ctftime.py          # Vercel serverless handler for /api/ctftime
│   ├── contact.py          # Vercel serverless handler for /api/contact
│   └── visit.py            # Vercel serverless handler for POST /api/visit
├── index.html              # Markup for all views and sections
├── styles.css              # Design tokens, responsive layout, and animations
├── app.js                  # Routing, timeline scroll animation, CTFtime sync, and contact form
├── server.py               # Local Python 3 HTTP preview server
├── vercel.json             # Security headers and rewrite rules
├── cipher-cartel-logo.png  # Brand emblem
├── favicon.png             # Cropped CC browser tab icon
└── README.md               # Project documentation
```

---

## Running Locally

Requires **Python 3.10+** (standard library only, no third-party packages required).

```powershell
python server.py
```

Open <http://127.0.0.1:8000/> in your browser.

---

## Contact Form Email Delivery

The contact form posts to `/api/contact`, which forwards submissions to `ciphercartelcollab@gmail.com`. Before starting `server.py`, set these environment variables in your shell (never commit passwords or secrets):

| Variable | Default | Description |
| --- | --- | --- |
| `RESEND_API_KEY` | *(unset)* | Recommended on Vercel: Resend HTTPS API key (port `443`, avoids Gmail serverless SMTP blocks) |
| `CC_RESEND_FROM` | `Cipher Cartel <contact@mail.ciphercartel-team.in>` *(falls back to `onboarding@resend.dev` until domain verifies)* | Sender address used with `RESEND_API_KEY` |
| `CC_SMTP_HOST` | `smtp.gmail.com` | SMTP server host (fallback when `RESEND_API_KEY` is unset) |
| `CC_SMTP_PORT` | `465` | SMTP port (`465` for SSL, `587` for STARTTLS) |
| `CC_SMTP_USER` | `ciphercartelcollab@gmail.com` | SMTP username |
| `CC_SMTP_PASSWORD` | *(unset)* | Gmail app password (keep outside source control) |

### Windows PowerShell Example

```powershell
$env:CC_SMTP_HOST = "smtp.gmail.com"
$env:CC_SMTP_PORT = "465"
$env:CC_SMTP_USER = "ciphercartelcollab@gmail.com"
$appPassword = Read-Host "Gmail app password" -AsSecureString
$env:CC_SMTP_PASSWORD = [System.Net.NetworkCredential]::new("", $appPassword).Password
python server.py
```

Stop the server with `Ctrl+C`, then clear the session variable:

```powershell
Remove-Item Env:CC_SMTP_PASSWORD
```

For **Vercel**, `/api/ctftime` (`api/ctftime.py`), `/api/contact` (`api/contact.py`), `/api/visit` (`api/visit.py`), and `/api/admin/visitors` (`api/admin/visitors.py`) are deployed automatically alongside the static files. Add `CC_SMTP_HOST`, `CC_SMTP_PORT`, `CC_SMTP_USER`, and `CC_SMTP_PASSWORD` under **Project Settings → Environment Variables** in Vercel and redeploy. A static-only host without Python endpoints cannot send email by itself; when SMTP is unconfigured, the form falls back to instructing visitors to email directly.

---

## Admin-Only Visitor IP Backend

Visitor IPs, IP-derived geographic coordinates (`latitude`, `longitude`, `coords`, `map_url`), device info, and ISP carrier are logged silently by `api/_visitors.py` via `POST /api/visit` and are **never** shown on the website or included in contact emails (no browser permissions or GPS prompts are used).

### Environment Variables
| Variable | Required | Description |
| --- | --- | --- |
| `CC_ADMIN_TOKEN` | Yes (to view/clear logs) | Secret bearer token required on `/api/admin/visitors` |
| `UPSTASH_REDIS_REST_URL` | Optional (Vercel persistence) | Upstash Redis REST URL for persistent serverless logs |
| `UPSTASH_REDIS_REST_TOKEN` | Optional (Vercel persistence) | Upstash Redis REST token |

- Locally (`python server.py`), logs are stored in `data/visitors.jsonl` (gitignored and blocked from HTTP access).
- On Vercel, configure `CC_ADMIN_TOKEN` (plus optional Upstash Redis credentials from Vercel Marketplace for persistent storage across cold starts; without Redis, logs use ephemeral `/tmp`).

### Viewing & Clearing Logs (Admin Only)

```powershell
# View latest 100 visitor entries (time, IP, location, IP coordinates, carrier, device, route)
$res = Invoke-RestMethod -Uri "https://ciphercartel-website.vercel.app/api/admin/visitors?limit=100" `
  -Headers @{ Authorization = "Bearer YOUR_CC_ADMIN_TOKEN" }
$res.visitors | Format-Table time_ist, ip, location, latitude, longitude, coords, carrier, device, route -AutoSize

# Or view full details including Google Maps URL & postal code
$res.visitors | Select-Object time_ist, ip, location_source, location, postal, latitude, longitude, coords, map_url, carrier, device, route | Format-List

# Clear stored visitor logs
Invoke-RestMethod -Method Delete -Uri "https://ciphercartel-website.vercel.app/api/admin/visitors" `
  -Headers @{ Authorization = "Bearer YOUR_CC_ADMIN_TOKEN" }
```

---

## Connect

- **CTFtime:** <https://ctftime.org/team/445511>
- **Discord:** <https://discord.gg/wG39N4SmNM>
- **Instagram:** <https://www.instagram.com/cipher._.cartel/>
- **LinkedIn:** <https://www.linkedin.com/company/cipher-cartel/posts/?feedView=all>
- **Email:** <mailto:ciphercartelcollab@gmail.com>
