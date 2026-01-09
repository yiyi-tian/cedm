# storage/event_storage.py
from storage.mysql_storage_base import MySQLStorageBase
import uuid
from datetime import datetime

class EventStorage(MySQLStorageBase):
    FIELDNAMES = [
        "event_id",
        "device_id",
        "event_type",
        "detail",
        "timestamp",
        "latency_sec" 
    ]
    TABLE_NAME = "device_events"

    def __init__(self):
        super().__init__()
        self._create_table_if_not_exists()
        print(f"✅ Event Storage: Table '{self.TABLE_NAME}' ready.")

    def _create_table_if_not_exists(self):
        """创建事件表（如果不存在）"""

        create_table_query = f"""
        CREATE TABLE IF NOT EXISTS {self.TABLE_NAME} (
            id INT AUTO_INCREMENT PRIMARY KEY,
            event_id VARCHAR(255) NOT NULL,
            device_id VARCHAR(255) NOT NULL,
            event_type VARCHAR(100),
            detail TEXT,
            timestamp DATETIME NOT NULL,
            # 【新增字段】：网络延迟，允许为空（不是所有事件都有延迟）
            latency_sec FLOAT NULL, 

            INDEX idx_device_id (device_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
        """
        try:
            self.cursor.execute(create_table_query)
            self.cnx.commit()
        except Exception as e:
            print(f"❌ Failed to create table {self.TABLE_NAME}: {e}")
            raise

    def log(self, device_id, event_type, detail="", latency_sec=None):
        """记录单个事件到数据库，【新增 latency_sec 参数】"""
        if not self.cnx:
            return

        event_data = {
            "event_id": str(uuid.uuid4()),
            "device_id": device_id,
            "event_type": event_type,
            "detail": detail,
            "timestamp": datetime.now(),
            "latency_sec": latency_sec
        }

        columns = ", ".join(self.FIELDNAMES)
        placeholders = ", ".join(["%s"] * len(self.FIELDNAMES))
        insert_query = f"""
            INSERT INTO {self.TABLE_NAME} ({columns})
            VALUES ({placeholders})
        """

        data = [event_data[k] for k in self.FIELDNAMES]

        try:
            self.cursor.execute(insert_query, data)
            self.cnx.commit()
        except Exception as e:
            print(f"❌ EventStorage log error: {e}")
            self.cnx.rollback()

    def query_by_device(self, device_id):
        if not self.cnx:
            return []

        select_query = f"""
            SELECT {', '.join(self.FIELDNAMES)}
            FROM {self.TABLE_NAME}
            WHERE device_id = %s
            ORDER BY timestamp DESC
        """
        try:
            self.cursor.execute(select_query, (device_id,))
            return self.cursor.fetchall()
        except Exception as e:
            print(f"❌ EventStorage query_by_device error: {e}")
            return []