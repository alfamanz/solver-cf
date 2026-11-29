# solver-cf

Backend API untuk **Cloudflare Turnstile token** dan **cf_clearance cookie**. Output selalu JSON —
aman dipakai langsung dari script farm, scraper, atau `jq`.

Python FastAPI (control plane) + Node `playwright-core` worker (browser engine).
Chromium Termux dipakai langsung, tanpa download browser.

```bash
cd ~/solver-cf && ./run.sh          # http://127.0.0.1:8123  · docs: /docs
./solve.py health                   # JSON
```

Token auth otomatis dibuat di `.solver_token` saat boot pertama. Semua endpoint butuh
`Authorization: Bearer <token>` (kecuali `SOLVER_ALLOW_UNAUTHENTICATED=1`).

## Endpoint

| Method | Path | Fungsi |
|---|---|---|
| POST | `/solve` | solve sinkron — turnstile / clearance / auto |
| GET | `/solve` | sama, query params (`?url=&sitekey=`) |
| POST | `/tasks` | solve async → `{task_id, status, poll}` |
| GET | `/tasks/{id}` | status task |
| GET | `/result?id=` | format lama `{errorId, solution:{token}}` |
| GET | `/sitekey?url=` | ekstrak sitekey `0x4…` dari halaman live (HTML → bundle JS → iframe → submit form) |
| POST | `/cookie/replay` | tes cookie + UA lewat curl_cffi (cek clearance tembus atau tidak) |
| POST/GET | `/proxy/check` | egress IP / lokasi lewat proxy |
| GET | `/health` | status engine + browser + upstream |

### `POST /solve`

```json
{"type":"turnstile","url":"https://site/sign-up","sitekey":"0x4AAAA...","timeout_s":60}
{"type":"clearance","url":"https://site/","timeout_s":120}
{"type":"auto","url":"https://site/","sitekey":"0x4AAAA..."}
```

Opsi: `action`, `cdata`, `proxy` (`http://user:pass@host:port`), `user_agent`,
`timeout_s`, `wait_until`.

Response (dipotong):

```json
{
  "ok": true,
  "type": "turnstile",
  "token": "XXXX.DUMMY.TOKEN.XXXX",
  "clearance": null,
  "method": "page-widget",
  "elapsed_ms": 32594,
  "user_agent": "Mozilla/5.0 (X11; Linux x86_64) ... Chrome/157.0.0.0 Safari/537.36",
  "cookie_header": "__cf_bm=...",
  "netscape": "# Netscape HTTP Cookie File\n...",
  "cookies": [{"name": "cf_clearance", "value": "...", "domain": ".site"}],
  "attempts": [],
  "error": null
}
```

Untuk clearance: `ok` true + `clearance` = nilai cookie, plus `cookie_header` / `netscape`
siap dipakai ulang. `cf_clearance` **terikat ke IP + User-Agent** — replay wajib pakai
`user_agent` dari response dan proxy yang sama.

## CLI (JSON murni di stdout)

```bash
./solve.py sitekey   --url https://dashboard.proxyscrape.com/v2/sign-up
./solve.py turnstile --url https://site/  --sitekey 0x4AAAA...
./solve.py clearance --url https://site/  --timeout 120
./solve.py replay    --url https://site/  --cookies "$(jq -r .cookie_header r.json)" --ua "$(jq -r .user_agent r.json)"
./solve.py solve ... --compact | jq -r .token
```

Exit `0` kalau `ok:true`, `1` kalau gagal — stdout tetap JSON di kedua kasus.

## Engine (urutan percobaan)

1. **upstream** — solver lain dengan browser headful + IP bersih (`UPSTREAM_URL`, `UPSTREAM_TOKEN`).
2. **external** — CapSolver / 2Captcha (`CAPSOLVER_KEY`, `TWOCAPTCHA_KEY`), hanya untuk Turnstile.
3. **local** — Chromium Termux + stealth init script.

`cf_clearance` tidak bisa dibeli dari vendor token — harus dari browser yang benar-benar
lolos challenge, jadi jalur local/upstream saja.

## Alur ambil sitekey (`/sitekey`)

