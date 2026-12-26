# VF AutoFish

Bot auto-fishing untuk **Virtual Fisher** di Discord (akun & server pribadi), menggunakan `discord.py-self` dan raw `POST /interactions`. Tersedia dalam versi CLI (`vf_autofish_v2.py`) dan GUI (`vf_autofish_gui.py`).

## Fitur

- Slash `/fish` via HTTP interaction dengan fallback prefix/DM
- Deteksi & solver captcha (teks/gambar, OCR.Space atau Tesseract lokal), `/verify`, dan fallback `regen` maks 3x
- Anti-ban: jitter `0–0.35 s`, micro-pause `8–20 s` tiap `25–45` cast, batas `900` cast/jam (rolling), auto-stop saat banned (exit `3`), dan backoff HTTP `429`
- Identitas klien mengikuti token PTB (`discord-desktop-ptb-windows`)
- Pembaca pesan Components V2 (Virtual Fisher 2026)
- Statistik JSON, log berotasi, dump captcha, mode dry-run, `--once`, dan `--max-casts`
- GUI Tkinter: start/stop, log live, statistik, dan pengaturan tersimpan secara lokal

## Struktur File

| File | Fungsi |
|---|---|
| `vf_autofish_gui.py` | Source GUI (Tkinter) |
| `vf_autofish_v2.py` | Bot inti / CLI (`v2.2.0`) |
| `commands.txt` | Daftar lengkap command PowerShell |
| `vf_autofish.ico` | Ikon aplikasi |

> File build & runtime (`VFAutoFish.exe`, `stats.json`, `logs/`, `captcha_dumps/`) diabaikan oleh `.gitignore` dan dibuat secara lokal.

## Persyaratan

- Python `3.12+`
- Dependensi:

```powershell
pip install discord.py-self aiohttp pillow
```

*(Opsional untuk OCR lokal: `pip install pytesseract` + Tesseract terpasang di `PATH`, lalu set `$env:VF_LOCAL_OCR = "1"`.)*

## Cara Pakai — GUI

1. Jalankan GUI:
   ```powershell
   python vf_autofish_gui.py
   ```
   *(Atau jalankan `VFAutoFish.exe` jika sudah di-build secara lokal.)*
2. Isi **Discord Token**, **Channel ID**, **Guild ID** (kosongkan jika DM), dan **OCR API Key** (opsional).
3. Klik **START** (`Ctrl+Enter`). Berhenti dengan **STOP** (`Esc`) atau tutup jendela.

Pengaturan GUI disimpan secara lokal di `%APPDATA%\vf_autofish_gui\settings.json`.

## Cara Pakai — CLI

Set environment variable di PowerShell sebelum menjalankan bot:

```powershell
$env:DISCORD_TOKEN = ""
$env:VF_CHANNEL_ID = ""
$env:VF_GUILD_ID   = ""
$env:OCR_API_KEY   = ""
```

Jalankan bot:

```powershell
python vf_autofish_v2.py --once --dry-run --verbose   # tes tanpa kirim
python vf_autofish_v2.py --once --verbose             # 1 cast
python vf_autofish_v2.py --verbose                    # loop penuh
```

## Cara Mendapatkan Token, ID, dan OCR API Key

### 1. Discord Token
1. Buka **Discord PTB** (disarankan, sesuai profil default `discord-desktop-ptb-windows`).
2. Tekan `Ctrl+Shift+I` untuk membuka DevTools, lalu buka tab **Network**.
3. Di kolom filter ketik `users/@me` (jika kosong, tekan `Ctrl+R` untuk reload).
4. Klik request `@me` → tab **Headers** → bagian **Request Headers** → salin nilai `authorization`.
5. **Jangan bagikan token ke siapa pun** dan jangan logout dari PTB setelah mengambil token (logout akan membuat token mati).

### 2. Channel ID & Guild (Server) ID
1. Di Discord, buka **User Settings** → **Advanced** → aktifkan **Developer Mode**.
2. **Guild (Server) ID:** klik kanan nama/ikon server → **Copy Server ID** *(kosongkan jika memancing lewat DM)*.
3. **Channel ID:** klik kanan channel tujuan → **Copy Channel ID**.

### 3. OCR API Key (Opsional)
Digunakan untuk memecahkan captcha gambar melalui OCR.Space:
1. Kunjungi https://ocr.space/ocrapi dan klik **Get your free API key**.
2. Isi form pendaftaran dengan email aktif, lalu konfirmasi email jika diminta.
3. Salin API key yang dikirim ke email kamu dan masukkan ke `OCR_API_KEY`.

> **Alternatif tanpa API key:** gunakan OCR lokal dengan memasang Tesseract + `pip install pytesseract`, lalu set `$env:VF_LOCAL_OCR = "1"`.

## Environment Variable

| Env | Default | Keterangan |
|---|---|---|
| `DISCORD_TOKEN` | *(wajib)* | Token akun Discord |
| `VF_CHANNEL_ID` | *(wajib)* | ID channel tempat memancing |
| `VF_GUILD_ID` | kosong | ID server (kosong = DM) |
| `OCR_API_KEY` | kosong | API key OCR.Space untuk captcha gambar |
| `VF_FISH_INTERVAL` | `3.6` | Jeda cast (clamp `2–15 s`) |
| `VF_MAX_CASTS_PER_HOUR` | `900` | Batas cast per jam (`0` = off) |
| `VF_VERIFY_OPTION` | `answer` | Nama opsi `/verify` |
| `VF_CLIENT_PROFILE` | `discord-desktop-ptb-windows` | Profil identitas klien |

Daftar lengkap tersedia di docstring `vf_autofish_v2.py` atau `commands.txt`.

## Exit Code

| Code | Arti |
|---|---|
| `0` | Selesai normal |
| `1` | Error runtime |
| `2` | Konfigurasi tidak valid |
| `3` | Akun terdeteksi banned/blocked |
| `4` | Autentikasi gagal (token tidak valid) |
| `130` | Dihentikan pengguna |

## Catatan

- Jangan pernah menyimpan token asli atau API key di dalam repository publik.
- Ambil token dari Discord PTB (`Ctrl+Shift+I` → Network → `api/v9/users/@me` → Request Headers → `Authorization`). Jangan logout dari PTB setelah mengambil token.
- Profil default `discord-desktop-ptb-windows` khusus untuk token PTB.
- Jangan biarkan bot terus mengirim `/fish` saat captcha belum selesai (risiko ban).
