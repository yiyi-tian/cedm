import multiprocessing

# 绑定端口和地址
bind = '0.0.0.0:8000'

# 使用 UvicornWorker 支持 Sanic 和 WebSocket
worker_class = 'uvicorn.workers.UvicornWorker'

# 进程数：您的 ECS 有 2 vCPU，建议设置为 (2 * CPU 核数) + 1 = 5
workers = (multiprocessing.cpu_count() * 2) + 1 

# 日志配置
accesslog = '-' # 输出到 stdout
errorlog = '-'  # 输出到 stderr
loglevel = 'info'
