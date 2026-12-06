# Video Downloader Bot | بوت تحميل فيديو — @Devi11111l_bot

**Free Telegram bot that downloads videos, photos and audio from 27+ platforms — send a link, get the file.**

👉 **Try it now:** https://t.me/Devi11111l_bot?start=src_github

![Bot screenshot](shot1.png)
![Bot screenshot](shot2.png)

## What it does

Send any supported link to [@Devi11111l_bot](https://t.me/Devi11111l_bot) and the bot sends the media back in seconds — video at 720p with no watermark, photos at original quality, audio as MP3 or voice note. No sign-up, no ads, completely free. Arabic + English interface.

- **Files up to ~450MB** — a local Telegram Bot API server lifts the usual 50MB bot limit, so long videos arrive complete.
- **Oversize files are fit-encoded** at the same resolution instead of rejected, and ZIP archives are unpacked part by part.
- **Works everywhere:** private chat, groups and channels (post a link and it downloads automatically), and inline mode in any chat.
- **Fast:** parallel ranged downloads (a 447MB file in ~80s), repeat links served from cache in about a second.
- **Video tools:** trim, GIF maker, audio extraction, compressor with live progress.
- **AI extras:** video summaries, voice-note translation, rich search with one-tap download links.
- **Channel tools:** publish downloads to your channel, scheduled posts, referral rewards (bulk downloads).

## Supported platforms (27+)

| Category | Platforms |
|---|---|
| Video | YouTube (incl. Shorts), TikTok, Instagram (reels, carousels, photos), Facebook, X (Twitter), Snapchat, Threads, Pinterest, Kwai, Likee, Dailymotion, OK.ru, Streamable, Twitch clips, 9GAG, Bluesky, Imgur, VK, Vimeo |
| Audio | SoundCloud, Bandcamp, YouTube audio (MP3 / voice) |
| Files & file hosts | MEGA (incl. folders), Google Drive, Dropbox, OneDrive, MediaFire, Pixeldrain (incl. lists), direct file links |
| Anything else | A generic fallback attempts any other link automatically |

## How to use

1. Open [@Devi11111l_bot](https://t.me/Devi11111l_bot) and press **Start**.
2. Paste a link from any supported platform.
3. Pick video / audio / voice when asked (long YouTube videos), and the file arrives in the chat.

In groups and channels, just post the link — the bot downloads it automatically.

## بوت تحميل فيديو تيليجرام — تحميل من كل التطبيقات

بوت تحميل فيديو مجاني على تيليجرام: ابعت رابط من يوتيوب أو تيك توك (بدون علامة مائية) أو إنستجرام (ريلز وصور) أو فيسبوك أو X أو سناب شات أو بينترست أو أي تطبيق من أكثر من 27 منصة، وهيوصلك الفيديو أو الصورة أو الصوت في ثواني بجودة 720p. يدعم الملفات الكبيرة حتى ~450MB، ويعمل في المجموعات والقنوات والوضع المضمن (Inline). أدوات إضافية: قص الفيديو، تحويل GIF، استخراج الصوت، ضغط الفيديو، تلخيص الفيديوهات، ترجمة الفويسات. مجاني بالكامل وبالعربي والإنجليزي.

👉 جرّبه الآن: https://t.me/Devi11111l_bot?start=src_github

## Tech notes

- Python + pyTelegramBotAPI, yt-dlp and per-platform resolvers, WARP egress rotation for blocked routes.
- Local Telegram Bot API server for large-file delivery; disk admission lanes + background janitor keep a 1GB disk safe.
- Runs on a free host with 0.5 vCore / 512MB RAM. Media files are deleted after sending; only user ids and referral/source counters are stored. No cookies are used for downloads.

## Run your own

```bash
pip install -r requirements.txt
BOT_TOKEN=... python main.py
```

Environment variables (names only): `BOT_TOKEN`, `ADMIN_CHAT_ID`, `PORT`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `TG_API_ID`, `TG_API_HASH`, `BOT_API_LOCAL`.

## Landing page

https://nouros-cloud.github.io/render-telegram-bot/

Made by **Light · لايت**.
