# My Portfolio (Flask + Neon database + Cloudflare R2 + Render)

Two links from one website:

| Link | Who | Password |
|---|---|---|
| `https://YOUR-SITE.onrender.com/` | Your clients | none |
| `https://YOUR-SITE.onrender.com/admin` | You only | yes (`ADMIN_PASSWORD`) |

**Neon (Postgres)** stores your works list, titles, categories, order and profile text.
**R2** stores only the files: originals (photos and videos) **full size**, plus a small gallery preview. The gallery shows a small
preview made in your browser, and the full-size file opens when a client clicks a work.
Uploads go straight from your browser to R2, so large files never overload Render.

---

## 0. Neon database (one time)

1. Neon console → create a project (or use your existing one).
2. Click **Connect** → copy the connection string (it looks like
   `postgresql://user:password@ep-xxxx.region.aws.neon.tech/neondb?sslmode=require`).
   This is `DATABASE_URL`.
3. Nothing else to do: the app creates its two tables (`works`, `settings`) automatically on first start.

## 1. Cloudflare R2 (one time)

1. Cloudflare dashboard → **R2 Object Storage** → **Create bucket** (e.g. `my-portfolio`).
2. Bucket → **Settings → Public access** → enable the **R2.dev subdomain** (or connect your own domain).
   Copy the public URL, e.g. `https://pub-xxxx.r2.dev` → this is `R2_PUBLIC_URL`.
3. Bucket → **Settings → CORS policy** → add (replace the site URL after you know it):

```json
[
  {
    "AllowedOrigins": ["https://YOUR-SITE.onrender.com"],
    "AllowedMethods": ["GET", "PUT", "HEAD"],
    "AllowedHeaders": ["*"],
    "MaxAgeSeconds": 3600
  }
]
```

4. R2 overview → **Manage API tokens** → **Create API token** → permission **Object Read & Write**,
   limited to your bucket. Copy the **Access Key ID** and **Secret Access Key**.
   Your **Account ID** is shown on the R2 overview page.

## 2. Put the code on GitHub

Create a private GitHub repo and upload this folder (the `.env` file is ignored on purpose).

## 3. Render

1. Render → **New → Blueprint** → pick your repo (it reads `render.yaml`).
   (Or **New → Web Service**, build `pip install -r requirements.txt`,
   start `gunicorn app:app --workers 2 --threads 4 --timeout 120`.)
2. Fill in the environment variables:

| Name | Value |
|---|---|
| `ADMIN_PASSWORD` | a long password only you know |
| `DATABASE_URL` | Neon connection string from step 0 |
| `R2_ACCOUNT_ID` | from step 1 |
| `R2_ACCESS_KEY_ID` | from step 1 |
| `R2_SECRET_ACCESS_KEY` | from step 1 |
| `R2_BUCKET` | your bucket name |
| `R2_PUBLIC_URL` | `https://pub-xxxx.r2.dev` (no trailing slash) |
| `ADMIN_PATH` | optional: change `admin` to a secret word to hide the login URL |

3. Deploy, then go back to R2 and put your real Render URL into the CORS `AllowedOrigins`.

Neon can pause an idle database, so the very first visit after a quiet period may take a second or two longer.
Render's free plan sleeps after inactivity (first visit takes ~30 s). The **Starter** plan avoids that.
Nothing is lost on sleep or redeploy: files live in R2 and data lives in Neon.

## Using the admin

- **Works → drop files**: pick a category first, then drop photos/videos. Add YouTube/Vimeo links for long videos.
- **Edit** to set title/category/description, **drag cards** to reorder, **Delete** removes the file from R2.
- **Profile & settings**: name, tagline, about, portrait, email, social links, accent colour.

## Try it on your computer first

```bash
pip install -r requirements.txt
cp .env.example .env        # set ADMIN_PASSWORD and DATABASE_URL, leave R2_* empty
python app.py               # http://localhost:5000  and  /admin
```

Without R2 keys it saves files in `./local_storage` (the database is still Neon) (the admin shows a yellow "Local test mode" badge).

## Notes

- Backup: use Neon's built-in backups / branches for the data, and the R2 bucket (`works/`, `site/`) for the files.
- Deleting a work in the admin removes its row from Neon and its files from R2.
- Videos up to 2 GB by default (`MAX_UPLOAD_MB`). Browsers play MP4 (H.264) best; MOV from some
  cameras may not preview in every browser, but the Open-full-size link always downloads the original.
- Change the password any time in Render env vars (this signs you out).
