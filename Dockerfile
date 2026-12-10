# One image does every job: `build` turns an OSM extract into the database,
# `serve` answers queries, and osmium-tool is present so a planet-scale input
# can be pre-filtered without a second toolchain. Only the `planet` job downloads (OSM data from Geofabrik); there is no
# second service to stand up, which is what makes this deployable behind an
# air gap as a single artefact.
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl osmium-tool \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first, so code edits do not invalidate the wheel layer.
# The trailing glob makes ./wheelhouse optional: when it exists the build is
# fully offline, when it does not pip falls back to the index.
# Populate it with scripts\Fetch-Wheels.ps1.
COPY requirements.txt wheelhouse*/ /tmp/deps/
RUN cd /tmp/deps \
 && if ls ./*.whl >/dev/null 2>&1; then \
        echo "installing from bundled wheels" && \
        pip install --no-cache-dir --no-index --find-links=. -r requirements.txt; \
    else \
        pip install --no-cache-dir -r requirements.txt; \
    fi \
 && cp requirements.txt /app/requirements.txt \
 && rm -rf /tmp/deps

COPY planet_geocoder/ ./planet_geocoder/
COPY builder/ ./builder/
COPY tests/ ./tests/
# Default settings; compose mounts the deployment's config/ over this read-only.
COPY config/ ./config/
COPY branding/brand.example/ ./branding/brand.example/
COPY entrypoint.sh .

# Belt and braces for Windows build hosts. Files copied over on a USB stick, unzipped
# by Explorer, or edited in Notepad can still carry CRLF. A single stray \r in
# the shebang makes the kernel look for an interpreter named "bash\r", and the
# resulting error names the script rather than the cause.
#
# entrypoint.sh only: scripts/ holds the host-side Windows (.ps1) build
# orchestration, which never runs inside this Linux image, so it is not
# copied in at all.
RUN sed -i 's/\r$//' entrypoint.sh \
 && chmod +x entrypoint.sh
# Fail the build here rather than at container start, where the error message
# names the file and not the reason.
RUN head -c 2 entrypoint.sh | grep -q '#!' \
 || (echo "entrypoint.sh lost its shebang; check the checkout" >&2 && exit 1)

RUN useradd --system --uid 10001 --home /app geocoder \
 && mkdir -p /data /app/data && chown -R geocoder:geocoder /app /data
USER geocoder

VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8080/healthz || exit 1

ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["serve"]
