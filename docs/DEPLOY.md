# Deploying Antwan Studio

The studio is one container: the React app is built into the image and served
by the FastAPI backend on port 8000. AI generation runs on a **Colab GPU
bridge** (`WANGP_MODE=colab`), so the host needs no GPU and no WanGP checkout.

## 1. Start the Colab GPU bridge

Open the notebook (`colab/WanGP_Colab.ipynb`), run it, and copy the bridge URL
and token it prints. The studio reaches the GPU through that URL.

## 2. Configure the host

Copy `.env.example` to `.env` on the host and set at least:

| Variable | Required | Purpose |
|---|---|---|
| `WANGP_API_KEY` | **yes** | Shared secret for the studio. The container refuses to start without it. Use a long random string. |
| `WANGP_COLAB_URL` | yes for generation | Bridge URL from the notebook. |
| `WANGP_COLAB_TOKEN` | yes for generation | Bridge token you chose in the notebook. |
| `ORIS_LLM_API_KEY` | no | Oris's brain (with `ORIS_LLM_MODEL`/`ORIS_LLM_BASE_URL`). Without a model configured, chat only replies with setup help — nothing is planned or generated. |
| `WANGP_ALLOW_OPEN` | no | Set to `1` to run without `WANGP_API_KEY` **only** on a private network. |
| `ANTWAN_REQUIRE_AUTH` | no | SaaS mode: require per-user accounts (login tokens) instead of the shared key. See "SaaS mode" below. |
| `ANTWAN_AUTH_SECRET` | **yes for SaaS** | Signs user tokens. The entrypoint refuses SaaS mode when neither it nor `WANGP_API_KEY` is set. Rotating it signs everyone out. |
| `ANTWAN_ALLOW_REGISTRATION` | no | Set `0` to close sign-ups on a hosted instance (the first account can always bootstrap). |
| `ANTWAN_REQUIRE_VERIFIED_EMAIL` | no | Block login until the email is verified (needs SMTP below). |
| `ANTWAN_BILLING_WEBHOOK_SECRET` + `ANTWAN_PAYMENT_CHECKOUT_URL` | no | Real payments (provider-neutral): subscribe hands the user to your provider's checkout (template with `{user_id}`/`{plan}`), and the plan activates when the provider POSTs a signed event to `/api/billing/webhook` (`X-Billing-Signature: sha256=<hmac-sha256 hex of body>`). Unset = instant stub activation for dev/self-host. |
| `WANGP_SMTP_*`, `ANTWAN_SITE_URL` | no | Password-reset / verification email. `ANTWAN_SITE_URL` is the public origin used in those links. |

`WANGP_MODE` defaults to `colab`. The other modes (`cli`, `api`, `tela`) run
WanGP/tela on a GPU host and are not available inside this image — see the
README's mode docs.

## 3. Run it

```sh
docker compose up -d --build
curl -fsS http://localhost:8000/api/health
```

Open `http://<host>:8000`, enter the access key (`WANGP_API_KEY`) on the Setup
page, and confirm the bridge with **Test bridge**.

Any Docker host works (a VPS, Fly.io, Render, Railway). Put it behind a TLS
proxy (Caddy, nginx, or the platform's HTTPS), because the access key travels
in headers. The container trusts `X-Forwarded-*` headers from any proxy, so
only expose port 8000 through that proxy.

### SaaS mode (per-user accounts)

Set `ANTWAN_REQUIRE_AUTH=1` and `ANTWAN_AUTH_SECRET` (long random string) in
`.env`, then restart. Users register in the browser; the **first account
created becomes the instance admin** — register it immediately after first
start, then set `ANTWAN_ALLOW_REGISTRATION=0` to close sign-ups. Each user
gets an isolated workspace (own jobs, chats, plan quotas); the shared
`WANGP_API_KEY` remains the operator/service credential and the admin panel
lives on the Setup page. Without SMTP configured, password-reset and
verification links are minted but not delivered — set `WANGP_SMTP_HOST`,
`WANGP_SMTP_FROM` (plus `WANGP_SMTP_PORT/USER/PASSWORD/TLS` as needed) and
`ANTWAN_SITE_URL=https://<your public origin>`. Put the instance behind TLS:
bearer tokens travel in headers, exactly like the access key.

## 4. Data

Jobs, Oris chats, saved flows and runs live in the `antwan-data` volume
(`/app/data`). Back it up with the usual Docker volume tools.

## Known limits

- The Colab bridge URL changes whenever the notebook restarts. Update
  `WANGP_COLAB_URL` in `.env` (or save it on the Setup page) and restart. A
  reserved tunnel domain removes this step.
- Generations run one at a time on the GPU in queue order (the image
  defaults `WANGP_WORKERS=1`; the Colab bridge serializes regardless).
- Auth rate limits and the audit trail are per-instance (in-process). Scale
  by running one container per tenant, or move those to shared storage.
