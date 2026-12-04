# Clip Agent v2 - campaign clipper. Separate from the old stack on purpose.
# Deno: yt-dlp needs a JavaScript runtime to solve YouTube's anti-bot challenges (since late 2025);
# without it YouTube lives fail with "Requested format is not available". Twitch doesn't need it.
FROM denoland/deno:bin AS deno
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core ca-certificates \
 && (apt-get install -y --no-install-recommends fonts-symbola || echo "no emoji font available; emoji stay hidden") \
 && rm -rf /var/lib/apt/lists/*
COPY --from=deno /deno /usr/local/bin/deno
# Python packages live in requirements.txt (one list for Docker and for running without it).
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
# yt-dlp changes often to keep up with YouTube. `.\clip.cmd -Update` bumps this to pull the newest one.
ARG YTDLP_REFRESH=1
RUN pip install --no-cache-dir -U "yt-dlp[default]" && deno --version && yt-dlp --version
WORKDIR /app
# Code is mounted from .\clipper at runtime (see compose.clipper.yaml), so edits need no rebuild.
ENTRYPOINT ["python", "-m", "clipper"]
