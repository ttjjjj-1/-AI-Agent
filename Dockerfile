# Day 24：最小可讲版本的单阶段镜像。
#
# 为什么单阶段：依赖全是纯 wheel（psycopg[binary] 自带二进制），没有编译产物可
# 分阶段搬运；多阶段只能省 pip 缓存，`--no-cache-dir` 已经做到了。
#
# 为什么容器里直接 uvicorn 而不复用 scripts/run_server.py：那个脚本只为 Windows 的
# Proactor 问题存在（psycopg3 不支持），Linux 容器里用不上，保留它反而多一层。
FROM python:3.12-slim

ENV PYTHONIOENCODING=utf-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 先装依赖再拷代码：改代码不会让 pip 层缓存失效。
COPY requirements.txt ./
# 直连 PyPI 为默认；构建失败时可换源重试一次：
#   docker compose build app --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir --timeout 60 --retries 3 \
    --index-url "${PIP_INDEX_URL}" -r requirements.txt

COPY . .
# entrypoint 在 Windows 上写出来可能带 CRLF，sh 会报 `\r: not found`——统一成 LF。
RUN chmod +x entrypoint.sh && sed -i 's/\r$//' entrypoint.sh

EXPOSE 8000
ENTRYPOINT ["/app/entrypoint.sh"]
