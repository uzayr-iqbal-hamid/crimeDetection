import mysql.connector
from mysql.connector import Error

try:
    # Connect to MySQL
    connection = mysql.connector.connect(
        host='localhost',
        user='root',
        password='uzayr'
    )
    
    if connection.is_connected():
        cursor = connection.cursor()
        
        # Create database
        cursor.execute("CREATE DATABASE IF NOT EXISTS surveillance_db")
        print("✓ Database 'surveillance_db' created successfully")
        
        cursor.close()
        connection.close()
        print("✓ Connection closed")
        
except Error as e:
    print(f"Error: {e}")