Sitekey Turnstile **selalu diawali `0x4`**, jadi yang dicari ya pola itu — tapi tidak
sembarang: `0x4` diikuti deret `A`, karena konstanta hex minified (`0x40000000`) juga
cocok dengan prefix `0x4` dan bikin false positive.

Urutan ekstraksi:

1. **HTML** — `data-sitekey`, atribut `sitekey:`, `iframe src=…sitekey=`, literal `0x4…`.
2. **Bundle JS** — semua `<script src>` halaman di-fetch (max 8, 3 MB per file) dan di-grep.
   SPA sering menaruh key-nya di chunk, bukan di markup.
3. **Iframe widget** — Turnstile me-mount di closed shadow root, tapi URL frame-nya
   membawa key: `/turnstile/f/av0/rch/<id>/0x4AAAA…/`.
4. **Submit form** — hanya kalau langkah 1–3 kosong: isi input pertama, klik kontrol
   `download|convert|get|start|submit|verify`, tunggu widget (±15s).

```bash
./solve.py sitekey --url https://podcastmp3.com/            # auto: submit hanya kalau perlu
./solve.py sitekey --url https://podcastmp3.com/ --submit   # paksa lewati form
./solve.py sitekey --url https://site/ --no-submit          # jangan sentuh form
./solve.py sitekey --url https://site/ --trigger "sign up" --sample "https://x.y/ep/1"
```

Response: `sitekey` (kandidat pertama), `candidates[]` lengkap dengan `source`
(`html`, `js-bundle`, `widget-frame`, `render-hook`, `data-sitekey`), `bundles[]`
(hasil fetch per script), `scripts[]`, `submitted`, `log` langkah submit.

## Proxy pool (`pool.py`)

`cf_clearance` terikat ke exit IP, jadi challenge yang nyangkut di IP seluler ini bisa
lolos di exit lain. `pool.py` yang ngurus rotasinya — health check, pilih exit, lalu
**solve + replay di exit yang sama** (cookie tanpa replay yang lolos itu nggak ada artinya).

```bash
./pool.py check                                  # probe semua proxy → cache JSON
./pool.py list --loc DE                          # lihat pool yang hidup
./pool.py clear --url https://codeku.theresav.eu/ --loc DE --attempts 3
./pool.py clear --url https://site/ --attempts 6 # campur semua negara
```

`clear` berhenti di exit pertama yang `ok:true` **dan** cookie-nya lolos replay; response
berisi `proxy`, `clearance`, `cookie_header`, `netscape`, `user_agent`, plus `attempts[]`
berisi alasan tiap kegagalan.

Default source: `/sdcard/Download/proxyscrape_premium_http_proxies.txt` (override
`--source` / `PROXY_FILE`). Cache: `~/.solver-cf/pool.json`.

> **CRLF**: export ProxyScrape pakai `\r\n`. Tanpa strip, curl bilang
> `Port number was not a decimal number` dan httpx gagal semua — `pool.py` sudah
> stripping, tapi kalau baca filenya manual, strip dulu: `tr -d '\r' < list.txt`.

## Hasil uji di device ini (Infinix, IP seluler)

| Target | Hasil |
|---|---|
| sitekey test `1x00000000000000000000AA` | ✅ token `XXXX.DUMMY…`, `page-widget`, ~5s |
| nopecha `0x4AAAAAAAA-1LUipBaoBpsG` | ✅ token, `page-widget`, ~4s |
| 2captcha `3x00000000000000000000FF` (interactive) | ✅ token, `page-widget`, ~12s |
| podcastmp3 `0x4AAAAAAAJLi3nCheV7anQr` (produksi) | ✅ token 709 char, `page-widget`, ~19s |
| podcastmp3 lewat proxy ikyy (`64.137.10.153`) | ✅ token 794 char, ~30s |
| dashboard.proxyscrape `0x4AAAAAAAFWUVCKyusT9T8r` | ✅ token 709 char, ~27s |
| `/sitekey` podcastmp3.com | ✅ `0x4AAAAAAAJLi3nCheV7anQr` (frame; `--submit` isi input + klik Download) |
| `/sitekey` dashboard.proxyscrape.com | ✅ `0x4AAAAAAAFWUVCKyusT9T8r` (dari URL frame) |
| clearance codeku.theresav.eu via IP seluler | ❌ 403 `cf-mitigated: challenge` |
| clearance codeku via 100 proxy ProxyScrape premium | ❌ 100/100 403 `cf-mitigated: challenge`, dicek tanpa browser |
| clearance codeku via `/sdcard/live.txt` (46 proxy) | ❌ 27 mati, 19 → 403 challenge, 0 halaman asli |

