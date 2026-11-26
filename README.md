# Bot Telegram — Ekstrak Arkib

Bot Telegram yang menerima fail arkib (ZIP, RAR, 7z, TAR, TAR.GZ, TAR.BZ2, TAR.XZ, GZ), mengekstraknya, dan menghantar balik **semua** fail sebagai dokumen.

## Ciri

- Sokongan format: ZIP, RAR, 7z, TAR, TAR.GZ/TGZ, TAR.BZ2/TBZ2, TAR.XZ/TXZ, GZ
- Arkib berkunci kata laluan (caption atau mesej teks seterusnya)
- Tiada had bilangan fail — semua dihantar satu persatu (dengan jeda + RetryAfter)
- Tiada had saiz ekstrak tetap — semakan **ruang cakera** + zip-slip
- Fail melebihi had muat naik → dipecah kepada bahagian 7z/zip dan dihantar
- Had Telegram boleh dikonfigurasi / dinaikkan dengan Bot API tempatan
- Semua mesej pengguna dalam Bahasa Melayu

## Had (lalai)

| Mod | Muat turun | Muat naik | Bahagian pecahan |
|-----|------------|-----------|------------------|
| Cloud Bot API | 20 MB | 50 MB | ~49 MB |
| Local (`TELEGRAM_API_BASE_URL` diset) | **5120 MB (5 GB)** | **2000 MB** | ~1900 MB |

Override dengan `MAX_DOWNLOAD_MB`, `MAX_UPLOAD_MB`, `SPLIT_PART_MB`.

## Keperluan

