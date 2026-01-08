import os
import mysql.connector
from mysql.connector import errorcode

# ⚠️ 从环境变量加载配置
DB_CONFIG = {
    "user": os.environ.get("DB_USER", "cheese"),
    "password": os.environ.get("DB_PASSWORD", "12345"),
    "host": os.environ.get("DB_HOST", "localhost"), # RDS 实例的内网或公网地址
    "database": os.environ.get("DB_NAME", "device_manager_db") 
}

class MySQLStorageBase:
    """
    MySQL 连接的抽象基类，用于处理连接管理。
    """
    def __init__(self):
        self.cnx = None
        self.cursor = None
        try:
            self.cnx = mysql.connector.connect(**DB_CONFIG)
            # 使用 dictionary=True 使得查询结果返回字典而不是元组
            self.cursor = self.cnx.cursor(dictionary=True) 
        except mysql.connector.Error as err:
            if err.errno == errorcode.ER_ACCESS_DENIED_ERROR:
                print("❌ DB Error: Something is wrong with your user name or password")
            elif err.errno == errorcode.ER_BAD_DB_ERROR:
                print("❌ DB Error: Database does not exist. Did you create 'device_manager_db'?")
            else:
                print(f"❌ DB Error: {err}")
            raise # 停止服务启动

    def _create_table_if_not_exists(self):
        """子类必须实现此方法以创建自己的表。"""
        raise NotImplementedError

    def close(self):
        if self.cursor:
            self.cursor.close()
        if self.cnx:
            self.cnx.close()