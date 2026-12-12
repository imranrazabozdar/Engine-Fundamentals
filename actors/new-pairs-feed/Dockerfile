FROM apify/actor-python:3.13
WORKDIR /usr/src/app
# Shared defi_risk package from the same public repository.
ADD https://codeload.github.com/imranrazabozdar/Engine-Fundamentals/tar.gz/refs/heads/main /tmp/ef.tgz
RUN mkdir /tmp/ef && tar -xzf /tmp/ef.tgz -C /tmp/ef --strip-components=1 \
 && pip install --no-cache-dir -r /tmp/ef/requirements.txt \
 && cp -r /tmp/ef/defi_risk ./defi_risk && rm -rf /tmp/ef /tmp/ef.tgz
COPY src ./src
COPY .actor ./.actor
ENV PYTHONPATH=/usr/src/app
CMD ["python3", "src/main.py"]