- Python 3.10+
- `TELEGRAM_EXTRACT_BOT_TOKEN`
- Binari `bin/7zz` dan `bin/unrar`
- Untuk had 5 GB: pelayan [telegram-bot-api](https://github.com/tdlib/telegram-bot-api) tempatan + `TELEGRAM_API_ID` / `TELEGRAM_API_HASH`

## Pemasangan & jalan

```bash
cd /workspace/telegram-extract-bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./start.sh          # auto-restart, log: bot.log
./stop.sh           # henti
```

### Bot API tempatan (pilihan, untuk 5 GB)

```bash
# 1) Dapatkan api_id / api_hash di https://my.telegram.org
# 2) Sediakan (tidak start tanpa kredensial):
./scripts/setup-telegram-bot-api.sh prepare
# 3) Bina / jalankan selepas kredensial ditetapkan:
export TELEGRAM_API_ID=...
export TELEGRAM_API_HASH=...
./scripts/setup-telegram-bot-api.sh build   # atau run
# 4) Arahkan bot:
export TELEGRAM_API_BASE_URL=http://127.0.0.1:8081
./stop.sh; ./start.sh
```

## Penggunaan

1. `/start` di Telegram
2. Hantar arkib sebagai **dokumen**
3. Jika berkunci, balas dengan kata laluan (atau caption)

## Kawalan akses

Hanya pemilik dan pengguna yang diberi kebenaran boleh guna bot ini. Orang lain (termasuk dalam kumpulan) tidak dapat sebarang balasan; kemas kini mereka diabaikan sebelum sebarang muat turun.

- Pemilik: @iambergs dan @helloojaja. @helloojaja akan diikat ke id Telegram pada mesej pertamanya, kemudian dilewati ikut id sahaja.
- Senarai tambahan disimpan dalam `access.json`.
- Pemilik: `/izin add <id|@username>`, `/izin remove …`, `/izin list`. Boleh juga balas mesej seseorang dengan `/izin add` atau `/izin remove`.

## Ujian

```bash
.venv/bin/python test_extract.py
.venv/bin/python test_access.py
```

## Struktur

```
telegram-extract-bot/
  bot.py, access.py, extract.py, start.sh, stop.sh, test_extract.py, test_access.py
  access.json (senarai pengguna; dijana automatik)
  scripts/setup-telegram-bot-api.sh
  bin/7zz, bin/unrar
  requirements.txt, README.md
```

## Mod semasa: Bot API tempatan (tanpa had muat turun)

- Pelayan: `scripts/tgapi-supervisor.sh {start|stop|status}` — `127.0.0.1:8081`, `--local`, data di `telegram-bot-api-server/data`, binari prebuilt (musl) dalam `telegram-bot-api-server/`.
- Kredensial: `/workspace/.tg_api_amoiibot.env` (TG_API_ID / TG_API_HASH).
- Tetapan: `local-api.env` (dibaca oleh `start.sh`; juga memulakan pelayan).
- Muat turun: tiada had; muat naik: 2000 MB; fail lebih besar dipecah ~1900 MB.
- Link post public (`t.me/nama/123`) dan peribadi `t.me/c/<id>/<msg>` (serta julat / 2 link / `/batch`) jika bot ialah ahli/admin dan kandungan tidak dilindungi. Jika bot tiada dalam chat itu, pemilik (`@iambergs`, DM) boleh `/login` akaun Telegram sebagai sandaran. Kandungan dilindungi (Restrict Saving Content) tidak pernah dipintas. Keadaan batch dalam `batches.json`; sesi akaun disulitkan dalam `user_session.enc`.

### Rollback ke api.telegram.org
1. `curl -s -X POST "http://127.0.0.1:8081/bot$TELEGRAM_EXTRACT_BOT_TOKEN/logOut"`
2. `./stop.sh; mv local-api.env local-api.env.off; ./scripts/tgapi-supervisor.sh stop; ./start.sh`
   (cloud API mungkin menolak bot ~10 minit selepas logOut). Fail asal: `*.bak-cloud`.

## Voice note & video bulat

| Hantar | Hasil |
|--------|-------|
| Arkib (ZIP/RAR/7z/TAR…) sebagai dokumen | Diekstrak seperti biasa (tiada perubahan) |
| Pautan post t.me / `/batch` | Seperti biasa |
| Fail audio (mesej audio, atau dokumen MP3/M4A/WAV/OGG/FLAC/AAC/OPUS…) | Ditukar ke OGG Opus mono 48 kHz (48 kbps) dan dihantar sebagai **voice note** (`sendVoice`). Audio lebih 60 minit dipecah setiap 60 minit (maks 24 bahagian). |
| Video (mesej video, atau dokumen MP4/MOV/MKV/WEBM…) | Ditukar ke **video bulat** (`sendVideoNote`): potong segi empat di tengah, 384×384, H.264 + AAC. Had video bulat 60 s: lalai ambil 60 s pertama sahaja. |
| Video + caption `semua` (atau `pecah`/`split`) | Video dipecah setiap 60 s, maks 20 video bulat. |
| Video + caption `asal` | Video tidak ditukar. |

Pemilihan berdasarkan jenis fail: arkib → ekstrak, audio → voice note, video → video bulat. Voice note asli dan video bulat yang dihantar kepada bot diabaikan.

## Hos: Cloudflare Containers (aktif sejak 24 Nov 2026)

Aliran: Telegram webhook → Worker `amoii-bot` (`cf/`, semak `secret_token`) → Durable Object `AmoiiContainer`
→ container (Dockerfile ini: telegram-bot-api `--local` + bot + ffmpeg/7zip/unrar).

- Polisi `durable_object`, saiz custom 1/4 vCPU, 1 GiB RAM, 8 GB disk (fail sampai 2 GB).
- Container hidup bila ada update daripada pengguna dibenarkan (orang lain ditapis di DO, container tak dikejut),
  dan tidur ~10 minit selepas aktiviti terakhir. Kerja panjang (ekstrak/convert/batch) memastikan ia kekal hidup (had 3 jam).
- Sesi Bot API tempatan (td.binlog) disimpan dalam storan DO dan dipulihkan setiap kali hidup (tiada login baharu → elak flood control).
- `access.json` / `batches.json` / sesi akaun tersulit (`user_session.enc`) diselaras ke storan DO.
- Bot juga polling pelayan tempatan; pendua (webhook + tempatan) ditapis ikut chat/message id.
- Rahsia (wrangler secret): `TELEGRAM_BOT_TOKEN`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `WEBHOOK_SECRET`, `INTERNAL_SECRET`.
- Deploy: `cd cf && npx wrangler deploy` (perlu Docker). Endpoint dalaman (header `X-Amoii-Internal`): `/status`, `/selfcheck`, `/stop`, `PUT /session`.

Salinan box (`start.sh`/`ensure-running.sh`) ialah sandaran: dimatikan, autostart dimatikan (`AUTOSTART_DISABLED`).
Untuk revert: padam webhook, kemudian `AMOII_FORCE=1 ./ensure-running.sh`.
