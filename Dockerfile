FROM python:3.13.9

WORKDIR /

RUN mkdir /app

COPY req.txt /app

RUN pip install --upgrade pip \
    && pip install --no-cache-dir -r /app/req.txt

COPY app /app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

