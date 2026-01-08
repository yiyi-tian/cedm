import mysql.connector
from mysql.connector import errorcode

# ⚠️ 数据库连接配置 (请根据您的环境修改)
DB_CONFIG = {
    "user": "cheese",        # <-- 替换为您的 MySQL 用户名
    "password": "12345",  # <-- 替换为您的 MySQL 密码
    "host": "localhost",
    "database": "device_manager_db"  # <-- 替换为您的数据库名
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