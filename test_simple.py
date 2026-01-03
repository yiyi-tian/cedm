#!/usr/bin/env python3
"""
简单的ECU管理系统测试脚本
用于验证登录和ECU创建功能
"""

import requests
import json

# 配置
BASE_URL = 'http://127.0.0.1:8080'
ADMIN_USER = 'admin'
ADMIN_PASSWORD = 'admin123'

def main():
    """主函数"""
    print("ECU管理系统简单测试脚本")
    print("=" * 50)
    
    # 测试1: 登录获取令牌
    print("\n1. 测试登录功能...")
    login_url = f'{BASE_URL}/api/auth/login'
    login_data = {
        'username': ADMIN_USER,
        'password': ADMIN_PASSWORD
    }
    
    try:
        response = requests.post(login_url, json=login_data, timeout=5)
        if response.status_code == 200:
            login_result = response.json()
            token = login_result['token']
            print(f"✅ 登录成功！")
            print(f"   用户名: {login_result['user']['username']}")
            print(f"   角色: {login_result['user']['role']}")
            print(f"   令牌前20位: {token[:20]}...")
        else:
            print(f"❌ 登录失败: {response.status_code} - {response.text}")
            return 1
    except Exception as e:
        print(f"❌ 登录测试失败: {str(e)}")
        return 1
    
    # 测试2: 创建ECU
    print("\n2. 测试创建ECU功能...")
    create_url = f'{BASE_URL}/api/ecus'
    headers = {
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json'
    }
    
    ecu_data = {
        'name': 'ECU-Test-001',
        'model': 'Model-X',
        'firmware_ver': '1.0.0',
        'edge_node_id': 'node-test-001'
    }
    
    try:
        response = requests.post(create_url, json=ecu_data, headers=headers, timeout=5)
        if response.status_code == 201:
            create_result = response.json()
            print(f"✅ ECU创建成功！")
            print(f"   ECU ID: {create_result['id']}")
            print(f"   ECU名称: {create_result['name']}")
            print(f"   状态: {create_result['status']}")
        else:
            print(f"❌ ECU创建失败: {response.status_code} - {response.text}")
            return 1
    except Exception as e:
        print(f"❌ ECU创建测试失败: {str(e)}")
        return 1
    
    # 测试3: 获取所有ECU
    print("\n3. 测试获取所有ECU功能...")
    get_url = f'{BASE_URL}/api/ecus'
    
    try:
        response = requests.get(get_url, headers=headers, timeout=5)
        if response.status_code == 200:
            get_result = response.json()
            print(f"✅ 获取ECU列表成功！")
            print(f"   共找到 {len(get_result)} 个ECU")
            for ecu in get_result:
                print(f"   - {ecu['name']} (ID: {ecu['id']}, 状态: {ecu['status']})")
        else:
            print(f"❌ 获取ECU列表失败: {response.status_code} - {response.text}")
            return 1
    except Exception as e:
        print(f"❌ 获取ECU列表测试失败: {str(e)}")
        return 1
    
    print("\n" + "=" * 50)
    print("🎉 所有测试通过！系统运行正常")
    print("=" * 50)
    return 0

if __name__ == '__main__':
    import sys
    sys.exit(main())