**Turnstile jalan; clearance tidak.** Bedanya: token Turnstile itu hasil kerja browser
dan bisa diverifikasi server target, sedangkan `cf_clearance` bergantung pada reputasi
exit IP. Proxy datacenter apa pun (ProxyScrape, list publik, ikyy) dijawab
`cf-mitigated: challenge` sebelum JS sempat jalan, jadi clearance butuh proxy
**residensial** — sementara Turnstile tidak butuh proxy sama sekali.

### Kenapa Turnstile awalnya gagal di sitekey produksi

Tiga hal bikin CF membalas `401` di endpoint `/pat/` (attestation ditolak) sehingga
token tidak pernah terbit. Semua sudah dicabut; angkanya hasil bisect, bukan dugaan:

| Penyebab | Efek |
|---|---|
| `extraHTTPHeaders` menulis `sec-ch-ua: "Google Chrome"` padahal engine-nya Chromium | header ≠ `navigator.userAgentData` → CF baca kontradiksi |
| `init_script` memalsukan `getHighEntropyValues` jadi `Windows / 15.0.0` | platform JS ≠ `sec-ch-ua-platform: Linux` |
| `init_script` mendefinisikan ulang `webdriver` dan `languages` | Chromium Termux **sudah** benar native (`webdriver=false`, `languages=['en-US','en']` frozen); override-nya mengganti getter dengan arrow function dan array jadi unfrozen — itu sendiri sidik jari |

Sekarang: `sec-ch-ua*` dibiarkan dibuat engine, `init_script` **opt-in**
(`WORKER_INIT=1`), dan `bypassCSP` default mati. `diag_turnstile.js` ada untuk
membedah ulang kalau ada target yang tetap menolak — dia mencetak setiap respons
`challenge-platform` beserta status `/pat/`:

```bash
node diag_turnstile.js https://target/ 0x4AAAAAAA…
```

```bash
# clearance butuh exit residensial, bukan datacenter
./solve.py clearance --url https://temp-mail.org/id/ --proxy http://user:pass@residential:port

# atau solver upstream (VPS + xvfb) — kontraknya identik
export UPSTREAM_URL=http://<vps>:8123 UPSTREAM_TOKEN=<token>
```

## Deploy ke Railway

Repo sudah berisi `Dockerfile`, `railway.json`, dan `scripts/boot.sh` — Railway
mendeteksi Dockerfile sendiri, jadi nggak ada build setting yang perlu diisi.

1. Railway → **New Project** → **Deploy from GitHub repo** → pilih `solver-cf`
2. Tab **Variables**:

| Variable | Default image | Kenapa |
|---|---|---|
| `SOLVER_ALLOW_UNAUTHENTICATED` | `1` | API terbuka — siapa pun yang tahu URL bisa pakai |
| `SOLVER_TOKEN` | — | kalau diisi **dan** `ALLOW_UNAUTHENTICATED=0`, bearer kembali wajib |
| `MAX_CONCURRENCY` | `2` | Chromium 1 halaman ≈ 700MB; turunkan ke `1` di plan kecil |
| `SOLVER_ALLOW_PRIVATE` | `0` | biarkan mati, kalau tidak ini jadi proxy SSRF |
| `CAPSOLVER_KEY` / `TWOCAPTCHA_KEY` | — | fallback token Turnstile |

3. **Settings → Networking → Generate Domain**
4. Healthcheck sudah diarahkan ke `/livez`

### Mode token (opsional)

Image ini default **tanpa auth**. Buat mengunci lagi tanpa ubah kode:

```
SOLVER_ALLOW_UNAUTHENTICATED=0
SOLVER_TOKEN=cfsk_<python3 -c "import secrets;print(secrets.token_urlsafe(32))">
```

