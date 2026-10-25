# 使用官方 Python 基础镜像
FROM python:3.10-slim

# 设置工作目录
WORKDIR /app

# 复制依赖文件并安装。这利用了 Docker 缓存，如果依赖不变，构建会更快。
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/

# 复制您的项目代码到容器中
# 假设您的应用入口文件和配置都在 /root/cedm/ 下
COPY . .

# 容器运行时使用的端口
EXPOSE 8000

# 容器启动命令：使用 Gunicorn 启动 Sanic 应用
# 注意：我们使用 gunicorn_config.py 作为配置文件，
# 并且运行 app:app (在 app.py 中定义的 Sanic 实例)
# CMD ["gunicorn", "app:app", "-c", "gunicorn_config.py"]

# 启动服务
CMD ["python", "app.py"]