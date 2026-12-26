FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg tzdata \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md ./
COPY cleaning_photos ./cleaning_photos
RUN pip install --no-cache-dir .
ENV CLEANING_PHOTOS_HOST=0.0.0.0 CLEANING_PHOTOS_DATA=/data
EXPOSE 8420
CMD ["cleaning-photos", "--no-browser"]
