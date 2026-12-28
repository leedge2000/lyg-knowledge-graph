@echo off
REM 重新构建并部署 API 容器（代码变更后使用）

cd /d "%~dp0"

echo [1/4] 构建镜像...
docker build -t lyg-api:0.3 -f infra\Dockerfile.api .
if errorlevel 1 goto :error

echo [2/4] 停止并移除旧容器...
docker stop lyg-kg-api >nul 2>&1
docker rm lyg-kg-api >nul 2>&1

echo [3/4] 启动新容器...
docker run -d --name lyg-kg-api --restart unless-stopped -p 127.0.0.1:8080:8080 -e DATABASE_URL=postgresql://postgres:grain_kg_local_dev@host.docker.internal:5432/lyg_kg -e NEO4J_URI=bolt://host.docker.internal:7687 -e NEO4J_USER=neo4j -e NEO4J_PASSWORD=grain_kg_local_dev -e SEMANTICA_ALLOW_ANONYMOUS=true lyg-api:0.3
if errorlevel 1 goto :error

echo [4/4] 等待启动...
timeout /t 8 >nul
docker ps --filter name=lyg-kg-api --format "{{.Names}} | {{.Status}}"
echo 接口文档: http://127.0.0.1:8080/docs
goto :eof

:error
echo 部署失败，请检查上面的错误信息
exit /b 1