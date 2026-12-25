# rakhwala, as a container that is not root. With no words after it, the demo: a home that does not exist.
FROM python:3.13-slim-trixie
RUN useradd --uid 10001 --create-home rakhwala
WORKDIR /srv/rakhwala
COPY api/requirements.txt api/requirements.txt
RUN pip install --no-cache-dir --disable-pip-version-check -r api/requirements.txt
COPY . .
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001
ENTRYPOINT ["python"]
CMD ["demo/run.py", "--try"]
