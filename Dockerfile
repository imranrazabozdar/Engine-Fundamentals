FROM apify/actor-python:3.13

WORKDIR /usr/src/app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Only the audit engine and the Actor entry point are copied into the image.
COPY defi_risk ./defi_risk
COPY src/main.py ./src/main.py
COPY .actor ./.actor

ENV PYTHONPATH=/usr/src/app
CMD ["python3", "src/main.py"]
