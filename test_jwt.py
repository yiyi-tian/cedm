import requests
import json

# 测试配置
BASE_URL = 'http://127.0.0.1:8080'
ADMIN_USER = 'admin'
ADMIN_PASSWORD = 'admin123'

def test_jwt验证():
    """仅测试JWT验证功能"""
    print("开始测试JWT验证功能...")
    
    # 1. 获取JWT令牌
    print("\n1. 获取JWT令牌...")
    login_url = f"{BASE_URL}/api/auth/login"
    login_data = {
        'username': ADMIN_USER,
        'password': ADMIN_PASSWORD
    }
    
    response = requests.post(login_url, json=login_data)
    if response.status_code != 200:
        print(f"登录失败: {response.status_code} - {response.text}")
        return False
    
    token_data = response.json()
    token = token_data['token']
    print(f"登录成功，获取到令牌: {token}")
    
    # 2. 测试访问受保护的ECU列表API
    print("\n2. 测试访问受保护的ECU列表API...")
    ecus_url = f"{BASE_URL}/api/ecus"
    headers = {
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json'
    }
    
    response = requests.get(ecus_url, headers=headers)
    print(f"响应状态码: {response.status_code}")
    print(f"响应内容: {response.text}")
    
    if response.status_code == 200:
        print("JWT验证成功！")
        return True
    else:
        print("JWT验证失败！")
        return False

if __name__ == "__main__":
    test_jwt验证()
