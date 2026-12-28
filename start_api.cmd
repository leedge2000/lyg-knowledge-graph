@echo off
REM 启动粮油知识图谱 API 容器
REM 容器由 Docker Desktop 托管，关闭终端不影响服务

docker start lyg-kg-api >nul 2>&1
if errorlevel 1 (
    echo 容器不存在，正在创建...
    docker run -d --name lyg-kg-api --restart unless-stopped -p 127.0.0.1:8080:8080 -e DATABASE_URL=postgresql://postgres:grain_kg_local_dev@host.docker.internal:5432/lyg_kg -e NEO4J_URI=bolt://host.docker.internal:7687 -e NEO4J_USER=neo4j -e NEO4J_PASSWORD=grain_kg_local_dev -e SEMANTICA_ALLOW_ANONYMOUS=true lyg-api:0.3
)

timeout /t 6 >nul
echo 服务状态:
docker ps --filter name=lyg-kg-api --format "{{.Names}} | {{.Status}}"
echo.
echo 接口文档: http://127.0.0.1:8080/docs