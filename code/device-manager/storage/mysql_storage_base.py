import os
import mysql.connector
from mysql.connector import errorcode

DB_CONFIG = {
    "user": os.environ.get("DB_USER", "cheese"),
    "password": os.environ.get("DB_PASSWORD", "12345"),
    "host": os.environ.get("DB_HOST", "localhost"), 
    "database": os.environ.get("DB_NAME", "device_manager_db") 
}

class MySQLStorageBase:
    def __init__(self):
        self.cnx = None
        self.cursor = None
        try:
            self.cnx = mysql.connector.connect(**DB_CONFIG)
            self.cursor = self.cnx.cursor(dictionary=True) 
        except mysql.connector.Error as err:
            if err.errno == errorcode.ER_ACCESS_DENIED_ERROR:
                print("❌ DB Error: Something is wrong with your user name or password")
            elif err.errno == errorcode.ER_BAD_DB_ERROR:
                print("❌ DB Error: Database does not exist. Did you create 'device_manager_db'?")
            else:
                print(f"❌ DB Error: {err}")
            raise 

    def _create_table_if_not_exists(self):
        raise NotImplementedError

    def close(self):
        if self.cursor:
            self.cursor.close()
        if self.cnx:
            self.cnx.close()