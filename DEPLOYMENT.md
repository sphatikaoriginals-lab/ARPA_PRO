# Deploying ARPA_Pro

Read this top to bottom once before running anything.

## What this deployment is, and is not

This sets up ARPA as an **authenticated, HTTPS, single-instance service with a
clinical audit trail**. That is enough for a hosted demo and for a controlled
pilot.

It does **not** make you compliant with anything. The moment a real patient's
details are entered, you are a Data Fiduciary under India's DPDP Act, handling
health data. Consent, retention, deletion, breach notification and the Gemini
cross-border transfer are legal questions, not deployment steps. See the
go-live requirements doc.

## 0. Before the first deploy

```bash
# From the project folder, on a branch:
git status                       # clean tree
.venv/bin/python -c "import config; print(config.ENV)"
```

Generate a session secret and put it in `.env`:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Copy `.env.example` to `.env` and fill in every value. **Rotate the Gemini and
Eka keys now** — the current ones have been sitting on a laptop.

## 1. Database

Use a managed PostgreSQL 17 instance in an India region:

- AWS RDS, `ap-south-1` (Mumbai)
- Azure Database for PostgreSQL, Central India
- GCP Cloud SQL, `asia-south1` (Mumbai)

Then, pointing `ARPA_DATABASE_URL` at it:

```bash
.venv/bin/python create_database.py      # base schema, first time only
.venv/bin/python migrate.py              # auth, audit log, provenance
.venv/bin/python migrate.py --status     # should show 0 pending
bash scripts/fix_safety_tables.sh        # clinical reference data
.venv/bin/python scripts/smoke_test_safety.py
```

Migrations are immutable once applied. To change the schema, add a new file in
`migrations/`; never edit one that has run. `migrate.py` checksums them and
refuses an edited migration rather than silently skipping it.

### Backups

Turn on automated daily backups and point-in-time recovery, then **rehearse a
restore into a scratch database before launch and write down how long it
took.** An untested backup is not a backup.

## 2. Create the first account

```bash
.venv/bin/python scripts/create_user.py --email you@clinic.in --name "Your Name" --role admin
```

The password is prompted for, never passed as an argument.

## 3. Deploy

```bash
export ARPA_DOMAIN=arpa.example.in     # also put it in .env
docker compose build
docker compose up -d
docker compose logs -f app
```

Caddy obtains the TLS certificate automatically on first request, so point DNS
at the host before starting it.

## 4. Verify, in this order

```bash
# 1. Health, and the database behind it
curl -fsS https://$ARPA_DOMAIN/health
#    -> {"status":"ok","database":"ok","environment":"production"}

# 2. The API refuses anonymous callers
curl -s -o /dev/null -w '%{http_code}\n' https://$ARPA_DOMAIN/api/stats
#    -> 401

# 3. Login works and sets a Secure, HttpOnly cookie
curl -i -s -X POST https://$ARPA_DOMAIN/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"you@clinic.in","password":"..."}' | grep -i set-cookie
#    -> arpa_session=...; HttpOnly; Secure; SameSite=Lax

# 4. An audit carries its ruleset version
#    (with the cookie from step 3)
curl -s https://$ARPA_DOMAIN/api/audit-prescription \
  -b arpa_session=... -H 'Content-Type: application/json' \
  -d '{"medicines":["Warfarin","Diclofenac"]}' | python3 -m json.tool | head -20
#    -> "ruleset_version": "...", and checks_skipped should be EMPTY

# 5. The audit was recorded
psql "$ARPA_DATABASE_URL" -c \
  "SELECT created_at, ruleset_version, overall_risk, duration_ms FROM audit_log ORDER BY audit_id DESC LIMIT 5;"
```

If step 4 shows anything in `checks_skipped`, a clinical table is missing or
empty and those checks did not run. Fix the data before letting anyone use it.

## 5. Configuration that is refused in production

`config.enforce()` runs at startup and the service will not boot if:

- `ARPA_AUTH_DISABLED` is set (the API would be open to anyone with the URL)
- `ARPA_SESSION_SECRET` is still the development value, or under 32 characters
- `ARPA_ALLOWED_ORIGINS` is empty or contains `*`
- `ARPA_DATABASE_URL` is unset

This is deliberate: a failed deploy is much cheaper than a clinical API open to
the internet.

## 6. Still to do before real patients

Tracked properly in the go-live requirements doc; the short version:

- **Clinical**: the golden set (`scripts/test_golden_set.py` currently reports
  every pair as a tracked gap), drug allergy checking, paediatric weight
- **Legal**: DPDP review, consent flow, retention and deletion, a data
  processing agreement with Google, and minimising what is sent to Gemini
- **Regulatory**: CDSCO software-as-a-medical-device classification
- **Operational**: error tracking (Sentry), uptime monitoring, a support
  channel a doctor can reach mid-clinic
- **Multi-clinic**: `app_users.clinic_id` exists, but queries do not filter on
  it yet. Do that before a second clinic is onboarded.

## 7. Rollback

```bash
docker compose down
git checkout <previous-tag>
docker compose up -d --build
```

Database migrations do not roll back automatically. Write a reversing
migration if one is ever needed, and restore from backup if a migration
corrupted data.
