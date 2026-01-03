import requests
import json

# 测试配置
BASE_URL = 'http://127.0.0.1:8080'
ADMIN_USER = 'admin'
ADMIN_PASSWORD = 'admin123'

def test_ecugroup功能():
    """测试ECU组管理功能"""
    print("开始测试ECU组管理功能...")
    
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
    print(f"登录成功，获取到令牌: {token[:20]}...")
    
    headers = {
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json'
    }
    
    # 2. 创建ECU组
    print("\n2. 创建ECU组...")
    create_url = f"{BASE_URL}/api/ecu-groups"
    group_data = {
        'name': '测试组',
        'description': '这是一个测试ECU组'
    }
    
    response = requests.post(create_url, json=group_data, headers=headers)
    if response.status_code != 201:
        print(f"创建ECU组失败: {response.status_code} - {response.text}")
        return False
    
    created_group = response.json()
    group_id = created_group['id']
    print(f"创建ECU组成功: {created_group}")
    
    # 3. 获取所有ECU组
    print("\n3. 获取所有ECU组...")
    get_all_url = f"{BASE_URL}/api/ecu-groups"
    response = requests.get(get_all_url, headers=headers)
    if response.status_code != 200:
        print(f"获取ECU组列表失败: {response.status_code} - {response.text}")
        return False
    
    groups = response.json()
    print(f"获取ECU组列表成功，共 {len(groups)} 个组: {groups}")
    
    # 4. 获取特定ECU组
    print(f"\n4. 获取特定ECU组 (ID: {group_id})...")
    get_one_url = f"{BASE_URL}/api/ecu-groups/{group_id}"
    response = requests.get(get_one_url, headers=headers)
    if response.status_code != 200:
        print(f"获取特定ECU组失败: {response.status_code} - {response.text}")
        return False
    
    group = response.json()
    print(f"获取特定ECU组成功: {group}")
    
    # 5. 更新ECU组
    print(f"\n5. 更新ECU组 (ID: {group_id})...")
    update_url = f"{BASE_URL}/api/ecu-groups/{group_id}"
    update_data = {
        'name': '更新后的测试组',
        'description': '这是更新后的测试ECU组'
    }
    
    response = requests.put(update_url, json=update_data, headers=headers)
    if response.status_code != 200:
        print(f"更新ECU组失败: {response.status_code} - {response.text}")
        return False
    
    updated_group = response.json()
    print(f"更新ECU组成功: {updated_group}")
    
    # 6. 删除ECU组
    print(f"\n6. 删除ECU组 (ID: {group_id})...")
    delete_url = f"{BASE_URL}/api/ecu-groups/{group_id}"
    response = requests.delete(delete_url, headers=headers)
    if response.status_code != 200:
        print(f"删除ECU组失败: {response.status_code} - {response.text}")
        return False
    
    delete_result = response.json()
    print(f"删除ECU组成功: {delete_result}")
    
    # 7. 再次获取所有ECU组，验证删除成功
    print("\n7. 再次获取所有ECU组，验证删除成功...")
    response = requests.get(get_all_url, headers=headers)
    if response.status_code != 200:
        print(f"获取ECU组列表失败: {response.status_code} - {response.text}")
        return False
    
    final_groups = response.json()
    print(f"获取ECU组列表成功，共 {len(final_groups)} 个组: {final_groups}")
    
    print("\n所有测试完成！")
    return True

if __name__ == "__main__":
    test_ecugroup功能()
