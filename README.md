# VideoDrop

Built by Hany Girgis 01006512355

Paste links separated by spaces or new lines and click **Download**. Accepted links move out of the input immediately. Fix any remaining links and submit again. Two videos can run at once. The next queued video starts when either worker becomes available. Each row has its own cancel button.

![Desktop preview with sample data](docs/desktop.png)

## Sources

YouTube, Facebook, TikTok, Instagram, X, Vimeo, Dailymotion, Streamable, Reddit, Twitch clips, Pinterest and public Google Drive videos are among the sources. **More sources → All supported extractors** shows the eligible extractor names from the installed [yt-dlp](https://github.com/yt-dlp/yt-dlp) release. Multiple extractors may serve a single site. Google video shares work when Google returns one supported video target. A direct video URL is preferable.

A matching link does not guarantee that the provider will permit access. Availability varies by video, location and network. YouTube in particular can require verification from cloud networks. Use only content you own or have permission to save. The app does not request provider logins or browser cookies. Generic pages, playlists, live streams, age-restricted and protected media are out of scope.

VideoDrop selects the best available resolution and audio and uses FFmpeg to merge tracks without re-encoding. Results can include MP4, MKV and WebM. Silent originals may have no sound.

## Windows

Install Python 3.12, uv, FFmpeg with ffprobe, and Deno. Make the tools available on PATH. From the project directory in PowerShell run

```powershell
uv venv --python 3.12 .venv
uv pip install -r requirements.txt
& '.\Start VideoDrop.cmd'
```

Double-click **Start VideoDrop.cmd** for later launches. Visit [the local app](http://127.0.0.1:8764/). **Open folder** opens the VideoDrop folder under Downloads. Existing files are preserved. You can submit up to 1,000 links per request subject to a 4 MiB request limit.

Closing the tab leaves the queue running. **Stop VideoDrop.cmd** stops active transfers. Queued entries resume when the app restarts. Local history and the pending queue are stored in .runtime on this PC. Existing videos in the download folder are indexed locally. Local history is visible to other people using the same Windows computer. The hosted app does not connect to this PC.

## Hosted edition

Optional YouTube recovery is off unless the operator sets `YOUTUBE_PROVIDER=argonfetch` in the server's Compose environment. If direct extraction encounters a bot verification request, VideoDrop checks YouTube oEmbed and can submit the canonical video URL to the [hosted ArgonFetch API](https://docs.argonfetch.dev/api). The provider receives the server request and video ID. Visitor cookies, logins and tracking parameters are never forwarded. Submit only public links you have permission to share. Unlisted links can behave like public links, so never submit confidential URLs. External service availability can change.

One recovery runs at a time. It selects the highest compatible H.264 video and AAC audio streams, checks byte counts, combines them into MP4 without transcoding and checks the duration of both tracks. The normal online file size limit applies. This feature does not connect the server to any Windows installation.

The online queue is shared across visitors, with separate histories and file access keyed by a secure, random first-party browser cookie. Keep the same browser and choose **Save** within one hour of completion. Online job records expire about a day after the file deadline. Clearing cookies loses access to the associated jobs.

- Up to 100 links per batch and per browser per hour, with a 256 KiB request limit. The server admits up to 300 jobs per hour in total. Two workers serve the entire queue in arrival order.
- Each online video is limited to 1 GiB (1,073,741,824 bytes), including audio. The queue allows 8 GiB for completed files and working space combined. Each transfer reserves 2 GiB plus 128 MiB for merging. New transfers must leave at least 4 GiB free after reservations. Expired files are checked every 15 seconds. A download times out after ten minutes. There are also request and connection limits.
- Docker Compose restricts the app to one CPU and 1,280 MiB RAM. The network gateway has a separate 0.25 CPU and 96 MiB limit. The worker uses an internal network. External HTTPS requests pass through a public-address-only gateway. Store the persistent data volume on a monitored disk.

Set PUBLIC_ORIGIN to the exact external HTTPS origin, including any nonstandard port and no trailing slash. Run `docker compose up -d --build` behind a TLS reverse proxy that preserves the Host header and sends traffic to 127.0.0.1:18764. Publish only that HTTP endpoint, never the private gateway or the Windows app. After editing gateway.py, restart the gateway service. Use `docker compose down` to stop without removing the data volume.

## Verification

```powershell
uv pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q tests
.\.venv\Scripts\ruff.exe check .
node --check static/app.js
```

The unit tests use fixtures. The [phone preview](docs/phone.png) also uses sample data.