Verifikasi:

```bash
HOST=https://solver-cf-production.up.railway.app

curl -s $HOST/livez
curl -s -X POST $HOST/solve -H 'content-type: application/json' \
  -d '{"type":"turnstile","url":"https://podcastmp3.com/","sitekey":"0x4AAAAAAAJLi3nCheV7anQr","timeout_s":70}'
```

Tanpa clone, cukup: `railway init && railway up` dari folder ini (CLI tetap
memakai Dockerfile yang sama).

> **Endpoint terbuka = tagihan lo.** Tanpa auth, siapa pun yang menemukan URL
> bisa menghabiskan CPU-hours dan bandwidth Railway lo. Kalau mulai jalan di
> kuota, set `SOLVER_TOKEN` dan matikan `SOLVER_ALLOW_UNAUTHENTICATED`.

> **IP Railway itu datacenter.** Turnstile tetap terbit token di sana (yang
> dinilai browser, bukan IP), tapi `cf_clearance` tidak — untuk clearance lewat
> `/cookie/replay` lo masih butuh proxy residensial.

## Konfigurasi

`.env.example` → copy ke `.env`. Yang penting:

| Env | Default | Fungsi |
|---|---|---|
| `PORT` | 8123 | port API |
| `SOLVER_TOKEN` | auto | bearer token |
| `MAX_CONCURRENCY` | 2 | antrean task (browser tetap 1 halaman sekaligus) |
| `DEFAULT_TIMEOUT_S` | 60 | budget default per solve |
| `WORKER_HEADLESS` | 1 | 0 = headful (butuh display) |
| `WORKER_PROFILE` | `~/.solver-cf/profile` | profil persisten; `0` = nonaktif |
| `WORKER_INIT` | 0 | 1 = pasang `init_script` (menutupi tanda headless, tapi mengganti nilai yang sudah benar) |
| `WORKER_INIT_SKIP` | — | daftar blok yang dilewati saat `WORKER_INIT=1`: `webdriver,plugins,languages,hardware,webgl,permissions,chrome,notification` |
| `WORKER_CSP` | 0 | 1 = `bypassCSP` (browser mengabaikan CSP halaman — sendiri jadi tanda) |
| `WORKER_ARGS_MIN` | 0 | 1 = argumen Chromium minimal (alat bisect) |
| `WORKER_IDLE_CLOSE_MS` | 180000 (60000 di image) | Chromium ditutup setelah idle sekian ms; 0 RAM selama idle, bayar cold start ~1–3s |
| `UA_PLATFORM` | `X11; Linux x86_64` | harus konsisten dengan OS nyata |
| `CHROME_PATH` | autodetect | binary chromium |
| `SOLVER_ALLOW_PRIVATE` | 0 | izinkan target loopback/privat (SSRF guard) |
| `UPSTREAM_URL` / `UPSTREAM_TOKEN` | — | solver upstream |
| `CAPSOLVER_KEY` / `TWOCAPTCHA_KEY` | — | vendor token Turnstile |

## Catatan teknis

- Turnstile me-mount iframe-nya di **closed shadow root** → `querySelector('iframe')` kosong.
  Deteksi lewat `page.frames()` + `frameElement().boundingBox()`; klik lewat `locator`
  di dalam frame, bukan hitungan koordinat manual.
- Sitekey di SPA tidak ada di HTML — diambil dari URL frame
  (`/turnstile/f/av0/rch/<id>/0x4AAAA.../`) setelah widget muncul (±8s).
- Jangan patch `turnstile.render` di halaman target: widget berhenti render sama sekali.
- Token Turnstile sekali pakai, valid ~300s. `cf_clearance` ~30 menit, terikat IP+UA.
- Satu worker = satu Chromium. Skala = proses worker tambahan, bukan halaman paralel.

## Struktur

```
app/            FastAPI: config, models, auth, store, engines, external, upstream,
                replay (curl_cffi), worker_client
worker/         browser_worker.js (HTTP loopback) + stealth.js
solve.py        CLI JSON
run.sh          bootstrap + uvicorn
```
