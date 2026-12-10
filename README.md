# EnrootOne Telegram → Cloudinary → Google Sheets (local Windows bot)

The bot runs locally on your Windows laptop. The spreadsheet is online in Google Sheets; no local Excel workbook is created.

## Processing flow

1. Receive a social-media video URL or a Telegram video.
2. Validate caption/description before downloading.
3. Reject missing/blank caption or description without downloading.
4. Download accepted video.
5. Upload video to Cloudinary and obtain its secure URL.
6. Append exactly three fields to Google Sheets:
   - Caption
   - Cloudinary URL
   - About the Post
7. Reply in Telegram with the result.

`About the Post` is derived from available caption/description and title metadata. This version does not perform AI visual analysis.

## A. Create the Google Sheet

1. Open https://sheets.google.com and create a blank spreadsheet.
2. Name it `EnrootOne Media Database`.
3. In row 1, enter these exact headers in cells A1, B1, C1:

   `Caption` | `Cloudinary URL` | `About the Post`

4. Copy the spreadsheet ID from its URL. For a URL like
   `https://docs.google.com/spreadsheets/d/SPREADSHEET_ID/edit`,
   copy only `SPREADSHEET_ID`.

## B. Create Google service-account credentials

1. Open https://console.cloud.google.com/
2. Create a Google Cloud project (or select an existing one).
3. Open **APIs & Services → Library**.
4. Search for **Google Sheets API** and enable it.
5. Search for **Google Drive API** and enable it too.
6. Open **IAM & Admin → Service Accounts**.
7. Create a service account, for example `enrootone-sheets-writer`.
8. Open that service account → **Keys** → **Add Key** → **Create new key** → choose **JSON**.
9. Download the JSON key file.
10. Rename it to `google-service-account.json`.
11. Place it in the same project folder as `bot.py`.
12. Open the JSON file and copy the `client_email` value.
13. Share your Google spreadsheet with that email address as an **Editor**.

Do not share the service-account JSON key with anyone. It grants access as that service account.

## C. Configure .env

1. Run `setup.bat` once.
2. Open the `.env` file it creates.
3. Fill in the Telegram token from BotFather.
4. Fill in Cloudinary Cloud name, API Key and API Secret from https://console.cloudinary.com/
5. Set `GOOGLE_SHEET_ID` to the spreadsheet ID copied in step A.
6. Keep `GOOGLE_SERVICE_ACCOUNT_FILE=google-service-account.json`.
7. Save `.env`.

Example:

```env
TELEGRAM_BOT_TOKEN=123456:replace_me
CLOUDINARY_CLOUD_NAME=replace_me
CLOUDINARY_API_KEY=replace_me
CLOUDINARY_API_SECRET=replace_me
GOOGLE_SHEET_ID=replace_with_spreadsheet_id
GOOGLE_SERVICE_ACCOUNT_FILE=google-service-account.json
GOOGLE_WORKSHEET_NAME=Posts
MAX_VIDEO_MB=100
```

## D. Run

1. Double-click `start.bat`.
2. Open your Telegram bot and send `/start`.
3. Send a supported social-media video URL, or forward a Telegram video with a caption.
4. Successful records appear in the online Google Sheet.

The bot runs on your laptop, so it stops when Windows shuts down or sleeps. The Google Sheet remains online.

## E. Deploy on Render Free (On-Demand Wake URL)

`bot.py` also runs a lightweight HTTP server (`Flask` + `Waitress`) on `0.0.0.0:$PORT` (default `10000`) alongside Telegram polling so it can run on Render's free Web Service tier:

- `GET /wake` — wakes the Render service and confirms whether the bot is awake and polling Telegram (`200` when ready, `202` while starting).
- `GET /health` — reports whether the bot is running and connected to Telegram (`200` when running, `503` otherwise).

### Render setup

1. Push this repo to GitHub (make sure `.env` and `google-service-account.json` remain gitignored).
2. Create a **Web Service** on Render (or deploy via `render.yaml`):
   - **Runtime**: Python 3
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `python bot.py`
   - **Health Check Path**: `/health`
3. Add the required Environment Variables in Render:
   - `TELEGRAM_BOT_TOKEN`
   - `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET`
   - `GOOGLE_SHEET_ID`, `GOOGLE_WORKSHEET_NAME` (`Posts`)
   - `GOOGLE_SERVICE_ACCOUNT_JSON`: paste the full contents of `google-service-account.json` (or upload a Render Secret File and set `GOOGLE_SERVICE_ACCOUNT_FILE` to its path, e.g. `/etc/secrets/google-service-account.json`).
   - `MAX_VIDEO_MB` (`100`)

### On-demand workflow

1. Open `https://<your-service>.onrender.com/wake` in your browser before sending posts (Render Free takes ~1 minute on cold start).
2. Wait until `/wake` responds with `"status": "running"` and `"telegram_connected": true`.
3. Send videos or links to the Telegram bot.
4. Render automatically sleeps after 15 minutes with no inbound HTTP traffic. Avoid running two instances (e.g. local + Render) with the same `TELEGRAM_BOT_TOKEN` at the same time.

## Important behavior / limitations

- Telegram video: checks the Telegram message caption before downloading the file.
- Social URL: uses yt-dlp metadata-only extraction before downloading; if `description` is absent, it rejects the post.
- Social platforms can block extraction, require login/cookies, or change page formats. This project does not bypass access controls.
- Only video URLs and Telegram video messages are handled. Image-only posts are not included.
- Keep the Google Sheet headers exactly as specified. The bot verifies them at startup.
- If Cloudinary upload succeeds but Google Sheets append fails, the Cloudinary asset may exist without a row. Check Cloudinary before retrying to avoid duplicate uploads.
- Cloudinary account storage/bandwidth limits apply.
- Only process content you own or are authorized to download and upload.

## Security

- `.env` and `google-service-account.json` are excluded by `.gitignore`.
- Never commit or send either file.
- If credentials leak, revoke/rotate them in the relevant provider console.

## Troubleshooting

- `SpreadsheetNotFound` / permission error: check `GOOGLE_SHEET_ID` and share the sheet with the service account `client_email` as Editor.
- `API has not been used` error: enable both Google Sheets API and Google Drive API in the selected Cloud project.
- `Missing google-service-account.json`: put the downloaded JSON key beside `bot.py`.
- `InvalidToken`: check the BotFather token.
- `Conflict: terminated by other getUpdates request`: stop other bot instances using the same token.
- `No usable post caption or description`: intentional rejection before media download.
