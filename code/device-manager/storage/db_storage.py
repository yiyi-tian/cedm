# storage/db_storage.py (设备存储)

from storage.mysql_storage_base import MySQLStorageBase
import mysql.connector


class DBStorage(MySQLStorageBase):
    FIELDNAMES = [
        "device_id",
        "device_type",
        "status",
        "last_heartbeat",
        "created_at",
        "group_id",
        "secret_key"
    ]
    TABLE_NAME = "devices"

    def __init__(self):
        super().__init__()
        self._create_table_if_not_exists()
        print(f"✅ Device Storage: Table '{self.TABLE_NAME}' ready.")

    def _create_table_if_not_exists(self):
        """创建设备表（如果不存在）"""
        create_table_query = f"""
            CREATE TABLE IF NOT EXISTS {self.TABLE_NAME} (
                device_id VARCHAR(255) PRIMARY KEY,
                device_type VARCHAR(255),
                status VARCHAR(50),
                last_heartbeat TEXT,
                created_at TEXT,
                group_id VARCHAR(50) DEFAULT NULL,
                secret_key TEXT NOT NULL
            );
        """
        try:
            self.cursor.execute(create_table_query)
            self.cnx.commit()
        except Exception as e:
            print(f"❌ Failed to create table {self.TABLE_NAME}: {e}")
            raise

    # =========================
    # CREATE
    # =========================
    def save(self, device):
        if not self.cnx:
            return

        d = device.to_dict()
        columns = ", ".join(self.FIELDNAMES)
        placeholders = ", ".join(["%s"] * len(self.FIELDNAMES))

        update_clauses = ", ".join(
            [f"{col}=VALUES({col})" for col in self.FIELDNAMES if col not in ("device_id", "secret_key")]
        )

        insert_query = f"""
            INSERT INTO {self.TABLE_NAME} ({columns}) 
            VALUES ({placeholders})
            ON DUPLICATE KEY UPDATE {update_clauses};
        """

        data = [d.get(key) for key in self.FIELDNAMES]

        try:
            self.cursor.execute(insert_query, data)
            self.cnx.commit()
        except Exception as e:
            print(f"❌ DBStorage save error: {e}")
            self.cnx.rollback()

    # =========================
    # READ
    # =========================
    def load_all(self):
        """加载所有设备信息（不含 secret_key）"""
        if not self.cnx:
            return []

        select_query = f"SELECT {', '.join(self.FIELDNAMES)} FROM {self.TABLE_NAME}"
        try:
            self.cursor.execute(select_query)
            results = self.cursor.fetchall()

            # 安全处理
            for r in results:
                if isinstance(r, dict):
                    r.pop("secret_key", None)

            return results
        except Exception as e:
            print(f"❌ DBStorage load_all error: {e}")
            return []

    def load_device_with_secret(self, device_id):
        """用于鉴权，返回完整数据"""
        if not self.cnx:
            return None

        select_query = f"""
            SELECT {', '.join(self.FIELDNAMES)} 
            FROM {self.TABLE_NAME} 
            WHERE device_id = %s
        """
        try:
            self.cursor.execute(select_query, (device_id,))
            return self.cursor.fetchone()
        except Exception as e:
            print(f"❌ DBStorage load_device_with_secret error: {e}")
            return None

    # ✅ 标准接口（🔥核心修复点）
    def get(self, device_id):
        """统一对外接口"""
        return self.load_device_with_secret(device_id)

    def list(self):
        """统一接口（可选增强）"""
        return self.load_all()

    # =========================
    # UPDATE
    # =========================
    def update_device(self, device_data):
        """根据 device_id 更新设备"""
        if not self.cnx:
            return False

        set_clauses = ", ".join(
            [f"{col} = %s" for col in self.FIELDNAMES if col != "device_id"]
        )
        update_query = f"""
            UPDATE {self.TABLE_NAME} 
            SET {set_clauses} 
            WHERE device_id = %s
        """

        data = [device_data.get(key) for key in self.FIELDNAMES if key != "device_id"]
        data.append(device_data.get("device_id"))

        try:
            self.cursor.execute(update_query, data)
            self.cnx.commit()
            return self.cursor.rowcount > 0
        except Exception as e:
            print(f"❌ DBStorage update_device error: {e}")
            self.cnx.rollback()
            return False

    # ✅ 标准接口（🔥统一 Service 调用）
    def update(self, device_id, device_data):
        return self.update_device(device_data)

    # =========================
    # DELETE
    # =========================
    def delete_device(self, device_id):
        if not self.cnx:
            return False

        delete_query = f"DELETE FROM {self.TABLE_NAME} WHERE device_id = %s"

        try:
            self.cursor.execute(delete_query, (device_id,))
            self.cnx.commit()
            return self.cursor.rowcount > 0
        except Exception as e:
            print(f"❌ DBStorage delete_device error: {e}")
            self.cnx.rollback()
            return False

    # ✅ 标准接口
    def delete(self, device_id):
        return self.delete_device(device_id)