FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN sed -i "s/^Components: main$/Components: main non-free/" /etc/apt/sources.list.d/debian.sources && apt-get update && apt-get install -y --no-install-recommends ffmpeg vainfo libmfx1 intel-media-va-driver-non-free fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
COPY scripts ./scripts
RUN chmod -R a+rX /app/scripts
RUN pip install --no-cache-dir . && mkdir -p /data /media && chown -R 1000:1000 /app /data
USER 1000:1000
EXPOSE 8000
CMD ["python", "-m", "iptv_manager"]
