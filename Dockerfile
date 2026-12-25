FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN sed -i "s/^Components: main$/Components: main non-free/" /etc/apt/sources.list.d/debian.sources && apt-get update && apt-get install -y --no-install-recommends ffmpeg vainfo libmfx1 intel-media-va-driver-non-free fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml requirements.lock ./
COPY src ./src
COPY scripts ./scripts
RUN chmod -R a+rX /app/scripts
RUN pip install --no-cache-dir -c requirements.lock . && mkdir -p /data /media && chown -R 1000:1000 /app /data
USER 1000:1000
EXPOSE 8000
CMD ["python", "-m", "iptv_manager"]
