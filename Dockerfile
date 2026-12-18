# The image version must match the playwright version in requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.66.0-noble

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN mkdir -p data reports && chown -R pwuser:pwuser data reports
USER pwuser

EXPOSE 8501
CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501"]
