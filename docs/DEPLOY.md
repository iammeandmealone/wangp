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

## 4. Data

Jobs, Oris chats, saved flows and runs live in the `antwan-data` volume
(`/app/data`). Back it up with the usual Docker volume tools.

## Known limits

- The Colab bridge URL changes whenever the notebook restarts. Update
  `WANGP_COLAB_URL` in `.env` (or save it on the Setup page) and restart. A
  reserved tunnel domain removes this step.
- Generations run one at a time on the GPU in queue order (the image
  defaults `WANGP_WORKERS=1`; the Colab bridge serializes regardless).
