# Curatarr in a container (NAS / server installs; the Windows tray stays the
# desktop route). Everything the app writes - the database, ChromaDB, logs,
# caches, backups and the .env the setup wizard writes - lives in /app/data:
# mount ONE volume there and the container itself stays disposable.
#
#   docker build -t curatarr .
#   docker run -d -p 8000:8000 -v /srv/curatarr:/app/data curatarr
#   (another owner for the data: -e PUID=1000 -e PGID=1000)
#
# deploy/docker-compose.yml is the TrueNAS / compose version.

# python:3.12.15-slim-trixie, pinned to the multi-arch index digest: a tag can
# be re-pointed, a digest cannot (bump both together).
FROM python:3.12.15-slim-trixie@sha256:cb33f7f771ecec2ef1225cf39b159591a040391bd73e4c01f00fdfc4c47611d2

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CURATARR_ENV_FILE=/app/data/.env \
    AUTO_BUILD_MODELS=1 \
    MALLOC_ARENA_MAX=2

WORKDIR /app

# The hash-pinned universal lock (src/deps_lock.py): the same install CI
# tests, every file checked against a sha256 written in the repo. Its own
# layer, so a code-only change does not reinstall the dependencies.
COPY requirements.txt ./
COPY lock/ lock/
RUN pip install --require-hashes -r lock/requirements.txt

COPY src/ src/
COPY frontend/ frontend/
COPY assets/ assets/
COPY build_models.py ./

# The app runs as PUID:PGID, default 568:568 (TrueNAS SCALE's "apps" user;
# Unraid: 99:100). The image starts as root only for the entrypoint: it hands
# /app/data to that user and drops to it with setpriv before the app starts.
# Started with --user, the entrypoint changes nothing and just runs the app.
COPY deploy/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh \
    && mkdir -p /app/data && chown -R 568:568 /app/data
ENV PUID=568 \
    PGID=568
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

# The commit this image was built from (the docker workflow passes it), for
# the version under the sidebar and the "Update available" check. Late in
# the file: a new commit only rebuilds these few layers.
ARG CURATARR_BUILD_SHA=""
ARG CURATARR_BUILD_DATE=""
# release: a vX.Y.Z build (:latest, :X.Y.Z); main: every merge (:main).
# The update check asks about the track the image came from.
ARG CURATARR_BUILD_TRACK="main"
# The build's number: the release it follows plus its commits since
# ("1.3.0+47"; a release itself: "1.3.0"), from git describe.
ARG CURATARR_BUILD_VERSION=""
ENV CURATARR_BUILD_SHA=$CURATARR_BUILD_SHA \
    CURATARR_BUILD_DATE=$CURATARR_BUILD_DATE \
    CURATARR_BUILD_TRACK=$CURATARR_BUILD_TRACK \
    CURATARR_BUILD_VERSION=$CURATARR_BUILD_VERSION
LABEL org.opencontainers.image.revision=$CURATARR_BUILD_SHA \
      org.opencontainers.image.created=$CURATARR_BUILD_DATE \
      org.opencontainers.image.source="https://github.com/Randomname653/Curatarr"

VOLUME ["/app/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=4)"]

# No --reload: an update is a new image, not a file change.
CMD ["python", "-m", "uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--timeout-graceful-shutdown", "8", "--no-server-header"]
