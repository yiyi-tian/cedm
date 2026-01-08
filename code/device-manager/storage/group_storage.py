# storage/group_storage.py
from storage.mysql_storage_base import MySQLStorageBase
import uuid
import mysql.connector

class GroupStorage(MySQLStorageBase):
    FIELDNAMES = [
        "group_id",
        "group_name"
    ]
    TABLE_NAME = "device_groups"

    def __init__(self):
        super().__init__()
        self._create_table_if_not_exists()
        print(f"✅ Group Storage: Table '{self.TABLE_NAME}' ready.")

    def _create_table_if_not_exists(self):
        """创建群组表（如果不存在）"""
        create_table_query = f"""
            CREATE TABLE IF NOT EXISTS {self.TABLE_NAME} (
                group_id VARCHAR(50) PRIMARY KEY,
                group_name VARCHAR(255) NOT NULL
            );
        """
        try:
            self.cursor.execute(create_table_query)
            self.cnx.commit()
        except Exception as e:
            print(f"❌ Failed to create table {self.TABLE_NAME}: {e}")
            raise

    def create_group(self, group_name):
        """新增群组记录"""
        if not self.cnx: return None
        
        group_id = str(uuid.uuid4())[:8]
        
        insert_query = f"INSERT INTO {self.TABLE_NAME} (group_id, group_name) VALUES (%s, %s)"
        data = (group_id, group_name)
        
        try:
            self.cursor.execute(insert_query, data)
            self.cnx.commit()
            return {"group_id": group_id, "group_name": group_name}
        except mysql.connector.IntegrityError:
            # 理论上 group_id 是 UUID，重复几率极低，但可以捕获 group_name 唯一性等约束
            print("❌ GroupStorage create_group error: Integrity constraint violated.")
            self.cnx.rollback()
            return None
        except Exception as e:
            print(f"❌ GroupStorage create_group error: {e}")
            self.cnx.rollback()
            return None

    def list_groups(self):
        """加载所有群组信息"""
        if not self.cnx: return []
        
        select_query = f"SELECT {', '.join(self.FIELDNAMES)} FROM {self.TABLE_NAME}"
        try:
            self.cursor.execute(select_query)
            return self.cursor.fetchall() 
        except Exception as e:
            print(f"❌ GroupStorage list_groups error: {e}")
            return []

    def update_group(self, group_id, new_group_name):
        """更新群组名称"""
        if not self.cnx: return False
        
        update_query = f"UPDATE {self.TABLE_NAME} SET group_name = %s WHERE group_id = %s"
        data = (new_group_name, group_id)
        
        try:
            self.cursor.execute(update_query, data)
            self.cnx.commit()
            return self.cursor.rowcount > 0
        except Exception as e:
            print(f"❌ GroupStorage update_group error: {e}")
            self.cnx.rollback()
            return False

    def delete_group(self, group_id):
        """删除群组记录"""
        if not self.cnx: return False
        
        delete_query = f"DELETE FROM {self.TABLE_NAME} WHERE group_id = %s"
        
        try:
            self.cursor.execute(delete_query, (group_id,))
            self.cnx.commit()
            return self.cursor.rowcount > 0
        except Exception as e:
            print(f"❌ GroupStorage delete_group error: {e}")
            self.cnx.rollback()
            return False
            
    def get_group_name(self, group_id):
        """根据 ID 获取群组名称"""
        if not self.cnx: return None
        
        select_query = f"SELECT group_name FROM {self.TABLE_NAME} WHERE group_id = %s"
        try:
            self.cursor.execute(select_query, (group_id,))
            result = self.cursor.fetchone()
            return result["group_name"] if result else None
        except Exception as e:
            print(f"❌ GroupStorage get_group_name error: {e}")
            return None