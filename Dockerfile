FROM python:3.12-slim
WORKDIR /app
COPY app.py .
CMD ["python", "-c", "from app import add, divide; print('add:', add(2, 3), '| divide:', divide(10, 2))"]
RUN testing 
